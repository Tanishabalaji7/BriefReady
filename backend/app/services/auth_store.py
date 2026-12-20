"""SQLite persistence, bcrypt password hashing, rate limiting, demo seeding, and signed cookies."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt

from app.schemas.auth import DemoInfoResponse, UserResponse
from app.schemas.history import HistoryCreateRequest
from app.services.analysis_pipeline import verify_and_normalize_analysis
from app.services.fallback_analyzer import analyze_with_fallback
from app.services.history_store import create_analysis, get_db_path, init_history_db

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "briefready_session"
SESSION_DURATION_SECONDS = 7 * 24 * 60 * 60  # 7 days
RATE_LIMIT_WINDOW_MINUTES = 10
MAX_FAILED_ATTEMPTS_PER_EMAIL = 5
MAX_FAILED_ATTEMPTS_PER_IP = 20
BCRYPT_ROUNDS = 12

# Precomputed dummy bcrypt hash for constant-time work when an email does not exist
_DUMMY_BCRYPT_HASH: bytes = bcrypt.hashpw(
    b"briefready-dummy-timing-guard", bcrypt.gensalt(rounds=BCRYPT_ROUNDS)
)

DEMO_SAMPLE_REQUESTS: list[tuple[str, str]] = [
    (
        "4-Page React Portfolio Website",
        "Please build a 4-page portfolio website (Home, About, Projects, Contact) in React. "
        "I'll send the content and photos by 5 January, and the site must go live by 20 January. "
        "Contact form should email me at the address I give you.",
    ),
    (
        "Small Yoga Studio Website",
        "Hi, we run a small yoga studio and need a new website. It should look modern, clean "
        "and professional. Please get it done ASAP, we're in a rush.",
    ),
    (
        "Bakery Website (Contradictory Launch Dates)",
        "I need a modern website for my bakery. It should look beautiful and be simple to use. "
        "Add a simple login system. The website should be ready ASAP. We want to launch next week. "
        "Actually, our launch date is June 15. Customers should be able to see our bakery products. "
        "Make sure everything works perfectly.",
    ),
]


class EmailAlreadyExistsError(Exception):
    """Raised on registration when an account with the email already exists."""


class InvalidCredentialsError(Exception):
    """Raised on login when email or password is wrong."""


class RateLimitExceededError(Exception):
    """Raised when login attempts exceed per-email (5/10m) or per-IP (20/10m) caps."""


def get_session_secret() -> str:
    """Read SESSION_SECRET from the environment with NO fallback value."""
    secret = os.getenv("SESSION_SECRET", "").strip()
    if not secret:
        raise RuntimeError(
            "SESSION_SECRET environment variable must be set (no fallback value allowed)."
        )
    return secret


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _connect() -> sqlite3.Connection:
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_auth_db() -> None:
    """Create users and login_attempts tables and migrate password_hash non-destructively."""
    with _connect() as conn:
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

        # Non-breaking migration for existing users tables created before password_hash existed
        cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "password_hash" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")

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
        conn.commit()


def hash_password(password: str) -> str:
    """Hash password with bcrypt using a unique per-user cryptographic salt."""
    pw_bytes = password.encode("utf-8")
    if len(pw_bytes) > 72:
        raise ValueError("Password cannot exceed 72 bytes.")
    return bcrypt.hashpw(pw_bytes, bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("utf-8")


def verify_password(password: str, stored_hash: Optional[str]) -> bool:
    """Verify password against stored bcrypt hash using constant-time comparison."""
    pw_bytes = password.encode("utf-8")
    if len(pw_bytes) > 72 or not stored_hash:
        bcrypt.checkpw(b"timing-guard", _DUMMY_BCRYPT_HASH)
        return False
    try:
        return bcrypt.checkpw(pw_bytes, stored_hash.encode("utf-8"))
    except ValueError:
        bcrypt.checkpw(b"timing-guard", _DUMMY_BCRYPT_HASH)
        return False


def register_user(email: str, password: str) -> UserResponse:
    """Create a new user with bcrypt password_hash; raise if email already exists."""
    init_auth_db()
    normalized_email = email.strip().lower()
    pw_hash = hash_password(password)
    user_id = str(uuid.uuid4())
    now_iso = _utc_now().isoformat()

    with _connect() as conn:
        existing = conn.execute(
            "SELECT id FROM users WHERE email = ?", (normalized_email,)
        ).fetchone()
        if existing is not None:
            raise EmailAlreadyExistsError(
                "An account with this email already exists. Log in instead."
            )

        conn.execute(
            "INSERT INTO users (id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (user_id, normalized_email, pw_hash, now_iso),
        )
        conn.commit()

    return UserResponse(id=user_id, email=normalized_email, created_at=now_iso)


def authenticate_user(email: str, password: str, *, client_ip: str = "unknown") -> UserResponse:
    """Authenticate email + password with per-email (5/10m) and per-IP (20/10m) rate limits."""
    init_auth_db()
    normalized_email = email.strip().lower()
    ip_addr = (client_ip or "unknown").strip()
    now = _utc_now()
    window_start = (now - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)).isoformat()

    with _connect() as conn:
        # Prune expired rate-limit records opportunistically
        conn.execute("DELETE FROM login_attempts WHERE created_at < ?", (window_start,))

        email_failures = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM login_attempts WHERE email = ? AND created_at >= ?",
                (normalized_email, window_start),
            ).fetchone()["cnt"]
        )
        if email_failures >= MAX_FAILED_ATTEMPTS_PER_EMAIL:
            conn.commit()
            raise RateLimitExceededError(
                "Too many failed login attempts for this email. Please wait 10 minutes and try again."
            )

        ip_failures = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM login_attempts WHERE ip_address = ? AND created_at >= ?",
                (ip_addr, window_start),
            ).fetchone()["cnt"]
        )
        if ip_failures >= MAX_FAILED_ATTEMPTS_PER_IP:
            conn.commit()
            raise RateLimitExceededError(
                "Too many failed login attempts from this network. Please wait 10 minutes and try again."
            )

        user_row = conn.execute(
            "SELECT id, email, password_hash, created_at FROM users WHERE email = ?",
            (normalized_email,),
        ).fetchone()

        stored_hash = user_row["password_hash"] if user_row is not None else None
        is_valid = verify_password(password, stored_hash)

        if not is_valid or user_row is None:
            conn.execute(
                "INSERT INTO login_attempts (email, ip_address, created_at) VALUES (?, ?, ?)",
                (normalized_email, ip_addr, now.isoformat()),
            )
            conn.commit()
            if email_failures + 1 >= MAX_FAILED_ATTEMPTS_PER_EMAIL:
                raise RateLimitExceededError(
                    "Too many failed login attempts for this email. Please wait 10 minutes and try again."
                )
            if ip_failures + 1 >= MAX_FAILED_ATTEMPTS_PER_IP:
                raise RateLimitExceededError(
                    "Too many failed login attempts from this network. Please wait 10 minutes and try again."
                )
            raise InvalidCredentialsError("Wrong email or password.")

        # Clear per-email failed attempt counter on successful login
        conn.execute("DELETE FROM login_attempts WHERE email = ?", (normalized_email,))
        conn.commit()

        return UserResponse(
            id=user_row["id"],
            email=user_row["email"],
            created_at=user_row["created_at"],
        )


def get_user_by_id(user_id: str) -> Optional[UserResponse]:
    init_auth_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, email, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if row is None:
        return None
    return UserResponse(id=row["id"], email=row["email"], created_at=row["created_at"])


def get_demo_info() -> DemoInfoResponse:
    """Return examiner demo account credentials only when both DEMO_EMAIL & DEMO_PASSWORD are set."""
    demo_email = os.getenv("DEMO_EMAIL", "").strip().lower()
    demo_password = os.getenv("DEMO_PASSWORD", "").strip()
    if not demo_email or not demo_password:
        return DemoInfoResponse(enabled=False)
    return DemoInfoResponse(enabled=True, email=demo_email, password=demo_password)


def init_demo_account() -> None:
    """If DEMO_EMAIL and DEMO_PASSWORD are set, create/sync the demo user, prune >24h items, and seed 3 samples."""
    demo = get_demo_info()
    if not demo.enabled or not demo.email or not demo.password:
        return

    if len(demo.password) < 8 or len(demo.password.encode("utf-8")) > 72:
        logger.warning("DEMO_PASSWORD does not meet length rules (8 chars..72 bytes); skipping demo seed.")
        return

    init_auth_db()
    init_history_db()

    now = _utc_now()
    cutoff_24h = (now - timedelta(hours=24)).isoformat()

    with _connect() as conn:
        row = conn.execute(
            "SELECT id, password_hash FROM users WHERE email = ?", (demo.email,)
        ).fetchone()
        if row is None:
            demo_user_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO users (id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (demo_user_id, demo.email, hash_password(demo.password), now.isoformat()),
            )
        else:
            demo_user_id = row["id"]
            if not verify_password(demo.password, row["password_hash"]):
                conn.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?",
                    (hash_password(demo.password), demo_user_id),
                )

        # Prune any analyses in the demo account older than 24 hours
        conn.execute(
            "DELETE FROM analyses WHERE user_id = ? AND created_at < ?",
            (demo_user_id, cutoff_24h),
        )

        existing_texts = {
            r["original_text"]
            for r in conn.execute(
                "SELECT original_text FROM analyses WHERE user_id = ?", (demo_user_id,)
            ).fetchall()
        }
        conn.commit()

    # Seed the 3 sample analyses (portfolio, yoga studio, bakery contradiction) if missing
    for title, text in DEMO_SAMPLE_REQUESTS:
        if text in existing_texts:
            continue
        raw = analyze_with_fallback(text)
        analyzed = verify_and_normalize_analysis(
            text,
            raw,
            analysis_mode="fallback",
            fallback_reason="Pre-seeded examiner demo analysis.",
        )
        result_dict = analyzed.model_dump()
        confirmed_items = [
            {**item, "approved": False, "source_type": "original"}
            for item in result_dict["confirmed"]
        ]
        approvals_dict = {
            "confirmed_items": confirmed_items,
            "unclear_items": result_dict["unclear"],
            "missing_items": result_dict["missing"],
            "questions": result_dict["questions"],
            "project_title": title,
            "summary_notes": "",
            "deliverables": [],
        }
        create_analysis(
            HistoryCreateRequest(
                original_text=text,
                title=title,
                result_json=result_dict,
                approvals_json=approvals_dict,
                status="in_review",
            ),
            user_id=demo_user_id,
        )


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def create_session_token(user: UserResponse) -> str:
    """Create an HMAC-SHA256 signed session token valid for 7 days."""
    exp = int((_utc_now() + timedelta(seconds=SESSION_DURATION_SECONDS)).timestamp())
    payload = json.dumps(
        {"uid": user.id, "email": user.email, "exp": exp},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    payload_b64 = _b64url_encode(payload)
    sig = hmac.new(
        get_session_secret().encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}"


def verify_session_token(token: Optional[str]) -> Optional[UserResponse]:
    """Verify signed session cookie token and return the UserResponse if valid."""
    if not token or "." not in token:
        return None

    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    payload_b64, sig_b64 = parts

    expected_sig = _b64url_encode(
        hmac.new(
            get_session_secret().encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
    )
    if not hmac.compare_digest(expected_sig, sig_b64):
        return None

    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:
        return None

    if not isinstance(payload, dict):
        return None

    uid = payload.get("uid")
    exp = payload.get("exp")
    if not isinstance(uid, str) or not isinstance(exp, int):
        return None

    if int(_utc_now().timestamp()) > exp:
        return None

    return get_user_by_id(uid)
