"""Backend tests for email one-time-code authentication (/api/auth/*)."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.auth_store import SESSION_COOKIE_NAME

_CODE_RE = re.compile(r"One-time login code for [^:]+: (\d{6})")


@pytest.fixture(autouse=True)
def isolated_auth_env(tmp_path, monkeypatch):
    db_file = tmp_path / "test_auth.db"
    monkeypatch.setenv("BRIEFREADY_DB_PATH", str(db_file))
    monkeypatch.setenv("SESSION_SECRET", "unit-test-session-secret-0123456789")
    monkeypatch.delenv("SMTP_HOST", raising=False)
    yield db_file


def _extract_console_code(captured_out: str) -> str:
    matches = _CODE_RE.findall(captured_out)
    assert matches, f"Expected 6-digit OTP printed to console, got: {captured_out!r}"
    return matches[-1]


def test_full_otp_login_me_logout_flow_and_no_plaintext_storage(isolated_auth_env, capsys):
    client = TestClient(app)

    # Unauthenticated /me returns 401
    assert client.get("/api/auth/me").status_code == 401

    # Invalid email rejected with 422
    assert client.post("/api/auth/request-code", json={"email": "not-an-email"}).status_code == 422

    # Request code for mixed-case email
    req_resp = client.post("/api/auth/request-code", json={"email": "Alice@Example.com"})
    assert req_resp.status_code == 200
    first_message = req_resp.json()["message"]

    code = _extract_console_code(capsys.readouterr().out)
    assert len(code) == 6 and code.isdigit()

    # Verify DB stores ONLY code_hash (never plaintext code)
    with sqlite3.connect(str(isolated_auth_env)) as conn:
        row = conn.execute("SELECT email, code_hash, used, attempts FROM login_codes").fetchone()
    assert row is not None
    assert row[0] == "alice@example.com"
    assert row[1] != code
    assert code not in row[1]
    assert row[2] == 0 and row[3] == 0

    # Verify code -> creates user & sets signed HttpOnly SameSite=Lax cookie
    verify_resp = client.post(
        "/api/auth/verify",
        json={"email": "ALICE@example.com", "code": code},
    )
    assert verify_resp.status_code == 200
    user = verify_resp.json()
    assert user["email"] == "alice@example.com"
    assert user["id"]
    assert user["created_at"]

    set_cookie = verify_resp.headers.get("set-cookie", "")
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie or "SameSite=Lax" in set_cookie
    assert "Max-Age=604800" in set_cookie
    assert "Secure" not in set_cookie  # localhost/testserver -> not Secure

    # Reusing the same code fails (used=1)
    reuse_resp = client.post(
        "/api/auth/verify",
        json={"email": "alice@example.com", "code": code},
    )
    assert reuse_resp.status_code == 401

    # Requesting code again for an existing user returns identical neutral message
    req_existing = client.post("/api/auth/request-code", json={"email": "alice@example.com"})
    assert req_existing.status_code == 200
    assert req_existing.json()["message"] == first_message

    # /me succeeds with cookie
    me_resp = client.get("/api/auth/me")
    assert me_resp.status_code == 200
    assert me_resp.json()["id"] == user["id"]
    assert me_resp.json()["email"] == "alice@example.com"

    # Logout clears cookie -> /me returns 401
    logout_resp = client.post("/api/auth/logout")
    assert logout_resp.status_code == 200
    assert logout_resp.json()["logged_out"] is True
    assert client.get("/api/auth/me").status_code == 401


def test_wrong_code_and_five_failed_attempts_invalidate_code(capsys):
    client = TestClient(app)
    assert client.post("/api/auth/request-code", json={"email": "bob@example.com"}).status_code == 200
    real_code = _extract_console_code(capsys.readouterr().out)
    wrong_code = "000000" if real_code != "000000" else "999999"

    # 5 failed attempts
    for attempt in range(1, 6):
        resp = client.post(
            "/api/auth/verify",
            json={"email": "bob@example.com", "code": wrong_code},
        )
        assert resp.status_code == 401

    # After 5 failed attempts, even the REAL code must fail because it was invalidated
    after_lockout = client.post(
        "/api/auth/verify",
        json={"email": "bob@example.com", "code": real_code},
    )
    assert after_lockout.status_code == 401


def test_expired_code_rejected(isolated_auth_env, capsys):
    client = TestClient(app)
    assert client.post("/api/auth/request-code", json={"email": "carol@example.com"}).status_code == 200
    code = _extract_console_code(capsys.readouterr().out)

    # Backdate expires_at by 15 minutes
    expired_ts = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
    with sqlite3.connect(str(isolated_auth_env)) as conn:
        conn.execute("UPDATE login_codes SET expires_at = ? WHERE email = ?", (expired_ts, "carol@example.com"))
        conn.commit()

    resp = client.post("/api/auth/verify", json={"email": "carol@example.com", "code": code})
    assert resp.status_code == 401
    assert "expired" in resp.json()["detail"].lower()


def test_rate_limit_max_three_requests_per_ten_minutes():
    client = TestClient(app)
    for _ in range(3):
        assert client.post("/api/auth/request-code", json={"email": "rate@example.com"}).status_code == 200

    fourth = client.post("/api/auth/request-code", json={"email": "rate@example.com"})
    assert fourth.status_code == 429
