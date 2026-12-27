"""Transactional email sender for BriefReady password reset links.

Supports three delivery modes (checked in order):
  1. Resend HTTPS API (when RESEND_API_KEY is configured — works reliably on Render/cloud)
  2. SMTP with STARTTLS / SSL (when SMTP_HOST is configured — works with Gmail App Passwords)
  3. Server console log fallback (when neither is configured, e.g. local dev or tests)

Never logs API keys or SMTP passwords.
"""

from __future__ import annotations

from email.message import EmailMessage
import json
import logging
import os
import smtplib
import ssl
from typing import Literal
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

DeliveryMode = Literal["resend", "smtp", "console"]


class EmailDeliveryError(Exception):
    """Raised when an explicitly configured email provider fails to send."""


def _build_reset_email_bodies(reset_url: str, expires_minutes: int) -> tuple[str, str]:
    plain = (
        "Reset your BriefReady password\n\n"
        "We received a request to change the password for your BriefReady account.\n"
        f"Open this link to choose a new password (valid for {expires_minutes} minutes, single use):\n\n"
        f"{reset_url}\n\n"
        "If you did not request this change, you can safely ignore this email — your old password will remain unchanged.\n"
    )
    html = (
        "<!doctype html><html><body style='font-family:Inter,Arial,sans-serif;color:#2c131d;background:#fff8e7;padding:24px;'>"
        "<div style='max-width:520px;margin:0 auto;background:#fffdf9;border:1px solid #4a1428;border-radius:10px;padding:24px;'>"
        "<h2 style='margin:0 0 12px;color:#4a1428;'>Reset your BriefReady password</h2>"
        "<p style='line-height:1.55;margin:0 0 16px;'>We received a request to change the password for your BriefReady account. "
        f"Click the button below to set a new password. This link expires in <strong>{expires_minutes} minutes</strong> and can only be used once.</p>"
        f"<p style='margin:0 0 18px;'><a href='{reset_url}' style='display:inline-block;background:#4a1428;color:#fff8e7;text-decoration:none;padding:10px 18px;border-radius:6px;font-weight:700;'>Change password</a></p>"
        f"<p style='font-size:12px;color:#6b4c57;word-break:break-all;margin:0 0 12px;'>Or paste this link into your browser:<br>{reset_url}</p>"
        "<p style='font-size:12px;color:#6b4c57;margin:0;'>If you didn't request a password reset, you can safely ignore this email.</p>"
        "</div></body></html>"
    )
    return plain, html


def _send_via_resend(to_email: str, subject: str, plain: str, html: str, api_key: str) -> None:
    mail_from = (
        os.getenv("MAIL_FROM", "").strip()
        or os.getenv("SMTP_FROM", "").strip()
        or "BriefReady <onboarding@resend.dev>"
    )
    payload = json.dumps(
        {
            "from": mail_from,
            "to": [to_email],
            "subject": subject,
            "text": plain,
            "html": html,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "BriefReady/2.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            if resp.status < 200 or resp.status >= 300:
                raise EmailDeliveryError(f"Resend returned HTTP {resp.status}.")
    except urllib.error.HTTPError as exc:
        logger.warning("Resend email delivery failed (HTTP %d).", exc.code)
        raise EmailDeliveryError("Unable to send reset email via email provider.") from exc
    except Exception as exc:
        logger.warning("Resend email delivery failed: %s", type(exc).__name__)
        raise EmailDeliveryError("Unable to send reset email via email provider.") from exc


def _send_via_smtp(to_email: str, subject: str, plain: str, html: str, smtp_host: str) -> None:
    smtp_port = int(os.getenv("SMTP_PORT", "587").strip() or "587")
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_password = os.getenv("SMTP_PASSWORD", "").strip()
    smtp_from = (
        os.getenv("SMTP_FROM", "").strip()
        or os.getenv("MAIL_FROM", "").strip()
        or smtp_user
        or "no-reply@briefready.app"
    )
    use_tls = os.getenv("SMTP_USE_TLS", "true").strip().lower() not in ("false", "0", "no")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_from
    msg["To"] = to_email
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")

    context = ssl.create_default_context()
    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=12, context=context) as server:
                if smtp_user and smtp_password:
                    server.login(smtp_user, smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=12) as server:
                server.ehlo()
                if use_tls:
                    server.starttls(context=context)
                    server.ehlo()
                if smtp_user and smtp_password:
                    server.login(smtp_user, smtp_password)
                server.send_message(msg)
    except Exception as exc:
        logger.warning("SMTP email delivery failed: %s", type(exc).__name__)
        raise EmailDeliveryError("Unable to send reset email via SMTP server.") from exc


def send_password_reset_email(
    to_email: str,
    reset_url: str,
    *,
    expires_minutes: int = 30,
) -> DeliveryMode:
    """Send a password reset link email via Resend, SMTP, or server-console fallback."""
    subject = "Reset your BriefReady password"
    plain, html = _build_reset_email_bodies(reset_url, expires_minutes)

    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    if resend_key:
        _send_via_resend(to_email, subject, plain, html, resend_key)
        logger.info("Password reset email sent via Resend to %s", to_email)
        return "resend"

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    if smtp_host:
        _send_via_smtp(to_email, subject, plain, html, smtp_host)
        logger.info("Password reset email sent via SMTP to %s", to_email)
        return "smtp"

    # Console fallback for local development / tests when no email provider env vars are set
    logger.warning(
        "Email provider (SMTP_HOST / RESEND_API_KEY) is not configured. "
        "Password reset link for %s: %s",
        to_email,
        reset_url,
    )
    print(f"[BriefReady Password Reset] Link for {to_email}: {reset_url}", flush=True)
    return "console"

