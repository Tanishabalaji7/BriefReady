"""Persistence and workflow service for Client Clarification Links & Pending Approval queue."""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from app.schemas.clarification import (
    DEFAULT_CLIENT_TITLE,
    ClarificationAnswerRecord,
    ClarificationAnswerReviewResponse,
    ClarificationLinkStatusResponse,
    ClarificationQuestionStatus,
    CreateClarificationLinkResponse,
    PublicClarifyViewResponse,
    PublicQuestionView,
    PublicSubmitAnswersRequest,
    PublicSubmitAnswersResponse,
)
from app.schemas.history import HistoryUpdateRequest
from app.services.database import connect, init_db
from app.services.history_store import get_analysis, update_analysis

PUBLIC_LINK_UNAVAILABLE_MESSAGE = (
    "This clarification link is no longer available. It may have expired, been revoked, "
    "or the URL may be incorrect."
)

# Rate limiting windows for public clarification submissions
PUBLIC_RATE_LIMIT_WINDOW_MINUTES = 10
MAX_PUBLIC_SUBMISSIONS_PER_TOKEN = 5
MAX_PUBLIC_SUBMISSIONS_PER_IP = 10


class ClarificationNotFoundError(Exception):
    """Raised when an owner analysis, link, or answer is not found for the authenticated user."""


class ClarificationValidationError(Exception):
    """Raised when a clarification link request or answer submission is invalid."""


class PublicLinkUnavailableError(Exception):
    """Raised for unknown, expired, OR revoked public links (identical generic error — no enumeration)."""


class PublicRateLimitError(Exception):
    """Raised when public submission rate limits (per-IP or per-token) are exceeded."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _parse_snapshot_questions(raw_json: Optional[str]) -> list[dict[str, Any]]:
    if not raw_json:
        return []
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    out: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        qid = str(item.get("id") or "").strip()
        text = str(item.get("text") or "").strip()
        if not qid or not text:
            continue
        rel = item.get("related_item_id")
        rel_str = str(rel).strip() if isinstance(rel, str) and rel.strip() else None
        raw_rel_ids = item.get("related_item_ids")
        rel_ids: list[str] = []
        if isinstance(raw_rel_ids, list):
            for rid in raw_rel_ids:
                s = str(rid or "").strip()
                if s and s not in rel_ids:
                    rel_ids.append(s)
        if rel_str and rel_str not in rel_ids:
            rel_ids.insert(0, rel_str)
        out.append(
            {
                "id": qid,
                "text": text,
                "related_item_id": rel_str or (rel_ids[0] if rel_ids else None),
                "related_item_ids": rel_ids,
            }
        )
    return out


def _extract_questions_snapshot_from_record(record: Any) -> list[dict[str, Any]]:
    """Snapshot current questions from approvals_json (falling back to result_json)."""
    approvals = record.approvals_json or {}
    result = record.result_json or {}

    raw_qs = approvals.get("questions")
    if not isinstance(raw_qs, list):
        raw_qs = result.get("questions") or []

    snapshot: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, q in enumerate(raw_qs, start=1):
        if not isinstance(q, dict):
            continue
        q_text = str(q.get("question") or "").strip()
        if not q_text:
            continue
        qid = str(q.get("id") or f"Q{idx}").strip()
        if qid in seen_ids:
            qid = f"Q{idx}"
        seen_ids.add(qid)
        rel = q.get("related_item_id")
        rel_str = str(rel).strip() if isinstance(rel, str) and rel.strip() else None
        rel_ids: list[str] = []
        raw_rel_ids = q.get("related_item_ids")
        if isinstance(raw_rel_ids, list):
            for rid in raw_rel_ids:
                s = str(rid or "").strip()
                if s and s not in rel_ids:
                    rel_ids.append(s)
        if rel_str and rel_str not in rel_ids:
            rel_ids.insert(0, rel_str)
        snapshot.append(
            {
                "id": qid,
                "text": q_text,
                "related_item_id": rel_str or (rel_ids[0] if rel_ids else None),
                "related_item_ids": rel_ids,
            }
        )
    return snapshot


def create_clarification_link(
    *,
    analysis_id: str,
    user_id: str,
    expires_in_days: Literal[1, 3, 7],
    base_url: str,
    client_title: Optional[str] = None,
    intro_message: Optional[str] = None,
) -> CreateClarificationLinkResponse:
    """Revoke any existing active link for this analysis, create a new hashed-token link, return URL once."""
    init_db()
    record = get_analysis(analysis_id, user_id=user_id)
    if record is None:
        raise ClarificationNotFoundError("Saved analysis not found.")

    snapshot = _extract_questions_snapshot_from_record(record)
    if not snapshot:
        raise ClarificationValidationError(
            "This analysis has no open clarification questions to share."
        )

    now = _utc_now()
    now_iso = now.isoformat()
    expires_iso = (now + timedelta(days=int(expires_in_days))).isoformat()

    resolved_title = (client_title or "").strip()[:200] or DEFAULT_CLIENT_TITLE
    resolved_intro = (intro_message or "").strip()[:500] or None

    link_id = str(uuid.uuid4())
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    snapshot_json = json.dumps(snapshot)

    with connect() as conn:
        conn.execute(
            """
            UPDATE clarification_links
            SET revoked_at = ?
            WHERE analysis_id = ? AND user_id = ? AND revoked_at IS NULL
            """,
            (now_iso, analysis_id, user_id),
        )
        conn.execute(
            """
            INSERT INTO clarification_links (
                id, analysis_id, user_id, token_hash, created_at, expires_at, revoked_at,
                questions_json, client_title, intro_message
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                link_id,
                analysis_id,
                user_id,
                token_hash,
                now_iso,
                expires_iso,
                None,
                snapshot_json,
                resolved_title,
                resolved_intro,
            ),
        )
        conn.commit()

    clean_base = base_url.rstrip("/")
    full_url = f"{clean_base}/c/{raw_token}" if clean_base else f"/c/{raw_token}"
    return CreateClarificationLinkResponse(
        id=link_id,
        analysis_id=analysis_id,
        url=full_url,
        client_title=resolved_title,
        intro_message=resolved_intro,
        created_at=now_iso,
        expires_at=expires_iso,
        status="active",
    )


def get_clarification_link_status(
    *,
    analysis_id: str,
    user_id: str,
) -> ClarificationLinkStatusResponse:
    """Return latest clarification link metadata, answer counts, and per-question answered markers."""
    init_db()
    record = get_analysis(analysis_id, user_id=user_id)
    if record is None:
        raise ClarificationNotFoundError("Saved analysis not found.")

    with connect() as conn:
        link_row = conn.execute(
            """
            SELECT id, created_at, expires_at, revoked_at, questions_json, client_title, intro_message
            FROM clarification_links
            WHERE analysis_id = ? AND user_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (analysis_id, user_id),
        ).fetchone()

        answer_rows = conn.execute(
            """
            SELECT a.question_id, a.status
            FROM clarification_answers a
            JOIN clarification_links l ON l.id = a.link_id
            WHERE a.analysis_id = ? AND l.user_id = ?
            """,
            (analysis_id, user_id),
        ).fetchall()

    counts = {"pending": 0, "approved": 0, "rejected": 0}
    per_question: dict[str, dict[str, int]] = {}
    for row in answer_rows:
        st = str(row["status"])
        qid = str(row["question_id"])
        if st in counts:
            counts[st] += 1
        q_bucket = per_question.setdefault(qid, {"pending": 0, "approved": 0, "rejected": 0})
        if st in q_bucket:
            q_bucket[st] += 1
    total = counts["pending"] + counts["approved"] + counts["rejected"]

    if link_row is None:
        return ClarificationLinkStatusResponse(
            has_link=False,
            status="none",
            total_answers=total,
            pending_answers=counts["pending"],
            approved_answers=counts["approved"],
            rejected_answers=counts["rejected"],
            question_statuses=[],
        )

    now = _utc_now()
    expires_dt = _parse_iso(link_row["expires_at"])
    if link_row["revoked_at"]:
        link_status: Literal["active", "expired", "revoked"] = "revoked"
    elif expires_dt is not None and expires_dt <= now:
        link_status = "expired"
    else:
        link_status = "active"

    snapshot = _parse_snapshot_questions(link_row["questions_json"])
    question_statuses: list[ClarificationQuestionStatus] = []
    for q in snapshot:
        qid = str(q["id"])
        q_counts = per_question.get(qid, {"pending": 0, "approved": 0, "rejected": 0})
        q_total = q_counts["pending"] + q_counts["approved"] + q_counts["rejected"]
        question_statuses.append(
            ClarificationQuestionStatus(
                id=qid,
                text=str(q["text"]),
                answered=q_total > 0,
                pending_count=q_counts["pending"],
                approved_count=q_counts["approved"],
                rejected_count=q_counts["rejected"],
            )
        )

    return ClarificationLinkStatusResponse(
        has_link=True,
        id=str(link_row["id"]),
        status=link_status,
        client_title=str(link_row["client_title"]) if link_row.get("client_title") else DEFAULT_CLIENT_TITLE,
        intro_message=str(link_row["intro_message"]) if link_row.get("intro_message") else None,
        created_at=str(link_row["created_at"]),
        expires_at=str(link_row["expires_at"]),
        revoked_at=str(link_row["revoked_at"]) if link_row["revoked_at"] else None,
        total_answers=total,
        pending_answers=counts["pending"],
        approved_answers=counts["approved"],
        rejected_answers=counts["rejected"],
        question_statuses=question_statuses,
    )


def revoke_clarification_link(*, analysis_id: str, user_id: str) -> bool:
    """Revoke any active clarification links for this analysis owned by user_id."""
    init_db()
    record = get_analysis(analysis_id, user_id=user_id)
    if record is None:
        raise ClarificationNotFoundError("Saved analysis not found.")

    now_iso = _utc_now().isoformat()
    with connect() as conn:
        cur = conn.execute(
            """
            UPDATE clarification_links
            SET revoked_at = ?
            WHERE analysis_id = ? AND user_id = ? AND revoked_at IS NULL
            """,
            (now_iso, analysis_id, user_id),
        )
        conn.commit()
        return cur.rowcount > 0


def _load_valid_public_link(conn: Any, raw_token: str) -> dict[str, Any]:
    """Resolve an active, non-expired, non-revoked link or raise generic PublicLinkUnavailableError.

    Queries ONLY clarification_links — never reads analyses.original_text or analyses.title.
    """
    cleaned = (raw_token or "").strip()
    if not cleaned or len(cleaned) > 128:
        raise PublicLinkUnavailableError(PUBLIC_LINK_UNAVAILABLE_MESSAGE)

    token_hash = _hash_token(cleaned)
    row = conn.execute(
        """
        SELECT id, analysis_id, expires_at, revoked_at, questions_json, client_title, intro_message
        FROM clarification_links
        WHERE token_hash = ?
        """,
        (token_hash,),
    ).fetchone()

    if row is None:
        raise PublicLinkUnavailableError(PUBLIC_LINK_UNAVAILABLE_MESSAGE)
    if row["revoked_at"]:
        raise PublicLinkUnavailableError(PUBLIC_LINK_UNAVAILABLE_MESSAGE)

    expires_dt = _parse_iso(row["expires_at"])
    if expires_dt is None or expires_dt <= _utc_now():
        raise PublicLinkUnavailableError(PUBLIC_LINK_UNAVAILABLE_MESSAGE)

    return row


def get_public_clarify_view(raw_token: str) -> PublicClarifyViewResponse:
    """Return ONLY client-facing title (never derived from original request), optional intro, and snapshot questions."""
    init_db()
    with connect() as conn:
        row = _load_valid_public_link(conn, raw_token)
        snapshot = _parse_snapshot_questions(row["questions_json"])
        prev_cnt_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM clarification_answers WHERE link_id = ?",
            (row["id"],),
        ).fetchone()
        already_submitted = int(prev_cnt_row["cnt"]) > 0 if prev_cnt_row else False

    client_title = str(row["client_title"]).strip() if row.get("client_title") else DEFAULT_CLIENT_TITLE
    intro_message = str(row["intro_message"]).strip() if row.get("intro_message") else None
    return PublicClarifyViewResponse(
        project_title=client_title or DEFAULT_CLIENT_TITLE,
        intro_message=intro_message or None,
        questions=[PublicQuestionView(id=q["id"] or "", text=q["text"] or "") for q in snapshot],
        already_submitted=already_submitted,
    )


def submit_public_answers(
    raw_token: str,
    payload: PublicSubmitAnswersRequest,
    *,
    client_ip: str = "unknown",
) -> PublicSubmitAnswersResponse:
    """Validate rate limits and token, then insert new pending clarification answers."""
    init_db()
    ip_addr = (client_ip or "unknown").strip()
    now = _utc_now()
    now_iso = now.isoformat()
    window_start = (now - timedelta(minutes=PUBLIC_RATE_LIMIT_WINDOW_MINUTES)).isoformat()
    token_hash = _hash_token((raw_token or "").strip())

    with connect() as conn:
        conn.execute(
            "DELETE FROM clarification_rate_limits WHERE created_at < ?",
            (window_start,),
        )

        ip_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM clarification_rate_limits
                WHERE bucket_type = 'ip' AND bucket_key = ? AND created_at >= ?
                """,
                (ip_addr, window_start),
            ).fetchone()["cnt"]
        )
        if ip_count >= MAX_PUBLIC_SUBMISSIONS_PER_IP:
            conn.commit()
            raise PublicRateLimitError(
                "Too many submissions from this network. Please wait a few minutes and try again."
            )

        link_row = _load_valid_public_link(conn, raw_token)

        token_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM clarification_rate_limits
                WHERE bucket_type = 'token' AND bucket_key = ? AND created_at >= ?
                """,
                (token_hash, window_start),
            ).fetchone()["cnt"]
        )
        if token_count >= MAX_PUBLIC_SUBMISSIONS_PER_TOKEN:
            conn.commit()
            raise PublicRateLimitError(
                "Too many submissions for this link. Please wait a few minutes and try again."
            )

        snapshot = _parse_snapshot_questions(link_row["questions_json"])
        snapshot_by_id = {q["id"]: q for q in snapshot if q["id"]}

        validated_rows: list[tuple[str, Optional[str], str]] = []
        for ans in payload.answers:
            snap_q = snapshot_by_id.get(ans.question_id)
            if snap_q is None:
                raise ClarificationValidationError(
                    f"Question '{ans.question_id}' does not belong to this clarification form."
                )
            validated_rows.append((ans.question_id, snap_q.get("related_item_id"), ans.answer_text))

        conn.execute(
            "INSERT INTO clarification_rate_limits (bucket_type, bucket_key, created_at) VALUES (?, ?, ?)",
            ("ip", ip_addr, now_iso),
        )
        conn.execute(
            "INSERT INTO clarification_rate_limits (bucket_type, bucket_key, created_at) VALUES (?, ?, ?)",
            ("token", token_hash, now_iso),
        )

        for question_id, item_id, answer_text in validated_rows:
            conn.execute(
                """
                INSERT INTO clarification_answers (
                    id, link_id, analysis_id, item_id, question_id, answer_text,
                    respondent_name, submitted_at, status, reviewed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    str(link_row["id"]),
                    str(link_row["analysis_id"]),
                    item_id,
                    question_id,
                    answer_text,
                    payload.respondent_name,
                    now_iso,
                    "pending",
                    None,
                ),
            )
        conn.commit()

    return PublicSubmitAnswersResponse(
        submitted_count=len(validated_rows),
        submitted_at=now_iso,
        message="Thank you, your answers were sent",
    )


def list_clarification_answers(
    *,
    analysis_id: str,
    user_id: str,
) -> list[ClarificationAnswerRecord]:
    """List all submitted client replies for an analysis owned by user_id (newest first)."""
    init_db()
    record = get_analysis(analysis_id, user_id=user_id)
    if record is None:
        raise ClarificationNotFoundError("Saved analysis not found.")

    with connect() as conn:
        rows = conn.execute(
            """
            SELECT a.id, a.link_id, a.analysis_id, a.item_id, a.question_id,
                   a.answer_text, a.respondent_name, a.submitted_at, a.status, a.reviewed_at,
                   l.questions_json
            FROM clarification_answers a
            JOIN clarification_links l ON l.id = a.link_id
            WHERE a.analysis_id = ? AND l.user_id = ?
            ORDER BY a.submitted_at DESC, a.id DESC
            """,
            (analysis_id, user_id),
        ).fetchall()

    results: list[ClarificationAnswerRecord] = []
    for row in rows:
        snap = _parse_snapshot_questions(row["questions_json"])
        q_map = {q["id"]: q["text"] for q in snap}
        q_text = q_map.get(str(row["question_id"])) or f"Question {row['question_id']}"
        results.append(
            ClarificationAnswerRecord(
                id=str(row["id"]),
                link_id=str(row["link_id"]),
                analysis_id=str(row["analysis_id"]),
                item_id=str(row["item_id"]) if row["item_id"] else None,
                question_id=str(row["question_id"]),
                question_text=q_text,
                answer_text=str(row["answer_text"]),
                respondent_name=str(row["respondent_name"]) if row["respondent_name"] else None,
                submitted_at=str(row["submitted_at"]),
                status=str(row["status"]),
                reviewed_at=str(row["reviewed_at"]) if row["reviewed_at"] else None,
            )
        )
    return results


def _apply_approved_answer_to_approvals(
    record: Any,
    *,
    item_id: Optional[str],
    linked_item_ids: list[str],
    question_id: str,
    question_text: str,
    answer_text: str,
) -> tuple[dict[str, Any], Literal["in_review", "approved"]]:
    """Promote ALL linked items for an approved question into Confirmed.

    Handles single items AND multi-item questions (such as paired Contradictions linking
    U1 and U2), removing all resolved items so summary counts, columns, brief, and PDF stay in sync.
    """
    result = record.result_json or {}
    approvals = dict(record.approvals_json or {})

    raw_confirmed = approvals.get("confirmed_items")
    if not isinstance(raw_confirmed, list):
        raw_confirmed = [
            {**c, "approved": bool(c.get("approved", False)), "source_type": c.get("source_type", "original")}
            for c in (result.get("confirmed") or [])
            if isinstance(c, dict)
        ]
    else:
        raw_confirmed = [dict(c) for c in raw_confirmed if isinstance(c, dict)]

    raw_unclear = approvals.get("unclear_items")
    if not isinstance(raw_unclear, list):
        raw_unclear = [dict(u) for u in (result.get("unclear") or []) if isinstance(u, dict)]
    else:
        raw_unclear = [dict(u) for u in raw_unclear if isinstance(u, dict)]

    raw_missing = approvals.get("missing_items")
    if not isinstance(raw_missing, list):
        raw_missing = [dict(m) for m in (result.get("missing") or []) if isinstance(m, dict)]
    else:
        raw_missing = [dict(m) for m in raw_missing if isinstance(m, dict)]

    raw_questions = approvals.get("questions")
    if not isinstance(raw_questions, list):
        raw_questions = [dict(q) for q in (result.get("questions") or []) if isinstance(q, dict)]
    else:
        raw_questions = [dict(q) for q in raw_questions if isinstance(q, dict)]

    # Gather ALL linked item IDs from snapshot, answer record, and live question definition
    all_linked: list[str] = []
    for candidate in linked_item_ids:
        if candidate and candidate not in all_linked:
            all_linked.append(candidate)
    if item_id and item_id not in all_linked:
        all_linked.append(item_id)
    for q in raw_questions:
        if q.get("id") == question_id:
            if isinstance(q.get("related_item_id"), str) and q["related_item_id"] not in all_linked:
                all_linked.append(q["related_item_id"])
            if isinstance(q.get("related_item_ids"), list):
                for rid in q["related_item_ids"]:
                    if isinstance(rid, str) and rid and rid not in all_linked:
                        all_linked.append(rid)

    linked_set = set(all_linked)
    matched_unclear = [u for u in raw_unclear if u.get("id") in linked_set]
    matched_missing = [m for m in raw_missing if m.get("id") in linked_set]

    new_cid = f"C{len(raw_confirmed) + 1}"
    if matched_unclear:
        first_u = matched_unclear[0]
        if len(matched_unclear) > 1:
            is_conflict = any(u.get("ambiguity_tag") == "Contradiction" for u in matched_unclear)
            phrases = [
                f'"{u["evidence_phrase"]}"'
                for u in matched_unclear
                if isinstance(u.get("evidence_phrase"), str) and u["evidence_phrase"].strip()
            ]
            if is_conflict and phrases:
                base_req = f"Resolved conflict ({' vs. '.join(phrases)})"
            else:
                base_req = str(first_u.get("requirement") or "Clarified requirement")
        else:
            base_req = str(first_u.get("requirement") or "Clarified requirement")

        promoted = {
            "id": new_cid,
            "requirement": f"{base_req} — Clarified: {answer_text}",
            "evidence_phrase": first_u.get("evidence_phrase"),
            "start": first_u.get("start"),
            "end": first_u.get("end"),
            "approved": True,
            "source_type": "clarification_unclear",
            "client_answer": answer_text,
        }
        resolved_u_ids = {u.get("id") for u in matched_unclear}
        resolved_m_ids = {m.get("id") for m in matched_missing}
        raw_unclear = [u for u in raw_unclear if u.get("id") not in resolved_u_ids]
        raw_missing = [m for m in raw_missing if m.get("id") not in resolved_m_ids]
        raw_confirmed.append(promoted)
    elif matched_missing:
        first_m = matched_missing[0]
        decision = str(first_m.get("decision") or question_text).strip()
        promoted = {
            "id": new_cid,
            "requirement": f"{decision}: {answer_text}",
            "evidence_phrase": None,
            "start": None,
            "end": None,
            "approved": True,
            "source_type": "clarification_missing",
            "original_question": decision,
            "client_answer": answer_text,
        }
        resolved_m_ids = {m.get("id") for m in matched_missing}
        raw_missing = [m for m in raw_missing if m.get("id") not in resolved_m_ids]
        raw_confirmed.append(promoted)
    else:
        promoted = {
            "id": new_cid,
            "requirement": f"{question_text}: {answer_text}",
            "evidence_phrase": None,
            "start": None,
            "end": None,
            "approved": True,
            "source_type": "clarification_missing",
            "original_question": question_text,
            "client_answer": answer_text,
        }
        raw_confirmed.append(promoted)

    # Remove the resolved question (and any question whose linked items are all resolved)
    remaining_open_ids = {u.get("id") for u in raw_unclear} | {m.get("id") for m in raw_missing}
    next_questions: list[dict[str, Any]] = []
    for q in raw_questions:
        if q.get("id") == question_id:
            continue
        q_links: list[str] = []
        if isinstance(q.get("related_item_ids"), list) and q["related_item_ids"]:
            q_links = [rid for rid in q["related_item_ids"] if isinstance(rid, str) and rid]
        elif isinstance(q.get("related_item_id"), str) and q["related_item_id"]:
            q_links = [q["related_item_id"]]
        if q_links and all(rid not in remaining_open_ids for rid in q_links):
            continue
        next_questions.append(q)

    approvals["confirmed_items"] = raw_confirmed
    approvals["unclear_items"] = raw_unclear
    approvals["missing_items"] = raw_missing
    approvals["questions"] = next_questions
    if "project_title" not in approvals:
        approvals["project_title"] = record.title or "Client Project Brief"
    if "summary_notes" not in approvals:
        approvals["summary_notes"] = ""
    if "deliverables" not in approvals:
        approvals["deliverables"] = []

    has_approved = any(c.get("approved") is True for c in raw_confirmed)
    next_status: Literal["in_review", "approved"] = "approved" if has_approved else "in_review"
    return approvals, next_status


def review_clarification_answer(
    *,
    analysis_id: str,
    answer_id: str,
    user_id: str,
    decision: Literal["approved", "rejected"],
) -> ClarificationAnswerReviewResponse:
    """Approve or reject a pending client reply for an analysis owned by user_id."""
    init_db()
    record = get_analysis(analysis_id, user_id=user_id)
    if record is None:
        raise ClarificationNotFoundError("Saved analysis not found.")

    with connect() as conn:
        row = conn.execute(
            """
            SELECT a.id, a.link_id, a.analysis_id, a.item_id, a.question_id,
                   a.answer_text, a.respondent_name, a.submitted_at, a.status, a.reviewed_at,
                   l.questions_json
            FROM clarification_answers a
            JOIN clarification_links l ON l.id = a.link_id
            WHERE a.id = ? AND a.analysis_id = ? AND l.user_id = ?
            """,
            (answer_id, analysis_id, user_id),
        ).fetchone()

        if row is None:
            raise ClarificationNotFoundError("Clarification answer not found.")

        if row["status"] != "pending":
            raise ClarificationValidationError(
                f"This reply has already been {row['status']}."
            )

        snap = _parse_snapshot_questions(row["questions_json"])
        snap_by_id = {q["id"]: q for q in snap}
        snap_q = snap_by_id.get(str(row["question_id"]))
        q_text = (snap_q["text"] if snap_q else None) or f"Question {row['question_id']}"
        snap_linked_ids = list(snap_q["related_item_ids"]) if snap_q else []

        reviewed_iso = _utc_now().isoformat()
        conn.execute(
            """
            UPDATE clarification_answers
            SET status = ?, reviewed_at = ?
            WHERE id = ? AND analysis_id = ?
            """,
            (decision, reviewed_iso, answer_id, analysis_id),
        )
        conn.commit()

    if decision == "approved":
        next_approvals, next_status = _apply_approved_answer_to_approvals(
            record,
            item_id=str(row["item_id"]) if row["item_id"] else None,
            linked_item_ids=snap_linked_ids,
            question_id=str(row["question_id"]),
            question_text=q_text,
            answer_text=str(row["answer_text"]),
        )
        updated_record = update_analysis(
            analysis_id,
            HistoryUpdateRequest(
                approvals_json=next_approvals,
                status=next_status,
            ),
            user_id=user_id,
            version_source="reply_approved",
            version_label="Client reply approved",
        )
        if updated_record is None:
            raise ClarificationNotFoundError("Saved analysis not found.")
    else:
        updated_record = record

    answer_obj = ClarificationAnswerRecord(
        id=str(row["id"]),
        link_id=str(row["link_id"]),
        analysis_id=str(row["analysis_id"]),
        item_id=str(row["item_id"]) if row["item_id"] else None,
        question_id=str(row["question_id"]),
        question_text=q_text,
        answer_text=str(row["answer_text"]),
        respondent_name=str(row["respondent_name"]) if row["respondent_name"] else None,
        submitted_at=str(row["submitted_at"]),
        status=decision,
        reviewed_at=reviewed_iso,
    )
    return ClarificationAnswerReviewResponse(answer=answer_obj, analysis=updated_record)
