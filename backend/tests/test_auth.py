"""Backend tests for email + password authentication, bcrypt hashing, rate limits, and demo account."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.auth_store import SESSION_COOKIE_NAME, get_session_secret, init_demo_account


@pytest.fixture(autouse=True)
def isolated_auth_env(tmp_path, monkeypatch):
    db_file = tmp_path / "test_password_auth.db"
    monkeypatch.setenv("BRIEFREADY_DB_PATH", str(db_file))
    monkeypatch.setenv("SESSION_SECRET", "unit-test-session-secret-0123456789")
    monkeypatch.delenv("DEMO_EMAIL", raising=False)
    monkeypatch.delenv("DEMO_PASSWORD", raising=False)
    yield db_file


def test_session_secret_has_no_fallback(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        get_session_secret()


def test_register_stores_bcrypt_hash_sets_cookie_and_rejects_duplicate_email(isolated_auth_env):
    client = TestClient(app)

    # Unauthenticated /me -> 401
    assert client.get("/api/auth/me").status_code == 401

    # Register mixed-case email
    reg = client.post(
        "/api/auth/register",
        json={"email": "Alice@Test.com", "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201
    user = reg.json()
    assert user["email"] == "alice@test.com"
    assert user["id"]

    # Check cookie attributes
    set_cookie = reg.headers.get("set-cookie", "")
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie or "SameSite=Lax" in set_cookie
    assert "Max-Age=604800" in set_cookie
    assert "Secure" not in set_cookie  # localhost/testserver

    # Check database holds a bcrypt hash, NOT the plain password
    with sqlite3.connect(str(isolated_auth_env)) as conn:
        row = conn.execute(
            "SELECT email, password_hash FROM users WHERE email = 'alice@test.com'"
        ).fetchone()
    assert row is not None
    assert row[1] != "StrongPassword123!"
    assert "StrongPassword123!" not in row[1]
    assert row[1].startswith("$2b$") or row[1].startswith("$2a$")

    # /me works while logged in, logout clears cookie -> /me returns 401
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401

    # Duplicate email registration returns clear 409 message
    dup = client.post(
        "/api/auth/register",
        json={"email": "alice@test.com", "password": "AnotherPassword99!"},
    )
    assert dup.status_code == 409
    assert dup.json()["detail"] == "An account with this email already exists. Log in instead."


def test_password_length_and_72_byte_limits_rejected():
    client = TestClient(app)

    # Shorter than 8 characters -> 422
    short = client.post(
        "/api/auth/register",
        json={"email": "short@test.com", "password": "short7!"},
    )
    assert short.status_code == 422
    assert "8 characters" in short.json()["detail"]

    # Longer than 72 ASCII bytes -> 422
    too_long_ascii = client.post(
        "/api/auth/register",
        json={"email": "long@test.com", "password": "a" * 73},
    )
    assert too_long_ascii.status_code == 422
    assert "72 bytes" in too_long_ascii.json()["detail"]

    # Multi-byte UTF-8 characters exceeding 72 bytes (20 * 4-byte emojis = 80 bytes) -> 422
    too_long_utf8 = client.post(
        "/api/auth/register",
        json={"email": "emoji@test.com", "password": "🔐" * 20},
    )
    assert too_long_utf8.status_code == 422
    assert "72 bytes" in too_long_utf8.json()["detail"]

    # Exactly 72 bytes succeeds
    exact_72 = client.post(
        "/api/auth/register",
        json={"email": "exact72@test.com", "password": "b" * 72},
    )
    assert exact_72.status_code == 201


def test_wrong_password_generic_message_and_five_wrong_attempts_return_429():
    client = TestClient(app)
    assert (
        client.post(
            "/api/auth/register",
            json={"email": "lock@test.com", "password": "CorrectPassword123"},
        ).status_code
        == 201
    )
    client.post("/api/auth/logout")

    # Nonexistent email gives the exact same generic message
    unknown = client.post(
        "/api/auth/login",
        json={"email": "nobody@test.com", "password": "WrongPassword123"},
    )
    assert unknown.status_code == 401
    assert unknown.json()["detail"] == "Wrong email or password."

    # Attempts 1..4 for existing user give exact same generic 401 message
    for _ in range(4):
        resp = client.post(
            "/api/auth/login",
            json={"email": "lock@test.com", "password": "WrongPassword123"},
        )
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Wrong email or password."

    # 5th failed attempt triggers 429 with retry message
    fifth = client.post(
        "/api/auth/login",
        json={"email": "lock@test.com", "password": "WrongPassword123"},
    )
    assert fifth.status_code == 429
    assert "10 minutes" in fifth.json()["detail"]

    # Even the correct password is rate-limited until the window expires
    sixth = client.post(
        "/api/auth/login",
        json={"email": "lock@test.com", "password": "CorrectPassword123"},
    )
    assert sixth.status_code == 429


def test_examiner_demo_account_seeding_and_24h_pruning(isolated_auth_env, monkeypatch):
    monkeypatch.setenv("DEMO_EMAIL", "examiner@briefready.demo")
    monkeypatch.setenv("DEMO_PASSWORD", "DemoPass2026!")

    init_demo_account()

    client = TestClient(app)
    info = client.get("/api/auth/demo-info").json()
    assert info == {
        "enabled": True,
        "email": "examiner@briefready.demo",
        "password": "DemoPass2026!",
    }

    # Log in as demo examiner -> 3 seeded sample analyses exist
    login_resp = client.post(
        "/api/auth/login",
        json={"email": "examiner@briefready.demo", "password": "DemoPass2026!"},
    )
    assert login_resp.status_code == 200
    demo_uid = login_resp.json()["id"]

    items = client.get("/api/history").json()
    assert len(items) == 3

    # Insert an item older than 24h in demo account, re-run startup init -> pruned!
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    with sqlite3.connect(str(isolated_auth_env)) as conn:
        conn.execute(
            """
            INSERT INTO analyses (id, user_id, created_at, updated_at, title, original_text, result_json, approvals_json, status)
            VALUES ('stale-demo-1', ?, ?, ?, 'Old Demo Item', 'Old text', NULL, '{}', 'in_review')
            """,
            (demo_uid, old_ts, old_ts),
        )
        conn.commit()

    init_demo_account()
    items_after = client.get("/api/history").json()
    assert len(items_after) == 3
    assert all(item["id"] != "stale-demo-1" for item in items_after)
