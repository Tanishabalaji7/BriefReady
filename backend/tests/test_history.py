"""Backend tests for Analysis History SQLite storage, search, duplicate, PDF export, and deletion."""

from __future__ import annotations

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.main import app

client = TestClient(app)

PORTFOLIO_TEXT = (
    "Please build a 4-page portfolio website (Home, About, Projects, Contact) in React. "
    "I'll send the content and photos by 5 January, and the site must go live by 20 January. "
    "Contact form should email me at the address I give you."
)


@pytest.fixture(autouse=True)
def isolated_history_db(tmp_path, monkeypatch):
    """Run every history test against a clean temporary SQLite DB file."""
    db_file = tmp_path / "test_briefready.db"
    monkeypatch.setenv("BRIEFREADY_DB_PATH", str(db_file))
    yield db_file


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


def test_history_save_approve_reload_search_duplicate_pdf_delete_and_clear_all():
    # 1. Save portfolio analysis
    result_json = _sample_result_json()
    create_resp = client.post(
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
    created = create_resp.json()
    record_id = created["id"]
    assert created["title"] == PORTFOLIO_TEXT[:60]

    # Approve one Confirmed item (C1) via PUT /api/history/{id}
    updated_confirmed = [
        {**result_json["confirmed"][0], "approved": True, "source_type": "original"},
        {**result_json["confirmed"][1], "approved": False, "source_type": "original"},
    ]
    put_resp = client.put(
        f"/api/history/{record_id}",
        json={
            "approvals_json": {
                "confirmed_items": updated_confirmed,
                "unclear_items": result_json["unclear"],
                "missing_items": result_json["missing"],
                "questions": result_json["questions"],
                "project_title": "React Portfolio Brief",
                "summary_notes": "Phase 1",
                "deliverables": [],
            },
            "status": "in_review",
        },
    )
    assert put_resp.status_code == 200

    # Reload via GET /api/history/{id} and verify approval persisted
    reloaded = client.get(f"/api/history/{record_id}").json()
    assert reloaded["id"] == record_id
    assert reloaded["original_text"] == PORTFOLIO_TEXT
    assert reloaded["approvals_json"]["confirmed_items"][0]["approved"] is True
    assert reloaded["approvals_json"]["confirmed_items"][1]["approved"] is False

    # 2. Search "React", "hosting", and "xyz"
    res_react = client.get("/api/history", params={"q": "React"}).json()
    assert len(res_react) == 1
    assert res_react[0]["id"] == record_id
    assert res_react[0]["approved_count"] == 1
    assert res_react[0]["confirmed_count"] == 2
    assert res_react[0]["unclear_count"] == 1
    assert res_react[0]["missing_count"] == 2

    res_hosting = client.get("/api/history", params={"q": "hosting"}).json()
    assert len(res_hosting) == 1
    assert res_hosting[0]["id"] == record_id

    res_xyz = client.get("/api/history", params={"q": "xyz"}).json()
    assert res_xyz == []

    # 3. Duplicate: same original_text, title prefixed "Copy of ", NO results and NO approvals
    dup_resp = client.post(f"/api/history/{record_id}/duplicate")
    assert dup_resp.status_code == 201
    dup = dup_resp.json()
    dup_id = dup["id"]
    assert dup_id != record_id
    assert dup["title"].startswith("Copy of ")
    assert dup["original_text"] == PORTFOLIO_TEXT

    dup_full = client.get(f"/api/history/{dup_id}").json()
    assert dup_full["result_json"] is None
    assert dup_full["approvals_json"] == {}
    assert dup_full["status"] == "in_review"

    # List returns newest first (duplicate first, original second)
    listed = client.get("/api/history").json()
    assert [item["id"] for item in listed] == [dup_id, record_id]
    assert listed[0]["has_results"] is False
    assert listed[1]["has_results"] is True

    # 4. Export PDF directly from history record: shows approved item C1, NOT unapproved C2, rest "To be confirmed"
    pdf_resp = client.get(f"/api/history/{record_id}/pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert pdf_resp.content.startswith(b"%PDF")

    pdf_text = "\n".join(
        page.extract_text() or "" for page in PdfReader(BytesIO(pdf_resp.content)).pages
    )
    assert "4-page portfolio website in React" in pdf_text
    assert "Contact form that emails the client" not in pdf_text
    assert "To be confirmed" in pdf_text
    assert "Website hosting" in pdf_text

    # 5. Delete one item, then Clear all -> list is empty
    del_resp = client.delete(f"/api/history/{dup_id}")
    assert del_resp.status_code == 200
    assert len(client.get("/api/history").json()) == 1

    clear_resp = client.delete("/api/history")
    assert clear_resp.status_code == 200
    assert client.get("/api/history").json() == []


def test_history_404_for_unknown_id():
    assert client.get("/api/history/nonexistent-id").status_code == 404
    assert client.put("/api/history/nonexistent-id", json={"approvals_json": {}, "status": "in_review"}).status_code == 404
    assert client.post("/api/history/nonexistent-id/duplicate").status_code == 404
    assert client.get("/api/history/nonexistent-id/pdf").status_code == 404
    assert client.delete("/api/history/nonexistent-id").status_code == 404
