"""SQLite persistence service for per-user BriefReady Analysis History (briefready.db).

Includes non-breaking migration adding user_id (FK to users) to existing analyses
tables. Legacy rows with user_id IS NULL are never shown to any authenticated user.
All SQL queries use parameterized placeholders exclusively.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.schemas.export import (
    ExportApprovedItem,
    ExportDeliverableItem,
    ExportMissingItem,
    ExportPdfRequest,
    ExportQuestionItem,
    ExportUnclearItem,
)
from app.schemas.history import (
    HistoryCreateRequest,
    HistoryCreateResponse,
    HistoryDuplicateResponse,
    HistoryRecord,
    HistorySummary,
    HistoryUpdateRequest,
)

_DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent.parent / "briefready.db"


def get_db_path() -> Path:
    custom = os.getenv("BRIEFREADY_DB_PATH", "").strip()
    return Path(custom) if custom else _DEFAULT_DB_PATH


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _derive_title(original_text: str, explicit_title: Optional[str] = None) -> str:
    if explicit_title and explicit_title.strip():
        return explicit_title.strip()[:120]
    collapsed = re.sub(r"\s+", " ", original_text.strip())
    return collapsed[:60] if collapsed else "Untitled Request"


def _connect() -> sqlite3.Connection:
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_history_db() -> None:
    """Create analyses table if missing and run non-breaking user_id migration."""
    with _connect() as conn:
        # Ensure users table exists for FK reference even if init_history_db runs first
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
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

        # Non-breaking migration for existing databases created before user_id existed
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(analyses)").fetchall()
        }
        if "user_id" not in cols:
            conn.execute("ALTER TABLE analyses ADD COLUMN user_id TEXT REFERENCES users(id)")

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_analyses_user_created ON analyses (user_id, created_at)"
        )
        conn.commit()


def _parse_json_dict(raw: Optional[str]) -> Optional[dict[str, Any]]:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _compute_counts(
    result_data: Optional[dict[str, Any]],
    approvals_data: dict[str, Any],
) -> tuple[int, int, int, int, bool]:
    """Compute (confirmed, unclear, missing, approved, has_results)."""
    has_results = result_data is not None
    if not has_results:
        return (0, 0, 0, 0, False)

    confirmed_list = approvals_data.get("confirmed_items")
    if not isinstance(confirmed_list, list):
        confirmed_list = result_data.get("confirmed", [])

    unclear_list = approvals_data.get("unclear_items")
    if not isinstance(unclear_list, list):
        unclear_list = result_data.get("unclear", [])

    missing_list = approvals_data.get("missing_items")
    if not isinstance(missing_list, list):
        missing_list = result_data.get("missing", [])

    approved_count = sum(
        1 for item in confirmed_list if isinstance(item, dict) and item.get("approved") is True
    )
    return (
        len(confirmed_list),
        len(unclear_list),
        len(missing_list),
        approved_count,
        True,
    )


def _extract_searchable_labels(
    result_data: Optional[dict[str, Any]],
    approvals_data: dict[str, Any],
) -> list[str]:
    """Collect item labels (requirements, evidence phrases, tags, missing decisions, questions)."""
    labels: list[str] = []

    def _collect_from_source(source: Optional[dict[str, Any]]) -> None:
        if not isinstance(source, dict):
            return
        for key in ("confirmed", "confirmed_items"):
            for item in source.get(key, []) or []:
                if isinstance(item, dict):
                    for field in ("requirement", "evidence_phrase", "client_answer"):
                        val = item.get(field)
                        if isinstance(val, str) and val.strip():
                            labels.append(val.strip())
        for key in ("unclear", "unclear_items"):
            for item in source.get(key, []) or []:
                if isinstance(item, dict):
                    for field in ("requirement", "evidence_phrase", "ambiguity_tag", "explanation"):
                        val = item.get(field)
                        if isinstance(val, str) and val.strip():
                            labels.append(val.strip())
        for key in ("missing", "missing_items"):
            for item in source.get(key, []) or []:
                if isinstance(item, dict):
                    for field in ("decision", "why_it_matters"):
                        val = item.get(field)
                        if isinstance(val, str) and val.strip():
                            labels.append(val.strip())
        for item in source.get("questions", []) or []:
            if isinstance(item, dict):
                for field in ("question", "category"):
                    val = item.get(field)
                    if isinstance(val, str) and val.strip():
                        labels.append(val.strip())

    _collect_from_source(result_data)
    _collect_from_source(approvals_data)
    return labels


def _match_query(
    query: str,
    title: str,
    original_text: str,
    result_data: Optional[dict[str, Any]],
    approvals_data: dict[str, Any],
) -> tuple[bool, Optional[str]]:
    """Case-insensitively match query against title, original_text, and item labels."""
    needle = query.strip().lower()
    if not needle:
        return (True, None)

    if needle in title.lower():
        return (True, None)

    if needle in original_text.lower():
        idx = original_text.lower().find(needle)
        start = max(0, idx - 32)
        end = min(len(original_text), idx + len(needle) + 48)
        snippet = re.sub(r"\s+", " ", original_text[start:end].strip())
        prefix = "…" if start > 0 else ""
        suffix = "…" if end < len(original_text) else ""
        return (True, f"{prefix}{snippet}{suffix}")

    for label in _extract_searchable_labels(result_data, approvals_data):
        if needle in label.lower():
            return (True, label[:90])

    return (False, None)


def create_analysis(payload: HistoryCreateRequest, *, user_id: str) -> HistoryCreateResponse:
    init_history_db()
    record_id = str(uuid.uuid4())
    now = _utc_now_iso()
    title = _derive_title(payload.original_text, payload.title)
    result_str = json.dumps(payload.result_json) if payload.result_json is not None else None
    approvals_str = json.dumps(payload.approvals_json or {})

    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO analyses (id, user_id, created_at, updated_at, title, original_text, result_json, approvals_json, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record_id,
                user_id,
                now,
                now,
                title,
                payload.original_text,
                result_str,
                approvals_str,
                payload.status,
            ),
        )
        conn.commit()

    return HistoryCreateResponse(
        id=record_id,
        title=title,
        created_at=now,
        updated_at=now,
        status=payload.status,
    )


def list_analyses(*, user_id: str, q: Optional[str] = None) -> list[HistorySummary]:
    """List only the authenticated user's analyses (rows with user_id IS NULL are excluded)."""
    init_history_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, created_at, updated_at, title, original_text, result_json, approvals_json, status
            FROM analyses
            WHERE user_id = ?
            ORDER BY created_at DESC, rowid DESC
            """,
            (user_id,),
        ).fetchall()

    summaries: list[HistorySummary] = []
    search_term = q.strip() if q else ""

    for row in rows:
        result_data = _parse_json_dict(row["result_json"])
        approvals_data = _parse_json_dict(row["approvals_json"]) or {}

        matched_snippet: Optional[str] = None
        if search_term:
            matched, matched_snippet = _match_query(
                search_term,
                row["title"],
                row["original_text"],
                result_data,
                approvals_data,
            )
            if not matched:
                continue

        confirmed_c, unclear_c, missing_c, approved_c, has_results = _compute_counts(
            result_data, approvals_data
        )

        summaries.append(
            HistorySummary(
                id=row["id"],
                title=row["title"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                status=row["status"],
                confirmed_count=confirmed_c,
                unclear_count=unclear_c,
                missing_count=missing_c,
                approved_count=approved_c,
                has_results=has_results,
                matched_snippet=matched_snippet,
            )
        )

    return summaries


def get_analysis(record_id: str, *, user_id: str) -> Optional[HistoryRecord]:
    init_history_db()
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT id, created_at, updated_at, title, original_text, result_json, approvals_json, status
            FROM analyses
            WHERE id = ? AND user_id = ?
            """,
            (record_id, user_id),
        ).fetchone()

    if row is None:
        return None

    return HistoryRecord(
        id=row["id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        title=row["title"],
        original_text=row["original_text"],
        result_json=_parse_json_dict(row["result_json"]),
        approvals_json=_parse_json_dict(row["approvals_json"]) or {},
        status=row["status"],
    )


def update_analysis(
    record_id: str,
    payload: HistoryUpdateRequest,
    *,
    user_id: str,
) -> Optional[HistoryRecord]:
    init_history_db()
    existing = get_analysis(record_id, user_id=user_id)
    if existing is None:
        return None

    now = _utc_now_iso()
    approvals_str = json.dumps(payload.approvals_json or {})
    next_result = (
        json.dumps(payload.result_json)
        if payload.result_json is not None
        else (json.dumps(existing.result_json) if existing.result_json is not None else None)
    )
    next_title = (
        payload.title.strip()[:120]
        if payload.title and payload.title.strip()
        else existing.title
    )

    with _connect() as conn:
        conn.execute(
            """
            UPDATE analyses
            SET approvals_json = ?, status = ?, updated_at = ?, result_json = ?, title = ?
            WHERE id = ? AND user_id = ?
            """,
            (approvals_str, payload.status, now, next_result, next_title, record_id, user_id),
        )
        conn.commit()

    return get_analysis(record_id, user_id=user_id)


def duplicate_analysis(record_id: str, *, user_id: str) -> Optional[HistoryDuplicateResponse]:
    """Create a new record for user_id with the same original_text only (no results, no approvals)."""
    init_history_db()
    existing = get_analysis(record_id, user_id=user_id)
    if existing is None:
        return None

    new_id = str(uuid.uuid4())
    now = _utc_now_iso()
    new_title = f"Copy of {existing.title}"[:120]

    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO analyses (id, user_id, created_at, updated_at, title, original_text, result_json, approvals_json, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_id,
                user_id,
                now,
                now,
                new_title,
                existing.original_text,
                None,
                json.dumps({}),
                "in_review",
            ),
        )
        conn.commit()

    return HistoryDuplicateResponse(
        id=new_id,
        title=new_title,
        original_text=existing.original_text,
        created_at=now,
        updated_at=now,
        status="in_review",
    )


def delete_analysis(record_id: str, *, user_id: str) -> bool:
    init_history_db()
    with _connect() as conn:
        cur = conn.execute(
            "DELETE FROM analyses WHERE id = ? AND user_id = ?",
            (record_id, user_id),
        )
        conn.commit()
        return cur.rowcount > 0


def clear_all_analyses(*, user_id: str) -> int:
    init_history_db()
    with _connect() as conn:
        cur = conn.execute("DELETE FROM analyses WHERE user_id = ?", (user_id,))
        conn.commit()
        return cur.rowcount


def build_export_payload_from_record(record: HistoryRecord) -> ExportPdfRequest:
    """Construct an ExportPdfRequest from a saved history record (approved items only)."""
    result = record.result_json or {}
    approvals = record.approvals_json or {}

    confirmed_source = approvals.get("confirmed_items")
    if not isinstance(confirmed_source, list):
        confirmed_source = result.get("confirmed", [])

    unclear_source = approvals.get("unclear_items")
    if not isinstance(unclear_source, list):
        unclear_source = result.get("unclear", [])

    missing_source = approvals.get("missing_items")
    if not isinstance(missing_source, list):
        missing_source = result.get("missing", [])

    questions_source = approvals.get("questions")
    if not isinstance(questions_source, list):
        questions_source = result.get("questions", [])

    approved_items: list[ExportApprovedItem] = []
    for item in confirmed_source:
        if not isinstance(item, dict) or item.get("approved") is not True:
            continue
        req_text = str(item.get("requirement", "")).strip()
        if not req_text:
            continue
        source_type = item.get("source_type")
        if source_type not in ("original", "clarification_unclear", "clarification_missing"):
            source_type = "original"
        approved_items.append(
            ExportApprovedItem(
                id=str(item.get("id") or f"C{len(approved_items) + 1}"),
                requirement=req_text,
                evidence_phrase=item.get("evidence_phrase"),
                source_type=source_type,
                original_question=item.get("original_question"),
                client_answer=item.get("client_answer"),
            )
        )

    unresolved_items: list[ExportUnclearItem] = []
    for item in unclear_source:
        if not isinstance(item, dict):
            continue
        req_text = str(item.get("requirement", "")).strip()
        if not req_text:
            continue
        unresolved_items.append(
            ExportUnclearItem(
                id=str(item.get("id") or f"U{len(unresolved_items) + 1}"),
                requirement=req_text,
                evidence_phrase=item.get("evidence_phrase"),
                ambiguity_tag=str(item.get("ambiguity_tag") or "Subjective Adjective"),
                explanation=str(item.get("explanation") or "Requires clarification."),
            )
        )

    missing_decisions: list[ExportMissingItem] = []
    for item in missing_source:
        if not isinstance(item, dict):
            continue
        dec_text = str(item.get("decision", "")).strip()
        if not dec_text:
            continue
        missing_decisions.append(
            ExportMissingItem(
                id=str(item.get("id") or f"M{len(missing_decisions) + 1}"),
                decision=dec_text,
                why_it_matters=str(item.get("why_it_matters") or "Affects project scoping."),
            )
        )

    questions: list[ExportQuestionItem] = []
    for q in questions_source:
        if not isinstance(q, dict):
            continue
        q_text = str(q.get("question", "")).strip()
        if not q_text:
            continue
        questions.append(
            ExportQuestionItem(
                id=str(q.get("id") or f"Q{len(questions) + 1}"),
                question=q_text,
                related_item_id=q.get("related_item_id"),
                priority=max(1, int(q.get("priority") or 1)),
                category=str(q.get("category") or "Clarification"),
                reason=q.get("reason"),
            )
        )

    deliverables: list[ExportDeliverableItem] = []
    for d in approvals.get("deliverables", []) or []:
        if isinstance(d, dict) and str(d.get("text", "")).strip():
            deliverables.append(
                ExportDeliverableItem(
                    text=str(d["text"]).strip(),
                    completed=bool(d.get("completed", False)),
                )
            )

    project_title = str(approvals.get("project_title") or record.title or "Project Brief").strip()
    summary_notes = approvals.get("summary_notes")
    analysis_mode = result.get("analysis_mode")
    if analysis_mode not in ("gemini", "fallback"):
        analysis_mode = "fallback"

    return ExportPdfRequest(
        project_title=project_title or "Project Brief",
        summary_notes=str(summary_notes) if isinstance(summary_notes, str) and summary_notes.strip() else None,
        original_request=record.original_text,
        analysis_mode=analysis_mode,
        approved_requirements=approved_items,
        deliverables=deliverables,
        unresolved_items=unresolved_items,
        missing_decisions=missing_decisions,
        questions=questions,
    )
