"""Dual SQLite / PostgreSQL persistence for Scope-Change Detection & Immutable Analysis Versions.

All queries use parameterised placeholders via app.services.database and strictly scope
every operation by user_id (returning 404 / not-found across users).
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from app.config import Settings
from app.schemas.history import HistoryRecord
from app.schemas.scope_change import (
    AnalysisVersionRecord,
    AnalysisVersionSummary,
    ComparisonStatus,
    ScopeApplyResponse,
    ScopeComparisonRecord,
    ScopeComparisonResult,
    ScopeDecisionInput,
    ScopeDecisionType,
    VersionDiffEntry,
    VersionDiffResponse,
    VersionSource,
)
from app.services.database import connect, init_db
from app.services.scope_change_analyzer import run_scope_change_analysis

# Rate limit caps for POST /api/history/{id}/compare
COMPARE_RATE_LIMIT_WINDOW_MINUTES = 10
MAX_COMPARES_PER_USER = 12
MAX_COMPARES_PER_IP = 20


class ScopeChangeNotFoundError(Exception):
    """Raised when an analysis, comparison, or version does not exist for user_id."""


class ScopeChangeValidationError(Exception):
    """Raised when a comparison or decision payload is invalid."""


class ScopeChangeRateLimitError(Exception):
    """Raised when scope comparison rate limits are exceeded."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _parse_json_dict(raw: Optional[str]) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _load_owned_analysis(analysis_id: str, user_id: str) -> Optional[HistoryRecord]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id, created_at, updated_at, title, original_text, result_json, approvals_json, status
            FROM analyses
            WHERE id = ? AND user_id = ?
            """,
            (analysis_id, user_id),
        ).fetchone()
    if row is None:
        return None
    res_raw = row["result_json"]
    res_dict = _parse_json_dict(res_raw) if res_raw else None
    return HistoryRecord(
        id=str(row["id"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        title=str(row["title"]),
        original_text=str(row["original_text"]),
        result_json=res_dict,
        approvals_json=_parse_json_dict(row["approvals_json"]),
        status=str(row["status"]),  # type: ignore[arg-type]
    )


def _normalize_workspace_state(
    result_json: Optional[dict[str, Any]],
    approvals_json: Optional[dict[str, Any]],
    *,
    title: str = "",
    status: str = "in_review",
) -> dict[str, Any]:
    """Build a normalized, self-contained immutable snapshot of all items, approvals, and answers."""
    result = result_json or {}
    approvals = approvals_json or {}

    raw_confirmed = approvals.get("confirmed_items")
    if not isinstance(raw_confirmed, list):
        confirmed_items = [
            {
                **dict(c),
                "approved": bool(c.get("approved", False)),
                "source_type": c.get("source_type", "original"),
            }
            for c in (result.get("confirmed") or [])
            if isinstance(c, dict)
        ]
    else:
        confirmed_items = [dict(c) for c in raw_confirmed if isinstance(c, dict)]

    raw_unclear = approvals.get("unclear_items")
    if not isinstance(raw_unclear, list):
        unclear_items = [dict(u) for u in (result.get("unclear") or []) if isinstance(u, dict)]
    else:
        unclear_items = [dict(u) for u in raw_unclear if isinstance(u, dict)]

    raw_missing = approvals.get("missing_items")
    if not isinstance(raw_missing, list):
        missing_items = [dict(m) for m in (result.get("missing") or []) if isinstance(m, dict)]
    else:
        missing_items = [dict(m) for m in raw_missing if isinstance(m, dict)]

    raw_questions = approvals.get("questions")
    if not isinstance(raw_questions, list):
        questions = [dict(q) for q in (result.get("questions") or []) if isinstance(q, dict)]
    else:
        questions = [dict(q) for q in raw_questions if isinstance(q, dict)]

    deliverables = approvals.get("deliverables")
    if not isinstance(deliverables, list):
        deliverables = []

    return {
        "title": str(approvals.get("project_title") or title or "Project Brief"),
        "status": status,
        "confirmed_items": confirmed_items,
        "unclear_items": unclear_items,
        "missing_items": missing_items,
        "questions": questions,
        "summary_notes": str(approvals.get("summary_notes") or ""),
        "deliverables": [dict(d) for d in deliverables if isinstance(d, dict)],
    }


def _summarize_version_row(row: dict[str, Any]) -> AnalysisVersionSummary:
    snap = _parse_json_dict(row["snapshot_json"])
    confirmed_items = snap.get("confirmed_items") if isinstance(snap.get("confirmed_items"), list) else []
    unclear_items = snap.get("unclear_items") if isinstance(snap.get("unclear_items"), list) else []
    missing_items = snap.get("missing_items") if isinstance(snap.get("missing_items"), list) else []
    approved_count = sum(
        1 for item in confirmed_items if isinstance(item, dict) and item.get("approved") is True
    )
    return AnalysisVersionSummary(
        id=str(row["id"]),
        analysis_id=str(row["analysis_id"]),
        version_no=int(row["version_no"]),
        created_at=str(row["created_at"]),
        label=str(row["label"]),
        source=str(row["source"]),  # type: ignore[arg-type]
        confirmed_count=len(confirmed_items),
        approved_count=approved_count,
        unclear_count=len(unclear_items),
        missing_count=len(missing_items),
    )


def create_version_snapshot(
    *,
    analysis_id: str,
    user_id: str,
    result_json: Optional[dict[str, Any]],
    approvals_json: Optional[dict[str, Any]],
    title: str,
    status: str,
    source: VersionSource,
    label: str,
) -> AnalysisVersionSummary:
    """Append an immutable version snapshot to analysis_versions with the next sequential version_no."""
    init_db()
    snapshot = _normalize_workspace_state(
        result_json, approvals_json, title=title, status=status
    )
    snapshot_str = json.dumps(snapshot)
    version_id = str(uuid.uuid4())
    now_iso = _utc_now_iso()
    clean_label = (label or "Snapshot").strip()[:160]

    with connect() as conn:
        max_row = conn.execute(
            "SELECT MAX(version_no) AS max_v FROM analysis_versions WHERE analysis_id = ? AND user_id = ?",
            (analysis_id, user_id),
        ).fetchone()
        next_version = (int(max_row["max_v"]) if max_row and max_row["max_v"] is not None else 0) + 1

        conn.execute(
            """
            INSERT INTO analysis_versions (
                id, analysis_id, user_id, version_no, created_at, label, snapshot_json, source
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                analysis_id,
                user_id,
                next_version,
                now_iso,
                clean_label,
                snapshot_str,
                source,
            ),
        )
        conn.commit()

    return _summarize_version_row(
        {
            "id": version_id,
            "analysis_id": analysis_id,
            "version_no": next_version,
            "created_at": now_iso,
            "label": clean_label,
            "snapshot_json": snapshot_str,
            "source": source,
        }
    )


def list_versions(*, analysis_id: str, user_id: str) -> list[AnalysisVersionSummary]:
    """List immutable version snapshots for an analysis owned by user_id (newest first)."""
    init_db()
    if _load_owned_analysis(analysis_id, user_id) is None:
        raise ScopeChangeNotFoundError("Saved analysis not found.")

    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, analysis_id, version_no, created_at, label, snapshot_json, source
            FROM analysis_versions
            WHERE analysis_id = ? AND user_id = ?
            ORDER BY version_no DESC
            """,
            (analysis_id, user_id),
        ).fetchall()

    return [_summarize_version_row(row) for row in rows]


def get_version(*, analysis_id: str, version_no: int, user_id: str) -> AnalysisVersionRecord:
    """Return a single read-only version snapshot owned by user_id."""
    init_db()
    if _load_owned_analysis(analysis_id, user_id) is None:
        raise ScopeChangeNotFoundError("Saved analysis not found.")

    with connect() as conn:
        row = conn.execute(
            """
            SELECT id, analysis_id, version_no, created_at, label, snapshot_json, source
            FROM analysis_versions
            WHERE analysis_id = ? AND user_id = ? AND version_no = ?
            """,
            (analysis_id, user_id, version_no),
        ).fetchone()

    if row is None:
        raise ScopeChangeNotFoundError(f"Version {version_no} not found.")

    summary = _summarize_version_row(row)
    return AnalysisVersionRecord(
        **summary.model_dump(),
        snapshot_json=_parse_json_dict(row["snapshot_json"]),
    )


def _item_display_label(category: str, item: dict[str, Any]) -> str:
    if category == "missing":
        return str(item.get("decision") or item.get("id") or "Missing decision")
    return str(item.get("requirement") or item.get("id") or "Requirement")


def _describe_item_changes(
    category: str, before: dict[str, Any], after: dict[str, Any]
) -> Optional[str]:
    diffs: list[str] = []
    if category == "missing":
        if str(before.get("decision") or "") != str(after.get("decision") or ""):
            diffs.append("Decision wording updated")
        if str(before.get("why_it_matters") or "") != str(after.get("why_it_matters") or ""):
            diffs.append("Impact note updated")
    else:
        if str(before.get("requirement") or "") != str(after.get("requirement") or ""):
            diffs.append(
                f"Wording updated from \"{before.get('requirement')}\" to \"{after.get('requirement')}\""
            )
        if bool(before.get("approved", False)) != bool(after.get("approved", False)):
            diffs.append(
                "Approved" if after.get("approved") else "Approval cleared (needs re-approval)"
            )
        if bool(before.get("needs_reapproval", False)) != bool(after.get("needs_reapproval", False)):
            diffs.append(
                "Flagged as needs re-approval" if after.get("needs_reapproval") else "Re-approval cleared"
            )
        if bool(before.get("in_conflict", False)) != bool(after.get("in_conflict", False)):
            diffs.append(
                "Flagged as in conflict" if after.get("in_conflict") else "Conflict cleared"
            )
        if str(before.get("client_answer") or "") != str(after.get("client_answer") or ""):
            diffs.append("Client clarification answer updated")
        if category == "unclear":
            if str(before.get("ambiguity_tag") or "") != str(after.get("ambiguity_tag") or ""):
                diffs.append(
                    f"Tag changed from {before.get('ambiguity_tag')} to {after.get('ambiguity_tag')}"
                )
            if str(before.get("explanation") or "") != str(after.get("explanation") or ""):
                diffs.append("Explanation updated")
    return "; ".join(diffs) if diffs else None


def diff_versions(
    *,
    analysis_id: str,
    from_version: int,
    to_version: int,
    user_id: str,
) -> VersionDiffResponse:
    """Compute structured added/removed/changed item diff between two version snapshots."""
    v_from = get_version(analysis_id=analysis_id, version_no=from_version, user_id=user_id)
    v_to = get_version(analysis_id=analysis_id, version_no=to_version, user_id=user_id)

    added: list[VersionDiffEntry] = []
    removed: list[VersionDiffEntry] = []
    changed: list[VersionDiffEntry] = []

    categories: list[tuple[Literal["confirmed", "unclear", "missing"], str]] = [
        ("confirmed", "confirmed_items"),
        ("unclear", "unclear_items"),
        ("missing", "missing_items"),
    ]

    for cat_name, snap_key in categories:
        before_list = v_from.snapshot_json.get(snap_key) or []
        after_list = v_to.snapshot_json.get(snap_key) or []

        before_map = {
            str(it.get("id")): it
            for it in before_list
            if isinstance(it, dict) and it.get("id")
        }
        after_map = {
            str(it.get("id")): it
            for it in after_list
            if isinstance(it, dict) and it.get("id")
        }

        for iid, after_it in after_map.items():
            if iid not in before_map:
                added.append(
                    VersionDiffEntry(
                        id=iid,
                        category=cat_name,
                        change_type="added",
                        label=_item_display_label(cat_name, after_it),
                        before=None,
                        after=after_it,
                        details=f"Added to {cat_name}",
                    )
                )

        for iid, before_it in before_map.items():
            if iid not in after_map:
                removed.append(
                    VersionDiffEntry(
                        id=iid,
                        category=cat_name,
                        change_type="removed",
                        label=_item_display_label(cat_name, before_it),
                        before=before_it,
                        after=None,
                        details=f"Removed from {cat_name}",
                    )
                )

        for iid, after_it in after_map.items():
            if iid in before_map:
                before_it = before_map[iid]
                change_desc = _describe_item_changes(cat_name, before_it, after_it)
                if change_desc:
                    changed.append(
                        VersionDiffEntry(
                            id=iid,
                            category=cat_name,
                            change_type="changed",
                            label=_item_display_label(cat_name, after_it),
                            before=before_it,
                            after=after_it,
                            details=change_desc,
                        )
                    )

    return VersionDiffResponse(
        analysis_id=analysis_id,
        from_version=from_version,
        to_version=to_version,
        added=added,
        removed=removed,
        changed=changed,
    )


def _deserialize_comparison_row(row: dict[str, Any]) -> ScopeComparisonRecord:
    raw_json = _parse_json_dict(row["result_json"])
    decisions_applied = raw_json.get("decisions_applied")
    if not isinstance(decisions_applied, dict):
        decisions_applied = {}

    result_payload = {k: v for k, v in raw_json.items() if k != "decisions_applied"}
    result_obj = ScopeComparisonResult.model_validate(result_payload)
    return ScopeComparisonRecord(
        id=str(row["id"]),
        analysis_id=str(row["analysis_id"]),
        message_text=str(row["message_text"]),
        created_at=str(row["created_at"]),
        status=str(row["status"]),  # type: ignore[arg-type]
        result=result_obj,
        decisions_applied=decisions_applied,  # type: ignore[arg-type]
    )


def compare_client_message(
    *,
    analysis_id: str,
    user_id: str,
    message_text: str,
    settings: Settings,
    client_ip: str = "unknown",
) -> ScopeComparisonRecord:
    """Compare a new follow-up client message against the saved analysis and persist the result."""
    init_db()
    record = _load_owned_analysis(analysis_id, user_id)
    if record is None:
        raise ScopeChangeNotFoundError("Saved analysis not found.")

    if record.result_json is None:
        raise ScopeChangeValidationError(
            "Run analysis on this request before comparing follow-up messages."
        )

    # Enforce per-user and per-IP rate limits
    now = _utc_now()
    now_iso = now.isoformat()
    window_start = (now - timedelta(minutes=COMPARE_RATE_LIMIT_WINDOW_MINUTES)).isoformat()
    ip_addr = (client_ip or "unknown").strip()

    with connect() as conn:
        conn.execute(
            "DELETE FROM clarification_rate_limits WHERE created_at < ?",
            (window_start,),
        )
        ip_cnt = int(
            conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM clarification_rate_limits
                WHERE bucket_type = 'compare_ip' AND bucket_key = ? AND created_at >= ?
                """,
                (ip_addr, window_start),
            ).fetchone()["cnt"]
        )
        if ip_cnt >= MAX_COMPARES_PER_IP:
            conn.commit()
            raise ScopeChangeRateLimitError(
                "Too many scope comparisons from this network. Please wait a few minutes and try again."
            )

        user_cnt = int(
            conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM clarification_rate_limits
                WHERE bucket_type = 'compare_user' AND bucket_key = ? AND created_at >= ?
                """,
                (user_id, window_start),
            ).fetchone()["cnt"]
        )
        if user_cnt >= MAX_COMPARES_PER_USER:
            conn.commit()
            raise ScopeChangeRateLimitError(
                "Too many scope comparisons in a short window. Please wait a few minutes and try again."
            )

        conn.execute(
            "INSERT INTO clarification_rate_limits (bucket_type, bucket_key, created_at) VALUES (?, ?, ?)",
            ("compare_ip", ip_addr, now_iso),
        )
        conn.execute(
            "INSERT INTO clarification_rate_limits (bucket_type, bucket_key, created_at) VALUES (?, ?, ?)",
            ("compare_user", user_id, now_iso),
        )
        conn.commit()

    workspace = _normalize_workspace_state(
        record.result_json, record.approvals_json, title=record.title, status=record.status
    )

    approved_items = [
        item for item in workspace["confirmed_items"] if item.get("approved") is True
    ]
    open_items = (
        [item for item in workspace["confirmed_items"] if item.get("approved") is not True]
        + list(workspace["unclear_items"])
        + list(workspace["missing_items"])
    )

    comparison_result = run_scope_change_analysis(
        approved_items=approved_items,
        open_items=open_items,
        message_text=message_text,
        settings=settings,
    )

    has_findings = bool(
        comparison_result.new or comparison_result.changed or comparison_result.conflicts
    )
    comp_status: ComparisonStatus = "pending" if has_findings else "dismissed"
    comp_id = str(uuid.uuid4())
    stored_json = comparison_result.model_dump()
    stored_json["decisions_applied"] = {}

    with connect() as conn:
        conn.execute(
            """
            INSERT INTO scope_comparisons (
                id, analysis_id, user_id, message_text, created_at, result_json, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                comp_id,
                analysis_id,
                user_id,
                message_text,
                now_iso,
                json.dumps(stored_json),
                comp_status,
            ),
        )
        conn.commit()

    return ScopeComparisonRecord(
        id=comp_id,
        analysis_id=analysis_id,
        message_text=message_text,
        created_at=now_iso,
        status=comp_status,
        result=comparison_result,
        decisions_applied={},
    )


def list_comparisons(*, analysis_id: str, user_id: str) -> list[ScopeComparisonRecord]:
    """List saved scope comparisons for an analysis owned by user_id (newest first)."""
    init_db()
    if _load_owned_analysis(analysis_id, user_id) is None:
        raise ScopeChangeNotFoundError("Saved analysis not found.")

    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, analysis_id, message_text, created_at, result_json, status
            FROM scope_comparisons
            WHERE analysis_id = ? AND user_id = ?
            ORDER BY created_at DESC, id DESC
            """,
            (analysis_id, user_id),
        ).fetchall()

    return [_deserialize_comparison_row(row) for row in rows]


def _next_sequential_id(items: list[dict[str, Any]], prefix: str) -> str:
    max_num = 0
    pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    for it in items:
        m = pattern.match(str(it.get("id") or ""))
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"{prefix}{max_num + 1}"


def _renumber_question_priorities(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for idx, q in enumerate(questions, start=1):
        q["priority"] = idx
    return questions


def apply_comparison_decisions(
    *,
    analysis_id: str,
    comparison_id: str,
    user_id: str,
    decisions: list[ScopeDecisionInput],
) -> ScopeApplyResponse:
    """Apply explicit human decisions for a scope comparison and append a new version snapshot.

    Nothing modifies approved scope unless an explicit accept_change or mark_conflict
    decision is submitted for that item.
    """
    init_db()
    record = _load_owned_analysis(analysis_id, user_id)
    if record is None:
        raise ScopeChangeNotFoundError("Saved analysis not found.")

    with connect() as conn:
        comp_row = conn.execute(
            """
            SELECT id, analysis_id, message_text, created_at, result_json, status
            FROM scope_comparisons
            WHERE id = ? AND analysis_id = ? AND user_id = ?
            """,
            (comparison_id, analysis_id, user_id),
        ).fetchone()

    if comp_row is None:
        raise ScopeChangeNotFoundError("Scope comparison not found.")

    comp = _deserialize_comparison_row(comp_row)
    new_by_id = {it.id: it for it in comp.result.new}
    changed_by_id = {it.id: it for it in comp.result.changed}
    conflicts_by_id = {it.id: it for it in comp.result.conflicts}
    all_result_ids = set(new_by_id) | set(changed_by_id) | set(conflicts_by_id)

    # Validate every decision before mutating anything.
    # Decisions are idempotent: already-applied result IDs are skipped without duplicating items.
    seen_ids: set[str] = set()
    pending_decisions: list[ScopeDecisionInput] = []
    for dec in decisions:
        rid = dec.result_id.strip()
        if rid in seen_ids:
            raise ScopeChangeValidationError(f"Duplicate decision for result '{rid}'.")
        seen_ids.add(rid)
        if rid not in all_result_ids:
            raise ScopeChangeValidationError(f"Result ID '{rid}' does not exist in this comparison.")
        if dec.decision == "accept_new" and rid not in new_by_id:
            raise ScopeChangeValidationError(f"accept_new is only valid for New items, not '{rid}'.")
        if dec.decision == "accept_change" and rid not in changed_by_id:
            raise ScopeChangeValidationError(f"accept_change is only valid for Changed items, not '{rid}'.")
        if dec.decision == "mark_conflict" and rid not in conflicts_by_id:
            raise ScopeChangeValidationError(f"mark_conflict is only valid for Conflict items, not '{rid}'.")
        if rid in comp.decisions_applied:
            # Already decided — skip for idempotency
            continue
        pending_decisions.append(dec)

    # Idempotent repeated call: all submitted result IDs were already applied -> return current state
    if not pending_decisions:
        existing_versions = list_versions(analysis_id=analysis_id, user_id=user_id)
        if existing_versions:
            latest_ver = existing_versions[0]
        else:
            latest_ver = create_version_snapshot(
                analysis_id=analysis_id,
                user_id=user_id,
                result_json=record.result_json,
                approvals_json=record.approvals_json,
                title=record.title,
                status=record.status,
                source="initial",
                label="Initial analysis",
            )
        return ScopeApplyResponse(
            comparison=comp,
            analysis=record,
            version=latest_ver,
        )

    workspace = _normalize_workspace_state(
        record.result_json, record.approvals_json, title=record.title, status=record.status
    )
    confirmed_items: list[dict[str, Any]] = workspace["confirmed_items"]
    unclear_items: list[dict[str, Any]] = workspace["unclear_items"]
    missing_items: list[dict[str, Any]] = workspace["missing_items"]
    questions: list[dict[str, Any]] = workspace["questions"]

    decisions_applied: dict[str, ScopeDecisionType] = dict(comp.decisions_applied)
    applied_counts = {"new": 0, "changed": 0, "conflict": 0, "dismissed": 0}
    priority_one_questions: list[dict[str, Any]] = []

    for dec in pending_decisions:
        rid = dec.result_id.strip()
        action = dec.decision
        decisions_applied[rid] = action

        if action == "dismiss":
            applied_counts["dismissed"] += 1
            continue

        if action == "accept_new":
            item = new_by_id[rid]
            applied_counts["new"] += 1
            if item.suggested_tag == "Missing Decision":
                new_mid = _next_sequential_id(missing_items, "M")
                missing_items.append(
                    {
                        "id": new_mid,
                        "decision": item.title,
                        "why_it_matters": item.explanation,
                        "from_scope_change": True,
                        "scope_change_evidence": item.evidence,
                    }
                )
                new_qid = _next_sequential_id(questions, "Q")
                questions.append(
                    {
                        "id": new_qid,
                        "question": f"Could you specify the exact scope and details for {item.title}?",
                        "related_item_id": new_mid,
                        "related_item_ids": [new_mid],
                        "priority": len(questions) + 1,
                        "reason": item.explanation,
                        "category": "Missing Decision",
                    }
                )
            else:
                new_uid = _next_sequential_id(unclear_items, "U")
                unclear_items.append(
                    {
                        "id": new_uid,
                        "requirement": item.title,
                        "evidence_phrase": item.evidence,
                        "ambiguity_tag": item.suggested_tag,
                        "explanation": item.explanation,
                        "start": None,
                        "end": None,
                        "from_scope_change": True,
                    }
                )
                new_qid = _next_sequential_id(questions, "Q")
                questions.append(
                    {
                        "id": new_qid,
                        "question": f"What exact requirements and boundaries apply to '{item.title}'?",
                        "related_item_id": new_uid,
                        "related_item_ids": [new_uid],
                        "priority": len(questions) + 1,
                        "reason": item.explanation,
                        "category": item.suggested_tag,
                    }
                )

        elif action == "accept_change":
            item = changed_by_id[rid]
            applied_counts["changed"] += 1
            updated = False
            for c_it in confirmed_items:
                if str(c_it.get("id")) == item.item_id:
                    c_it["previous_requirement"] = c_it.get("requirement")
                    c_it["requirement"] = item.proposed_wording
                    c_it["approved"] = False
                    c_it["needs_reapproval"] = True
                    c_it["in_conflict"] = False
                    c_it["change_evidence"] = item.evidence
                    updated = True
                    break
            if not updated:
                for u_it in unclear_items:
                    if str(u_it.get("id")) == item.item_id:
                        u_it["previous_requirement"] = u_it.get("requirement")
                        u_it["requirement"] = item.proposed_wording
                        u_it["needs_reapproval"] = True
                        updated = True
                        break
            if not updated:
                for m_it in missing_items:
                    if str(m_it.get("id")) == item.item_id:
                        m_it["decision"] = item.proposed_wording
                        updated = True
                        break

        elif action == "mark_conflict":
            item = conflicts_by_id[rid]
            applied_counts["conflict"] += 1
            for c_it in confirmed_items:
                if str(c_it.get("id")) == item.item_id:
                    c_it["in_conflict"] = True
                    c_it["conflict_evidence"] = item.evidence
                    c_it["conflict_explanation"] = item.explanation
                    break
            for u_it in unclear_items:
                if str(u_it.get("id")) == item.item_id:
                    u_it["in_conflict"] = True
                    break

            # Add the conflicting statement as a Contradiction item in unclear_items
            new_uid = _next_sequential_id(unclear_items, "U")
            unclear_items.append(
                {
                    "id": new_uid,
                    "requirement": f"Conflicting statement for {item.item_id}: {item.evidence}",
                    "evidence_phrase": item.evidence,
                    "ambiguity_tag": "Contradiction",
                    "explanation": item.explanation,
                    "start": None,
                    "end": None,
                    "from_scope_change": True,
                    "conflicts_with_item_id": item.item_id,
                }
            )

            new_qid = _next_sequential_id(questions + priority_one_questions, "Q")
            priority_one_questions.append(
                {
                    "id": new_qid,
                    "question": (
                        f"Your new message states \"{item.evidence}\", which conflicts with "
                        f"\"{item.related_requirement}\" — which one should we follow?"
                    ),
                    "related_item_id": new_uid,
                    "related_item_ids": [new_uid, item.item_id],
                    "priority": 1,
                    "reason": item.explanation,
                    "category": "Contradiction",
                }
            )

    if priority_one_questions:
        questions = priority_one_questions + questions
    questions = _renumber_question_priorities(questions)

    next_approvals = dict(record.approvals_json or {})
    next_approvals["confirmed_items"] = confirmed_items
    next_approvals["unclear_items"] = unclear_items
    next_approvals["missing_items"] = missing_items
    next_approvals["questions"] = questions
    next_approvals.setdefault("project_title", record.title or "Client Project Brief")
    next_approvals.setdefault("summary_notes", "")
    next_approvals.setdefault("deliverables", [])

    has_approved = any(c.get("approved") is True for c in confirmed_items)
    next_analysis_status: Literal["in_review", "approved"] = (
        "approved" if has_approved else "in_review"
    )

    # Mark comparison "applied" when every result has a decision, "pending" otherwise.
    if all_result_ids.issubset(set(decisions_applied.keys())):
        next_comp_status: ComparisonStatus = "applied"
    else:
        next_comp_status = "pending"

    stored_comp_json = comp.result.model_dump()
    stored_comp_json["decisions_applied"] = decisions_applied
    now_iso = _utc_now_iso()

    with connect() as conn:
        conn.execute(
            """
            UPDATE scope_comparisons
            SET result_json = ?, status = ?
            WHERE id = ? AND analysis_id = ? AND user_id = ?
            """,
            (json.dumps(stored_comp_json), next_comp_status, comparison_id, analysis_id, user_id),
        )
        conn.execute(
            """
            UPDATE analyses
            SET approvals_json = ?, status = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                json.dumps(next_approvals),
                next_analysis_status,
                now_iso,
                analysis_id,
                user_id,
            ),
        )
        conn.commit()

    # Build human-readable version label
    label_parts: list[str] = []
    if applied_counts["new"]:
        label_parts.append(f"{applied_counts['new']} new added")
    if applied_counts["changed"]:
        label_parts.append(f"{applied_counts['changed']} changed")
    if applied_counts["conflict"]:
        label_parts.append(f"{applied_counts['conflict']} conflict flagged")
    if applied_counts["dismissed"] and not label_parts:
        label_parts.append(f"{applied_counts['dismissed']} dismissed")
    version_label = (
        f"Scope changes applied ({', '.join(label_parts)})"
        if label_parts
        else "Scope changes reviewed"
    )

    version_summary = create_version_snapshot(
        analysis_id=analysis_id,
        user_id=user_id,
        result_json=record.result_json,
        approvals_json=next_approvals,
        title=record.title,
        status=next_analysis_status,
        source="change_applied",
        label=version_label,
    )

    updated_analysis = _load_owned_analysis(analysis_id, user_id)
    assert updated_analysis is not None

    updated_comp = ScopeComparisonRecord(
        id=comp.id,
        analysis_id=comp.analysis_id,
        message_text=comp.message_text,
        created_at=comp.created_at,
        status=next_comp_status,
        result=comp.result,
        decisions_applied=decisions_applied,
    )

    return ScopeApplyResponse(
        comparison=updated_comp,
        analysis=updated_analysis,
        version=version_summary,
    )
