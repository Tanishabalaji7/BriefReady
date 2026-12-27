"""Dual SQLite / PostgreSQL persistence service for per-user BriefReady Analysis History.

Uses app.services.database (PostgreSQL when DATABASE_URL is set, SQLite otherwise).
Legacy rows with user_id IS NULL are never shown to any authenticated user.
All SQL queries use parameterised placeholders exclusively and filter by user_id.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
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
from app.schemas.scope_change import VersionSource
from app.services.database import connect, get_db_path, init_db
from app.services.scope_change_store import create_version_snapshot


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _derive_title(original_text: str, explicit_title: Optional[str] = None) -> str:
    if explicit_title and explicit_title.strip():
        return explicit_title.strip()[:120]
    collapsed = re.sub(r"\s+", " ", original_text.strip())
    return collapsed[:60] if collapsed else "Untitled Request"


def init_history_db() -> None:
    """Create tables if missing and apply pending versioned migrations."""
    init_db()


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

    with connect() as conn:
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

    if payload.result_json is not None:
        create_version_snapshot(
            analysis_id=record_id,
            user_id=user_id,
            result_json=payload.result_json,
            approvals_json=payload.approvals_json or {},
            title=title,
            status=payload.status,
            source="initial",
            label="Initial analysis",
        )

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
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, created_at, updated_at, title, original_text, result_json, approvals_json, status
            FROM analyses
            WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
            """,
            (user_id,),
        ).fetchall()
        pending_rows = conn.execute(
            """
            SELECT analysis_id, COUNT(*) AS cnt
            FROM scope_comparisons
            WHERE user_id = ? AND status = 'pending'
            GROUP BY analysis_id
            """,
            (user_id,),
        ).fetchall()

    pending_by_analysis = {str(r["analysis_id"]): int(r["cnt"]) for r in pending_rows}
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
                pending_scope_changes=pending_by_analysis.get(str(row["id"]), 0),
            )
        )

    return summaries


def get_analysis(record_id: str, *, user_id: str) -> Optional[HistoryRecord]:
    init_history_db()
    with connect() as conn:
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


def _approvals_items_changed(
    prev_approvals: dict[str, Any],
    next_approvals: dict[str, Any],
) -> bool:
    tracked_keys = ("confirmed_items", "unclear_items", "missing_items", "questions")
    for key in tracked_keys:
        if prev_approvals.get(key) != next_approvals.get(key):
            return True
    return False


def update_analysis(
    record_id: str,
    payload: HistoryUpdateRequest,
    *,
    user_id: str,
    version_source: Optional[VersionSource] = None,
    version_label: Optional[str] = None,
) -> Optional[HistoryRecord]:
    init_history_db()
    existing = get_analysis(record_id, user_id=user_id)
    if existing is None:
        return None

    now = _utc_now_iso()
    next_approvals_dict = payload.approvals_json or {}
    approvals_str = json.dumps(next_approvals_dict)
    next_result_dict = (
        payload.result_json if payload.result_json is not None else existing.result_json
    )
    next_result = (
        json.dumps(next_result_dict) if next_result_dict is not None else None
    )
    next_title = (
        payload.title.strip()[:120]
        if payload.title and payload.title.strip()
        else existing.title
    )

    with connect() as conn:
        conn.execute(
            """
            UPDATE analyses
            SET approvals_json = ?, status = ?, updated_at = ?, result_json = ?, title = ?
            WHERE id = ? AND user_id = ?
            """,
            (approvals_str, payload.status, now, next_result, next_title, record_id, user_id),
        )
        conn.commit()

    # Append an immutable version snapshot when initial results arrive, a reply is approved,
    # or approvals/items change.
    if existing.result_json is None and next_result_dict is not None:
        create_version_snapshot(
            analysis_id=record_id,
            user_id=user_id,
            result_json=next_result_dict,
            approvals_json=next_approvals_dict,
            title=next_title,
            status=payload.status,
            source=version_source or "initial",
            label=version_label or "Initial analysis",
        )
    elif version_source is not None:
        create_version_snapshot(
            analysis_id=record_id,
            user_id=user_id,
            result_json=next_result_dict,
            approvals_json=next_approvals_dict,
            title=next_title,
            status=payload.status,
            source=version_source,
            label=version_label or "Approvals updated",
        )
    elif next_result_dict is not None and _approvals_items_changed(
        existing.approvals_json or {}, next_approvals_dict
    ):
        prev_approved = sum(
            1
            for c in (existing.approvals_json or {}).get("confirmed_items", [])
            if isinstance(c, dict) and c.get("approved") is True
        )
        next_approved = sum(
            1
            for c in next_approvals_dict.get("confirmed_items", [])
            if isinstance(c, dict) and c.get("approved") is True
        )
        if next_approved != prev_approved:
            auto_label = f"Approvals updated ({next_approved} approved)"
        else:
            auto_label = "Scope items updated"
        create_version_snapshot(
            analysis_id=record_id,
            user_id=user_id,
            result_json=next_result_dict,
            approvals_json=next_approvals_dict,
            title=next_title,
            status=payload.status,
            source="approval",
            label=auto_label,
        )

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

    with connect() as conn:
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
    with connect() as conn:
        existing = conn.execute(
            "SELECT id FROM analyses WHERE id = ? AND user_id = ?",
            (record_id, user_id),
        ).fetchone()
        if existing is None:
            return False
        conn.execute("DELETE FROM clarification_answers WHERE analysis_id = ?", (record_id,))
        conn.execute(
            "DELETE FROM clarification_links WHERE analysis_id = ? AND user_id = ?",
            (record_id, user_id),
        )
        conn.execute(
            "DELETE FROM scope_comparisons WHERE analysis_id = ? AND user_id = ?",
            (record_id, user_id),
        )
        conn.execute(
            "DELETE FROM analysis_versions WHERE analysis_id = ? AND user_id = ?",
            (record_id, user_id),
        )
        cur = conn.execute(
            "DELETE FROM analyses WHERE id = ? AND user_id = ?",
            (record_id, user_id),
        )
        conn.commit()
        return cur.rowcount > 0


def clear_all_analyses(*, user_id: str) -> int:
    init_history_db()
    with connect() as conn:
        conn.execute(
            """
            DELETE FROM clarification_answers
            WHERE analysis_id IN (SELECT id FROM analyses WHERE user_id = ?)
            """,
            (user_id,),
        )
        conn.execute("DELETE FROM clarification_links WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM scope_comparisons WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM analysis_versions WHERE user_id = ?", (user_id,))
        cur = conn.execute("DELETE FROM analyses WHERE user_id = ?", (user_id,))
        conn.commit()
        return cur.rowcount


def _next_item_id(items: list[dict[str, Any]], prefix: str) -> str:
    max_num = 0
    pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    for it in items:
        m = pattern.match(str(it.get("id") or ""))
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"{prefix}{max_num + 1}"


def apply_verification_gap_action(
    record_id: str,
    gap_id: str,
    action: str,
    *,
    user_id: str,
) -> Optional[HistoryRecord]:
    """Add or dismiss a verification gap on a saved analysis owned by user_id.

    CRITICAL: 'add' ONLY adds an Unclear or Missing item plus a linked question.
    It NEVER moves or adds an item to Confirmed.
    """
    init_history_db()
    existing = get_analysis(record_id, user_id=user_id)
    if existing is None:
        return None

    approvals = dict(existing.approvals_json or {})
    result = existing.result_json or {}
    verification = approvals.get("verification")
    if not isinstance(verification, dict):
        raw_ver = result.get("verification")
        verification = json.loads(json.dumps(raw_ver)) if isinstance(raw_ver, dict) else {}
    else:
        verification = json.loads(json.dumps(verification))

    missed_list = verification.get("missed")
    if not isinstance(missed_list, list):
        raise ValueError(f"Verification gap '{gap_id}' not found.")

    target_gap = None
    for gap in missed_list:
        if isinstance(gap, dict) and str(gap.get("id")) == gap_id:
            target_gap = gap
            break
    if target_gap is None:
        raise ValueError(f"Verification gap '{gap_id}' not found.")
    if target_gap.get("status") != "pending":
        raise ValueError(f"Verification gap '{gap_id}' has already been {target_gap.get('status')}.")

    confirmed_items = approvals.get("confirmed_items")
    if not isinstance(confirmed_items, list):
        confirmed_items = [
            {**dict(c), "approved": bool(c.get("approved", False)), "source_type": c.get("source_type", "original")}
            for c in (result.get("confirmed") or [])
            if isinstance(c, dict)
        ]
    else:
        confirmed_items = [dict(c) for c in confirmed_items if isinstance(c, dict)]

    unclear_items = approvals.get("unclear_items")
    if not isinstance(unclear_items, list):
        unclear_items = [dict(u) for u in (result.get("unclear") or []) if isinstance(u, dict)]
    else:
        unclear_items = [dict(u) for u in unclear_items if isinstance(u, dict)]

    missing_items = approvals.get("missing_items")
    if not isinstance(missing_items, list):
        missing_items = [dict(m) for m in (result.get("missing") or []) if isinstance(m, dict)]
    else:
        missing_items = [dict(m) for m in missing_items if isinstance(m, dict)]

    questions = approvals.get("questions")
    if not isinstance(questions, list):
        questions = [dict(q) for q in (result.get("questions") or []) if isinstance(q, dict)]
    else:
        questions = [dict(q) for q in questions if isinstance(q, dict)]

    if action == "add":
        tag = str(target_gap.get("tag_or_missing") or "Missing Decision")
        title = str(target_gap.get("title") or "Clarification needed").strip()
        reason = str(target_gap.get("reason") or "Flagged by second-pass verification.").strip()
        evidence = target_gap.get("evidence")
        start = target_gap.get("start")
        end = target_gap.get("end")

        if tag == "Missing Decision" or not evidence:
            new_mid = _next_item_id(missing_items, "M")
            missing_items.append(
                {
                    "id": new_mid,
                    "decision": title,
                    "why_it_matters": reason,
                }
            )
            new_qid = _next_item_id(questions, "Q")
            questions.append(
                {
                    "id": new_qid,
                    "question": f"What should we plan for {title.rstrip('?.')}?",
                    "related_item_id": new_mid,
                    "related_item_ids": [new_mid],
                    "priority": len(questions) + 1,
                    "reason": reason,
                    "category": "Missing Decision",
                }
            )
        else:
            new_uid = _next_item_id(unclear_items, "U")
            unclear_items.append(
                {
                    "id": new_uid,
                    "requirement": title,
                    "evidence_phrase": str(evidence),
                    "ambiguity_tag": tag,
                    "explanation": reason,
                    "start": start,
                    "end": end,
                }
            )
            new_qid = _next_item_id(questions, "Q")
            q_obj = {
                "id": new_qid,
                "question": f"What specific details apply to \"{evidence}\" ({title.rstrip('?.')})?",
                "related_item_id": new_uid,
                "related_item_ids": [new_uid],
                "priority": 1 if tag == "Contradiction" else len(questions) + 1,
                "reason": reason,
                "category": tag,
            }
            if tag == "Contradiction":
                questions.insert(0, q_obj)
            else:
                questions.append(q_obj)

        for idx, q in enumerate(questions, start=1):
            q["priority"] = idx

        target_gap["status"] = "added"
        version_label = f"Verification gap added ({title[:60]})"
    elif action == "dismiss":
        target_gap["status"] = "dismissed"
        version_label = f"Verification gap dismissed ({gap_id})"
    else:
        raise ValueError("Action must be 'add' or 'dismiss'.")

    approvals["confirmed_items"] = confirmed_items
    approvals["unclear_items"] = unclear_items
    approvals["missing_items"] = missing_items
    approvals["questions"] = questions
    approvals["verification"] = verification

    has_approved = any(c.get("approved") is True for c in confirmed_items)
    next_status = "approved" if (has_approved and not unclear_items and not missing_items) else (
        "approved" if has_approved else "in_review"
    )
    return update_analysis(
        record_id,
        HistoryUpdateRequest(approvals_json=approvals, status=next_status),
        user_id=user_id,
        version_source="approval" if action == "add" else None,
        version_label=version_label if action == "add" else None,
    )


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
