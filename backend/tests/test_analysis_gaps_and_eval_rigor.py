"""Part 3 Regression Tests: Analysis Gaps, Context Awareness, Question Quality & Rigorous Evaluation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.eval.run import (
    MIN_INDEPENDENT_SAMPLES,
    check_dataset_leakage,
    compute_prf1,
    default_repo_root,
    load_testset,
    run_evaluation,
)
from app.main import app
from app.schemas.analysis import (
    ClarificationQuestion,
    RawAnalysisOutput,
    RawConfirmedItem,
    RawMissingItem,
    RawQuestionItem,
    RawUnclearItem,
)
from app.services.analysis_pipeline import (
    RULES_VERSION,
    run_analysis_pipeline,
    validate_question_quality,
    verify_and_normalize_analysis,
)
from app.services.gemini_analyzer import PROMPT_VERSION
from app.utils.span_matcher import match_evidence_span


def _fallback_settings() -> Settings:
    return Settings(
        gemini_api_key="",
        gemini_model="gemini-3.5-flash-lite",
        gemini_timeout_seconds=15.0,
        allowed_origins=["http://localhost:5173"],
        max_input_length=15000,
        log_level="INFO",
    )


# ==============================================================================
# PART 1 / PART 3A: Vague Quality Requirements & Missing Measurable Criteria
# ==============================================================================


@pytest.mark.parametrize(
    "text, expected_evidence, expected_tag, expected_q_keywords",
    [
        (
            "Build a customer portal. The application should be scalable.",
            "scalable",
            "Missing Metric",
            ("concurrent", "traffic", "users"),
        ),
        (
            "Build an order processor. The system should work efficiently.",
            "work efficiently",
            "Missing Metric",
            ("response time", "performance"),
        ),
        (
            "Build an onboarding tool. The interface should be user-friendly.",
            "user-friendly",
            "Subjective Adjective",
            ("accessibility", "navigation", "usability"),
        ),
        (
            "Build a medical alert service. The application should be reliable.",
            "reliable",
            "Missing Metric",
            ("uptime", "reliability", "failover"),
        ),
        (
            "Build a medical alert service. The application should be highly reliable.",
            "highly reliable",
            "Missing Metric",
            ("uptime", "reliability", "failover"),
        ),
        (
            "Build an internal billing tool. The platform should be robust.",
            "robust",
            "Missing Metric",
            ("load", "recovery", "error-handling"),
        ),
        (
            "Build a CRM web app. The system should provide seamless integration.",
            "seamless integration",
            "Hidden Scope Multiplier",
            ("external systems", "integrated", "data"),
        ),
        (
            "Build a travel planner app. The application should have an intuitive design.",
            "intuitive design",
            "Subjective Adjective",
            ("navigation", "accessibility", "reference"),
        ),
        (
            "Build an analytics portal. The platform should deliver optimal performance.",
            "optimal performance",
            "Missing Metric",
            ("response time", "performance"),
        ),
    ],
)
def test_vague_quality_claims_detected_with_verbatim_evidence_and_specific_questions(
    text: str,
    expected_evidence: str,
    expected_tag: str,
    expected_q_keywords: tuple[str, ...],
):
    result = run_analysis_pipeline(text, _fallback_settings(), include_verification=False)

    # Exact original text preserved
    assert result.original_text == text

    # Flagged as Unclear with verbatim evidence and expected tag
    matched = [
        u
        for u in result.unclear
        if expected_evidence.lower() in u.evidence_phrase.lower()
        and u.ambiguity_tag == expected_tag
    ]
    assert matched, f"Expected Unclear({expected_tag}) for '{expected_evidence}', got {result.unclear}"
    target = matched[0]
    assert text[target.start : target.end].lower() == target.evidence_phrase.lower()

    # Never silently treated as Confirmed or auto-approved
    assert all(c.approved is False for c in result.confirmed)
    assert not any(expected_evidence.lower() == c.evidence_phrase.lower() for c in result.confirmed)

    # Linked to a specific non-template question
    linked_qs = [
        q for q in result.questions if target.id == q.related_item_id or target.id in q.related_item_ids
    ]
    assert linked_qs, f"No linked question found for {target.id}"
    q_low = linked_qs[0].question.lower()
    assert any(kw in q_low for kw in expected_q_keywords), (
        f"Expected one of {expected_q_keywords} in question: {linked_qs[0].question}"
    )


# ==============================================================================
# PART 1 / PART 3B: Context-Aware Detection
# ==============================================================================


def test_backend_only_project_receives_no_irrelevant_frontend_pages_or_domain_questions():
    text = (
        "Develop a backend-only REST API in Python to process webhook events and store them in "
        "PostgreSQL on our existing AWS infrastructure. Budget is $3,500."
    )
    result = run_analysis_pipeline(text, _fallback_settings(), include_verification=False)

    missing_decisions = [m.decision.lower() for m in result.missing]
    for forbidden in ("page", "domain", "dns", "design", "frontend", "website hosting"):
        assert not any(forbidden in d for d in missing_decisions), (
            f"Backend-only request should not get '{forbidden}' missing item: {missing_decisions}"
        )

    all_q_text = " ".join(q.question.lower() for q in result.questions)
    for forbidden_q in ("which exact pages", "own a domain", "brand guidelines", "logo, colours"):
        assert forbidden_q not in all_q_text

    # Even if Gemini mistakenly emits frontend/domain Missing items, pipeline filters them out
    raw_with_bad_missing = RawAnalysisOutput(
        confirmed=[RawConfirmedItem(id="C1", requirement="Backend REST API", evidence_phrase="backend-only REST API")],
        unclear=[],
        missing=[
            RawMissingItem(id="M1", decision="Required website pages", why_it_matters="Page count."),
            RawMissingItem(id="M2", decision="Domain name and DNS", why_it_matters="Domain."),
            RawMissingItem(id="M3", decision="Design direction", why_it_matters="Colors."),
            RawMissingItem(id="M4", decision="Post-launch maintenance", why_it_matters="Ongoing support after delivery."),
        ],
        questions=[],
    )
    norm = verify_and_normalize_analysis(
        text, raw_with_bad_missing, analysis_mode="gemini", ensure_web_launch_missing=True
    )
    norm_decisions = [m.decision.lower() for m in norm.missing]
    assert not any("page" in d or "domain" in d or "design" in d for d in norm_decisions)
    assert any("maintenance" in d for d in norm_decisions)


def test_existing_website_does_not_get_automatic_domain_hosting_or_new_site_confirmed():
    text = (
        "We already have a website for our retail store and want to improve its loading speed. "
        "We do not need a new website."
    )
    result = run_analysis_pipeline(text, _fallback_settings(), include_verification=False)

    # No fabricated "Build a new website" deliverable
    assert not any("build a" in c.requirement.lower() and "website" in c.requirement.lower() for c in result.confirmed)

    # No automatic Website hosting, Domain name and DNS, or Required website pages
    missing_decisions = [m.decision.lower() for m in result.missing]
    assert not any("hosting" in d for d in missing_decisions)
    assert not any("domain" in d or "dns" in d for d in missing_decisions)
    assert not any("pages" in d for d in missing_decisions)


def test_conflicting_budgets_produce_single_p1_question_and_zero_budget_in_confirmed():
    text = (
        "Build a store website for handmade soaps. Our budget is ₹80,000. "
        "Update from finance: keep total budget under ₹50,000."
    )
    result = run_analysis_pipeline(text, _fallback_settings(), include_verification=False)

    # Neither conflicting budget appears in Confirmed
    for c in result.confirmed:
        assert "80,000" not in c.requirement and "50,000" not in c.requirement

    contra_items = [u for u in result.unclear if u.ambiguity_tag == "Contradiction"]
    assert len(contra_items) == 2
    contra_qs = [q for q in result.questions if q.category == "Contradiction"]
    assert len(contra_qs) == 1
    assert contra_qs[0].priority == 1
    assert set(contra_qs[0].related_item_ids) == {u.id for u in contra_items}


def test_future_dependency_including_multi_word_role_promise_is_pending_not_confirmed():
    text = (
        "Build an internal HR onboarding portal. Budget is ₹1,20,000. "
        "Our IT lead will share the credentials next Tuesday."
    )
    result = run_analysis_pipeline(text, _fallback_settings(), include_verification=False)

    pending = [u for u in result.unclear if u.ambiguity_tag == "Pending Dependency"]
    assert len(pending) >= 1
    assert any("it lead will share the credentials" in u.evidence_phrase.lower() for u in pending)
    # Must NEVER appear in Confirmed
    assert not any("credentials" in c.requirement.lower() for c in result.confirmed)
    # Specific credential question generated
    pending_qs = [q for q in result.questions if q.category == "Pending Dependency"]
    assert len(pending_qs) >= 1
    assert "credential" in pending_qs[0].question.lower()


def test_csv_reports_and_dashboards_confirmed_without_false_hidden_scope():
    text = (
        "Build an internal analytics dashboard that generates CSV reports for our finance team. "
        "Budget is $4,000 and we will deploy on our existing AWS server."
    )
    result = run_analysis_pipeline(text, _fallback_settings(), include_verification=False)

    conf_text = " ".join(c.requirement.lower() for c in result.confirmed)
    assert "dashboard" in conf_text
    assert "csv" in conf_text
    # Must not falsely flag CSV reports or analytics dashboard as Hidden Scope Multiplier
    hidden = [u for u in result.unclear if u.ambiguity_tag == "Hidden Scope Multiplier"]
    assert hidden == []
    # Existing AWS -> no Website hosting missing item
    assert not any("hosting" in m.decision.lower() for m in result.missing)


def test_online_appointment_booking_detected_as_confirmed_and_hidden_scope_with_question():
    text = (
        "Build a clinic website with online appointment booking. Budget is ₹95,000."
    )
    result = run_analysis_pipeline(text, _fallback_settings(), include_verification=False)

    assert any("online appointment booking" in c.evidence_phrase.lower() for c in result.confirmed)
    hidden = [
        u for u in result.unclear
        if u.ambiguity_tag == "Hidden Scope Multiplier"
        and "appointment booking" in u.evidence_phrase.lower()
    ]
    assert len(hidden) == 1
    linked_qs = [
        q for q in result.questions
        if hidden[0].id == q.related_item_id or hidden[0].id in q.related_item_ids
    ]
    assert linked_qs
    assert "booking" in linked_qs[0].question.lower()


# ==============================================================================
# PART 3C: Evidence Validity, Duplicate Question Detection & Human Approval Rules
# ==============================================================================


def test_evidence_validity_drops_fabricated_evidence_and_preserves_human_approval():
    text = "Build a 3-page portfolio website in React. Budget is ₹40,000."
    raw = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="3-page portfolio website", evidence_phrase="3-page portfolio website"),
            RawConfirmedItem(id="C2", requirement="Stripe subscriptions", evidence_phrase="monthly Stripe subscriptions"),
        ],
        unclear=[
            RawUnclearItem(
                id="U1",
                requirement="Hallucinated mobile requirement",
                evidence_phrase="native iOS widgets",
                ambiguity_tag="Hidden Scope Multiplier",
                explanation="Invented phrase.",
            )
        ],
        missing=[],
        questions=[],
    )
    norm = verify_and_normalize_analysis(text, raw, analysis_mode="gemini")
    assert norm.dropped_count == 2
    assert len(norm.confirmed) == 1
    assert norm.confirmed[0].approved is False
    assert text[norm.confirmed[0].start : norm.confirmed[0].end] == "3-page portfolio website"


def test_duplicate_question_detection_consolidates_semantic_duplicates():
    text = "Build a web app. The system should work efficiently and deliver optimal performance."
    raw = RawAnalysisOutput(
        confirmed=[RawConfirmedItem(id="C1", requirement="Build a web app", evidence_phrase="web app")],
        unclear=[
            RawUnclearItem(
                id="U1",
                requirement="Unquantified efficiency",
                evidence_phrase="work efficiently",
                ambiguity_tag="Missing Metric",
                explanation="No response time target specified.",
            ),
            RawUnclearItem(
                id="U2",
                requirement="Unquantified performance",
                evidence_phrase="optimal performance",
                ambiguity_tag="Missing Metric",
                explanation="No performance target specified.",
            ),
        ],
        missing=[],
        questions=[
            RawQuestionItem(
                id="Q1",
                question="What response time or performance target should the system meet?",
                related_item_id="U1",
                related_item_ids=["U1"],
                priority=1,
                reason="Without measurable response-time targets, performance cannot be verified and may require rework.",
                category="Missing Metric",
            ),
            RawQuestionItem(
                id="Q2",
                question="What response time or performance target should the system meet?",
                related_item_id="U2",
                related_item_ids=["U2"],
                priority=2,
                reason="Without measurable performance targets, acceptance criteria remain untestable.",
                category="Missing Metric",
            ),
        ],
    )
    norm = verify_and_normalize_analysis(text, raw, analysis_mode="gemini")
    open_ids = {u.id for u in norm.unclear} | {m.id for m in norm.missing}
    q_validation = validate_question_quality(norm.questions, open_ids)
    assert q_validation["valid"] is True, f"Question validation failed: {q_validation}"
    assert q_validation["duplicate_pairs"] == []

    # One consolidated performance question covers BOTH U1 and U2
    perf_qs = [q for q in norm.questions if "performance" in q.question.lower()]
    assert len(perf_qs) == 1
    assert set(perf_qs[0].related_item_ids) >= {"U1", "U2"}


# ==============================================================================
# PART 3D: Evaluation Dataset Separation, P/R/F1 Math, Zero-Sample & Reproducibility
# ==============================================================================


def test_dev_and_heldout_datasets_have_zero_leakage_and_verbatim_evidence():
    repo_root = default_repo_root()
    dev_records = load_testset(repo_root / "eval" / "testset.jsonl")
    heldout_records = load_testset(repo_root / "eval" / "heldout_testset.jsonl")

    assert len(dev_records) == 30
    assert len(heldout_records) >= MIN_INDEPENDENT_SAMPLES

    # Zero leakage between development and held-out sets
    leakage = check_dataset_leakage(dev_records, heldout_records)
    assert leakage["leakage_detected"] is False

    # All 8 required domains represented in held-out dataset
    domains = {r["domain"] for r in heldout_records}
    expected_domains = {
        "healthcare",
        "ecommerce",
        "education",
        "finance",
        "saas",
        "event_management",
        "mobile_applications",
        "enterprise_software",
    }
    assert expected_domains.issubset(domains)

    # Held-out records honestly marked as synthetic awaiting human review
    for rec in heldout_records:
        assert rec["dataset_type"] == "held_out"
        assert rec["review_status"] == "awaiting_human_review"
        assert rec["reviewed_by"] is None
        text = rec["text"]
        exp = rec["expected"]
        for phrase in exp.get("confirmed", []):
            assert match_evidence_span(text, phrase) is not None, f"{rec['id']}: confirmed '{phrase}' not verbatim"
        for item in exp.get("unclear", []):
            assert match_evidence_span(text, item["evidence"]) is not None, f"{rec['id']}: unclear '{item['evidence']}' not verbatim"
        for pair in exp.get("conflicts", []):
            for p in pair:
                assert match_evidence_span(text, p) is not None, f"{rec['id']}: conflict '{p}' not verbatim"
        for p in exp.get("pending", []):
            assert match_evidence_span(text, p) is not None, f"{rec['id']}: pending '{p}' not verbatim"

    # Leakage detector raises ValueError when a duplicate text or duplicate ID is injected
    with pytest.raises(ValueError, match="leakage"):
        check_dataset_leakage(dev_records, [dev_records[0]])
    dup_text_only = [{**heldout_records[0], "id": "HO-999", "text": dev_records[0]["text"].upper()}]
    with pytest.raises(ValueError, match="leakage"):
        check_dataset_leakage(dev_records, dup_text_only)


def test_precision_recall_f1_math_and_zero_denominator_safety():
    # Standard case: TP=6, FP=2, FN=4 -> P=0.75, R=0.60, F1=0.6667
    res = compute_prf1(tp=6, fp=2, fn=4)
    assert res["precision"] == 0.75
    assert res["recall"] == 0.6
    assert res["f1"] == round((2 * 0.75 * 0.6) / (0.75 + 0.6), 4)
    assert res["undefined_reason"] is None

    # Zero predicted (TP=0, FP=0, FN=3) -> Precision undefined, Recall=0.0, F1 undefined
    no_pred = compute_prf1(tp=0, fp=0, fn=3)
    assert no_pred["precision"] is None
    assert no_pred["recall"] == 0.0
    assert no_pred["f1"] is None
    assert "Precision undefined" in (no_pred["undefined_reason"] or "")

    # Zero ground truth (TP=0, FP=2, FN=0) -> Precision=0.0, Recall undefined, F1 undefined
    no_gold = compute_prf1(tp=0, fp=2, fn=0)
    assert no_gold["precision"] == 0.0
    assert no_gold["recall"] is None
    assert no_gold["f1"] is None
    assert "Recall undefined" in (no_gold["undefined_reason"] or "")

    # Both zero (TP=0, FP=0, FN=0) -> all None with explanation
    all_zero = compute_prf1(tp=0, fp=0, fn=0)
    assert all_zero["precision"] is None
    assert all_zero["recall"] is None
    assert all_zero["f1"] is None
    assert all_zero["undefined_reason"]


def test_empty_and_small_dataset_handling_marks_insufficient_evaluation_data(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    empty_file = tmp_path / "empty.jsonl"
    empty_file.write_text("", encoding="utf-8")
    out_empty = tmp_path / "empty_out.json"

    res_empty = run_evaluation(
        testset_path=empty_file,
        output_path=out_empty,
        dataset_type="held_out",
        mode="both",
    )
    rep_empty = res_empty["report"]
    assert rep_empty["testset_size"] == 0
    assert rep_empty["insufficient_evaluation_data"] is True
    assert rep_empty["summary"]["first_pass"]["evidence_validity"]["rate"] is None
    assert rep_empty["summary"]["first_pass"]["confirmed_prf1"]["precision"] is None
    assert rep_empty["summary"]["first_pass"]["unclear_prf1"]["recall"] is None

    # Small held-out set (< MIN_INDEPENDENT_SAMPLES) also flags insufficient_evaluation_data=True
    small_file = tmp_path / "small_heldout.jsonl"
    small_rec = {
        "id": "SM-1",
        "category": "vague_wording",
        "text": "Build a portal. The application should be scalable.",
        "expected": {
            "confirmed": ["portal"],
            "unclear": [{"evidence": "scalable", "tag": "Missing Metric"}],
            "missing_topics": ["budget"],
            "conflicts": [],
            "pending": [],
            "must_not_confirm": [],
        },
    }
    small_file.write_text(json.dumps(small_rec) + "\n", encoding="utf-8")
    res_small = run_evaluation(
        testset_path=small_file,
        output_path=tmp_path / "small_out.json",
        dataset_type="held_out",
        mode="both",
    )
    assert res_small["report"]["insufficient_evaluation_data"] is True


def test_evaluation_results_are_reproducible_with_version_metadata(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    fixture = tmp_path / "repro.jsonl"
    recs = [
        {
            "id": "RP-1",
            "category": "subjective_quality",
            "text": "Build a portal. The application should be scalable and user-friendly.",
            "expected": {
                "confirmed": ["portal"],
                "unclear": [
                    {"evidence": "scalable", "tag": "Missing Metric"},
                    {"evidence": "user-friendly", "tag": "Subjective Adjective"},
                ],
                "missing_topics": ["budget"],
                "conflicts": [],
                "pending": [],
                "must_not_confirm": ["mobile app"],
            },
        }
    ]
    fixture.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")

    run1 = run_evaluation(testset_path=fixture, output_path=tmp_path / "r1.json", mode="both")["report"]
    run2 = run_evaluation(testset_path=fixture, output_path=tmp_path / "r2.json", mode="both")["report"]

    assert run1["prompt_version"] == PROMPT_VERSION
    assert run1["rules_version"] == RULES_VERSION
    assert run1["dataset_sha256"] == run2["dataset_sha256"]
    assert run1["summary"] == run2["summary"]
    assert run1["per_category"] == run2["per_category"]
    assert run1["pass_comparison"] == run2["pass_comparison"]
