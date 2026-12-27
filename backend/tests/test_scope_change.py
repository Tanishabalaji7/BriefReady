"""Backend tests for Scope-Change Detection and Immutable Analysis Versions (SQLite + PostgreSQL)."""

from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.main import app
from app.schemas.scope_change import (
    RawScopeChangedItem,
    RawScopeComparisonOutput,
    RawScopeConflictItem,
    RawScopeNewItem,
)
from app.services.auth_store import DEMO_SAMPLE_CHANGE_MESSAGE, init_demo_account
from app.services.database import connect, get_database_backend, init_db
from app.services.scope_change_analyzer import verify_scope_comparison

PORTFOLIO_WITH_BUDGET = (
    "Please build a 4-page portfolio website (Home, About, Projects, Contact) in React. "
    "Our budget is ₹50,000. I'll send the content and photos by 5 January, and the site must "
    "go live by 20 January. Contact form should email me at the address I give you."
)

SAMPLE_CHANGE_MSG = (
    "Hi! Can we also add a blog section with categories? "
    "Let's move the launch date to 30 January so we have extra time to review. "
    "Actually, we need to keep the total budget under ₹35,000."
)


@pytest.fixture(autouse=True)
def isolated_scope_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_scope_change.db"
    monkeypatch.setenv("BRIEFREADY_DB_PATH", str(db_file))
    monkeypatch.setenv("SESSION_SECRET", "scope-change-test-secret-0123456789")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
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


def _register_client(email: str, password: str = "StrongPass2026!") -> TestClient:
    c = TestClient(app)
    resp = c.post("/api/auth/register", json={"email": email, "password": password})
    assert resp.status_code == 201
    return c


def _create_analysis_with_two_approved_items(client: TestClient) -> tuple[str, dict]:
    """Run /api/analyze, save to /api/history (creates v1), then approve 2 items (creates v2)."""
    analyzed = client.post("/api/analyze", json={"text": PORTFOLIO_WITH_BUDGET})
    assert analyzed.status_code == 200
    res_json = analyzed.json()

    confirmed_items = [
        {**item, "approved": False, "source_type": "original"}
        for item in res_json["confirmed"]
    ]
    # Ensure budget & launch date are present in confirmed items for deterministic testing
    has_budget = any("50,000" in c["requirement"] or "50,000" in (c.get("evidence_phrase") or "") for c in confirmed_items)
    if not has_budget:
        idx = PORTFOLIO_WITH_BUDGET.index("₹50,000")
        confirmed_items.append(
            {
                "id": f"C{len(confirmed_items) + 1}",
                "requirement": "Project budget of ₹50,000",
                "evidence_phrase": "₹50,000",
                "start": idx,
                "end": idx + len("₹50,000"),
                "approved": False,
                "source_type": "original",
            }
        )
    has_deadline = any("20 January" in c["requirement"] or "20 January" in (c.get("evidence_phrase") or "") for c in confirmed_items)
    if not has_deadline:
        idx = PORTFOLIO_WITH_BUDGET.index("go live by 20 January")
        confirmed_items.append(
            {
                "id": f"C{len(confirmed_items) + 1}",
                "requirement": "Site must go live by 20 January",
                "evidence_phrase": "go live by 20 January",
                "start": idx,
                "end": idx + len("go live by 20 January"),
                "approved": False,
                "source_type": "original",
            }
        )

    initial_approvals = {
        "confirmed_items": confirmed_items,
        "unclear_items": res_json["unclear"],
        "missing_items": res_json["missing"],
        "questions": res_json["questions"],
        "project_title": "4-Page React Portfolio Website",
        "summary_notes": "",
        "deliverables": [],
    }

    created = client.post(
        "/api/history",
        json={
            "original_text": PORTFOLIO_WITH_BUDGET,
            "title": "4-Page React Portfolio Website",
            "result_json": res_json,
            "approvals_json": initial_approvals,
            "status": "in_review",
        },
    )
    assert created.status_code == 201
    record_id = created.json()["id"]

    # Approve the budget item and the 20 January launch deadline item -> creates v2
    approved_confirmed = []
    approved_count = 0
    for c in confirmed_items:
        copy_c = dict(c)
        text_low = f"{c['requirement']} {c.get('evidence_phrase', '')}".lower()
        if approved_count < 2 and ("50,000" in text_low or "20 january" in text_low):
            copy_c["approved"] = True
            approved_count += 1
        approved_confirmed.append(copy_c)
    assert approved_count == 2

    updated = client.put(
        f"/api/history/{record_id}",
        json={
            "approvals_json": {
                **initial_approvals,
                "confirmed_items": approved_confirmed,
            },
            "status": "approved",
        },
    )
    assert updated.status_code == 200
    return record_id, updated.json()


# --- TEST 1: 1 new + 1 changed + 1 conflict with verbatim evidence ---


def test_compare_adds_feature_changes_deadline_and_contradicts_budget():
    client = _register_client("freelancer1@test.com")
    record_id, _ = _create_analysis_with_two_approved_items(client)

    # Versions v1 (initial) and v2 (approval) were created automatically
    versions = client.get(f"/api/history/{record_id}/versions").json()
    assert [v["version_no"] for v in versions] == [2, 1]
    assert versions[1]["source"] == "initial"
    assert versions[0]["source"] == "approval"

    comp_resp = client.post(
        f"/api/history/{record_id}/compare",
        json={"message_text": SAMPLE_CHANGE_MSG},
    )
    assert comp_resp.status_code == 201
    comp = comp_resp.json()
    assert comp["status"] == "pending"

    res = comp["result"]
    assert len(res["new"]) == 1
    assert len(res["changed"]) == 1
    assert len(res["conflicts"]) == 1
    assert res["summary"] == "1 new, 1 changed, 1 conflict"

    # Every evidence phrase must match verbatim at [start:end] in SAMPLE_CHANGE_MSG
    for group in (res["new"], res["changed"], res["conflicts"]):
        for item in group:
            s, e = item["start"], item["end"]
            assert 0 <= s < e <= len(SAMPLE_CHANGE_MSG)
            assert SAMPLE_CHANGE_MSG[s:e] == item["evidence"]

    assert "blog" in res["new"][0]["evidence"].lower()
    assert "30 january" in res["changed"][0]["evidence"].lower()
    assert "35,000" in res["conflicts"][0]["evidence"]

    # History list shows pending_scope_changes == 1 ("Scope changes" badge)
    hist_list = client.get("/api/history").json()
    match_row = next(r for r in hist_list if r["id"] == record_id)
    assert match_row["pending_scope_changes"] == 1


# --- TEST 2: Unrelated message returns empty groups with clear summary ---


def test_compare_unrelated_message_returns_empty_groups():
    client = _register_client("unrelated@test.com")
    record_id, _ = _create_analysis_with_two_approved_items(client)

    comp_resp = client.post(
        f"/api/history/{record_id}/compare",
        json={"message_text": "Thanks so much! Everything looks great, speak tomorrow."},
    )
    assert comp_resp.status_code == 201
    comp = comp_resp.json()
    res = comp["result"]
    assert res["new"] == []
    assert res["changed"] == []
    assert res["conflicts"] == []
    assert res["summary"] == "No scope changes found."
    assert comp["status"] == "dismissed"


# --- TEST 3: Unverified evidence & invalid item_ids are dropped & counted; mutual exclusion ---


def test_unverified_evidence_dropped_and_mutual_exclusion_enforced():
    approved = [
        {"id": "C1", "requirement": "Project budget of ₹50,000", "evidence_phrase": "₹50,000"},
        {"id": "C2", "requirement": "Go live by 20 January", "evidence_phrase": "20 January"},
    ]
    msg = "Let's add dark mode. Actually, the budget must stay under ₹35,000."
    raw = RawScopeComparisonOutput(
        new=[
            RawScopeNewItem(
                title="Add dark mode",
                evidence="add dark mode",
                explanation="New visual mode requested.",
                suggested_tag="Hidden Scope Multiplier",
            ),
            RawScopeNewItem(
                title="Hallucinated mobile app",
                evidence="build an iOS app for us",  # NOT in msg -> must be dropped
                explanation="Invented feature.",
                suggested_tag="Hidden Scope Multiplier",
            ),
        ],
        changed=[
            RawScopeChangedItem(
                item_id="C1",  # Also in conflicts -> conflicts MUST win
                evidence="budget must stay under ₹35,000",
                explanation="Changed budget.",
                proposed_wording="Budget under ₹35,000",
            ),
            RawScopeChangedItem(
                item_id="C99",  # Nonexistent item_id -> must be dropped
                evidence="add dark mode",
                explanation="Invalid link.",
                proposed_wording="Updated C99",
            ),
        ],
        conflicts=[
            RawScopeConflictItem(
                item_id="C1",
                evidence="budget must stay under ₹35,000",
                explanation="Contradicts approved ₹50,000 budget.",
            ),
            RawScopeConflictItem(
                item_id="C2",
                evidence="launch next Christmas",  # NOT in msg -> must be dropped
                explanation="Hallucinated conflict.",
            ),
        ],
    )

    verified = verify_scope_comparison(
        raw,
        approved_items=approved,
        open_items=[],
        message_text=msg,
        analysis_mode="gemini",
    )
    assert verified.dropped_count == 3  # 1 hallucinated new + 1 invalid C99 + 1 hallucinated conflict
    assert len(verified.new) == 1
    assert verified.new[0].evidence == "add dark mode"
    assert len(verified.conflicts) == 1
    assert verified.conflicts[0].item_id == "C1"
    # C1 cannot appear in both changed and conflicts
    assert all(ch.item_id != "C1" for ch in verified.changed)


# --- TEST 4 & 5: Applying decisions creates versions; approved scope untouched until explicit decision; exact diff ---


def test_apply_decisions_creates_versions_and_diff_shows_exact_changes():
    client = _register_client("apply@test.com")
    record_id, before_record = _create_analysis_with_two_approved_items(client)

    comp = client.post(
        f"/api/history/{record_id}/compare",
        json={"message_text": SAMPLE_CHANGE_MSG},
    ).json()
    comp_id = comp["id"]
    sn_id = comp["result"]["new"][0]["id"]
    sg_id = comp["result"]["changed"][0]["id"]
    sc_id = comp["result"]["conflicts"][0]["id"]
    changed_target_id = comp["result"]["changed"][0]["item_id"]
    conflict_target_id = comp["result"]["conflicts"][0]["item_id"]

    # Before applying: approved items on the analysis MUST be completely untouched
    unchanged_rec = client.get(f"/api/history/{record_id}").json()
    assert unchanged_rec["approvals_json"]["confirmed_items"] == before_record["approvals_json"]["confirmed_items"]

    # Apply only dismiss on SN1 first — verify approved items STILL unchanged
    dismiss_resp = client.post(
        f"/api/history/{record_id}/comparisons/{comp_id}/apply",
        json={"decisions": [{"result_id": sn_id, "decision": "dismiss"}]},
    )
    assert dismiss_resp.status_code == 200
    after_dismiss = dismiss_resp.json()["analysis"]
    assert after_dismiss["approvals_json"]["confirmed_items"] == before_record["approvals_json"]["confirmed_items"]
    assert dismiss_resp.json()["version"]["version_no"] == 3

    # Now compare again and explicitly apply accept_new + accept_change + mark_conflict
    comp2 = client.post(
        f"/api/history/{record_id}/compare",
        json={"message_text": SAMPLE_CHANGE_MSG},
    ).json()
    c2_id = comp2["id"]
    c2_sn = comp2["result"]["new"][0]["id"]
    c2_sg = comp2["result"]["changed"][0]["id"]
    c2_sc = comp2["result"]["conflicts"][0]["id"]

    apply_resp = client.post(
        f"/api/history/{record_id}/comparisons/{c2_id}/apply",
        json={
            "decisions": [
                {"result_id": c2_sn, "decision": "accept_new"},
                {"result_id": c2_sg, "decision": "accept_change"},
                {"result_id": c2_sc, "decision": "mark_conflict"},
            ]
        },
    )
    assert apply_resp.status_code == 200
    applied_body = apply_resp.json()
    assert applied_body["comparison"]["status"] == "applied"
    assert applied_body["version"]["version_no"] == 4
    assert applied_body["version"]["source"] == "change_applied"

    updated_approvals = applied_body["analysis"]["approvals_json"]
    # 1. accept_new added an open item (in unclear_items or missing_items) + linked question (NEVER Confirmed)
    new_unclear = [
        u for u in updated_approvals["unclear_items"]
        if u.get("from_scope_change") and u.get("ambiguity_tag") != "Contradiction"
    ]
    assert len(new_unclear) == 1
    assert "blog" in new_unclear[0]["requirement"].lower()

    # 2. accept_change updated wording, kept old wording in previous_requirement + history,
    #    and reset approved=False, needs_reapproval=True
    changed_item = next(
        c for c in updated_approvals["confirmed_items"] if c["id"] == changed_target_id
    )
    assert changed_item["approved"] is False
    assert changed_item["needs_reapproval"] is True
    assert "30 january" in changed_item["requirement"].lower()
    assert "20 january" in (changed_item.get("previous_requirement") or "").lower()

    # Verify item needing re-approval does NOT appear under Approved Requirements in exported PDF
    pdf_resp = client.get(f"/api/history/{record_id}/pdf")
    assert pdf_resp.status_code == 200
    pdf_text = "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf_resp.content)).pages)
    assert "30 January" not in pdf_text

    # 3. mark_conflict flagged approved item as in_conflict=True, added a Contradiction item,
    #    and ranked its Contradiction question P1
    conflict_item = next(
        c for c in updated_approvals["confirmed_items"] if c["id"] == conflict_target_id
    )
    assert conflict_item["in_conflict"] is True
    added_contra_items = [
        u for u in updated_approvals["unclear_items"]
        if u.get("ambiguity_tag") == "Contradiction" and u.get("conflicts_with_item_id") == conflict_target_id
    ]
    assert len(added_contra_items) == 1
    top_q = updated_approvals["questions"][0]
    assert top_q["priority"] == 1
    assert top_q["category"] == "Contradiction"
    assert conflict_target_id in top_q["related_item_ids"]
    assert added_contra_items[0]["id"] in top_q["related_item_ids"]

    # 4. Idempotency: repeating the exact same apply call returns 200 and duplicates NOTHING
    unclear_count_before = len(updated_approvals["unclear_items"])
    questions_count_before = len(updated_approvals["questions"])
    versions_before = len(client.get(f"/api/history/{record_id}/versions").json())

    repeat_resp = client.post(
        f"/api/history/{record_id}/comparisons/{c2_id}/apply",
        json={
            "decisions": [
                {"result_id": c2_sn, "decision": "accept_new"},
                {"result_id": c2_sg, "decision": "accept_change"},
                {"result_id": c2_sc, "decision": "mark_conflict"},
            ]
        },
    )
    assert repeat_resp.status_code == 200
    repeat_approvals = repeat_resp.json()["analysis"]["approvals_json"]
    assert len(repeat_approvals["unclear_items"]) == unclear_count_before
    assert len(repeat_approvals["questions"]) == questions_count_before
    assert len(client.get(f"/api/history/{record_id}/versions").json()) == versions_before

    # 5. Reloading the analysis and comparisons from the API shows the exact persisted state
    reloaded = client.get(f"/api/history/{record_id}").json()
    reloaded_changed = next(
        c for c in reloaded["approvals_json"]["confirmed_items"] if c["id"] == changed_target_id
    )
    assert reloaded_changed["needs_reapproval"] is True
    assert reloaded_changed["approved"] is False
    reloaded_comps = client.get(f"/api/history/{record_id}/comparisons").json()
    reloaded_c2 = next(c for c in reloaded_comps if c["id"] == c2_id)
    assert reloaded_c2["status"] == "applied"
    assert reloaded_c2["decisions_applied"] == {
        c2_sn: "accept_new",
        c2_sg: "accept_change",
        c2_sc: "mark_conflict",
    }

    # Read-only version snapshot v2 still holds the unmodified approved baseline
    v2 = client.get(f"/api/history/{record_id}/versions/2").json()
    v2_changed_item = next(
        c for c in v2["snapshot_json"]["confirmed_items"] if c["id"] == changed_target_id
    )
    assert v2_changed_item["approved"] is True
    assert "20 january" in v2_changed_item["requirement"].lower()

    # Diff v3 -> v4 shows exact added open item and changed confirmed items
    diff = client.get(
        f"/api/history/{record_id}/versions/diff",
        params={"from_version": 3, "to_version": 4},
    ).json()
    assert diff["from_version"] == 3
    assert diff["to_version"] == 4
    assert any(e["category"] == "unclear" and "blog" in e["label"].lower() for e in diff["added"])
    changed_ids_in_diff = {e["id"] for e in diff["changed"]}
    assert changed_target_id in changed_ids_in_diff
    assert conflict_target_id in changed_ids_in_diff


# --- TEST 6: Cross-user access returns 404; rate limit returns 429 ---


def test_cross_user_isolation_and_rate_limit():
    alice = _register_client("alice_scope@test.com")
    bob = _register_client("bob_scope@test.com")

    record_id, _ = _create_analysis_with_two_approved_items(alice)
    comp = alice.post(
        f"/api/history/{record_id}/compare",
        json={"message_text": SAMPLE_CHANGE_MSG},
    ).json()
    comp_id = comp["id"]

    # Bob gets 404 across every scope-change and version endpoint for Alice's record
    assert bob.post(f"/api/history/{record_id}/compare", json={"message_text": "hi"}).status_code == 404
    assert bob.get(f"/api/history/{record_id}/comparisons").status_code == 404
    assert (
        bob.post(
            f"/api/history/{record_id}/comparisons/{comp_id}/apply",
            json={"decisions": [{"result_id": "SN1", "decision": "dismiss"}]},
        ).status_code
        == 404
    )
    assert bob.get(f"/api/history/{record_id}/versions").status_code == 404
    assert bob.get(f"/api/history/{record_id}/versions/1").status_code == 404
    assert (
        bob.get(
            f"/api/history/{record_id}/versions/diff",
            params={"from_version": 1, "to_version": 2},
        ).status_code
        == 404
    )

    # Unauthenticated client gets 401
    anon = TestClient(app)
    assert anon.get(f"/api/history/{record_id}/versions").status_code == 401

    # Rate limit triggers 429 after MAX_COMPARES_PER_USER (12) requests (1 already used above)
    for _ in range(11):
        r = alice.post(
            f"/api/history/{record_id}/compare",
            json={"message_text": "Looks good, thanks!"},
        )
        assert r.status_code == 201

    blocked = alice.post(
        f"/api/history/{record_id}/compare",
        json={"message_text": "One more message"},
    )
    assert blocked.status_code == 429


# --- TEST 7: Invalid JSON from Gemini retries once, then falls back cleanly ---


def test_gemini_invalid_json_retries_once_then_falls_back(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-key-for-mocked-gemini")
    client = _register_client("retry@test.com")
    record_id, _ = _create_analysis_with_two_approved_items(client)

    call_counter = {"count": 0}

    class _FakeModels:
        def generate_content(self, **kwargs):
            call_counter["count"] += 1
            return SimpleNamespace(text="{not valid json!!!", parsed=None)

    fake_client = SimpleNamespace(models=_FakeModels())

    with patch(
        "app.services.scope_change_analyzer._get_or_create_client",
        return_value=fake_client,
    ):
        resp = client.post(
            f"/api/history/{record_id}/compare",
            json={"message_text": SAMPLE_CHANGE_MSG},
        )

    assert resp.status_code == 201
    # 1 initial attempt + 1 bounded retry = 2 calls
    assert call_counter["count"] == 2
    res = resp.json()["result"]
    assert res["analysis_mode"] == "fallback"
    assert res["fallback_reason"]
    assert len(res["new"]) == 1
    assert len(res["changed"]) == 1
    assert len(res["conflicts"]) == 1


# --- TEST 8: Demo account seeds an analysis with 2 approved items + ready-to-use sample change message ---


def test_demo_account_seeded_with_two_approved_items_and_sample_change_message(monkeypatch):
    monkeypatch.setenv("DEMO_EMAIL", "demo@briefready.app")
    monkeypatch.setenv("DEMO_PASSWORD", "DemoPass2026!")

    init_demo_account()

    demo_client = TestClient(app)
    login = demo_client.post(
        "/api/auth/login",
        json={"email": "demo@briefready.app", "password": "DemoPass2026!"},
    )
    assert login.status_code == 200

    items = demo_client.get("/api/history").json()
    assert len(items) == 3

    portfolio_summary = next(i for i in items if "Portfolio" in i["title"])
    assert portfolio_summary["approved_count"] == 2

    portfolio_rec = demo_client.get(f"/api/history/{portfolio_summary['id']}").json()
    approvals = portfolio_rec["approvals_json"]
    assert approvals.get("sample_change_message") == DEMO_SAMPLE_CHANGE_MESSAGE

    # Has version 1 (initial) and version 2 (approval) ready for judges to inspect
    versions = demo_client.get(f"/api/history/{portfolio_summary['id']}/versions").json()
    assert [v["version_no"] for v in versions] == [2, 1]

    # Comparing the ready-to-use sample change message works out of the box
    comp = demo_client.post(
        f"/api/history/{portfolio_summary['id']}/compare",
        json={"message_text": approvals["sample_change_message"]},
    )
    assert comp.status_code == 201
    res = comp.json()["result"]
    assert len(res["new"]) >= 1
    assert len(res["changed"]) >= 1
    assert len(res["conflicts"]) >= 1


# --- TEST 9 (STAGE 3): All 4 snapshot triggers, ?from=a&to=b diff, read-only & cross-user 404 ---


def test_stage3_versions_all_four_triggers_from_to_diff_readonly_and_cross_user_404():
    owner = _register_client("stage3_owner@test.com")
    other = _register_client("stage3_other@test.com")

    # Trigger 1 (initial) & Trigger 2 (approval)
    record_id, _ = _create_analysis_with_two_approved_items(owner)

    # Trigger 3 (reply_approved): create clarification link, submit client answer, approve reply
    link_resp = owner.post(
        f"/api/history/{record_id}/clarification-link",
        json={"expires_in_days": 3},
    )
    assert link_resp.status_code == 201
    token = link_resp.json()["url"].split("/c/")[1]

    pub = TestClient(app)
    pub_view = pub.get(f"/api/public/clarify/{token}")
    assert pub_view.status_code == 200
    first_q = pub_view.json()["questions"][0]

    submit_resp = pub.post(
        f"/api/public/clarify/{token}/answers",
        json={
            "respondent_name": "Client Priya",
            "answers": [
                {"question_id": first_q["id"], "answer_text": "We will host on Vercel and own the domain."}
            ],
        },
    )
    assert submit_resp.status_code == 201

    answers = owner.get(f"/api/history/{record_id}/answers").json()
    assert len(answers) == 1
    approve_reply = owner.post(
        f"/api/history/{record_id}/answers/{answers[0]['id']}/approve"
    )
    assert approve_reply.status_code == 200

    # Trigger 4 (change_applied): compare follow-up message and apply scope decisions
    comp = owner.post(
        f"/api/history/{record_id}/compare",
        json={"message_text": SAMPLE_CHANGE_MSG},
    ).json()
    apply_resp = owner.post(
        f"/api/history/{record_id}/comparisons/{comp['id']}/apply",
        json={
            "decisions": [
                {"result_id": comp["result"]["new"][0]["id"], "decision": "accept_new"},
                {"result_id": comp["result"]["changed"][0]["id"], "decision": "accept_change"},
                {"result_id": comp["result"]["conflicts"][0]["id"], "decision": "mark_conflict"},
            ]
        },
    )
    assert apply_resp.status_code == 200

    # Verify all 4 immutable snapshots in descending order with exact sources
    versions = owner.get(f"/api/history/{record_id}/versions").json()
    assert [v["version_no"] for v in versions] == [4, 3, 2, 1]
    assert [v["source"] for v in versions] == [
        "change_applied",
        "reply_approved",
        "approval",
        "initial",
    ]
    for v in versions:
        assert v["id"]
        assert v["created_at"]
        assert v["label"]

    # Diff using Stage 3 ?from=a&to=b query syntax across reply_approved (v2 -> v3)
    diff_reply = owner.get(
        f"/api/history/{record_id}/versions/diff",
        params={"from": 2, "to": 3},
    )
    assert diff_reply.status_code == 200
    diff_reply_body = diff_reply.json()
    assert diff_reply_body["from_version"] == 2
    assert diff_reply_body["to_version"] == 3
    assert len(diff_reply_body["added"]) >= 1  # promoted confirmed item
    assert len(diff_reply_body["removed"]) >= 1  # resolved open item removed from unclear/missing

    # Diff using ?from=3&to=4 across change_applied (added + changed)
    diff_scope = owner.get(
        f"/api/history/{record_id}/versions/diff",
        params={"from": 3, "to": 4},
    )
    assert diff_scope.status_code == 200
    diff_scope_body = diff_scope.json()
    assert len(diff_scope_body["added"]) >= 1
    assert len(diff_scope_body["changed"]) >= 1

    # Missing query parameters return 422
    assert owner.get(f"/api/history/{record_id}/versions/diff").status_code == 422

    # Snapshots are strictly read-only (no write methods accepted)
    assert owner.put(f"/api/history/{record_id}/versions/1", json={}).status_code == 405
    assert owner.delete(f"/api/history/{record_id}/versions/1").status_code == 405

    # Cross-user access returns 404 for list, detail, and ?from=&to= diff
    assert other.get(f"/api/history/{record_id}/versions").status_code == 404
    assert other.get(f"/api/history/{record_id}/versions/1").status_code == 404
    assert (
        other.get(
            f"/api/history/{record_id}/versions/diff",
            params={"from": 1, "to": 2},
        ).status_code
        == 404
    )
