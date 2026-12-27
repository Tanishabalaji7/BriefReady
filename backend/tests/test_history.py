"""Backend tests for per-user Analysis History, user_id migration, and cross-user isolation."""

from __future__ import annotations

import re
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.main import app
from app.services.database import connect, get_database_backend, init_db
from app.services.history_store import init_history_db

PORTFOLIO_TEXT = (
    "Please build a 4-page portfolio website (Home, About, Projects, Contact) in React. "
    "I'll send the content and photos by 5 January, and the site must go live by 20 January. "
    "Contact form should email me at the address I give you."
)

_CODE_RE = re.compile(r"One-time login code for [^:]+: (\d{6})")


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_per_user_history.db"
    monkeypatch.setenv("BRIEFREADY_DB_PATH", str(db_file))
    monkeypatch.setenv("SESSION_SECRET", "per-user-history-test-secret-012345")
    monkeypatch.delenv("SMTP_HOST", raising=False)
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


def _login_client(email: str, password: str = "TestPass1234!") -> TestClient:
    c = TestClient(app)
    reg = c.post("/api/auth/register", json={"email": email, "password": password})
    if reg.status_code == 409:
        log = c.post("/api/auth/login", json={"email": email, "password": password})
        assert log.status_code == 200
    else:
        assert reg.status_code == 201
    return c


def _sample_result_json():
    return {
        "original_text": PORTFOLIO_TEXT,
        "confirmed": [
            {
                "id": "C1",
                "requirement": "4-page portfolio website in React",
                "evidence_phrase": "4-page portfolio website (Home, About, Projects, Contact) in React",
                "start": 15,
                "end": 81,
                "approved": False,
            },
            {
                "id": "C2",
                "requirement": "Contact form that emails the client",
                "evidence_phrase": "Contact form should email me",
                "start": 171,
                "end": 199,
                "approved": False,
            },
        ],
        "unclear": [
            {
                "id": "U1",
                "requirement": "Contact form email address pending",
                "evidence_phrase": "at the address I give you",
                "ambiguity_tag": "Pending Dependency",
                "explanation": "Recipient email has not been provided yet.",
                "start": 200,
                "end": 225,
            }
        ],
        "missing": [
            {
                "id": "M1",
                "decision": "Website hosting",
                "why_it_matters": "Affects deployment workflow and costs.",
            },
            {
                "id": "M2",
                "decision": "Project budget",
                "why_it_matters": "Determines scope boundaries.",
            },
        ],
        "questions": [
            {
                "id": "Q1",
                "question": "What is your allocated budget?",
                "related_item_id": "M2",
                "priority": 1,
                "reason": "Without a budget range, scope may overshoot.",
                "category": "Missing Decision",
            },
            {
                "id": "Q2",
                "question": "Which email address should the contact form send to?",
                "related_item_id": "U1",
                "priority": 2,
                "reason": "Contact form cannot be wired without destination email.",
                "category": "Pending Dependency",
            },
            {
                "id": "Q3",
                "question": "Where should the site be hosted?",
                "related_item_id": "M1",
                "priority": 3,
                "reason": "Deployment pipeline depends on chosen host.",
                "category": "Missing Decision",
            },
        ],
        "dropped_count": 0,
        "analysis_mode": "gemini",
        "fallback_reason": None,
    }


def test_history_requires_authentication_for_all_endpoints():
    anon = TestClient(app)
    assert anon.get("/api/history").status_code == 401
    assert anon.post("/api/history", json={"original_text": "hello"}).status_code == 401
    assert anon.get("/api/history/some-id").status_code == 401
    assert anon.put("/api/history/some-id", json={"approvals_json": {}, "status": "in_review"}).status_code == 401
    assert anon.post("/api/history/some-id/duplicate").status_code == 401
    assert anon.get("/api/history/some-id/pdf").status_code == 401
    assert anon.delete("/api/history/some-id").status_code == 401
    assert anon.delete("/api/history").status_code == 401


def test_non_breaking_migration_hides_legacy_null_user_rows(isolated_db):
    # Create a legacy analyses table WITHOUT user_id and insert a pre-existing row
    with connect() as conn:
        conn.execute("DROP TABLE IF EXISTS clarification_answers")
        conn.execute("DROP TABLE IF EXISTS clarification_links")
        conn.execute("DROP TABLE IF EXISTS scope_comparisons")
        conn.execute("DROP TABLE IF EXISTS analysis_versions")
        conn.execute("DROP TABLE IF EXISTS analyses")
        conn.execute("DELETE FROM schema_migrations WHERE version IN (2, 3, 4, 5)")
        conn.execute(
            """
            CREATE TABLE analyses (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                title TEXT NOT NULL,
                original_text TEXT NOT NULL,
                result_json TEXT,
                approvals_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('in_review', 'approved'))
            )
            """
        )
        conn.execute(
            """
            INSERT INTO analyses (id, created_at, updated_at, title, original_text, result_json, approvals_json, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-row-1",
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
                "Legacy Row",
                "Old request",
                None,
                "{}",
                "in_review",
            ),
        )
        conn.commit()

    # Run versioned migration
    init_history_db()

    with connect() as conn:
        row = conn.execute(
            "SELECT id, user_id FROM analyses WHERE id = ?", ("legacy-row-1",)
        ).fetchone()
    assert row is not None
    assert (row["id"], row["user_id"]) == ("legacy-row-1", None)

    # Logged-in user must never see legacy NULL user_id rows
    client_a = _login_client("a@test.com")
    assert client_a.get("/api/history").json() == []
    assert client_a.get("/api/history/legacy-row-1").status_code == 404


def test_per_user_history_isolation_logout_relogin_search_duplicate_pdf_delete_clear():
    # 1. a@test.com saves portfolio analysis and approves 1 item
    client_a = _login_client("a@test.com")
    result_json = _sample_result_json()

    create_resp = client_a.post(
        "/api/history",
        json={
            "original_text": PORTFOLIO_TEXT,
            "result_json": result_json,
            "approvals_json": {
                "confirmed_items": [
                    {**c, "approved": False, "source_type": "original"}
                    for c in result_json["confirmed"]
                ],
                "unclear_items": result_json["unclear"],
                "missing_items": result_json["missing"],
                "questions": result_json["questions"],
                "project_title": "React Portfolio Brief",
                "summary_notes": "",
                "deliverables": [],
            },
            "status": "in_review",
        },
    )
    assert create_resp.status_code == 201
    record_id = create_resp.json()["id"]

    updated_confirmed = [
        {**result_json["confirmed"][0], "approved": True, "source_type": "original"},
        {**result_json["confirmed"][1], "approved": False, "source_type": "original"},
    ]
    assert (
        client_a.put(
            f"/api/history/{record_id}",
            json={
                "approvals_json": {
                    "confirmed_items": updated_confirmed,
                    "unclear_items": result_json["unclear"],
                    "missing_items": result_json["missing"],
                    "questions": result_json["questions"],
                    "project_title": "React Portfolio Brief",
                    "summary_notes": "",
                    "deliverables": [],
                },
                "status": "in_review",
            },
        ).status_code
        == 200
    )

    # Log out a@test.com, log back in -> history and approval still present
    assert client_a.post("/api/auth/logout").status_code == 200
    assert client_a.get("/api/history").status_code == 401

    client_a2 = _login_client("a@test.com")
    list_a = client_a2.get("/api/history").json()
    assert len(list_a) == 1
    assert list_a[0]["id"] == record_id
    assert list_a[0]["approved_count"] == 1
    reloaded = client_a2.get(f"/api/history/{record_id}").json()
    assert reloaded["approvals_json"]["confirmed_items"][0]["approved"] is True

    # 2. b@test.com sees NONE of a's items and gets 404 on a's record id across all endpoints
    client_b = _login_client("b@test.com")
    assert client_b.get("/api/history").json() == []
    assert client_b.get(f"/api/history/{record_id}").status_code == 404
    assert (
        client_b.put(
            f"/api/history/{record_id}",
            json={"approvals_json": {}, "status": "in_review"},
        ).status_code
        == 404
    )
    assert client_b.post(f"/api/history/{record_id}/duplicate").status_code == 404
    assert client_b.get(f"/api/history/{record_id}/pdf").status_code == 404
    assert client_b.delete(f"/api/history/{record_id}").status_code == 404

    # Clearing b's history must not affect a's records
    assert client_b.delete("/api/history").status_code == 200
    assert len(client_a2.get("/api/history").json()) == 1

    # 3. Search "React" and "xyz"
    assert len(client_a2.get("/api/history", params={"q": "React"}).json()) == 1
    assert client_a2.get("/api/history", params={"q": "xyz"}).json() == []

    # 4. Duplicate creates a copy with original_text only, title "Copy of ...", no results/approvals
    dup = client_a2.post(f"/api/history/{record_id}/duplicate").json()
    dup_id = dup["id"]
    assert dup["title"].startswith("Copy of ")
    dup_full = client_a2.get(f"/api/history/{dup_id}").json()
    assert dup_full["original_text"] == PORTFOLIO_TEXT
    assert dup_full["result_json"] is None
    assert dup_full["approvals_json"] == {}

    # 5. Export PDF from history matches main Export PDF (approved confirmed, rest To be confirmed)
    hist_pdf = client_a2.get(f"/api/history/{record_id}/pdf")
    assert hist_pdf.status_code == 200
    assert hist_pdf.headers["content-type"] == "application/pdf"
    hist_text = "\n".join(
        p.extract_text() or "" for p in PdfReader(BytesIO(hist_pdf.content)).pages
    )

    main_pdf = client_a2.post(
        "/api/export-pdf",
        json={
            "project_title": "React Portfolio Brief",
            "original_request": PORTFOLIO_TEXT,
            "analysis_mode": "gemini",
            "approved_requirements": [
                {
                    "id": "C1",
                    "requirement": "4-page portfolio website in React",
                    "evidence_phrase": "4-page portfolio website (Home, About, Projects, Contact) in React",
                    "source_type": "original",
                }
            ],
            "deliverables": [],
            "unresolved_items": result_json["unclear"],
            "missing_decisions": result_json["missing"],
            "questions": result_json["questions"],
        },
    )
    assert main_pdf.status_code == 200
    main_text = "\n".join(
        p.extract_text() or "" for p in PdfReader(BytesIO(main_pdf.content)).pages
    )
    assert "4-page portfolio website in React" in hist_text
    assert "Contact form that emails the client" not in hist_text
    assert "To be confirmed" in hist_text
    # Core content sections match between history PDF and main Export PDF
    assert "4-page portfolio website in React" in main_text
    assert "Website hosting" in hist_text and "Website hosting" in main_text

    # 6. Delete one item -> stays deleted; Clear all -> empties list
    assert client_a2.delete(f"/api/history/{dup_id}").status_code == 200
    assert len(client_a2.get("/api/history").json()) == 1
    assert client_a2.get(f"/api/history/{dup_id}").status_code == 404

    assert client_a2.delete("/api/history").status_code == 200
    assert client_a2.get("/api/history").json() == []
