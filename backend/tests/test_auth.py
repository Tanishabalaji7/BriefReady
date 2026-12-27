"""Backend tests for email + password authentication, bcrypt hashing, rate limits, and demo account."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app, create_app
from app.schemas.analysis import AnalyzeResponse, ConfirmedItem
from app.services.auth_store import (
    DEMO_SAMPLE_REQUESTS,
    SESSION_COOKIE_NAME,
    get_session_secret,
    init_demo_account,
)
from app.services.database import (
    connect,
    get_applied_migration_versions,
    get_database_backend,
    init_db,
    normalize_postgres_url,
)


@pytest.fixture(autouse=True)
def isolated_auth_env(tmp_path, monkeypatch):
    db_file = tmp_path / "test_password_auth.db"
    monkeypatch.setenv("BRIEFREADY_DB_PATH", str(db_file))
    monkeypatch.setenv("SESSION_SECRET", "unit-test-session-secret-0123456789")
    monkeypatch.delenv("DEMO_EMAIL", raising=False)
    monkeypatch.delenv("DEMO_PASSWORD", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    init_db()
    if get_database_backend() == "postgres":
        with connect() as conn:
            conn.execute("DELETE FROM clarification_answers")
            conn.execute("DELETE FROM clarification_links")
            conn.execute("DELETE FROM clarification_rate_limits")
            conn.execute("DELETE FROM scope_comparisons")
            conn.execute("DELETE FROM analysis_versions")
            conn.execute("DELETE FROM password_reset_tokens")
            conn.execute("DELETE FROM analyses")
            conn.execute("DELETE FROM login_attempts")
            conn.execute("DELETE FROM users")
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
    with connect() as conn:
        row = conn.execute(
            "SELECT email, password_hash FROM users WHERE email = ?",
            ("alice@test.com",),
        ).fetchone()
    assert row is not None
    assert row["password_hash"] != "StrongPassword123!"
    assert "StrongPassword123!" not in row["password_hash"]
    assert row["password_hash"].startswith("$2b$") or row["password_hash"].startswith("$2a$")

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
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO analyses (id, user_id, created_at, updated_at, title, original_text, result_json, approvals_json, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("stale-demo-1", demo_uid, old_ts, old_ts, "Old Demo Item", "Old text", None, "{}", "in_review"),
        )
        conn.commit()

    init_demo_account()
    items_after = client.get("/api/history").json()
    assert len(items_after) == 3
    assert all(item["id"] != "stale-demo-1" for item in items_after)


def test_demo_seed_removes_old_fallback_mode_analyses_and_reseeds_fresh(monkeypatch):
    monkeypatch.setenv("DEMO_EMAIL", "examiner@briefready.demo")
    monkeypatch.setenv("DEMO_PASSWORD", "DemoPass2026!")

    # First seed without API key -> creates fallback-mode analyses
    init_demo_account()
    client = TestClient(app)
    login_resp = client.post(
        "/api/auth/login",
        json={"email": "examiner@briefready.demo", "password": "DemoPass2026!"},
    )
    assert login_resp.status_code == 200
    demo_uid = login_resp.json()["id"]

    # Insert an extra old fallback-mode seed row
    now_iso = datetime.now(timezone.utc).isoformat()
    old_fallback_json = json.dumps(
        {
            "original_text": "Old fallback seed",
            "confirmed": [],
            "unclear": [],
            "missing": [],
            "questions": [],
            "dropped_count": 0,
            "analysis_mode": "fallback",
            "fallback_reason": "Pre-seeded examiner demo analysis.",
        }
    )
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO analyses (id, user_id, created_at, updated_at, title, original_text, result_json, approvals_json, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "old-fallback-seed-1",
                demo_uid,
                now_iso,
                now_iso,
                "Old Fallback Seed",
                "Old fallback seed",
                old_fallback_json,
                "{}",
                "in_review",
            ),
        )

    # Now re-run startup seed with mocked Gemini pipeline returning analysis_mode="gemini"
    def _fake_gemini_pipeline(text: str, _settings):
        return AnalyzeResponse(
            original_text=text,
            confirmed=[
                ConfirmedItem(
                    id="C1",
                    requirement="Confirmed requirement",
                    evidence_phrase=text[:12],
                    start=0,
                    end=12,
                    approved=False,
                )
            ],
            unclear=[],
            missing=[],
            questions=[],
            dropped_count=0,
            analysis_mode="gemini",
            fallback_reason=None,
        )

    with patch("app.services.auth_store.run_analysis_pipeline", side_effect=_fake_gemini_pipeline) as mock_pipe:
        init_demo_account()
        assert mock_pipe.call_count == len(DEMO_SAMPLE_REQUESTS)

    items = client.get("/api/history").json()
    assert len(items) == 3
    assert all(item["id"] != "old-fallback-seed-1" for item in items)
    for item in items:
        rec = client.get(f"/api/history/{item['id']}").json()
        assert rec["result_json"]["analysis_mode"] == "gemini"

    # Re-running startup seed again keeps the 3 fresh gemini rows without re-calling pipeline
    with patch("app.services.auth_store.run_analysis_pipeline", side_effect=_fake_gemini_pipeline) as mock_pipe2:
        init_demo_account()
        assert mock_pipe2.call_count == 0


def test_healthz_returns_200_without_touching_database():
    client = TestClient(app)
    with patch("app.services.database.connect", side_effect=AssertionError("DB must not be touched")):
        resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_postgres_url_normalization_migrations_and_startup_log_never_exposes_url(caplog):
    assert (
        normalize_postgres_url("postgres://user:secret@host.example:5432/briefready")
        == "postgresql://user:secret@host.example:5432/briefready"
    )
    assert (
        normalize_postgres_url("postgresql+psycopg://user:secret@host/db")
        == "postgresql://user:secret@host/db"
    )
    with pytest.raises(ValueError):
        normalize_postgres_url("mysql://user:secret@host/db")

    # Versioned migrations recorded in schema_migrations
    versions = get_applied_migration_versions()
    assert versions == [1, 2, 3, 4, 5, 6]

    # Startup logs "Database: sqlite" or "Database: postgres" and never logs DATABASE_URL
    expected_backend = get_database_backend()
    with caplog.at_level(logging.INFO, logger="app.main"):
        create_app()
    assert any(f"Database: {expected_backend}" in rec.getMessage() for rec in caplog.records)
    for rec in caplog.records:
        msg = rec.getMessage()
        assert "postgres://" not in msg
        assert "postgresql://" not in msg


def test_password_reset_email_link_end_to_end_single_use_and_rate_limit(monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    client = TestClient(app)

    # Register user with initial password
    reg = client.post(
        "/api/auth/register",
        json={"email": "resetuser@test.com", "password": "OldPassword123!"},
    )
    assert reg.status_code == 201
    client.post("/api/auth/logout")

    # Wrong password fails with 401
    bad = client.post(
        "/api/auth/login",
        json={"email": "resetuser@test.com", "password": "WrongPassword99!"},
    )
    assert bad.status_code == 401

    # Request password reset link and capture the emitted link
    sent_links: list[tuple[str, str]] = []

    def _capture_email(to_email: str, reset_url: str, *, expires_minutes: int = 30):
        sent_links.append((to_email, reset_url))
        return "smtp"

    with patch("app.services.auth_store.send_password_reset_email", side_effect=_capture_email):
        fp = client.post(
            "/api/auth/forgot-password",
            json={"email": "resetuser@test.com"},
        )
    assert fp.status_code == 200
    assert fp.json()["delivery_mode"] == "smtp"
    assert len(sent_links) == 1
    to_email, reset_url = sent_links[0]
    assert to_email == "resetuser@test.com"
    assert "/reset-password/" in reset_url
    raw_token = reset_url.rsplit("/reset-password/", 1)[1]

    # DB stores ONLY the hash of the token, never the raw token
    with connect() as conn:
        tok_row = conn.execute(
            "SELECT token_hash, used_at FROM password_reset_tokens"
        ).fetchone()
    assert tok_row is not None
    assert tok_row["token_hash"] != raw_token
    assert tok_row["used_at"] is None

    # Unknown email returns the SAME generic 200 response (no user enumeration)
    with patch("app.services.auth_store.send_password_reset_email") as mock_send:
        unknown_fp = client.post(
            "/api/auth/forgot-password",
            json={"email": "nobody@test.com"},
        )
    assert unknown_fp.status_code == 200
    assert unknown_fp.json()["message"] == fp.json()["message"]
    assert mock_send.call_count == 0

    # Validate token via GET /api/auth/reset-password/{token}
    check = client.get(f"/api/auth/reset-password/{raw_token}")
    assert check.status_code == 200
    assert check.json()["valid"] is True
    assert check.json()["masked_email"] == "r***r@test.com"
    assert check.headers.get("referrer-policy") == "no-referrer"
    assert check.headers.get("cache-control") == "no-store"

    # Change password using the emailed link token
    reset_resp = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "new_password": "NewStrongPassword456!"},
    )
    assert reset_resp.status_code == 200

    # Reusing the same token fails with 410 Gone (single-use)
    assert client.get(f"/api/auth/reset-password/{raw_token}").status_code == 410
    assert (
        client.post(
            "/api/auth/reset-password",
            json={"token": raw_token, "new_password": "AnotherPassword789!"},
        ).status_code
        == 410
    )

    # Old password no longer works; new password logs in cleanly
    assert (
        client.post(
            "/api/auth/login",
            json={"email": "resetuser@test.com", "password": "OldPassword123!"},
        ).status_code
        == 401
    )
    ok_login = client.post(
        "/api/auth/login",
        json={"email": "resetuser@test.com", "password": "NewStrongPassword456!"},
    )
    assert ok_login.status_code == 200
    assert ok_login.json()["email"] == "resetuser@test.com"

    # Rate limit blocks >3 reset requests for the same email within 15 minutes
    with patch("app.services.auth_store.send_password_reset_email", return_value="console"):
        assert client.post("/api/auth/forgot-password", json={"email": "resetuser@test.com"}).status_code == 200
        assert client.post("/api/auth/forgot-password", json={"email": "resetuser@test.com"}).status_code == 200
        assert client.post("/api/auth/forgot-password", json={"email": "resetuser@test.com"}).status_code == 429


def test_reviewer_demo_seed_clarification_link_restore_concurrent_logins_and_rate_limit(monkeypatch):
    monkeypatch.setenv("DEMO_EMAIL", "demo@briefready.app")
    monkeypatch.setenv("DEMO_PASSWORD", "BriefReady2026!")

    init_demo_account()

    # Demo email is NOT locked out after 5 wrong attempts (higher cap for shared demo account)
    probe = TestClient(app)
    for _ in range(7):
        r = probe.post(
            "/api/auth/login",
            json={"email": "demo@briefready.app", "password": "WrongPassword99!"},
        )
        assert r.status_code == 401

    # Two concurrent reviewers can both log into the demo account simultaneously
    rev1 = TestClient(app)
    rev2 = TestClient(app)
    l1 = rev1.post("/api/auth/login", json={"email": "demo@briefready.app", "password": "BriefReady2026!"})
    l2 = rev2.post("/api/auth/login", json={"email": "demo@briefready.app", "password": "BriefReady2026!"})
    assert l1.status_code == 200 and l1.json()["is_demo"] is True
    assert l2.status_code == 200 and l2.json()["is_demo"] is True
    assert rev1.get("/api/auth/me").status_code == 200
    assert rev2.get("/api/auth/me").status_code == 200

    # Portfolio analysis has 2 approved items (budget & deadline) + active sample clarification link
    items = rev1.get("/api/history").json()
    assert len(items) == 3
    portfolio = next(i for i in items if "Portfolio" in i["title"])
    assert portfolio["approved_count"] == 2
    rec = rev1.get(f"/api/history/{portfolio['id']}").json()
    sample_path = rec["approvals_json"].get("sample_clarify_path")
    assert sample_path and sample_path.startswith("/c/")
    sample_token = sample_path.split("/c/", 1)[1]

    # Sample client page loads with NO login
    public_view = TestClient(app).get(f"/api/public/clarify/{sample_token}")
    assert public_view.status_code == 200
    assert len(public_view.json()["questions"]) >= 1

    # Non-demo user CANNOT call /api/auth/demo/restore (403)
    regular = TestClient(app)
    reg_u = regular.post("/api/auth/register", json={"email": "normal@test.com", "password": "StrongPassword123!"})
    assert reg_u.status_code == 201 and reg_u.json()["is_demo"] is False
    assert regular.post("/api/auth/demo/restore").status_code == 403

    # Demo user deletes an analysis, then calls Restore demo data -> 3 fresh analyses restored
    assert rev1.delete(f"/api/history/{portfolio['id']}").status_code == 200
    assert len(rev1.get("/api/history").json()) == 2
    restored = rev1.post("/api/auth/demo/restore")
    assert restored.status_code == 200
    assert restored.json()["restored"] is True
    assert len(rev1.get("/api/history").json()) == 3
