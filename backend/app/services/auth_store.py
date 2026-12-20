"""SQLite persistence, OTP hashing/rate-limiting, SMTP/console delivery, and signed cookies."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import smtplib
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Optional

from app.schemas.auth import UserResponse
from app.services.history_store import get_db_path

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "briefready_session"
SESSION_DURATION_SECONDS = 7 * 24 * 60 * 60  # 7 days
OTP_EXPIRY_MINUTES = 10
OTP_RATE_LIMIT_WINDOW_MINUTES = 10
OTP_MAX_REQUESTS_PER_WINDOW = 3
OTP_MAX_VERIFY_ATTEMPTS = 5

_EPHEMERAL_FALLBACK_SECRET = secrets.token_urlsafe(32)
_WARNED_MISSING_SECRET = False


def get_session_secret() -> str:
    """Read SESSION_SECRET from environment variables."""
    global _WARNED_MISSING_SECRET
    secret = os.getenv("SESSION_SECRET", "").strip()
    if secret:
        return secret
    if not _WARNED_MISSING_SECRET:
        logger.warning(
            "SESSION_SECRET is not set; using an ephemeral process secret. "
            "Set SESSION_SECRET in backend/.env for persistent sessions."
        )
        _WARNED_MISSING_SECRET = True
    return _EPHEMERAL_FALLBACK_SECRET


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _connect() -> sqlite3.Connection:
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def init_auth_db() -> None:
    """Create users and login_codes tables if they do not exist."""
    with _connect() as conn:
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
            CREATE TABLE IF NOT EXISTS login_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                used INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_login_codes_email_created ON login_codes (email, created_at)"
        )
        conn.commit()


def hash_login_code(email: str, code: str) -> str:
    """Compute keyed HMAC-SHA256 hash of a 6-digit login code (never store plaintext)."""
    secret_bytes = get_session_secret().encode("utf-8")
    msg = f"otp:{email.strip().lower()}:{code.strip()}".encode("utf-8")
    return hmac.new(secret_bytes, msg, hashlib.sha256).hexdigest()


def generate_six_digit_code() -> str:
    """Generate a cryptographically secure random 6-digit code using secrets."""
    return f"{secrets.randbelow(1_000_000):06d}"


class RateLimitExceededError(Exception):
    """Raised when an email exceeds 3 OTP requests within 10 minutes."""


class CodeVerificationError(Exception):
    """Raised when a login code is missing, wrong, expired, used, or locked out."""


def deliver_login_code(email: str, code: str) -> None:
    """Send the 6-digit code via SMTP when configured, else print to server console."""
    smtp_host = os.getenv("SMTP_HOST", "").strip()
    if not smtp_host:
        print(
            f"[BriefReady Auth] One-time login code for {email}: {code} "
            f"(valid for {OTP_EXPIRY_MINUTES} minutes)",
            flush=True,
        )
        return

    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_password = os.getenv("SMTP_PASSWORD", "").strip()
    smtp_from = os.getenv("SMTP_FROM", smtp_user or "noreply@briefready.local").strip()

    msg = EmailMessage()
    msg["Subject"] = "Your BriefReady login code"
    msg["From"] = smtp_from
    msg["To"] = email
    msg.set_content(
        f"Your BriefReady one-time login code is: {code}\n\n"
        f"This code expires in {OTP_EXPIRY_MINUTES} minutes. "
        "If you did not request it, you can ignore this email."
    )

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=10) as server:
            if smtp_user and smtp_password:
                server.login(smtp_user, smtp_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            if smtp_user and smtp_password:
                server.login(smtp_user, smtp_password)
            server.send_message(msg)


def request_login_code(email: str) -> None:
    """Enforce rate limit, store hashed 6-digit OTP (10m expiry), and deliver it."""
    init_auth_db()
    normalized_email = email.strip().lower()
    now = _utc_now()
    window_start = (now - timedelta(minutes=OTP_RATE_LIMIT_WINDOW_MINUTES)).isoformat()

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM login_codes
            WHERE email = ? AND created_at >= ?
            """,
            (normalized_email, window_start),
        ).fetchone()
        recent_count = int(row["cnt"]) if row else 0
        if recent_count >= OTP_MAX_REQUESTS_PER_WINDOW:
            raise RateLimitExceededError(
                "Too many login code requests. Please wait up to 10 minutes before requesting another code."
            )

        code = generate_six_digit_code()
        code_hash = hash_login_code(normalized_email, code)
        expires_at = (now + timedelta(minutes=OTP_EXPIRY_MINUTES)).isoformat()

        conn.execute(
            """
            INSERT INTO login_codes (email, code_hash, created_at, expires_at, attempts, used)
            VALUES (?, ?, ?, ?, 0, 0)
            """,
            (normalized_email, code_hash, now.isoformat(), expires_at),
        )
        conn.commit()

    deliver_login_code(normalized_email, code)


def verify_login_code(email: str, code: str) -> UserResponse:
    """Verify hash, expiry, used flag, and attempt cap (max 5, then invalidate)."""
    init_auth_db()
    normalized_email = email.strip().lower()
    now = _utc_now()

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT id, email, code_hash, expires_at, attempts, used
            FROM login_codes
            WHERE email = ? AND used = 0
            ORDER BY id DESC
            LIMIT 1
            """,
            (normalized_email,),
        ).fetchone()

        if row is None:
            raise CodeVerificationError("Invalid or expired login code.")

        code_id = row["id"]
        expires_at = datetime.fromisoformat(row["expires_at"])
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        if now > expires_at:
            conn.execute("UPDATE login_codes SET used = 1 WHERE id = ?", (code_id,))
            conn.commit()
            raise CodeVerificationError("Login code has expired. Please request a new code.")

        attempts = int(row["attempts"])
        if attempts >= OTP_MAX_VERIFY_ATTEMPTS:
            conn.execute("UPDATE login_codes SET used = 1 WHERE id = ?", (code_id,))
            conn.commit()
            raise CodeVerificationError(
                "Too many failed attempts. This code has been invalidated; please request a new code."
            )

        expected_hash = hash_login_code(normalized_email, code)
        if not hmac.compare_digest(expected_hash, row["code_hash"]):
            new_attempts = attempts + 1
            invalidate = 1 if new_attempts >= OTP_MAX_VERIFY_ATTEMPTS else 0
            conn.execute(
                "UPDATE login_codes SET attempts = ?, used = ? WHERE id = ?",
                (new_attempts, invalidate, code_id),
            )
            conn.commit()
            if invalidate:
                raise CodeVerificationError(
                    "Too many failed attempts. This code has been invalidated; please request a new code."
                )
            raise CodeVerificationError("Invalid login code.")

        # Valid code -> mark used and create user if new
        conn.execute("UPDATE login_codes SET used = 1 WHERE id = ?", (code_id,))

        user_row = conn.execute(
            "SELECT id, email, created_at FROM users WHERE email = ?",
            (normalized_email,),
        ).fetchone()

        if user_row is None:
            user_id = str(uuid.uuid4())
            created_at = now.isoformat()
            conn.execute(
                "INSERT INTO users (id, email, created_at) VALUES (?, ?, ?)",
                (user_id, normalized_email, created_at),
            )
            conn.commit()
            return UserResponse(id=user_id, email=normalized_email, created_at=created_at)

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
