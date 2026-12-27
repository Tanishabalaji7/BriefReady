"""Dual SQLite / PostgreSQL data layer with versioned schema migrations.

Uses PostgreSQL automatically whenever DATABASE_URL is set, and falls back to
local SQLite (BRIEFREADY_DB_PATH or backend/briefready.db) otherwise.
All queries use parameterised placeholders exclusively and never log DATABASE_URL.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, Optional, Sequence

logger = logging.getLogger(__name__)

DatabaseBackend = Literal["postgres", "sqlite"]

_DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent.parent / "briefready.db"
_PG_MIGRATION_LOCK_KEY = 7283941


def get_db_path() -> Path:
    """Return the configured SQLite database file path."""
    custom = os.getenv("BRIEFREADY_DB_PATH", "").strip()
    return Path(custom) if custom else _DEFAULT_DB_PATH


def get_database_url() -> str:
    """Return the raw DATABASE_URL env var (empty string when unset)."""
    return os.getenv("DATABASE_URL", "").strip()


def get_database_backend() -> DatabaseBackend:
    """Return 'postgres' when DATABASE_URL is set, otherwise 'sqlite'."""
    return "postgres" if get_database_url() else "sqlite"


def normalize_postgres_url(url: str) -> str:
    """Convert postgres:// (or SQLAlchemy postgresql+driver://) URLs to postgresql:// for psycopg."""
    cleaned = url.strip()
    lower = cleaned.lower()
    if lower.startswith("postgres://"):
        return "postgresql://" + cleaned[len("postgres://") :]
    if lower.startswith("postgresql+psycopg://"):
        return "postgresql://" + cleaned[len("postgresql+psycopg://") :]
    if lower.startswith("postgresql+psycopg2://"):
        return "postgresql://" + cleaned[len("postgresql+psycopg2://") :]
    if lower.startswith("postgresql://"):
        return cleaned
    raise ValueError("Unsupported DATABASE_URL scheme; expected postgres:// or postgresql://.")


def _adapt_sql(sql: str, backend: DatabaseBackend) -> str:
    """Adapt '?' parameter placeholders to '%s' for PostgreSQL outside quoted string literals."""
    if backend != "postgres":
        return sql

    out: list[str] = []
    in_single_quote = False
    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single_quote and i + 1 < length and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single_quote = not in_single_quote
        elif ch == "?" and not in_single_quote:
            out.append("%s")
        elif ch == "%":
            out.append("%%")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class DBCursor:
    """Unified cursor wrapper returning dict rows on both SQLite and PostgreSQL."""

    def __init__(self, raw_cursor: Any, backend: DatabaseBackend) -> None:
        self._cursor = raw_cursor
        self._backend = backend

    @property
    def rowcount(self) -> int:
        return int(self._cursor.rowcount)

    def fetchone(self) -> Optional[dict[str, Any]]:
        row = self._cursor.fetchone()
        if row is None:
            return None
        return dict(row)

    def fetchall(self) -> list[dict[str, Any]]:
        rows = self._cursor.fetchall()
        return [dict(row) for row in rows]


class DBConnection:
    """Unified database connection wrapper supporting parameterised SQL on SQLite and PostgreSQL."""

    def __init__(self, raw_conn: Any, backend: DatabaseBackend) -> None:
        self._conn = raw_conn
        self.backend: DatabaseBackend = backend

    def execute(self, sql: str, params: Sequence[Any] = ()) -> DBCursor:
        adapted_sql = _adapt_sql(sql, self.backend)
        if self.backend == "postgres":
            cur = self._conn.cursor()
            cur.execute(adapted_sql, tuple(params))
            return DBCursor(cur, self.backend)
        cur = self._conn.execute(adapted_sql, tuple(params))
        return DBCursor(cur, self.backend)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


@contextmanager
def connect() -> Iterator[DBConnection]:
    """Open a database connection to PostgreSQL (when DATABASE_URL is set) or SQLite."""
    backend = get_database_backend()
    if backend == "postgres":
        import psycopg
        from psycopg.rows import dict_row

        conn_str = normalize_postgres_url(get_database_url())
        raw_conn = psycopg.connect(conn_str, row_factory=dict_row, connect_timeout=10)
    else:
        db_path = get_db_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        raw_conn = sqlite3.connect(str(db_path), timeout=10.0)
        raw_conn.row_factory = sqlite3.Row
        raw_conn.execute("PRAGMA foreign_keys = ON")

    db_conn = DBConnection(raw_conn, backend)
    try:
        yield db_conn
        db_conn.commit()
    except Exception:
        db_conn.rollback()
        raise
    finally:
        db_conn.close()


def _table_columns(conn: DBConnection, table_name: str) -> set[str]:
    if conn.backend == "postgres":
        rows = conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = ?
            """,
            (table_name,),
        ).fetchall()
        return {str(r["column_name"]) for r in rows}

    # SQLite: table_name is strictly internal constant
    if table_name not in (
        "users",
        "analyses",
        "login_attempts",
        "clarification_links",
        "clarification_answers",
        "analysis_versions",
        "scope_comparisons",
        "password_reset_tokens",
    ):
        raise ValueError(f"Unsupported table name: {table_name}")
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r["name"]) for r in rows}


def _migration_001_initial_schema(conn: DBConnection) -> None:
    """Create core users, analyses, and login_attempts tables and indexes if missing."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS analyses (
            id TEXT PRIMARY KEY,
            user_id TEXT REFERENCES users(id),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            title TEXT NOT NULL,
            original_text TEXT NOT NULL,
            result_json TEXT,
            approvals_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('in_review', 'approved'))
        )
        """
    )

    if conn.backend == "postgres":
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS login_attempts (
                id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                email TEXT NOT NULL,
                ip_address TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
    else:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS login_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                ip_address TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_login_attempts_email_created ON login_attempts (email, created_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_login_attempts_ip_created ON login_attempts (ip_address, created_at)"
    )


def _migration_002_legacy_columns(conn: DBConnection) -> None:
    """Non-destructively add password_hash / user_id to legacy tables and index user_id."""
    user_cols = _table_columns(conn, "users")
    if "password_hash" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")

    analyses_cols = _table_columns(conn, "analyses")
    if "user_id" not in analyses_cols:
        conn.execute("ALTER TABLE analyses ADD COLUMN user_id TEXT REFERENCES users(id)")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_analyses_user_created ON analyses (user_id, created_at)"
    )


def _migration_003_clarification_tables(conn: DBConnection) -> None:
    """Add clarification_links, clarification_answers, and public rate-limit tables."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS clarification_links (
            id TEXT PRIMARY KEY,
            analysis_id TEXT NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id),
            token_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked_at TEXT,
            questions_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_links_analysis ON clarification_links (analysis_id, user_id, created_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_links_token_hash ON clarification_links (token_hash)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS clarification_answers (
            id TEXT PRIMARY KEY,
            link_id TEXT NOT NULL REFERENCES clarification_links(id) ON DELETE CASCADE,
            analysis_id TEXT NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
            item_id TEXT,
            question_id TEXT NOT NULL,
            answer_text TEXT NOT NULL,
            respondent_name TEXT,
            submitted_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending', 'approved', 'rejected')),
            reviewed_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_answers_analysis ON clarification_answers (analysis_id, status, submitted_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_answers_link ON clarification_answers (link_id)"
    )

    if conn.backend == "postgres":
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS clarification_rate_limits (
                id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                bucket_type TEXT NOT NULL,
                bucket_key TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
    else:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS clarification_rate_limits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bucket_type TEXT NOT NULL,
                bucket_key TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_clarification_rl_bucket ON clarification_rate_limits (bucket_type, bucket_key, created_at)"
    )


def _migration_004_clarification_link_metadata(conn: DBConnection) -> None:
    """Add optional client-facing title and intro message columns to clarification_links."""
    link_cols = _table_columns(conn, "clarification_links")
    if "client_title" not in link_cols:
        conn.execute("ALTER TABLE clarification_links ADD COLUMN client_title TEXT")
    if "intro_message" not in link_cols:
        conn.execute("ALTER TABLE clarification_links ADD COLUMN intro_message TEXT")


def _migration_005_scope_changes_and_versions(conn: DBConnection) -> None:
    """Add immutable analysis_versions and scope_comparisons tables."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS analysis_versions (
            id TEXT PRIMARY KEY,
            analysis_id TEXT NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id),
            version_no INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            label TEXT NOT NULL,
            snapshot_json TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('initial', 'approval', 'reply_approved', 'change_applied', 'restore')),
            UNIQUE (analysis_id, version_no)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_analysis_versions_analysis ON analysis_versions (analysis_id, user_id, version_no)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scope_comparisons (
            id TEXT PRIMARY KEY,
            analysis_id TEXT NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id),
            message_text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            result_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending', 'applied', 'dismissed'))
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_scope_comparisons_analysis ON scope_comparisons (analysis_id, user_id, created_at)"
    )


def _migration_006_password_reset_tokens(conn: DBConnection) -> None:
    """Add single-use, hashed password_reset_tokens table for email password reset links."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS password_reset_tokens (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_hash TEXT NOT NULL UNIQUE,
            expires_at TEXT NOT NULL,
            used_at TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_password_reset_token_hash ON password_reset_tokens (token_hash)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_password_reset_user ON password_reset_tokens (user_id, created_at)"
    )


# Ordered list of versioned migrations. Append new entries with incrementing integer
# versions so upgrades apply safely once across SQLite and PostgreSQL.
MIGRATIONS: list[tuple[int, str, Callable[[DBConnection], None]]] = [
    (1, "001_initial_schema", _migration_001_initial_schema),
    (2, "002_legacy_columns", _migration_002_legacy_columns),
    (3, "003_clarification_links_and_answers", _migration_003_clarification_tables),
    (4, "004_clarification_link_metadata", _migration_004_clarification_link_metadata),
    (5, "005_scope_changes_and_versions", _migration_005_scope_changes_and_versions),
    (6, "006_password_reset_tokens", _migration_006_password_reset_tokens),
]


def init_db() -> DatabaseBackend:
    """Ensure tables exist and apply any pending versioned schema migrations."""
    backend = get_database_backend()
    now_iso = datetime.now(timezone.utc).isoformat()

    with connect() as conn:
        if conn.backend == "postgres":
            conn.execute("SELECT pg_advisory_xact_lock(?)", (_PG_MIGRATION_LOCK_KEY,))

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )

        applied_rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        applied_versions = {int(r["version"]) for r in applied_rows}

        for version, name, migrate_fn in MIGRATIONS:
            if version in applied_versions:
                continue
            migrate_fn(conn)
            conn.execute(
                """
                INSERT INTO schema_migrations (version, name, applied_at)
                VALUES (?, ?, ?)
                ON CONFLICT (version) DO NOTHING
                """,
                (version, name, now_iso),
            )

        conn.commit()

    return backend


def get_applied_migration_versions() -> list[int]:
    """Return sorted list of applied migration versions in the active database."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version ASC"
        ).fetchall()
    return [int(r["version"]) for r in rows]
