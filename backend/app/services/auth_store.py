"""Dual SQLite / PostgreSQL auth persistence, bcrypt hashing, rate limiting, demo seeding, and signed cookies."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt

from app.config import get_settings
from app.schemas.auth import DemoInfoResponse, UserResponse
from app.schemas.history import HistoryCreateRequest, HistoryUpdateRequest
from app.services.analysis_pipeline import run_analysis_pipeline
from app.services.database import connect, init_db
from app.services.history_store import create_analysis, init_history_db, update_analysis
from app.services.mailer import DeliveryMode, send_password_reset_email

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "briefready_session"
SESSION_DURATION_SECONDS = 7 * 24 * 60 * 60  # 7 days
RATE_LIMIT_WINDOW_MINUTES = 10
MAX_FAILED_ATTEMPTS_PER_EMAIL = 5
MAX_FAILED_ATTEMPTS_PER_IP = 20
MAX_DEMO_FAILED_ATTEMPTS_PER_EMAIL = 100
MAX_DEMO_FAILED_ATTEMPTS_PER_IP = 200
DEMO_CLARIFICATION_LINK_DAYS = 30
BCRYPT_ROUNDS = 12
PASSWORD_RESET_EXPIRY_MINUTES = 30
PASSWORD_RESET_WINDOW_MINUTES = 15
MAX_PASSWORD_RESET_PER_EMAIL = 3
MAX_PASSWORD_RESET_PER_IP = 10

# Precomputed dummy bcrypt hash for constant-time work when an email does not exist
_DUMMY_BCRYPT_HASH: bytes = bcrypt.hashpw(
    b"briefready-dummy-timing-guard", bcrypt.gensalt(rounds=BCRYPT_ROUNDS)
)

DEMO_SAMPLE_CHANGE_MESSAGE = (
    "Hi! Can we also add a blog section with categories? "
    "Let's move the launch date to 30 January so we have extra time to review. "
    "Actually, we need to keep the total budget under ₹35,000."
)

DEMO_SAMPLE_REQUESTS: list[tuple[str, str]] = [
    (
        "4-Page React Portfolio Website",
        "Please build a 4-page portfolio website (Home, About, Projects, Contact) in React. "
        "Our budget is ₹50,000. I'll send the content and photos by 5 January, and the site must "
        "go live by 20 January. Contact form should email me at the address I give you.",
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
    """Raised when login or password-reset attempts exceed rate-limit caps."""


class InvalidResetTokenError(Exception):
    """Raised when a password reset token is unknown, expired, or already used."""


class DemoAccountProtectedError(Exception):
    """Raised when attempting to reset the password of the shared examiner demo account."""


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


def init_auth_db() -> None:
    """Ensure auth tables exist and apply any pending versioned migrations."""
    init_db()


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


def _is_demo_email(email: str) -> bool:
    demo = get_demo_info()
    return bool(demo.enabled and demo.email and email.strip().lower() == demo.email)


def register_user(email: str, password: str) -> UserResponse:
    """Create a new user with bcrypt password_hash; raise if email already exists."""
    init_auth_db()
    normalized_email = email.strip().lower()
    pw_hash = hash_password(password)
    user_id = str(uuid.uuid4())
    now_iso = _utc_now().isoformat()

    with connect() as conn:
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

    return UserResponse(
        id=user_id,
        email=normalized_email,
        created_at=now_iso,
        is_demo=_is_demo_email(normalized_email),
    )


def authenticate_user(email: str, password: str, *, client_ip: str = "unknown") -> UserResponse:
    """Authenticate email + password with per-email (5/10m) and per-IP (20/10m) rate limits.

    The shared examiner demo account uses a much higher threshold so concurrent reviewers
    are never locked out by attacker-oriented rate limits.
    """
    init_auth_db()
    normalized_email = email.strip().lower()
    ip_addr = (client_ip or "unknown").strip()
    now = _utc_now()
    window_start = (now - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)).isoformat()

    is_demo_acct = _is_demo_email(normalized_email)
    email_limit = MAX_DEMO_FAILED_ATTEMPTS_PER_EMAIL if is_demo_acct else MAX_FAILED_ATTEMPTS_PER_EMAIL
    ip_limit = MAX_DEMO_FAILED_ATTEMPTS_PER_IP if is_demo_acct else MAX_FAILED_ATTEMPTS_PER_IP

    with connect() as conn:
        # Prune expired rate-limit records opportunistically
        conn.execute("DELETE FROM login_attempts WHERE created_at < ?", (window_start,))

        email_failures = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM login_attempts WHERE email = ? AND created_at >= ?",
                (normalized_email, window_start),
            ).fetchone()["cnt"]
        )
        if email_failures >= email_limit:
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
        if ip_failures >= ip_limit:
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
            if email_failures + 1 >= email_limit:
                raise RateLimitExceededError(
                    "Too many failed login attempts for this email. Please wait 10 minutes and try again."
                )
            if ip_failures + 1 >= ip_limit:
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
            is_demo=_is_demo_email(str(user_row["email"])),
        )


def get_user_by_id(user_id: str) -> Optional[UserResponse]:
    init_auth_db()
    with connect() as conn:
        row = conn.execute(
            "SELECT id, email, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if row is None:
        return None
    return UserResponse(
        id=row["id"],
        email=row["email"],
        created_at=row["created_at"],
        is_demo=_is_demo_email(str(row["email"])),
    )


def get_demo_info() -> DemoInfoResponse:
    """Return examiner demo account credentials only when both DEMO_EMAIL & DEMO_PASSWORD are set."""
    demo_email = os.getenv("DEMO_EMAIL", "").strip().lower()
    demo_password = os.getenv("DEMO_PASSWORD", "").strip()
    if not demo_email or not demo_password:
        return DemoInfoResponse(enabled=False)
    return DemoInfoResponse(enabled=True, email=demo_email, password=demo_password)


def _seed_demo_clarification_link(
    *,
    analysis_id: str,
    user_id: str,
    questions: list[dict],
    client_title: str,
    intro_message: str,
) -> Optional[str]:
    """Create a long-expiry (30 days) active sample Clarification Link for a demo analysis.

    Returns the relative client page path `/c/<raw_token>` so the demo UI can render
    an "Open sample client page" button for reviewers.
    """
    snapshot: list[dict] = []
    seen_ids: set[str] = set()
    for idx, q in enumerate(questions, start=1):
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
        if isinstance(q.get("related_item_ids"), list):
            for rid in q["related_item_ids"]:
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

    if not snapshot:
        return None

    now = _utc_now()
    now_iso = now.isoformat()
    expires_iso = (now + timedelta(days=DEMO_CLARIFICATION_LINK_DAYS)).isoformat()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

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
                str(uuid.uuid4()),
                analysis_id,
                user_id,
                token_hash,
                now_iso,
                expires_iso,
                None,
                json.dumps(snapshot),
                client_title[:200],
                intro_message[:500],
            ),
        )
        conn.commit()

    return f"/c/{raw_token}"


def _ensure_portfolio_budget_and_deadline_confirmed(
    text: str,
    confirmed_items: list[dict],
) -> list[dict]:
    """Ensure the seeded Portfolio demo has explicit verbatim Confirmed items for BOTH budget and deadline."""
    items = [dict(c) for c in confirmed_items]
    has_budget = any(
        any(tok in f"{c.get('requirement', '')} {c.get('evidence_phrase', '')}".lower() for tok in ("₹", "50,000", "budget"))
        for c in items
    )
    if not has_budget and "₹50,000" in text:
        idx = text.index("₹50,000")
        items.append(
            {
                "id": f"C{len(items) + 1}",
                "requirement": "Project budget of ₹50,000",
                "evidence_phrase": "₹50,000",
                "start": idx,
                "end": idx + len("₹50,000"),
                "approved": False,
                "source_type": "original",
            }
        )
    has_deadline = any(
        any(tok in f"{c.get('requirement', '')} {c.get('evidence_phrase', '')}".lower() for tok in ("20 january", "live by"))
        for c in items
    )
    if not has_deadline and "go live by 20 January" in text:
        idx = text.index("go live by 20 January")
        items.append(
            {
                "id": f"C{len(items) + 1}",
                "requirement": "Site must go live by 20 January",
                "evidence_phrase": "go live by 20 January",
                "start": idx,
                "end": idx + len("go live by 20 January"),
                "approved": False,
                "source_type": "original",
            }
        )
    return items


def init_demo_account(*, force_reseed: bool = False) -> int:
    """If DEMO_EMAIL and DEMO_PASSWORD are set, create/sync the demo user, prune >24h items, and seed 3 samples."""
    demo = get_demo_info()
    if not demo.enabled or not demo.email or not demo.password:
        return 0

    if len(demo.password) < 8 or len(demo.password.encode("utf-8")) > 72:
        logger.warning("DEMO_PASSWORD does not meet length rules (8 chars..72 bytes); skipping demo seed.")
        return 0

    init_auth_db()
    init_history_db()

    now = _utc_now()
    cutoff_24h = (now - timedelta(hours=24)).isoformat()
    settings = get_settings()

    with connect() as conn:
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

        if force_reseed:
            conn.execute(
                """
                DELETE FROM clarification_answers
                WHERE analysis_id IN (SELECT id FROM analyses WHERE user_id = ?)
                """,
                (demo_user_id,),
            )
            conn.execute("DELETE FROM clarification_links WHERE user_id = ?", (demo_user_id,))
            conn.execute("DELETE FROM scope_comparisons WHERE user_id = ?", (demo_user_id,))
            conn.execute("DELETE FROM analysis_versions WHERE user_id = ?", (demo_user_id,))
            conn.execute("DELETE FROM analyses WHERE user_id = ?", (demo_user_id,))
            existing_texts: set[str] = set()
            conn.commit()
        else:
            # Prune any analyses in the demo account older than 24 hours (child rows first for Postgres FKs)
            conn.execute(
                """
                DELETE FROM clarification_answers
                WHERE analysis_id IN (SELECT id FROM analyses WHERE user_id = ? AND created_at < ?)
                """,
                (demo_user_id, cutoff_24h),
            )
            conn.execute(
                """
                DELETE FROM clarification_links
                WHERE analysis_id IN (SELECT id FROM analyses WHERE user_id = ? AND created_at < ?)
                """,
                (demo_user_id, cutoff_24h),
            )
            conn.execute(
                """
                DELETE FROM scope_comparisons
                WHERE analysis_id IN (SELECT id FROM analyses WHERE user_id = ? AND created_at < ?)
                """,
                (demo_user_id, cutoff_24h),
            )
            conn.execute(
                """
                DELETE FROM analysis_versions
                WHERE analysis_id IN (SELECT id FROM analyses WHERE user_id = ? AND created_at < ?)
                """,
                (demo_user_id, cutoff_24h),
            )
            conn.execute(
                "DELETE FROM analyses WHERE user_id = ? AND created_at < ?",
                (demo_user_id, cutoff_24h),
            )

            # Remove any old fallback-mode analyses from the demo seed so fresh analyses replace them
            demo_rows = conn.execute(
                "SELECT id, original_text, result_json, approvals_json FROM analyses WHERE user_id = ?",
                (demo_user_id,),
            ).fetchall()

            existing_texts = set()
            existing_rows_by_text: dict[str, dict] = {}
            fallback_ids_to_delete: list[str] = []
            for demo_row in demo_rows:
                is_fallback_seed = False
                raw_res = demo_row.get("result_json")
                if isinstance(raw_res, str) and raw_res.strip():
                    try:
                        parsed_res = json.loads(raw_res)
                        if isinstance(parsed_res, dict) and parsed_res.get("analysis_mode") == "fallback":
                            is_fallback_seed = True
                    except json.JSONDecodeError:
                        pass
                if is_fallback_seed:
                    fallback_ids_to_delete.append(str(demo_row["id"]))
                else:
                    orig_txt = str(demo_row["original_text"])
                    existing_texts.add(orig_txt)
                    existing_rows_by_text[orig_txt] = dict(demo_row)

            for stale_id in fallback_ids_to_delete:
                conn.execute("DELETE FROM clarification_answers WHERE analysis_id = ?", (stale_id,))
                conn.execute("DELETE FROM clarification_links WHERE analysis_id = ?", (stale_id,))
                conn.execute("DELETE FROM scope_comparisons WHERE analysis_id = ?", (stale_id,))
                conn.execute("DELETE FROM analysis_versions WHERE analysis_id = ?", (stale_id,))
                conn.execute(
                    "DELETE FROM analyses WHERE id = ? AND user_id = ?",
                    (stale_id, demo_user_id),
                )
            conn.commit()
    if force_reseed:
        existing_rows_by_text = {}

    seeded_now = 0
    # Seed the 3 sample analyses (portfolio, yoga studio, bakery contradiction) if missing.
    # Sample 0 (Portfolio): 2 approved items (budget + deadline), sample_change_message,
    # AND an active 30-day sample Clarification Link with sample_clarify_path for one-click review.
    for idx, (title, text) in enumerate(DEMO_SAMPLE_REQUESTS):
        if text in existing_texts:
            # Upgrade an existing Portfolio seed row in place if it lacks an active sample Clarification Link
            if idx == 0 and text in existing_rows_by_text:
                existing_row = existing_rows_by_text[text]
                existing_id = str(existing_row["id"])
                try:
                    existing_approvals = (
                        json.loads(existing_row["approvals_json"])
                        if isinstance(existing_row.get("approvals_json"), str)
                        and existing_row["approvals_json"].strip()
                        else {}
                    )
                except json.JSONDecodeError:
                    existing_approvals = {}
                try:
                    existing_res = (
                        json.loads(existing_row["result_json"])
                        if isinstance(existing_row.get("result_json"), str)
                        and existing_row["result_json"].strip()
                        else {}
                    )
                except json.JSONDecodeError:
                    existing_res = {}

                has_active_link = False
                with connect() as link_conn:
                    active_row = link_conn.execute(
                        """
                        SELECT id FROM clarification_links
                        WHERE analysis_id = ? AND user_id = ?
                          AND revoked_at IS NULL AND expires_at > ?
                        LIMIT 1
                        """,
                        (existing_id, demo_user_id, _utc_now().isoformat()),
                    ).fetchone()
                    has_active_link = active_row is not None

                if not existing_approvals.get("sample_clarify_path") or not has_active_link:
                    questions_for_link = existing_approvals.get("questions") or existing_res.get("questions") or []
                    sample_link_path = _seed_demo_clarification_link(
                        analysis_id=existing_id,
                        user_id=demo_user_id,
                        questions=questions_for_link,
                        client_title="Portfolio Website — Clarification Questions",
                        intro_message=(
                            "Hi! Before I finalize the project brief, could you confirm a few quick details below?"
                        ),
                    )
                    if sample_link_path:
                        existing_approvals["sample_clarify_path"] = sample_link_path
                    if not existing_approvals.get("sample_change_message"):
                        existing_approvals["sample_change_message"] = DEMO_SAMPLE_CHANGE_MESSAGE
                    with connect() as upd_conn:
                        upd_conn.execute(
                            "UPDATE analyses SET approvals_json = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                            (
                                json.dumps(existing_approvals),
                                _utc_now().isoformat(),
                                existing_id,
                                demo_user_id,
                            ),
                        )
                        upd_conn.commit()
            continue
        analyzed = run_analysis_pipeline(text, settings)
        result_dict = analyzed.model_dump()
        confirmed_items = [
            {**item, "approved": False, "source_type": "original"}
            for item in result_dict["confirmed"]
        ]
        if idx == 0:
            confirmed_items = _ensure_portfolio_budget_and_deadline_confirmed(text, confirmed_items)

        approvals_dict = {
            "confirmed_items": confirmed_items,
            "unclear_items": result_dict["unclear"],
            "missing_items": result_dict["missing"],
            "questions": result_dict["questions"],
            "verification": result_dict.get("verification"),
            "project_title": title,
            "summary_notes": "",
            "deliverables": [],
        }
        if idx == 0:
            approvals_dict["sample_change_message"] = DEMO_SAMPLE_CHANGE_MESSAGE

        created = create_analysis(
            HistoryCreateRequest(
                original_text=text,
                title=title,
                result_json=result_dict,
                approvals_json=approvals_dict,
                status="in_review",
            ),
            user_id=demo_user_id,
        )
        seeded_now += 1

        # For Sample 0 (Portfolio): pre-approve budget + deadline items AND create active sample Clarification Link
        if idx == 0:
            sample_link_path = _seed_demo_clarification_link(
                analysis_id=created.id,
                user_id=demo_user_id,
                questions=result_dict["questions"],
                client_title="Portfolio Website — Clarification Questions",
                intro_message=(
                    "Hi! Before I finalize the project brief, could you confirm a few quick details below?"
                ),
            )
            if sample_link_path:
                approvals_dict["sample_clarify_path"] = sample_link_path

            approved_items_copy = [dict(c) for c in confirmed_items]
            budget_idx = next(
                (
                    i for i, c_it in enumerate(approved_items_copy)
                    if any(tok in f"{c_it.get('requirement', '')} {c_it.get('evidence_phrase', '')}".lower() for tok in ("₹", "budget", "50,000"))
                ),
                None,
            )
            deadline_idx = next(
                (
                    i for i, c_it in enumerate(approved_items_copy)
                    if i != budget_idx
                    and any(tok in f"{c_it.get('requirement', '')} {c_it.get('evidence_phrase', '')}".lower() for tok in ("20 january", "live by", "deadline"))
                ),
                None,
            )
            priority_indices: list[int] = [
                i for i in (budget_idx, deadline_idx) if i is not None
            ]
            for i in range(len(approved_items_copy)):
                if i not in priority_indices:
                    priority_indices.append(i)

            approved_now = 0
            for i in priority_indices[:2]:
                approved_items_copy[i]["approved"] = True
                approved_now += 1

            updated_approvals = {
                **approvals_dict,
                "confirmed_items": approved_items_copy,
                "deliverables": [
                    {"text": c["requirement"], "completed": False}
                    for c in approved_items_copy
                    if c.get("approved") is True
                ],
            }
            update_analysis(
                created.id,
                HistoryUpdateRequest(
                    approvals_json=updated_approvals,
                    status="approved" if approved_now > 0 else "in_review",
                ),
                user_id=demo_user_id,
                version_source="approval",
                version_label=f"Approved {approved_now} baseline requirements (budget & deadline)",
            )

    return seeded_now


def restore_demo_data() -> int:
    """Delete all analyses in the demo account and re-seed the 3 fresh sample analyses."""
    return init_demo_account(force_reseed=True)


def _mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    if not local or not domain:
        return "***"
    if len(local) <= 2:
        masked_local = local[0] + "*"
    else:
        masked_local = local[0] + "***" + local[-1]
    return f"{masked_local}@{domain}"


def _hash_reset_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _parse_iso_dt(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def request_password_reset(
    email: str,
    *,
    base_url: str,
    client_ip: str = "unknown",
) -> tuple[str, DeliveryMode]:
    """Create a single-use hashed reset token (30 min) and email the reset link.

    Never reveals whether an email exists to prevent account enumeration.
    """
    init_auth_db()
    normalized_email = email.strip().lower()
    ip_addr = (client_ip or "unknown").strip()
    now = _utc_now()
    now_iso = now.isoformat()
    window_start = (now - timedelta(minutes=PASSWORD_RESET_WINDOW_MINUTES)).isoformat()

    demo = get_demo_info()
    if demo.enabled and demo.email and normalized_email == demo.email:
        raise DemoAccountProtectedError(
            "The shared examiner demo account password cannot be changed."
        )

    with connect() as conn:
        conn.execute(
            "DELETE FROM clarification_rate_limits WHERE created_at < ?",
            (window_start,),
        )
        ip_cnt = int(
            conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM clarification_rate_limits
                WHERE bucket_type = 'pwreset_ip' AND bucket_key = ? AND created_at >= ?
                """,
                (ip_addr, window_start),
            ).fetchone()["cnt"]
        )
        if ip_cnt >= MAX_PASSWORD_RESET_PER_IP:
            conn.commit()
            raise RateLimitExceededError(
                "Too many password reset requests from this network. Please wait 15 minutes and try again."
            )

        email_cnt = int(
            conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM clarification_rate_limits
                WHERE bucket_type = 'pwreset_email' AND bucket_key = ? AND created_at >= ?
                """,
                (normalized_email, window_start),
            ).fetchone()["cnt"]
        )
        if email_cnt >= MAX_PASSWORD_RESET_PER_EMAIL:
            conn.commit()
            raise RateLimitExceededError(
                "Too many password reset requests for this email. Please wait 15 minutes and try again."
            )

        conn.execute(
            "INSERT INTO clarification_rate_limits (bucket_type, bucket_key, created_at) VALUES (?, ?, ?)",
            ("pwreset_ip", ip_addr, now_iso),
        )
        conn.execute(
            "INSERT INTO clarification_rate_limits (bucket_type, bucket_key, created_at) VALUES (?, ?, ?)",
            ("pwreset_email", normalized_email, now_iso),
        )

        user_row = conn.execute(
            "SELECT id, email FROM users WHERE email = ?",
            (normalized_email,),
        ).fetchone()

        raw_token: Optional[str] = None
        if user_row is not None:
            user_id = str(user_row["id"])
            # Invalidate any previously issued unused tokens for this user
            conn.execute(
                "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
                (now_iso, user_id),
            )
            raw_token = secrets.token_urlsafe(32)
            token_hash = _hash_reset_token(raw_token)
            expires_iso = (now + timedelta(minutes=PASSWORD_RESET_EXPIRY_MINUTES)).isoformat()
            conn.execute(
                """
                INSERT INTO password_reset_tokens (id, user_id, token_hash, expires_at, used_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), user_id, token_hash, expires_iso, None, now_iso),
            )

        conn.commit()

    generic_msg = (
        "If an account exists for that email, a password reset link has been sent. "
        "Please check your inbox and spam folder."
    )
    if raw_token is None:
        # Determine configured delivery mode without sending any email
        mode: DeliveryMode = (
            "resend"
            if os.getenv("RESEND_API_KEY", "").strip()
            else ("smtp" if os.getenv("SMTP_HOST", "").strip() else "console")
        )
        return generic_msg, mode

    clean_base = base_url.rstrip("/")
    reset_url = f"{clean_base}/reset-password/{raw_token}" if clean_base else f"/reset-password/{raw_token}"
    delivery_mode = send_password_reset_email(
        normalized_email,
        reset_url,
        expires_minutes=PASSWORD_RESET_EXPIRY_MINUTES,
    )
    return generic_msg, delivery_mode


def validate_password_reset_token(raw_token: str) -> str:
    """Verify a password reset token is valid, unused, and unexpired; return masked email."""
    init_auth_db()
    cleaned = (raw_token or "").strip()
    if not cleaned or len(cleaned) > 256:
        raise InvalidResetTokenError(
            "This password reset link is invalid or has expired. Please request a new one."
        )

    token_hash = _hash_reset_token(cleaned)
    with connect() as conn:
        row = conn.execute(
            """
            SELECT t.expires_at, t.used_at, u.email
            FROM password_reset_tokens t
            JOIN users u ON u.id = t.user_id
            WHERE t.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()

    if row is None or row["used_at"]:
        raise InvalidResetTokenError(
            "This password reset link is invalid or has expired. Please request a new one."
        )
    expires_dt = _parse_iso_dt(row["expires_at"])
    if expires_dt is None or expires_dt <= _utc_now():
        raise InvalidResetTokenError(
            "This password reset link is invalid or has expired. Please request a new one."
        )
    return _mask_email(str(row["email"]))


def complete_password_reset(raw_token: str, new_password: str) -> None:
    """Replace user's old password with new_password (bcrypt) and consume the reset token."""
    init_auth_db()
    cleaned = (raw_token or "").strip()
    if not cleaned or len(cleaned) > 256:
        raise InvalidResetTokenError(
            "This password reset link is invalid or has expired. Please request a new one."
        )

    token_hash = _hash_reset_token(cleaned)
    now = _utc_now()
    now_iso = now.isoformat()
    new_hash = hash_password(new_password)

    with connect() as conn:
        row = conn.execute(
            """
            SELECT t.id, t.user_id, t.expires_at, t.used_at, u.email
            FROM password_reset_tokens t
            JOIN users u ON u.id = t.user_id
            WHERE t.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()

        if row is None or row["used_at"]:
            raise InvalidResetTokenError(
                "This password reset link is invalid or has expired. Please request a new one."
            )
        expires_dt = _parse_iso_dt(row["expires_at"])
        if expires_dt is None or expires_dt <= now:
            raise InvalidResetTokenError(
                "This password reset link is invalid or has expired. Please request a new one."
            )

        user_id = str(row["user_id"])
        user_email = str(row["email"])

        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (new_hash, user_id),
        )
        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now_iso, user_id),
        )
        # Clear any previous failed login attempts so the user can sign in immediately
        conn.execute("DELETE FROM login_attempts WHERE email = ?", (user_email,))
        conn.commit()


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
