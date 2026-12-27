"""Backend tests for Client Clarification Links and Pending Approval queue (SQLite + PostgreSQL)."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.main import app
from app.services.database import connect, get_database_backend, init_db

PORTFOLIO_TEXT = (
    "Please build a 4-page portfolio website (Home, About, Projects, Contact) in React. "
    "I'll send the content and photos by 5 January, and the site must go live by 20 January. "
    "Contact form should email me at the address I give you."
)


@pytest.fixture(autouse=True)
def isolated_clarification_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_clarification.db"
    monkeypatch.setenv("BRIEFREADY_DB_PATH", str(db_file))
    monkeypatch.setenv("SESSION_SECRET", "clarification-test-secret-0123456789")
    monkeypatch.delenv("DEMO_EMAIL", raising=False)
    monkeypatch.delenv("DEMO_PASSWORD", raising=False)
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


def _register_and_login(email: str, password: str = "StrongPass2026!") -> TestClient:
    c = TestClient(app)
    resp = c.post("/api/auth/register", json={"email": email, "password": password})
    assert resp.status_code == 201
    return c


def _create_saved_analysis(client: TestClient) -> str:
    result_json = {
        "original_text": PORTFOLIO_TEXT,
        "confirmed": [
            {
                "id": "C1",
                "requirement": "4-page portfolio website in React",
                "evidence_phrase": "4-page portfolio website (Home, About, Projects, Contact) in React",
                "start": 15,
                "end": 81,
                "approved": False,
            }
        ],
        "unclear": [
            {
                "id": "U1",
                "requirement": "Contact form destination email pending",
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
                "why_it_matters": "Determines deployment setup and recurring fees.",
            }
        ],
        "questions": [
            {
                "id": "Q1",
                "question": "Which email address should contact-form messages go to?",
                "related_item_id": "U1",
                "related_item_ids": ["U1"],
                "priority": 1,
                "reason": "Contact form cannot be wired without destination email.",
                "category": "Pending Dependency",
            },
            {
                "id": "Q2",
                "question": "Do you already have a hosting provider, or should we recommend one?",
                "related_item_id": "M1",
                "related_item_ids": ["M1"],
                "priority": 2,
                "reason": "Deployment pipeline depends on chosen host.",
                "category": "Missing Decision",
            },
        ],
        "dropped_count": 0,
        "analysis_mode": "gemini",
        "fallback_reason": None,
    }
    resp = client.post(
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
    assert resp.status_code == 201
    return resp.json()["id"]


def _extract_token(url: str) -> str:
    assert "/c/" in url
    return url.rsplit("/c/", 1)[1]


def test_clarification_end_to_end_public_submit_approve_reject_and_pdf():
    # 1. Owner creates a clarification link
    owner = _register_and_login("owner@test.com")
    analysis_id = _create_saved_analysis(owner)

    link_resp = owner.post(
        f"/api/history/{analysis_id}/clarification-link",
        json={"expires_in_days": 3},
    )
    assert link_resp.status_code == 201
    link_data = link_resp.json()
    raw_token = _extract_token(link_data["url"])
    assert len(raw_token) >= 32

    # Verify DB stores ONLY SHA-256 token_hash (never raw token)
    expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    with connect() as conn:
        row = conn.execute(
            "SELECT token_hash FROM clarification_links WHERE id = ?", (link_data["id"],)
        ).fetchone()
    assert row is not None
    assert row["token_hash"] == expected_hash
    assert row["token_hash"] != raw_token

    # Owner GET status never exposes raw token
    status_resp = owner.get(f"/api/history/{analysis_id}/clarification-link")
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert status_body["has_link"] is True
    assert status_body["status"] == "active"
    assert raw_token not in status_resp.text

    # 2. Anonymous client opens public endpoint without logging in
    anon = TestClient(app)
    pub_get = anon.get(f"/api/public/clarify/{raw_token}")
    assert pub_get.status_code == 200
    pub_body = pub_get.json()

    # 3. Strict key check: NO original_text, NO confirmed/unclear/missing, NO user data,
    # and default title is "Project clarification questions" (NEVER derived from original request!)
    assert set(pub_body.keys()) == {"project_title", "intro_message", "questions", "already_submitted"}
    assert pub_body["project_title"] == "Project clarification questions"
    assert pub_body["intro_message"] is None
    assert pub_body["already_submitted"] is False
    assert pub_get.headers.get("referrer-policy") == "no-referrer"
    assert pub_get.headers.get("cache-control") == "no-store"
    assert "noindex" in pub_get.headers.get("x-robots-tag", "").lower()
    assert len(pub_body["questions"]) == 2
    for q in pub_body["questions"]:
        assert set(q.keys()) == {"id", "text"}
    assert PORTFOLIO_TEXT not in pub_get.text
    assert "React Portfolio Brief" not in pub_get.text
    assert "owner@test.com" not in pub_get.text

    # Client submits answers to both questions
    submit = anon.post(
        f"/api/public/clarify/{raw_token}/answers",
        json={
            "respondent_name": "Priya",
            "answers": [
                {"question_id": "Q1", "answer_text": "hello@priyadance.in"},
                {"question_id": "Q2", "answer_text": "We already use Vercel."},
            ],
        },
    )
    assert submit.status_code == 201
    assert submit.json()["submitted_count"] == 2
    assert submit.json()["message"] == "Thank you, your answers were sent"

    # Re-opening shows already_submitted=True; resubmitting adds new pending entries (replaces nothing)
    pub_get2 = anon.get(f"/api/public/clarify/{raw_token}")
    assert pub_get2.status_code == 200
    assert pub_get2.json()["already_submitted"] is True

    # Owner sees 2 pending replies
    replies_resp = owner.get(f"/api/history/{analysis_id}/answers")
    assert replies_resp.status_code == 200
    replies = replies_resp.json()
    assert len(replies) == 2
    assert all(r["status"] == "pending" for r in replies)

    q1_reply = next(r for r in replies if r["question_id"] == "Q1")
    q2_reply = next(r for r in replies if r["question_id"] == "Q2")

    # 4. Approve Q1 reply -> U1 promoted to Confirmed with client_answer stored separately; brief & PDF show it
    approve_resp = owner.post(
        f"/api/history/{analysis_id}/answers/{q1_reply['id']}/approve"
    )
    assert approve_resp.status_code == 200
    approved_body = approve_resp.json()
    assert approved_body["answer"]["status"] == "approved"
    confirmed_items = approved_body["analysis"]["approvals_json"]["confirmed_items"]
    promoted = [c for c in confirmed_items if c.get("approved") is True]
    assert len(promoted) == 1
    assert promoted[0]["client_answer"] == "hello@priyadance.in"
    assert promoted[0]["source_type"] == "clarification_unclear"
    assert promoted[0]["evidence_phrase"] == "at the address I give you"

    # Export PDF from history contains the approved clarification
    pdf_resp = owner.get(f"/api/history/{analysis_id}/pdf")
    assert pdf_resp.status_code == 200
    pdf_text = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf_resp.content)).pages)
    assert "hello@priyadance.in" in pdf_text

    # 5. Reject Q2 reply -> M1 stays unchanged in Missing, NOT promoted to Confirmed
    reject_resp = owner.post(
        f"/api/history/{analysis_id}/answers/{q2_reply['id']}/reject"
    )
    assert reject_resp.status_code == 200
    assert reject_resp.json()["answer"]["status"] == "rejected"
    reloaded = owner.get(f"/api/history/{analysis_id}").json()
    assert any(m["id"] == "M1" for m in reloaded["approvals_json"]["missing_items"])
    assert not any(
        "Vercel" in c.get("requirement", "")
        for c in reloaded["approvals_json"]["confirmed_items"]
    )


def test_expired_revoked_and_unknown_tokens_return_identical_non_enumerable_response():
    owner = _register_and_login("tokens@test.com")
    analysis_id = _create_saved_analysis(owner)
    anon = TestClient(app)

    # 1. Unknown token
    unknown_get = anon.get("/api/public/clarify/nonexistent-token-abc123")
    unknown_post = anon.post(
        "/api/public/clarify/nonexistent-token-abc123/answers",
        json={"answers": [{"question_id": "Q1", "answer_text": "Test"}]},
    )

    # 2. Revoked token
    link1 = owner.post(
        f"/api/history/{analysis_id}/clarification-link", json={"expires_in_days": 1}
    ).json()
    tok1 = _extract_token(link1["url"])
    assert owner.delete(f"/api/history/{analysis_id}/clarification-link").status_code == 200
    revoked_get = anon.get(f"/api/public/clarify/{tok1}")
    revoked_post = anon.post(
        f"/api/public/clarify/{tok1}/answers",
        json={"answers": [{"question_id": "Q1", "answer_text": "After revoke"}]},
    )

    # 3. Expired token
    link2 = owner.post(
        f"/api/history/{analysis_id}/clarification-link", json={"expires_in_days": 1}
    ).json()
    tok2 = _extract_token(link2["url"])
    past_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with connect() as conn:
        conn.execute(
            "UPDATE clarification_links SET expires_at = ? WHERE id = ?",
            (past_iso, link2["id"]),
        )
    expired_get = anon.get(f"/api/public/clarify/{tok2}")
    expired_post = anon.post(
        f"/api/public/clarify/{tok2}/answers",
        json={"answers": [{"question_id": "Q1", "answer_text": "After expiry"}]},
    )

    # All 3 must share the exact same 410 status, identical body, and security headers (zero enumeration)
    for resp in (unknown_get, revoked_get, expired_get, unknown_post, revoked_post, expired_post):
        assert resp.status_code == 410
        assert resp.json() == unknown_get.json()
        assert resp.headers.get("referrer-policy") == "no-referrer"
        assert resp.headers.get("cache-control") == "no-store"


def test_rate_limit_blocks_rapid_repeated_submissions_and_validation_enforced():
    owner = _register_and_login("ratelimit@test.com")
    analysis_id = _create_saved_analysis(owner)
    link = owner.post(
        f"/api/history/{analysis_id}/clarification-link", json={"expires_in_days": 7}
    ).json()
    tok = _extract_token(link["url"])

    anon = TestClient(app)

    # Answer > 2000 chars rejected with 422
    too_long = anon.post(
        f"/api/public/clarify/{tok}/answers",
        json={"answers": [{"question_id": "Q1", "answer_text": "x" * 2001}]},
    )
    assert too_long.status_code == 422

    # 5 submissions succeed (each adds new pending entries without replacing previous ones)
    for idx in range(5):
        r = anon.post(
            f"/api/public/clarify/{tok}/answers",
            json={"answers": [{"question_id": "Q1", "answer_text": f"Reply {idx}"}]},
        )
        assert r.status_code == 201

    # Verify all 5 are stored as separate pending entries
    assert len(owner.get(f"/api/history/{analysis_id}/answers").json()) == 5

    # 6th rapid submission blocked with 429
    sixth = anon.post(
        f"/api/public/clarify/{tok}/answers",
        json={"answers": [{"question_id": "Q1", "answer_text": "Spam"}]},
    )
    assert sixth.status_code == 429


def test_cross_user_privacy_and_regeneration_revokes_previous_link():
    user_a = _register_and_login("usera@test.com")
    user_b = _register_and_login("userb@test.com")
    analysis_a = _create_saved_analysis(user_a)

    # User A creates link 1 and anonymous client submits 1 answer
    link1 = user_a.post(
        f"/api/history/{analysis_a}/clarification-link", json={"expires_in_days": 7}
    ).json()
    tok1 = _extract_token(link1["url"])

    anon = TestClient(app)
    assert (
        anon.post(
            f"/api/public/clarify/{tok1}/answers",
            json={"answers": [{"question_id": "Q1", "answer_text": "team@agency.com"}]},
        ).status_code
        == 201
    )
    answer_id = user_a.get(f"/api/history/{analysis_a}/answers").json()[0]["id"]

    # User B gets 404 on ALL owner link & answer endpoints for User A's analysis
    assert user_b.get(f"/api/history/{analysis_a}/clarification-link").status_code == 404
    assert (
        user_b.post(
            f"/api/history/{analysis_a}/clarification-link", json={"expires_in_days": 3}
        ).status_code
        == 404
    )
    assert user_b.delete(f"/api/history/{analysis_a}/clarification-link").status_code == 404
    assert user_b.get(f"/api/history/{analysis_a}/answers").status_code == 404
    assert (
        user_b.post(f"/api/history/{analysis_a}/answers/{answer_id}/approve").status_code == 404
    )
    assert (
        user_b.post(f"/api/history/{analysis_a}/answers/{answer_id}/reject").status_code == 404
    )

    # Unauthenticated requests to owner endpoints return 401
    assert anon.get(f"/api/history/{analysis_a}/clarification-link").status_code == 401
    assert anon.get(f"/api/history/{analysis_a}/answers").status_code == 401

    # Regenerating a link revokes the previous token immediately
    link2 = user_a.post(
        f"/api/history/{analysis_a}/clarification-link", json={"expires_in_days": 1}
    ).json()
    tok2 = _extract_token(link2["url"])
    assert tok2 != tok1

    assert anon.get(f"/api/public/clarify/{tok1}").status_code == 410
    assert anon.get(f"/api/public/clarify/{tok2}").status_code == 200

    # Public SPA route /c/{token} serves HTML with noindex, no-referrer, and no-store
    spa_resp = anon.get(f"/c/{tok2}")
    assert spa_resp.status_code == 200
    assert "noindex" in spa_resp.headers.get("x-robots-tag", "").lower()
    assert spa_resp.headers.get("referrer-policy") == "no-referrer"
    assert spa_resp.headers.get("cache-control") == "no-store"
    assert '<meta name="robots" content="noindex" />' in spa_resp.text
    assert '<meta name="referrer" content="no-referrer" />' in spa_resp.text


def test_public_base_url_custom_title_intro_x_forwarded_for_and_per_question_markers(monkeypatch):
    owner = _register_and_login("hardening@test.com")
    analysis_id = _create_saved_analysis(owner)

    # 1. PUBLIC_BASE_URL is used to build the clarification link URL
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://briefready.example.com/")
    too_long_title = owner.post(
        f"/api/history/{analysis_id}/clarification-link",
        json={"expires_in_days": 7, "client_title": "T" * 201},
    )
    assert too_long_title.status_code == 422

    too_long_intro = owner.post(
        f"/api/history/{analysis_id}/clarification-link",
        json={"expires_in_days": 7, "intro_message": "I" * 501},
    )
    assert too_long_intro.status_code == 422

    link_resp = owner.post(
        f"/api/history/{analysis_id}/clarification-link",
        json={
            "expires_in_days": 7,
            "client_title": "Quick Website Questions",
            "intro_message": "Hi Priya, could you confirm these two details before we start?",
        },
    )
    assert link_resp.status_code == 201
    link_url = link_resp.json()["url"]
    assert link_url.startswith("https://briefready.example.com/c/")
    tok = _extract_token(link_url)

    # Non-local host without PUBLIC_BASE_URL must fail cleanly (no Host header spoofing)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    prod_client = TestClient(app, base_url="https://app.briefready.example")
    no_base_resp = prod_client.post(
        f"/api/history/{analysis_id}/clarification-link",
        cookies={"briefready_session": owner.cookies.get("briefready_session")},
        json={"expires_in_days": 7},
    )
    assert no_base_resp.status_code == 500

    # 2. Public endpoint returns custom client_title & intro_message (never original request title)
    anon = TestClient(app)
    pub = anon.get(f"/api/public/clarify/{tok}")
    assert pub.status_code == 200
    assert pub.json()["project_title"] == "Quick Website Questions"
    assert pub.json()["intro_message"] == "Hi Priya, could you confirm these two details before we start?"
    assert pub.headers.get("referrer-policy") == "no-referrer"
    assert pub.headers.get("cache-control") == "no-store"

    # 3. Before answering, both Q1 and Q2 show answered=False in owner status
    status_before = owner.get(f"/api/history/{analysis_id}/clarification-link").json()
    qs_before = {q["id"]: q for q in status_before["question_statuses"]}
    assert qs_before["Q1"]["answered"] is False
    assert qs_before["Q2"]["answered"] is False

    # 4. Submit answer to Q1 only via X-Forwarded-For header -> Q1 becomes answered=True, Q2 stays False
    sub = anon.post(
        f"/api/public/clarify/{tok}/answers",
        headers={"X-Forwarded-For": "203.0.113.10, 10.0.0.1"},
        json={"answers": [{"question_id": "Q1", "answer_text": "hello@priya.in"}]},
    )
    assert sub.status_code == 201
    assert sub.headers.get("referrer-policy") == "no-referrer"
    assert sub.headers.get("cache-control") == "no-store"

    status_after = owner.get(f"/api/history/{analysis_id}/clarification-link").json()
    qs_after = {q["id"]: q for q in status_after["question_statuses"]}
    assert qs_after["Q1"]["answered"] is True
    assert qs_after["Q1"]["pending_count"] == 1
    assert qs_after["Q2"]["answered"] is False

    # 5. X-Forwarded-For per-IP rate limiting isolates distinct client IPs cleanly
    # Exhaust per-token limit (4 more submissions from 203.0.113.10 -> total 5)
    for i in range(4):
        assert (
            anon.post(
                f"/api/public/clarify/{tok}/answers",
                headers={"X-Forwarded-For": "203.0.113.10"},
                json={"answers": [{"question_id": "Q1", "answer_text": f"follow-up {i}"}]},
            ).status_code
            == 201
        )
    # Create a second link on another analysis to test per-IP (10/10m) using X-Forwarded-For
    analysis_2 = _create_saved_analysis(owner)
    tok_b = _extract_token(
        owner.post(f"/api/history/{analysis_2}/clarification-link", json={"expires_in_days": 7}).json()["url"]
    )
    for i in range(5):
        assert (
            anon.post(
                f"/api/public/clarify/{tok_b}/answers",
                headers={"X-Forwarded-For": "203.0.113.10"},
                json={"answers": [{"question_id": "Q1", "answer_text": f"second-link {i}"}]},
            ).status_code
            == 201
        )
    # IP 203.0.113.10 now has 10 submissions -> 11th blocked with 429 even on a fresh 3rd link
    analysis_3 = _create_saved_analysis(owner)
    tok_c = _extract_token(
        owner.post(f"/api/history/{analysis_3}/clarification-link", json={"expires_in_days": 7}).json()["url"]
    )
    blocked_ip = anon.post(
        f"/api/public/clarify/{tok_c}/answers",
        headers={"X-Forwarded-For": "203.0.113.10"},
        json={"answers": [{"question_id": "Q1", "answer_text": "blocked"}]},
    )
    assert blocked_ip.status_code == 429
    assert blocked_ip.headers.get("referrer-policy") == "no-referrer"
    assert blocked_ip.headers.get("cache-control") == "no-store"

    # A different real client IP in X-Forwarded-For succeeds on tok_c
    other_ip = anon.post(
        f"/api/public/clarify/{tok_c}/answers",
        headers={"X-Forwarded-For": "198.51.100.77"},
        json={"answers": [{"question_id": "Q1", "answer_text": "allowed from other IP"}]},
    )
    assert other_ip.status_code == 201


def test_approving_contradiction_answer_resolves_all_conflicting_budget_items_and_updates_brief_and_pdf():
    owner = _register_and_login("conflict@test.com")
    conflict_text = (
        "Priya: We need a dance academy website. Our budget is ₹60,000.\n"
        "Arjun: Please keep it under ₹40,000."
    )
    result_json = {
        "original_text": conflict_text,
        "confirmed": [
            {
                "id": "C1",
                "requirement": "Build a dance academy website",
                "evidence_phrase": "dance academy website",
                "start": 17,
                "end": 38,
                "approved": False,
            }
        ],
        "unclear": [
            {
                "id": "U1",
                "requirement": "Conflicting project budget (₹60,000)",
                "evidence_phrase": "budget is ₹60,000",
                "ambiguity_tag": "Contradiction",
                "explanation": "Conflicts with under ₹40,000.",
                "start": 44,
                "end": 61,
            },
            {
                "id": "U2",
                "requirement": "Conflicting project budget (under ₹40,000)",
                "evidence_phrase": "keep it under ₹40,000",
                "ambiguity_tag": "Contradiction",
                "explanation": "Conflicts with ₹60,000.",
                "start": 77,
                "end": 98,
            },
        ],
        "missing": [],
        "questions": [
            {
                "id": "Q1",
                "question": "Should the project budget be ₹60,000 or under ₹40,000?",
                "related_item_id": "U1",
                "related_item_ids": ["U1", "U2"],
                "priority": 1,
                "reason": "Conflicting budgets prevent accurate scoping.",
                "category": "Contradiction",
            }
        ],
        "dropped_count": 0,
        "analysis_mode": "gemini",
        "fallback_reason": None,
    }

    hist_resp = owner.post(
        "/api/history",
        json={
            "original_text": conflict_text,
            "result_json": result_json,
            "approvals_json": {
                "confirmed_items": [{**result_json["confirmed"][0], "approved": False, "source_type": "original"}],
                "unclear_items": result_json["unclear"],
                "missing_items": [],
                "questions": result_json["questions"],
                "project_title": "Dance Academy Brief",
                "summary_notes": "",
                "deliverables": [],
            },
            "status": "in_review",
        },
    )
    assert hist_resp.status_code == 201
    analysis_id = hist_resp.json()["id"]

    # Create link and submit client answer resolving the budget conflict
    link = owner.post(
        f"/api/history/{analysis_id}/clarification-link",
        json={"expires_in_days": 3},
    ).json()
    tok = _extract_token(link["url"])

    anon = TestClient(app)
    assert (
        anon.post(
            f"/api/public/clarify/{tok}/answers",
            json={
                "respondent_name": "Arjun",
                "answers": [{"question_id": "Q1", "answer_text": "Agreed budget is ₹45,000 final."}],
            },
        ).status_code
        == 201
    )

    answer_id = owner.get(f"/api/history/{analysis_id}/answers").json()[0]["id"]
    approved = owner.post(f"/api/history/{analysis_id}/answers/{answer_id}/approve")
    assert approved.status_code == 200

    # BOTH conflicting budget items (U1 and U2) must be resolved (unclear_items == [], questions == [])
    approvals_after = approved.json()["analysis"]["approvals_json"]
    assert approvals_after["unclear_items"] == []
    assert approvals_after["questions"] == []
    promoted = [c for c in approvals_after["confirmed_items"] if c.get("approved") is True]
    assert len(promoted) == 1
    assert promoted[0]["client_answer"] == "Agreed budget is ₹45,000 final."
    assert "₹60,000" in promoted[0]["requirement"] and "₹40,000" in promoted[0]["requirement"]

    # Summary counts reflect 0 unclear and 1 approved
    summary = next(item for item in owner.get("/api/history").json() if item["id"] == analysis_id)
    assert summary["unclear_count"] == 0
    assert summary["approved_count"] == 1

    # Exported brief PDF includes the resolved ₹45,000 budget under Approved Requirements
    pdf_resp = owner.get(f"/api/history/{analysis_id}/pdf")
    assert pdf_resp.status_code == 200
    pdf_text = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf_resp.content)).pages)
    assert "45,000" in pdf_text

