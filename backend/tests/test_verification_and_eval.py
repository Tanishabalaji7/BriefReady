"""Tests for Second-Pass Verification, Eval Runner, and Public /quality endpoint."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.eval.run import run_evaluation
from app.main import app
from app.schemas.analysis import (
    AnalyzeResponse,
    ClarificationQuestion,
    ConfirmedItem,
    MissingItem,
    RawVerificationMissed,
    RawVerificationOutput,
    RawVerificationOverlap,
    RawVerificationVerdict,
    UnclearItem,
)
from app.services.database import connect, get_database_backend, init_db
from app.services.verification_auditor import verify_auditor_output

SAMPLE_TEXT = (
    "Hi, we run a small yoga studio and need a new website. "
    "It should look modern, clean and professional. Please get it done ASAP."
)


@pytest.fixture(autouse=True)
def isolated_verification_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_verification.db"
    monkeypatch.setenv("BRIEFREADY_DB_PATH", str(db_file))
    monkeypatch.setenv("SESSION_SECRET", "verification-test-secret-0123456789")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("DEMO_EMAIL", raising=False)
    monkeypatch.delenv("DEMO_PASSWORD", raising=False)
    monkeypatch.delenv("EVAL_RESULTS_DIR", raising=False)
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


def _register(email: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/auth/register", json={"email": email, "password": "StrongPass2026!"})
    assert r.status_code == 201
    return c


def _mock_first_pass_and_auditor(first_json: dict, auditor_json: dict):
    """Return a fake google-genai client returning first_json then auditor_json."""
    call_count = {"n": 0}

    class _FakeModels:
        def generate_content(self, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return SimpleNamespace(text=json.dumps(first_json), parsed=None)
            return SimpleNamespace(text=json.dumps(auditor_json), parsed=None)

    return SimpleNamespace(models=_FakeModels()), call_count


# --- TEST 1: Second pass runs on every analysis route (POST /api/analyze, History save, Duplicate + reanalyze) ---


def test_second_pass_runs_on_every_analysis_route_and_stores_results(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key-for-test")
    first_json = {
        "confirmed": [
            {"id": "C1", "requirement": "Build a new website for a yoga studio", "evidence_phrase": "need a new website"}
        ],
        "unclear": [
            {
                "id": "U1",
                "requirement": "Desired visual style is subjective",
                "evidence_phrase": "modern, clean and professional",
                "ambiguity_tag": "Subjective Adjective",
                "explanation": "Aesthetic terms require visual references.",
            }
        ],
        "missing": [
            {"id": "M1", "decision": "Project budget", "why_it_matters": "Bounds scope before quoting."}
        ],
        "questions": [],
    }
    auditor_json = {
        "verdicts": [
            {"item_id": "C1", "verdict": "supported", "reason": "Explicitly stated verbatim."},
            {"item_id": "U1", "verdict": "supported", "reason": "Subjective wording confirmed."},
            {"item_id": "M1", "verdict": "supported", "reason": "Budget is absent."},
        ],
        "missed": [
            {
                "title": "Urgent deadline without a date",
                "evidence": "ASAP",
                "tag_or_missing": "Missing Metric",
                "reason": "ASAP gives no calendar target date.",
            }
        ],
        "overlaps": [],
    }

    client = _register("auditor1@test.com")

    # 1a. POST /api/analyze runs both passes
    fake_client, counter = _mock_first_pass_and_auditor(first_json, auditor_json)
    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_client):
        analyze_resp = client.post("/api/analyze", json={"text": SAMPLE_TEXT})
    assert analyze_resp.status_code == 200
    assert counter["n"] == 2
    data = analyze_resp.json()
    assert data["verification"]["status"] == "completed"
    assert data["verification"]["supported_count"] == 3
    assert data["verification"]["gaps_count"] == 1
    assert data["verification"]["missed"][0]["evidence"] == "ASAP"

    # 1b. Save to History and verify verification is stored
    saved = client.post(
        "/api/history",
        json={
            "original_text": SAMPLE_TEXT,
            "result_json": data,
            "approvals_json": {
                "confirmed_items": data["confirmed"],
                "unclear_items": data["unclear"],
                "missing_items": data["missing"],
                "questions": data["questions"],
                "verification": data["verification"],
            },
            "status": "in_review",
        },
    )
    assert saved.status_code == 201
    hist_id = saved.json()["id"]
    reloaded = client.get(f"/api/history/{hist_id}").json()
    assert reloaded["result_json"]["verification"]["status"] == "completed"
    assert reloaded["approvals_json"]["verification"]["gaps_count"] == 1

    # 1c. Duplicate + reanalyze runs the second pass and stores results on the copy
    dup = client.post(f"/api/history/{hist_id}/duplicate").json()
    dup_id = dup["id"]

    fake_client2, counter2 = _mock_first_pass_and_auditor(first_json, auditor_json)
    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_client2):
        reanalyzed = client.post(f"/api/history/{dup_id}/reanalyze")
    assert reanalyzed.status_code == 200
    assert counter2["n"] == 2
    dup_rec = reanalyzed.json()
    assert dup_rec["result_json"]["verification"]["status"] == "completed"
    assert dup_rec["approvals_json"]["verification"]["supported_count"] == 3


# --- TEST 2: Invalid auditor JSON retries once, then skips verification without failing ---


def test_invalid_auditor_json_skips_verification_without_failing(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key-for-test")
    first_json = {
        "confirmed": [
            {"id": "C1", "requirement": "Build a new website", "evidence_phrase": "need a new website"}
        ],
        "unclear": [],
        "missing": [],
        "questions": [],
    }

    calls = {"n": 0}

    class _BadAuditorModels:
        def generate_content(self, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return SimpleNamespace(text=json.dumps(first_json), parsed=None)
            # Both auditor attempts return malformed JSON
            return SimpleNamespace(text="{not-valid-auditor-json", parsed=None)

    fake_client = SimpleNamespace(models=_BadAuditorModels())
    client = TestClient(app)

    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_client):
        resp = client.post("/api/analyze", json={"text": SAMPLE_TEXT})

    assert resp.status_code == 200
    # 1 first-pass call + 2 auditor attempts (initial + 1 retry) = 3 calls
    assert calls["n"] == 3
    body = resp.json()
    assert body["analysis_mode"] == "gemini"
    assert len(body["confirmed"]) == 1
    assert body["verification"]["status"] == "unavailable"
    assert "Verification unavailable" in body["verification"]["reason"]


# --- TEST 3: Unverified evidence & nonexistent item_ids in auditor output are dropped and counted ---


def test_auditor_unverified_evidence_and_invalid_ids_dropped_and_counted():
    base_analysis = AnalyzeResponse(
        original_text=SAMPLE_TEXT,
        confirmed=[
            ConfirmedItem(
                id="C1",
                requirement="Build a new website",
                evidence_phrase="need a new website",
                start=SAMPLE_TEXT.index("need a new website"),
                end=SAMPLE_TEXT.index("need a new website") + len("need a new website"),
                approved=False,
            )
        ],
        unclear=[
            UnclearItem(
                id="U1",
                requirement="Subjective style",
                evidence_phrase="modern, clean and professional",
                ambiguity_tag="Subjective Adjective",
                explanation="Subjective.",
                start=SAMPLE_TEXT.index("modern, clean and professional"),
                end=SAMPLE_TEXT.index("modern, clean and professional")
                + len("modern, clean and professional"),
            )
        ],
        missing=[
            MissingItem(id="M1", decision="Project budget", why_it_matters="Bounds scope.")
        ],
        questions=[],
        dropped_count=0,
        analysis_mode="gemini",
    )

    raw_auditor = RawVerificationOutput(
        verdicts=[
            RawVerificationVerdict(item_id="C1", verdict="supported", reason="Verbatim."),
            RawVerificationVerdict(item_id="C99", verdict="weak", reason="Does not exist!"),
        ],
        missed=[
            RawVerificationMissed(
                title="Urgent timeline",
                evidence="ASAP",
                tag_or_missing="Missing Metric",
                reason="No calendar date.",
            ),
            RawVerificationMissed(
                title="Hallucinated payment gap",
                evidence="Stripe checkout integration",  # NOT in SAMPLE_TEXT -> must drop
                tag_or_missing="Hidden Scope Multiplier",
                reason="Invented.",
            ),
        ],
        overlaps=[
            RawVerificationOverlap(item_ids=["C1", "U99"], reason="Invalid item id -> must drop")
        ],
    )

    verified = verify_auditor_output(SAMPLE_TEXT, base_analysis, raw_auditor)
    assert verified.status == "completed"
    # 1 invalid verdict (C99) + 1 unverified missed evidence + 1 invalid overlap = 3 dropped
    assert verified.dropped_count == 3
    assert len(verified.verdicts) == 1
    assert verified.verdicts[0].item_id == "C1"
    assert len(verified.missed) == 1
    assert verified.missed[0].evidence == "ASAP"
    assert SAMPLE_TEXT[verified.missed[0].start : verified.missed[0].end] == "ASAP"
    assert verified.overlaps == []


# --- TEST 4 & 5: Auditor never promotes to Confirmed; Add and Dismiss on gaps work and persist ---


def test_auditor_never_promotes_to_confirmed_and_gap_add_dismiss_persist():
    client = _register("gaps@test.com")
    base_result = {
        "original_text": SAMPLE_TEXT,
        "confirmed": [
            {
                "id": "C1",
                "requirement": "Build a new website",
                "evidence_phrase": "need a new website",
                "start": SAMPLE_TEXT.index("need a new website"),
                "end": SAMPLE_TEXT.index("need a new website") + len("need a new website"),
                "approved": False,
            }
        ],
        "unclear": [],
        "missing": [],
        "questions": [],
        "dropped_count": 0,
        "analysis_mode": "gemini",
        "verification": {
            "status": "completed",
            "reason": None,
            "verdicts": [
                {"item_id": "C1", "verdict": "weak", "reason": "High-level statement only."}
            ],
            "missed": [
                {
                    "id": "G1",
                    "title": "Urgent deadline without a date",
                    "evidence": "ASAP",
                    "start": SAMPLE_TEXT.index("ASAP"),
                    "end": SAMPLE_TEXT.index("ASAP") + len("ASAP"),
                    "tag_or_missing": "Missing Metric",
                    "reason": "ASAP does not give a calendar launch date.",
                    "status": "pending",
                },
                {
                    "id": "G2",
                    "title": "Post-launch maintenance",
                    "evidence": None,
                    "start": None,
                    "end": None,
                    "tag_or_missing": "Missing Decision",
                    "reason": "Who updates the site after launch is unspecified.",
                    "status": "pending",
                },
            ],
            "overlaps": [],
            "dropped_count": 0,
            "supported_count": 0,
            "weak_count": 1,
            "unsupported_count": 0,
            "gaps_count": 2,
            "latency_ms": 900,
            "model": "gemini-test",
        },
    }

    created = client.post(
        "/api/history",
        json={
            "original_text": SAMPLE_TEXT,
            "title": "Yoga Studio Website",
            "result_json": base_result,
            "approvals_json": {
                "confirmed_items": base_result["confirmed"],
                "unclear_items": [],
                "missing_items": [],
                "questions": [],
                "verification": base_result["verification"],
            },
            "status": "in_review",
        },
    )
    assert created.status_code == 201
    rec_id = created.json()["id"]

    # Add G1 -> MUST create an Unclear item + linked question, and NEVER add to Confirmed
    add_resp = client.post(
        f"/api/history/{rec_id}/verification/gaps/G1",
        json={"action": "add"},
    )
    assert add_resp.status_code == 200
    after_add = add_resp.json()["approvals_json"]
    assert len(after_add["confirmed_items"]) == 1  # Confirmed untouched!
    assert after_add["confirmed_items"][0]["approved"] is False
    assert len(after_add["unclear_items"]) == 1
    assert after_add["unclear_items"][0]["evidence_phrase"] == "ASAP"
    assert after_add["unclear_items"][0]["ambiguity_tag"] == "Missing Metric"
    assert len(after_add["questions"]) == 1
    assert after_add["questions"][0]["related_item_id"] == after_add["unclear_items"][0]["id"]

    # Dismiss G2 -> leaves items unchanged and persists status == "dismissed"
    dismiss_resp = client.post(
        f"/api/history/{rec_id}/verification/gaps/G2",
        json={"action": "dismiss"},
    )
    assert dismiss_resp.status_code == 200

    # Reload from DB to verify persistence
    reloaded = client.get(f"/api/history/{rec_id}").json()
    saved_gaps = {g["id"]: g["status"] for g in reloaded["approvals_json"]["verification"]["missed"]}
    assert saved_gaps == {"G1": "added", "G2": "dismissed"}
    assert len(reloaded["approvals_json"]["confirmed_items"]) == 1
    assert len(reloaded["approvals_json"]["unclear_items"]) == 1
    assert len(reloaded["approvals_json"]["missing_items"]) == 0


# --- TEST 6: Eval runner produces results file with every metric and exact counts on a 3-request fixture ---


def test_eval_runner_produces_all_metrics_with_exact_counts_on_3_request_fixture(tmp_path):
    fixture_testset = tmp_path / "fixture_3.jsonl"
    records = [
        {
            "id": "FX-1",
            "category": "vague_wording",
            "project_type": "website",
            "text": "We need a website. It should look modern and be done ASAP.",
            "expected": {
                "confirmed": ["need a website"],
                "unclear": [
                    {"evidence": "modern", "tag": "Subjective Adjective"},
                    {"evidence": "ASAP", "tag": "Missing Metric"},
                ],
                "missing_topics": ["budget"],
                "conflicts": [],
                "pending": [],
                "must_not_confirm": ["online booking"],
            },
            "reviewed_by": "Tester",
            "reviewed_at": "2026-12-26",
        },
        {
            "id": "FX-2",
            "category": "contradictions",
            "project_type": "website",
            "text": "Build a bakery website. Budget is ₹50,000. Wait, keep budget under ₹30,000.",
            "expected": {
                "confirmed": ["bakery website"],
                "unclear": [
                    {"evidence": "₹50,000", "tag": "Contradiction"},
                    {"evidence": "₹30,000", "tag": "Contradiction"},
                ],
                "missing_topics": ["pages"],
                "conflicts": [["₹50,000", "₹30,000"]],
                "pending": [],
                "must_not_confirm": ["₹50,000", "₹30,000"],
            },
            "reviewed_by": "Tester",
            "reviewed_at": "2026-12-26",
        },
        {
            "id": "FX-3",
            "category": "pending_dependencies",
            "project_type": "website",
            "text": "Build a portfolio website. Rahul will email the brand kit on Monday.",
            "expected": {
                "confirmed": ["portfolio website"],
                "unclear": [
                    {"evidence": "Rahul will email the brand kit on Monday", "tag": "Pending Dependency"}
                ],
                "missing_topics": ["budget"],
                "conflicts": [],
                "pending": ["Rahul will email the brand kit on Monday"],
                "must_not_confirm": ["Rahul will email the brand kit on Monday"],
            },
            "reviewed_by": "Tester",
            "reviewed_at": "2026-12-26",
        },
    ]
    fixture_testset.write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )
    output_file = tmp_path / "out.json"

    res = run_evaluation(testset_path=fixture_testset, output_path=output_file, mode="both")
    assert output_file.is_file()
    report = res["report"]

    assert report["testset_size"] == 3
    assert report["mode"] == "both"
    assert report["run_date"]
    assert report["model"]
    assert report["category_counts"] == {
        "vague_wording": 1,
        "contradictions": 1,
        "pending_dependencies": 1,
    }

    for mode_key in ("first_pass", "verified"):
        m = report["summary"][mode_key]
        assert m["evidence_validity"]["rate"] == 1.0
        assert m["ambiguity_recall"]["total"] == 5
        assert m["ambiguity_recall"]["matched"] == 5
        assert m["conflict_recall"] == {"matched": 1, "total": 1, "rate": 1.0}
        assert m["pending_dependency_recall"] == {"matched": 1, "total": 1, "rate": 1.0}
        assert m["confirmed_leakage"]["leaked"] == 0
        assert m["question_checks"]["open_items_linked"]["rate"] == 1.0
        assert m["question_checks"]["dense_priorities"]["rate"] == 1.0
        assert m["question_checks"]["contradictions_first"]["rate"] == 1.0
        assert "verification_effect" in m


# --- TEST 7: /api/public/quality serves fixture report with no login and never calls Gemini ---


def test_public_quality_endpoint_reads_fixture_without_login_or_gemini(tmp_path, monkeypatch):
    fixture_dir = tmp_path / "eval_results"
    fixture_dir.mkdir()
    fixture_report = {
        "run_date": "2026-12-26T12:00:00+00:00",
        "model": "gemini-3.5-flash-lite",
        "mode": "both",
        "testset_size": 30,
        "matching_rule": "50% span IoU",
        "category_counts": {"vague_wording": 4, "contradictions": 5},
        "summary": {
            "first_pass": {
                "evidence_validity": {"valid": 100, "total": 100, "dropped": 0, "rate": 1.0},
                "ambiguity_recall": {"matched": 50, "total": 59, "rate": 0.8475},
                "false_flag_rate": {"false_flags": 5, "total_returned_unclear": 55, "rate": 0.0909},
                "conflict_recall": {"matched": 9, "total": 10, "rate": 0.9},
                "pending_dependency_recall": {"matched": 12, "total": 12, "rate": 1.0},
                "confirmed_leakage": {"leaked": 0, "total_must_not_confirm": 76, "rate": 0.0},
                "question_checks": {
                    "open_items_linked": {"linked": 100, "total": 100, "rate": 1.0},
                    "single_decision_per_question": {"passed": 90, "total": 90, "rate": 1.0},
                    "no_template_wording": {"passed": 90, "total": 90, "rate": 1.0},
                    "dense_priorities": {"passed": 30, "total": 30, "rate": 1.0},
                    "contradictions_first": {"passed": 9, "total": 9, "rate": 1.0},
                },
                "verification_effect": {
                    "gaps_matched_expected": 0,
                    "gaps_total": 0,
                    "gap_match_rate": 0.0,
                    "weak_verdicts_truly_unsupported": 0,
                    "weak_verdicts_total": 0,
                    "weak_precision_rate": 0.0,
                },
            },
            "verified": {
                "evidence_validity": {"valid": 120, "total": 120, "dropped": 0, "rate": 1.0},
                "ambiguity_recall": {"matched": 55, "total": 59, "rate": 0.9322},
                "false_flag_rate": {"false_flags": 5, "total_returned_unclear": 55, "rate": 0.0909},
                "conflict_recall": {"matched": 10, "total": 10, "rate": 1.0},
                "pending_dependency_recall": {"matched": 12, "total": 12, "rate": 1.0},
                "confirmed_leakage": {"leaked": 0, "total_must_not_confirm": 76, "rate": 0.0},
                "question_checks": {
                    "open_items_linked": {"linked": 100, "total": 100, "rate": 1.0},
                    "single_decision_per_question": {"passed": 90, "total": 90, "rate": 1.0},
                    "no_template_wording": {"passed": 90, "total": 90, "rate": 1.0},
                    "dense_priorities": {"passed": 30, "total": 30, "rate": 1.0},
                    "contradictions_first": {"passed": 9, "total": 9, "rate": 1.0},
                },
                "verification_effect": {
                    "gaps_matched_expected": 5,
                    "gaps_total": 6,
                    "gap_match_rate": 0.8333,
                    "weak_verdicts_truly_unsupported": 3,
                    "weak_verdicts_total": 4,
                    "weak_precision_rate": 0.75,
                },
            },
        },
        "before_after": None,
        "failures": [{"request_id": "BR-06", "category": "vague_wording", "what_went_wrong": "Missed fast"}],
        "limitations": "Small hand-labelled test set of 30 requests.",
    }
    (fixture_dir / "20261226T120000Z.json").write_text(
        json.dumps(fixture_report), encoding="utf-8"
    )
    monkeypatch.setenv("EVAL_RESULTS_DIR", str(fixture_dir))

    anon = TestClient(app)
    with patch("app.services.gemini_analyzer.genai.Client", side_effect=AssertionError("Must not call Gemini")):
        resp = anon.get("/api/public/quality")
    assert resp.status_code == 200
    body = resp.json()
    assert body["model"] == "gemini-3.5-flash-lite"
    assert body["testset_size"] == 30
    assert body["summary"]["verified"]["ambiguity_recall"]["matched"] == 55
    assert len(body["failures"]) == 1
