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

    return UserResponse(id=user_id, email=normalized_email, created_at=now_iso)


def authenticate_user(email: str, password: str, *, client_ip: str = "unknown") -> UserResponse:
    """Authenticate email + password with per-email (5/10m) and per-IP (20/10m) rate limits."""
    init_auth_db()
    normalized_email = email.strip().lower()
    ip_addr = (client_ip or "unknown").strip()
    now = _utc_now()
    window_start = (now - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)).isoformat()

    with connect() as conn:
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
    with connect() as conn:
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
            "SELECT id, original_text, result_json FROM analyses WHERE user_id = ?",
            (demo_user_id,),
        ).fetchall()

        existing_texts: set[str] = set()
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
                existing_texts.add(str(demo_row["original_text"]))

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

    # Seed the 3 sample analyses (portfolio, yoga studio, bakery contradiction) if missing.
    # The first sample (Portfolio) is seeded with 2 approved items + a ready-to-use
    # sample_change_message so judges can test scope-change detection in one click.
    for idx, (title, text) in enumerate(DEMO_SAMPLE_REQUESTS):
        if text in existing_texts:
            continue
        analyzed = run_analysis_pipeline(text, settings)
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

        # For the first demo analysis, pre-approve two confirmed items (preferring budget & launch date
        # when present) so judges immediately have an approved baseline + v2 version snapshot.
        if idx == 0 and confirmed_items:
            approved_items_copy = [dict(c) for c in confirmed_items]
            # Prioritize approving budget and deadline items first for the sample change demo
            priority_indices: list[int] = []
            for i, c_it in enumerate(approved_items_copy):
                req_low = f"{c_it.get('requirement', '')} {c_it.get('evidence_phrase', '')}".lower()
                if any(tok in req_low for tok in ("₹", "budget", "50,000", "20 january", "live by")):
                    priority_indices.append(i)
            for i in range(len(approved_items_copy)):
                if i not in priority_indices:
                    priority_indices.append(i)

            approved_now = 0
            for i in priority_indices[:2]:
                approved_items_copy[i]["approved"] = True
                approved_now += 1

            if approved_now > 0:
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
                        status="approved",
                    ),
                    user_id=demo_user_id,
                    version_source="approval",
                    version_label=f"Approved {approved_now} baseline requirements",
                )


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
