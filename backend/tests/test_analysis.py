"""Backend tests for POST /api/analyze, Gemini integration, fallback, and validation."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app
from app.schemas.analysis import (
    AnalyzeResponse,
    RawAnalysisOutput,
    RawConfirmedItem,
    RawMissingItem,
    RawQuestionItem,
    RawUnclearItem,
)
from app.services.analysis_pipeline import run_analysis_pipeline, verify_and_normalize_analysis

client = TestClient(app)

SAMPLE_BAKERY_TEXT = (
    "I need a modern website for my bakery. It should look beautiful and be simple to use. "
    "Add a simple login system. The website should be ready ASAP. We want to launch next week. "
    "Actually, our launch date is June 15. Customers should be able to see our bakery products. "
    "Make sure everything works perfectly."
)


def _make_settings(api_key: str = "") -> Settings:
    return Settings(
        gemini_api_key=api_key,
        gemini_model="gemini-2.5-flash",
        gemini_timeout_seconds=10.0,
        allowed_origins=["http://localhost:5173"],
        max_input_length=50000,
        log_level="INFO",
    )


def test_health_endpoint():
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["service"] == "BriefReady API"


def test_unified_frontend_served_from_root():
    res = client.get("/")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert "BriefReady" in res.text

    missing_api = client.get("/api/does-not-exist")
    assert missing_api.status_code == 404


def test_empty_and_whitespace_input_rejected():
    for bad in ("", "   \n\t  "):
        res = client.post("/api/analyze", json={"text": bad})
        assert res.status_code == 422
        assert "detail" in res.json()


def test_oversized_input_rejected():
    res = client.post("/api/analyze", json={"text": "a" * 50005})
    assert res.status_code == 413


def test_valid_gemini_response_parsing_and_offset_computation():
    mock_ai_json = {
        "confirmed": [
            {
                "id": "C1",
                "requirement": "Build a website for a bakery",
                "evidence_phrase": "website for my bakery",
                "approved": True,  # Server MUST ignore this and force approved=False
            },
            {
                "id": "C2",
                "requirement": "Hallucinated mobile app",
                "evidence_phrase": "native iOS bakery app",  # Does not exist -> dropped!
            },
        ],
        "unclear": [
            {
                "id": "U1",
                "requirement": "Modern visual aesthetic",
                "evidence_phrase": "MODERN",  # Case mismatch -> must match "modern"
                "ambiguity_tag": "Subjective Adjective",
                "explanation": "Visual style is subjective.",
            },
            {
                "id": "U2",
                "requirement": "Conflicting launch timeline",
                "evidence_phrase": "launch next week",
                "ambiguity_tag": "Contradiction",
                "explanation": "Conflicts with June 15 launch date.",
            },
        ],
        "missing": [
            {
                "id": "M1",
                "decision": "Required website pages",
                "why_it_matters": "Page count determines scope.",
            }
        ],
        "questions": [
            {
                "id": "Q1",
                "question": "What does modern mean to you?",
                "related_item_id": "U1",
                "priority": 4,
                "reason": "Subjective design wording.",
                "category": "Subjective Adjective",
            },
            {
                "id": "Q2",
                "question": "Should we launch next week or June 15?",
                "related_item_id": "U2",
                "priority": 2,  # Contradiction must be promoted to priority 1 & sorted first
                "reason": "Conflicting dates.",
                "category": "Contradiction",
            },
            {
                "id": "Q3",
                "question": "Question tied to hallucinated item",
                "related_item_id": "C2",  # C2 was dropped -> Q3 must be cleaned up
                "priority": 3,
                "reason": "Should be removed.",
                "category": "Clarification",
            },
        ],
    }

    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = SimpleNamespace(
        text=json.dumps(mock_ai_json)
    )

    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_client):
        result = run_analysis_pipeline(SAMPLE_BAKERY_TEXT, _make_settings(api_key="test-fake-key"))

    assert isinstance(result, AnalyzeResponse)
    assert result.analysis_mode == "gemini"
    assert result.original_text == SAMPLE_BAKERY_TEXT
    assert result.dropped_count == 1
    assert len(result.confirmed) == 1
    assert result.confirmed[0].approved is False
    assert (
        SAMPLE_BAKERY_TEXT[result.confirmed[0].start : result.confirmed[0].end]
        == "website for my bakery"
    )
    assert len(result.unclear) == 2
    assert SAMPLE_BAKERY_TEXT[result.unclear[0].start : result.unclear[0].end] == "modern"
    # Contradiction question must be sorted first with priority 1, hallucinated Q3 dropped,
    # and every remaining U# and M# guaranteed a linked question with dense P1..PN priorities
    assert len(result.questions) >= 2
    assert result.questions[0].category == "Contradiction"
    assert result.questions[0].priority == 1
    assert [q.priority for q in result.questions] == list(range(1, len(result.questions) + 1))
    linked_ids = {q.related_item_id for q in result.questions}
    for u in result.unclear:
        assert u.id in linked_ids
    for m in result.missing:
        assert m.id in linked_ids


def test_missing_api_key_triggers_fallback_with_valid_shape():
    result = run_analysis_pipeline(SAMPLE_BAKERY_TEXT, _make_settings(api_key=""))
    assert result.analysis_mode == "fallback"
    assert result.fallback_reason is not None
    assert result.original_text == SAMPLE_BAKERY_TEXT
    assert result.dropped_count == 0
    assert len(result.confirmed) >= 2
    assert all(c.approved is False for c in result.confirmed)


def test_gemini_api_failure_triggers_fallback():
    fake_client = MagicMock()
    fake_client.models.generate_content.side_effect = RuntimeError("Network failure")

    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_client):
        result = run_analysis_pipeline(SAMPLE_BAKERY_TEXT, _make_settings(api_key="test-fake-key"))

    assert result.analysis_mode == "fallback"
    assert len(result.unclear) > 0
    assert result.original_text == SAMPLE_BAKERY_TEXT


def test_invalid_gemini_json_triggers_fallback():
    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = SimpleNamespace(
        text="{ not valid json at all"
    )

    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_client):
        result = run_analysis_pipeline(SAMPLE_BAKERY_TEXT, _make_settings(api_key="test-fake-key"))

    assert result.analysis_mode == "fallback"
    assert "malformed JSON" in (result.fallback_reason or "")


def test_invalid_gemini_schema_triggers_fallback():
    bad_schema_payload = {
        "confirmed": [],
        "unclear": [
            {
                "id": "U1",
                "requirement": "Invalid tag",
                "evidence_phrase": "modern",
                "ambiguity_tag": "Made Up Invalid Tag",  # Fails Literal validation
                "explanation": "Should fail Pydantic.",
            }
        ],
        "missing": [],
        "questions": [],
    }
    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = SimpleNamespace(
        text=json.dumps(bad_schema_payload)
    )

    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_client):
        result = run_analysis_pipeline(SAMPLE_BAKERY_TEXT, _make_settings(api_key="test-fake-key"))

    assert result.analysis_mode == "fallback"


def test_sample_bakery_fallback_detects_all_four_ambiguity_tags_and_contradiction_priority():
    with patch("app.routes.analyze.get_settings", return_value=_make_settings(api_key="")):
        res = client.post("/api/analyze", json={"text": SAMPLE_BAKERY_TEXT})

    assert res.status_code == 200
    data = res.json()
    assert data["analysis_mode"] == "fallback"
    assert data["original_text"] == SAMPLE_BAKERY_TEXT
    assert data["dropped_count"] == 0

    tags_found = {item["ambiguity_tag"] for item in data["unclear"]}
    assert "Subjective Adjective" in tags_found
    assert "Missing Metric" in tags_found
    assert "Hidden Scope Multiplier" in tags_found
    assert "Contradiction" in tags_found

    # Every Confirmed and Unclear item has exact original offsets
    for item in data["confirmed"]:
        assert item["approved"] is False
        assert SAMPLE_BAKERY_TEXT[item["start"] : item["end"]] == item["evidence_phrase"]
    for item in data["unclear"]:
        assert SAMPLE_BAKERY_TEXT[item["start"] : item["end"]] == item["evidence_phrase"]

    # Missing items have no fabricated evidence
    assert len(data["missing"]) >= 2
    for m in data["missing"]:
        assert "evidence_phrase" not in m
        assert "start" not in m
        assert "end" not in m

    # Contradiction questions come first
    assert data["questions"][0]["category"] == "Contradiction"
    assert data["questions"][0]["priority"] == 1


def test_single_message_and_multi_message_conversations():
    single = "We need a portfolio website for our design studio. Make it clean and fast."
    res_single = client.post("/api/analyze", json={"text": single})
    assert res_single.status_code == 200
    body_single = res_single.json()
    assert body_single["original_text"] == single
    assert any(u["ambiguity_tag"] == "Subjective Adjective" for u in body_single["unclear"])
    assert any(u["ambiguity_tag"] == "Missing Metric" for u in body_single["unclear"])

    multi = (
        "Sarah: Hi! We need an online store for our coffee roastery.\n"
        "Sarah: Our budget is $3,000 and we want to launch next week.\n"
        "Mark: Actually, let's set the budget to $5,000 and launch on July 20.\n"
        "Sarah: Also add a simple login and customers should be able to browse our products."
    )
    res_multi = client.post("/api/analyze", json={"text": multi})
    assert res_multi.status_code == 200
    body_multi = res_multi.json()
    assert body_multi["original_text"] == multi
    contradictions = [u for u in body_multi["unclear"] if u["ambiguity_tag"] == "Contradiction"]
    assert len(contradictions) >= 2
    assert body_multi["questions"][0]["category"] == "Contradiction"


def test_dropped_evidence_counting():
    raw = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="Bakery site", evidence_phrase="bakery website"),
            RawConfirmedItem(id="C2", requirement="Fake 1", evidence_phrase="nonexistent phrase"),
        ],
        unclear=[
            RawUnclearItem(
                id="U1",
                requirement="Fake 2",
                evidence_phrase="another hallucination",
                ambiguity_tag="Subjective Adjective",
                explanation="Does not exist",
            )
        ],
        missing=[],
        questions=[
            RawQuestionItem(
                id="Q1",
                question="About fake U1",
                related_item_id="U1",
                priority=3,
                reason="Test",
                category="Subjective Adjective",
            )
        ],
    )
    res = verify_and_normalize_analysis(
        "I want a bakery website with a $2,000 budget.", raw, analysis_mode="gemini"
    )
    assert res.dropped_count == 2
    assert len(res.confirmed) == 1
    assert len(res.unclear) == 0
    assert len(res.questions) == 0


def test_combined_missing_items_split_capped_at_six_and_all_open_items_get_dense_priorities():
    raw = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="Yoga studio website", evidence_phrase="yoga studio"),
        ],
        unclear=[
            RawUnclearItem(
                id="U1",
                requirement="Modern design",
                evidence_phrase="modern",
                ambiguity_tag="Subjective Adjective",
                explanation="Subjective aesthetic term.",
            ),
            RawUnclearItem(
                id="U2",
                requirement="Urgent delivery",
                evidence_phrase="ASAP",
                ambiguity_tag="Missing Metric",
                explanation="No concrete deadline.",
            ),
        ],
        missing=[
            RawMissingItem(
                id="M1",
                decision="Class schedules, booking systems, or payment processing needs",
                why_it_matters="Affects backend and integration scope.",
            ),
            RawMissingItem(
                id="M2",
                decision="Required website pages",
                why_it_matters="Determines page count.",
            ),
            RawMissingItem(
                id="M3",
                decision="Content ownership",
                why_it_matters="Determines who writes copy and provides photos.",
            ),
            RawMissingItem(
                id="M4",
                decision="Hosting preference",
                why_it_matters="Affects deployment.",
            ),
            RawMissingItem(
                id="M5",
                decision="Analytics tracking",
                why_it_matters="Optional telemetry.",
            ),
        ],
        # Intentionally omit almost all questions so post-validation must synthesize them!
        questions=[],
    )

    text = "Hi, we run a small yoga studio and need a modern website ASAP."
    res = verify_and_normalize_analysis(text, raw, analysis_mode="gemini")

    # Max 6 missing items, split cleanly, budget included
    assert len(res.missing) <= 6
    assert any("budget" in m.decision.lower() for m in res.missing)
    for m in res.missing:
        assert "," not in m.decision
        assert " or " not in m.decision.lower()
        assert " and " not in m.decision.lower()

    # Every U# and M# has at least one linked question
    linked = {q.related_item_id for q in res.questions}
    for u in res.unclear:
        assert u.id in linked
    for m in res.missing:
        assert m.id in linked

    # Dense sequential priorities P1..PN with no gaps:
    # No contradictions -> P1 is Budget, then scope/cost items, then Subjective Adjective last
    assert [q.priority for q in res.questions] == list(range(1, len(res.questions) + 1))
    assert "budget" in res.questions[0].question.lower()
    assert res.questions[-1].category == "Subjective Adjective"


def test_question_quality_dedupes_design_splits_hosting_domain_blocks_templates_and_supports_pending_dependencies():
    text = (
        "Please build a 4-page portfolio website (Home, About, Projects, Contact) in React. "
        "I'll send the content and photos by 5 January, and the site must go live by 20 January. "
        "Contact form should email me at the address I give you."
    )
    raw = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="4-page portfolio website in React", evidence_phrase="4-page portfolio website"),
        ],
        unclear=[
            RawUnclearItem(
                id="U1",
                requirement="Destination email address pending",
                evidence_phrase="the address I give you",
                ambiguity_tag="Pending Dependency",
                explanation="Recipient email has not been provided yet.",
            ),
            RawUnclearItem(
                id="U2",
                requirement="Content and photos format pending",
                evidence_phrase="I'll send the content and photos",
                ambiguity_tag="Pending Dependency",
                explanation="Format of incoming text and photos is unknown.",
            ),
        ],
        missing=[
            RawMissingItem(id="M1", decision="Design assets", why_it_matters="Visual styling."),
            RawMissingItem(id="M2", decision="Branding", why_it_matters="Brand colours and logo."),
            RawMissingItem(id="M3", decision="Hosting and domain", why_it_matters="Deployment setup."),
        ],
        questions=[
            RawQuestionItem(
                id="Q1",
                question="Could you clarify your decision regarding design assets?",
                related_item_id="M1",
                priority=1,
                reason="Template wording must be replaced.",
                category="Missing Decision",
            ),
            RawQuestionItem(
                id="Q2",
                question="Do you have branding guidelines?",
                related_item_id="M2",
                priority=2,
                reason="Duplicate of M1 after merge.",
                category="Missing Decision",
            ),
        ],
    )

    res = verify_and_normalize_analysis(text, raw, analysis_mode="gemini")

    # Design assets + Branding merged into ONE "Design direction" item
    design_items = [m for m in res.missing if m.decision == "Design direction"]
    assert len(design_items) == 1

    # Hosting and domain split into TWO separate Missing items
    assert any(m.decision == "Website hosting" for m in res.missing)
    assert any(m.decision == "Domain name and DNS" for m in res.missing)

    # Zero template wording anywhere in questions
    for q in res.questions:
        assert "clarify your decision regarding" not in q.question.lower()

    # Pending Dependencies preserved and linked to concrete questions
    assert any(u.ambiguity_tag == "Pending Dependency" for u in res.unclear)
    assert any("email address" in q.question.lower() for q in res.questions)
    assert any("format" in q.question.lower() for q in res.questions)
    assert any("hosting" in q.question.lower() or "hosted" in q.question.lower() for q in res.questions)
    assert any("domain" in q.question.lower() and "dns" in q.question.lower() for q in res.questions)
    assert [q.priority for q in res.questions] == list(range(1, len(res.questions) + 1))


def test_never_empty_pending_dependency_check_regenerates_when_gemini_returns_empty_unclear():
    text = (
        "Build a 4-page site in React. I'll send the content next week. "
        "Send contact form replies to the address I give you. For the logo, I'll share it soon."
    )
    empty_unclear_response = {
        "confirmed": [
            {"id": "C1", "requirement": "4-page React site", "evidence_phrase": "4-page site in React"}
        ],
        "unclear": [],
        "missing": [],
        "questions": [],
    }
    regenerated_response = {
        "confirmed": [
            {"id": "C1", "requirement": "4-page React site", "evidence_phrase": "4-page site in React"}
        ],
        "unclear": [
            {
                "id": "U1",
                "requirement": "Content promised later",
                "evidence_phrase": "I'll send the content next week",
                "ambiguity_tag": "Pending Dependency",
                "explanation": "Content format and delivery are pending.",
            }
            # Deliberately still missing "the address I give you" and "I'll share it" to verify fallback enforcement too
        ],
        "missing": [],
        "questions": [],
    }

    fake_client = MagicMock()
    fake_client.models.generate_content.side_effect = [
        SimpleNamespace(text=json.dumps(empty_unclear_response)),
        SimpleNamespace(text=json.dumps(regenerated_response)),
    ]

    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_client):
        res = run_analysis_pipeline(
            text, _make_settings(api_key="test-fake-key"), include_verification=False
        )

    # Must have regenerated once (2 Gemini calls total)
    assert fake_client.models.generate_content.call_count == 2
    assert res.analysis_mode == "gemini"
    # Unclear list MUST NOT be empty and MUST cover all three promises as Pending Dependency
    pending = [u for u in res.unclear if u.ambiguity_tag == "Pending Dependency"]
    assert len(pending) == 3
    phrases = " | ".join(u.evidence_phrase.lower() for u in pending)
    assert "i'll send the content" in phrases
    assert "the address i give you" in phrases
    assert "i'll share it" in phrases
    # Every Pending Dependency has a linked question
    linked = {q.related_item_id for q in res.questions}
    for u in pending:
        assert u.id in linked


def test_priority_order_budget_then_scope_then_pending_then_hosting_domain_and_consequence_reasons():
    text = (
        "Please build a 4-page portfolio website (Home, About, Projects, Contact) in React. "
        "I'll send the content and photos by 5 January, and the site must go live by 20 January. "
        "Contact form should email me at the address I give you."
    )
    raw = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(
                id="C1",
                requirement="Contact form that emails the client",
                evidence_phrase="Contact form should email me",
            ),
        ],
        unclear=[
            RawUnclearItem(
                id="U1",
                requirement="Content and photos delivery pending",
                evidence_phrase="I'll send the content and photos by 5 January",
                ambiguity_tag="Pending Dependency",
                explanation="Format, delivery method, and photo readiness are unspecified.",
            ),
            RawUnclearItem(
                id="U2",
                requirement="Contact form email address pending",
                evidence_phrase="at the address I give you",
                ambiguity_tag="Pending Dependency",
                explanation="Recipient email is not provided yet.",
            ),
        ],
        missing=[
            RawMissingItem(id="M1", decision="Website hosting", why_it_matters="Deployment choice."),
            RawMissingItem(id="M2", decision="Domain name and DNS", why_it_matters="Live URL setup."),
            RawMissingItem(id="M3", decision="Design direction", why_it_matters="Visual design scope."),
        ],
        questions=[
            RawQuestionItem(
                id="Q1",
                question="Where should the site be hosted?",
                related_item_id="M1",
                priority=1,
                reason="Clarifies the missing hosting preference.",  # Weak reason -> must be upgraded!
                category="Missing Decision",
            ),
            RawQuestionItem(
                id="Q2",
                question="Do you already own a domain name, and who will manage its DNS?",
                related_item_id="M2",
                priority=2,
                reason="Identifies the domain setup.",  # Weak reason -> must be upgraded!
                category="Missing Decision",
            ),
            RawQuestionItem(
                id="Q3",
                question="Do you have a logo, colours or brand guidelines I should follow?",
                related_item_id="M3",
                priority=3,
                reason="Clarifies the visual design direction.",  # Weak reason -> must be upgraded!
                category="Missing Decision",
            ),
        ],
    )

    res = verify_and_normalize_analysis(text, raw, analysis_mode="gemini")
    # Priority order: P1 Budget -> P2 Design (scope/cost) -> P3/P4 Pending Dependencies -> P5 Hosting -> P6 Domain
    qs = res.questions
    assert [q.priority for q in qs] == [1, 2, 3, 4, 5, 6]
    assert "budget" in qs[0].question.lower()
    assert "logo" in qs[1].question.lower() or "design" in qs[1].question.lower()
    assert qs[2].category == "Pending Dependency"
    assert qs[3].category == "Pending Dependency"
    assert "hosted" in qs[4].question.lower()
    assert "domain" in qs[5].question.lower() and "dns" in qs[5].question.lower()

    # None of the reasons may be lazy restatements like "Clarifies the missing..."
    for q in qs:
        assert not q.reason.lower().startswith("clarifies the missing")
        assert not q.reason.lower().startswith("identifies the")
        assert not q.reason.lower().startswith("clarifies the visual")


def test_indian_currency_formats_recognized_and_non_budget_prices_ignored():
    from app.utils.budget_detector import find_conflicting_budgets, has_explicit_budget

    budget_inputs = [
        "Our budget is ₹50,000 for this website.",
        "We have INR 75,000 allocated.",
        "Maximum spend is Rs. 40,000.",
        "Target budget is Rs 1.5 lakh.",
        "Around ₹25k for the site.",
        "We can spend 50k INR total.",
        "Budget range is ₹30,000–₹50,000.",
        "Project cost cap is ₹1,50,000.",
        "Enterprise rebuild budget is ₹1.2 crore.",
    ]
    for sample in budget_inputs:
        assert has_explicit_budget(sample) is True, f"Failed to detect budget in: {sample}"
        res = run_analysis_pipeline(sample, _make_settings(api_key=""))
        assert not any(
            "budget" in m.decision.lower() for m in res.missing
        ), f"False Missing budget injected for: {sample}"

    # Single range or equivalent restatement must NOT trigger conflict
    assert find_conflicting_budgets("Our budget is ₹30,000–₹50,000.") == []
    assert find_conflicting_budgets("Budget is ₹50,000. Yes, 50k INR total.") == []

    # Non-budget product / class pricing must NOT suppress Missing project budget
    non_budget = "I run a yoga studio and need a website. We charge ₹500 per class and ₹2,000 per month membership."
    assert has_explicit_budget(non_budget) is False
    res_nb = run_analysis_pipeline(non_budget, _make_settings(api_key=""))
    assert any("budget" in m.decision.lower() for m in res_nb.missing)


def test_conflicting_inr_budgets_detected_with_single_consolidated_question():
    text = (
        "Client: We need a website for our studio. Our budget is Rs. 1.5 lakh.\n"
        "Partner: Actually, let's cap the budget at ₹75,000."
    )
    res = run_analysis_pipeline(text, _make_settings(api_key=""))
    budget_contras = [u for u in res.unclear if u.ambiguity_tag == "Contradiction"]
    assert len(budget_contras) == 2
    assert {text[u.start : u.end] for u in budget_contras} == {"Rs. 1.5 lakh", "₹75,000"}

    # Exactly ONE consolidated P1 contradiction question covering both U# IDs
    contra_qs = [q for q in res.questions if q.category == "Contradiction"]
    assert len(contra_qs) == 1
    assert contra_qs[0].priority == 1
    assert set(contra_qs[0].related_item_ids) == {u.id for u in budget_contras}
    # Budget was stated (albeit conflicting), so no duplicate Missing budget item
    assert not any("budget" in m.decision.lower() for m in res.missing)


def test_confirmed_website_deliverables_not_suppressed_by_subjective_modifiers():
    cases = [
        ("I need a new website.", False),
        ("I need a modern website.", True),
        ("We need a professional website.", True),
        ("Build a website for our yoga studio.", False),
    ]
    for text, expect_subjective in cases:
        res = run_analysis_pipeline(text, _make_settings(api_key=""))
        assert len(res.confirmed) >= 1, f"Missing confirmed deliverable for: {text}"
        assert any("website" in c.requirement.lower() for c in res.confirmed)
        for c in res.confirmed:
            assert c.approved is False
            assert text[c.start : c.end] == c.evidence_phrase
        if expect_subjective:
            assert any(u.ambiguity_tag == "Subjective Adjective" for u in res.unclear)


def test_yoga_studio_no_assumed_booking_or_payment_and_no_duplicate_design_questions():
    yoga_text = (
        "I run a small yoga studio and need a new website. "
        "It should look modern, clean and professional. Please get it done ASAP."
    )
    res = run_analysis_pipeline(yoga_text, _make_settings(api_key=""))

    # Confirmed: high-level website deliverable, zero unsupported features
    assert len(res.confirmed) == 1
    assert "website" in res.confirmed[0].requirement.lower()
    assert yoga_text[res.confirmed[0].start : res.confirmed[0].end] == res.confirmed[0].evidence_phrase

    # Unclear: grouped subjective adjectives + ASAP deadline
    tags = {u.ambiguity_tag for u in res.unclear}
    assert "Subjective Adjective" in tags
    assert "Missing Metric" in tags
    assert any(u.evidence_phrase == "ASAP" for u in res.unclear)
    assert any("modern, clean and professional" == u.evidence_phrase for u in res.unclear)

    # Missing: neutral decisions only — NO assumed booking, payments, or class schedules
    missing_decisions = " | ".join(m.decision.lower() for m in res.missing)
    assert "booking" not in missing_decisions
    assert "payment" not in missing_decisions
    assert "schedule" not in missing_decisions
    assert any("page" in m.decision.lower() for m in res.missing)
    assert any("functionality" in m.decision.lower() for m in res.missing)

    # Only ONE visual/design question total (no 3x/4x duplication)
    design_qs = [
        q
        for q in res.questions
        if any(k in q.question.lower() for k in ("reference", "brand", "modern", "clean", "professional", "logo"))
    ]
    assert len(design_qs) == 1
    assert [q.priority for q in res.questions] == list(range(1, len(res.questions) + 1))


def test_grouped_subjective_adjectives_and_design_missing_consolidate_to_one_question():
    text = "I need a website. It should be modern, clean, and professional."
    raw = RawAnalysisOutput(
        confirmed=[RawConfirmedItem(id="C1", requirement="Website", evidence_phrase="website")],
        unclear=[
            RawUnclearItem(id="U1", requirement="Modern look", evidence_phrase="modern", ambiguity_tag="Subjective Adjective", explanation="Subjective."),
            RawUnclearItem(id="U2", requirement="Clean look", evidence_phrase="clean", ambiguity_tag="Subjective Adjective", explanation="Subjective."),
            RawUnclearItem(id="U3", requirement="Professional look", evidence_phrase="professional", ambiguity_tag="Subjective Adjective", explanation="Subjective."),
        ],
        missing=[
            RawMissingItem(id="M1", decision="Design direction", why_it_matters="Determines visual design hours."),
        ],
        questions=[],
    )
    res = verify_and_normalize_analysis(text, raw, analysis_mode="gemini")
    design_qs = [
        q
        for q in res.questions
        if q.category == "Subjective Adjective" or "brand" in q.question.lower() or "logo" in q.question.lower()
    ]
    assert len(design_qs) == 1
    covered = set(design_qs[0].related_item_ids)
    assert {"U1", "U2", "U3"}.issubset(covered)


def test_single_question_for_paired_contradictions_in_deadline_and_tech():
    text = (
        "Our budget is ₹25,000. The website should be ready within 10 days. "
        "Actually, we may need 30 days."
    )
    res = run_analysis_pipeline(text, _make_settings(api_key=""))
    contra_items = [u for u in res.unclear if u.ambiguity_tag == "Contradiction"]
    assert len(contra_items) == 2
    contra_qs = [q for q in res.questions if q.category == "Contradiction"]
    assert len(contra_qs) == 1
    assert contra_qs[0].priority == 1
    assert set(contra_qs[0].related_item_ids) == {u.id for u in contra_items}
    assert not any("budget" in m.decision.lower() for m in res.missing)


def test_compound_missing_phrases_protected_and_copywriting_classified_correctly():
    from app.services.analysis_pipeline import _canonical_missing_group, _split_combined_decision

    assert _split_combined_decision("Terms and conditions page") == ["Terms and conditions page"]
    assert _split_combined_decision("Content and photo ownership") == ["Content and photo ownership"]
    assert _split_combined_decision("iOS and Android support") == ["iOS and Android support"]
    assert _split_combined_decision("Search and filter functionality") == ["Search and filter functionality"]

    # Genuine independent list still splits cleanly
    assert _split_combined_decision("Hosting and domain") == ["Hosting", "Domain"]
    assert len(_split_combined_decision("Class schedules, booking systems, or payment processing needs")) == 3

    # Landing page copywriting maps to content_ownership, NOT required pages
    assert _canonical_missing_group("Landing page copywriting") == ("content_ownership", "Content ownership")
    assert _canonical_missing_group("Homepage hero photography") == ("content_ownership", "Content ownership")

    # Non-web project must not inject Website hosting / Domain name and DNS
    non_web = "We need a Python CLI script to parse CSV invoices. Budget is ₹15,000."
    res_nw = run_analysis_pipeline(non_web, _make_settings(api_key=""))
    assert not any("hosting" in m.decision.lower() or "domain" in m.decision.lower() for m in res_nw.missing)


def test_multi_message_repeated_phrases_and_tech_contradiction():
    text = (
        "Alice: We need a website built in React.\n"
        "Bob: Actually, let's build the website in WordPress instead.\n"
        "Alice: Make sure it is 4 pages.\n"
        "Bob: Wait, we need 10 pages for all services."
    )
    res = run_analysis_pipeline(text, _make_settings(api_key=""))
    contra_qs = [q for q in res.questions if q.category == "Contradiction"]
    assert len(contra_qs) == 2
    assert any("react" in q.question.lower() and "wordpress" in q.question.lower() for q in contra_qs)
    assert any("4 pages" in q.question.lower() and "10 pages" in q.question.lower() for q in contra_qs)
    # Every contradiction highlight slices exact original text
    for u in res.unclear:
        assert text[u.start : u.end] == u.evidence_phrase


def test_gemini_structured_output_config_and_retry_behavior():
    from google.genai import errors as genai_errors
    from app.services.gemini_analyzer import MAX_OUTPUT_TOKENS, analyze_with_gemini

    valid_payload = {
        "confirmed": [{"id": "C1", "requirement": "Build website", "evidence_phrase": "new website"}],
        "unclear": [],
        "missing": [],
        "questions": [],
    }

    # 1. Verify structured response config + retry success after 1 malformed JSON response
    fake_client = MagicMock()
    fake_client.models.generate_content.side_effect = [
        SimpleNamespace(text="{ malformed json"),
        SimpleNamespace(text=json.dumps(valid_payload)),
    ]
    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_client):
        res = run_analysis_pipeline(
            "I need a new website.", _make_settings(api_key="test-key"), include_verification=False
        )

    assert res.analysis_mode == "gemini"
    assert fake_client.models.generate_content.call_count == 2
    call_kwargs = fake_client.models.generate_content.call_args_list[0].kwargs
    cfg = call_kwargs["config"]
    assert cfg.response_mime_type == "application/json"
    assert cfg.response_schema is RawAnalysisOutput
    assert cfg.max_output_tokens == MAX_OUTPUT_TOKENS
    assert cfg.temperature == 0.1

    # 2. Verify retry exhaustion falls back cleanly after exactly 2 attempts (1 initial + 1 retry)
    fake_fail = MagicMock()
    fake_fail.models.generate_content.side_effect = RuntimeError("Temporary 503 outage")
    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_fail), patch(
        "app.services.gemini_analyzer.time.sleep"
    ):
        res_fb = run_analysis_pipeline(
            "I need a new website.", _make_settings(api_key="test-key"), include_verification=False
        )
    assert res_fb.analysis_mode == "fallback"
    assert fake_fail.models.generate_content.call_count == 2

    # 3. Verify permanent HTTP 401/403/404 errors are NOT retried (fail fast in 1 attempt)
    perm_exc = genai_errors.ClientError(401, {"error": {"message": "Invalid API key", "status": "UNAUTHENTICATED"}})
    fake_perm = MagicMock()
    fake_perm.models.generate_content.side_effect = perm_exc
    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_perm):
        res_perm = run_analysis_pipeline(
            "I need a new website.", _make_settings(api_key="bad-key"), include_verification=False
        )
    assert res_perm.analysis_mode == "fallback"
    assert fake_perm.models.generate_content.call_count == 1


def test_dropped_raw_ids_never_collide_with_renumbered_survivors():
    # Case 1: Dropped M1 (explicit INR budget) + surviving M2 renumbered to M1
    raw_m = RawAnalysisOutput(
        confirmed=[RawConfirmedItem(id="C1", requirement="Budget ₹50,000", evidence_phrase="₹50,000")],
        unclear=[],
        missing=[
            RawMissingItem(id="M1", decision="Project budget", why_it_matters="Determines scope."),
            RawMissingItem(id="M2", decision="Required website pages", why_it_matters="Page count sets effort."),
        ],
        questions=[
            RawQuestionItem(
                id="Q1",
                question="What is your target budget?",
                related_item_id="M1",
                priority=1,
                reason="Budget determines feasible scope.",
                category="Missing Decision",
            ),
            RawQuestionItem(
                id="Q2",
                question="Which exact pages do you need at launch?",
                related_item_id="M2",
                priority=2,
                reason="Page count changes layout and QA hours.",
                category="Missing Decision",
            ),
        ],
    )
    res_m = verify_and_normalize_analysis("Our budget is ₹50,000 for a website.", raw_m, analysis_mode="gemini")
    assert [(m.id, m.decision) for m in res_m.missing] == [("M1", "Required website pages")]
    assert len(res_m.questions) == 1
    assert res_m.questions[0].related_item_id == "M1"
    assert res_m.questions[0].related_item_ids == ["M1"]
    assert "pages" in res_m.questions[0].question.lower()

    # Case 2: Dropped U1 (hallucinated) + surviving U2 renumbered to U1
    raw_u = RawAnalysisOutput(
        confirmed=[],
        unclear=[
            RawUnclearItem(
                id="U1",
                requirement="Hallucinated feature",
                evidence_phrase="nonexistent phrase",
                ambiguity_tag="Subjective Adjective",
                explanation="Fake.",
            ),
            RawUnclearItem(
                id="U2",
                requirement="Modern visual style",
                evidence_phrase="modern",
                ambiguity_tag="Subjective Adjective",
                explanation="Subjective taste.",
            ),
        ],
        missing=[],
        questions=[
            RawQuestionItem(
                id="Q1",
                question="Hallucinated question about U1?",
                related_item_id="U1",
                priority=1,
                reason="Fake reason causing rework.",
                category="Subjective Adjective",
            ),
            RawQuestionItem(
                id="Q2",
                question="Can you share 2 reference sites matching your modern style?",
                related_item_id="U2",
                priority=2,
                reason="Without visual references, design risks unpaid rework.",
                category="Subjective Adjective",
            ),
        ],
    )
    res_u = verify_and_normalize_analysis("Make it modern. Our budget is ₹50,000.", raw_u, analysis_mode="gemini")
    assert [(u.id, u.evidence_phrase) for u in res_u.unclear] == [("U1", "modern")]
    assert len(res_u.questions) == 1
    assert res_u.questions[0].related_item_id == "U1"
    assert "modern" in res_u.questions[0].question.lower()

    # Case 3: Dropped C1 + surviving C2 renumbered to C1, plus consolidated multi-item question filtering
    raw_c = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="Fake item", evidence_phrase="does not exist"),
            RawConfirmedItem(id="C2", requirement="Build website", evidence_phrase="website"),
        ],
        unclear=[
            RawUnclearItem(
                id="U1",
                requirement="Fake conflict side",
                evidence_phrase="invented date",
                ambiguity_tag="Contradiction",
                explanation="Fake.",
            ),
            RawUnclearItem(
                id="U2",
                requirement="Real ASAP deadline",
                evidence_phrase="ASAP",
                ambiguity_tag="Missing Metric",
                explanation="No date.",
            ),
        ],
        missing=[],
        questions=[
            RawQuestionItem(
                id="Q1",
                question="Orphan question for dropped C1?",
                related_item_id="C1",
                priority=2,
                reason="Should be dropped.",
                category="Clarification",
            ),
            RawQuestionItem(
                id="Q2",
                question="What exact calendar date do you need delivery by?",
                related_item_id="U1",
                related_item_ids=["U1", "U2", "M99"],
                priority=1,
                reason="Without a concrete date, milestone scheduling fails.",
                category="Missing Metric",
            ),
        ],
    )
    res_c = verify_and_normalize_analysis(
        "Need a website ASAP. Our budget is ₹50,000.", raw_c, analysis_mode="gemini"
    )
    assert [(c.id, c.evidence_phrase) for c in res_c.confirmed] == [("C1", "website")]
    assert [(u.id, u.evidence_phrase) for u in res_c.unclear] == [("U1", "ASAP")]
    valid_ids = {c.id for c in res_c.confirmed} | {u.id for u in res_c.unclear} | {m.id for m in res_c.missing}
    assert len(res_c.questions) == 1
    assert res_c.questions[0].related_item_id == "U1"
    assert res_c.questions[0].related_item_ids == ["U1"]
    for q in res_c.questions:
        assert all(rid in valid_ids for rid in q.related_item_ids)


def test_budget_detector_rejects_all_non_budget_pricing_and_keeps_genuine_budgets():
    from app.utils.budget_detector import (
        find_budget_mentions,
        find_conflicting_budgets,
        has_explicit_budget,
    )

    non_budget_examples = [
        "We offer a ₹500 gift card on the website.",
        "Free shipping on orders above ₹999.",
        "Customers get ₹100 cashback.",
        "Minimum order value is ₹250.",
        "Show product prices like ₹1,200.",
        "Users can tip ₹50 or ₹100.",
        "Apply a ₹200 discount coupon at checkout.",
        "Members can redeem a ₹300 voucher.",
        "Visitors can donate ₹500 to our shelter.",
        "Patients pay ₹500 per class.",
        "Customers pay ₹1,500 monthly subscription.",
        "We want to show a ₹10,000 prize on the homepage.",
    ]
    for sample in non_budget_examples:
        assert has_explicit_budget(sample) is False, f"Falsely flagged non-budget as budget: {sample}"
        assert find_conflicting_budgets(sample) == []

    # Standalone short budget-only messages remain supported
    for short_budget in ("₹50,000", "Around ₹25k", "INR 75,000", "Rs. 40,000 total"):
        assert has_explicit_budget(short_budget) is True, f"Failed standalone budget: {short_budget}"

    # Mixed message: genuine project budget + unrelated product/gift-card/per-class pricing
    mixed = (
        "Our budget is ₹50,000 and we offer a ₹500 gift card on the website. "
        "Free shipping on orders above ₹999. Patients pay ₹300 per class."
    )
    mentions = find_budget_mentions(mixed)
    assert [m.phrase for m in mentions] == ["₹50,000"]
    assert find_conflicting_budgets(mixed) == []
    res_mixed = run_analysis_pipeline(mixed, _make_settings(api_key=""))
    assert not any("budget" in m.decision.lower() for m in res_mixed.missing)


def test_gemini_invalid_response_parsed_dict_triggers_schema_retry_and_fallback():
    invalid_parsed = {
        "confirmed": [],
        "unclear": [
            {
                "id": "U1",
                "requirement": "Bad tag",
                "evidence_phrase": "modern",
                "ambiguity_tag": "Not A Valid Tag",
                "explanation": "Should fail RawAnalysisOutput validation.",
            }
        ],
        "missing": [],
        "questions": [],
    }
    valid_parsed = {
        "confirmed": [{"id": "C1", "requirement": "Build website", "evidence_phrase": "website"}],
        "unclear": [],
        "missing": [],
        "questions": [],
    }

    # 1. Invalid response.parsed dict triggers schema-correction retry and succeeds on attempt 2
    fake_retry_ok = MagicMock()
    fake_retry_ok.models.generate_content.side_effect = [
        SimpleNamespace(parsed=invalid_parsed, text=None),
        SimpleNamespace(parsed=valid_parsed, text=None),
    ]
    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_retry_ok):
        res_ok = run_analysis_pipeline(
            "I need a website.", _make_settings(api_key="test-key"), include_verification=False
        )
    assert res_ok.analysis_mode == "gemini"
    assert fake_retry_ok.models.generate_content.call_count == 2
    second_prompt = fake_retry_ok.models.generate_content.call_args_list[1].kwargs["contents"]
    assert "IMPORTANT CORRECTION REQUIRED" in second_prompt

    # 2. Retry exhaustion on 2 invalid parsed dicts falls back cleanly
    fake_retry_fail = MagicMock()
    fake_retry_fail.models.generate_content.side_effect = [
        SimpleNamespace(parsed=invalid_parsed, text=None),
        SimpleNamespace(parsed=invalid_parsed, text=None),
    ]
    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_retry_fail):
        res_fb = run_analysis_pipeline(
            "I need a website.", _make_settings(api_key="test-key"), include_verification=False
        )
    assert res_fb.analysis_mode == "fallback"
    assert fake_retry_fail.models.generate_content.call_count == 2


def test_fallback_does_not_fabricate_confirmed_website_for_existing_or_negated_sites():
    no_website_build_cases = [
        "We already have a website and want to improve speed.",
        "Our old website is slow and ugly.",
        "We don't need a new website.",
    ]
    for text in no_website_build_cases:
        res = run_analysis_pipeline(text, _make_settings(api_key=""))
        assert not any(
            "website" in c.requirement.lower() for c in res.confirmed
        ), f"Fabricated website deliverable for: {text} -> {res.confirmed}"

    # Negated website + requested mobile app -> confirms mobile app ONLY
    neg_text = "We do not need a website, we need a mobile app."
    res_neg = run_analysis_pipeline(neg_text, _make_settings(api_key=""))
    assert not any("website" in c.requirement.lower() for c in res_neg.confirmed)
    assert any("mobile app" in c.requirement.lower() for c in res_neg.confirmed)

    # Explicit rebuild request DOES confirm website deliverable
    rebuild_text = "Our old website is slow, please rebuild our website."
    res_reb = run_analysis_pipeline(rebuild_text, _make_settings(api_key=""))
    assert any("website" in c.requirement.lower() for c in res_reb.confirmed)


def test_date_extraction_preserves_day_numbers_supports_day_first_and_separates_milestones():
    # 1. Separate milestones must NOT create a false contradiction
    separate_month_first = "Design mockup ready by June 5. Final website launch on June 20."
    res_sep_mf = run_analysis_pipeline(separate_month_first, _make_settings(api_key=""))
    assert not any(u.ambiguity_tag == "Contradiction" for u in res_sep_mf.unclear)

    separate_day_first = (
        "Please build a 4-page portfolio website in React. "
        "I'll send the content and photos by 5 January, and the site must go live by 20 January."
    )
    res_sep_df = run_analysis_pipeline(separate_day_first, _make_settings(api_key=""))
    assert not any(u.ambiguity_tag == "Contradiction" for u in res_sep_df.unclear)

    # 2. Same milestone with conflicting month-first dates preserves full day numbers
    conflict_mf = "We want the site ready by June 5. Actually, final launch is on June 20."
    res_cmf = run_analysis_pipeline(conflict_mf, _make_settings(api_key=""))
    contras_mf = [u for u in res_cmf.unclear if u.ambiguity_tag == "Contradiction"]
    assert len(contras_mf) == 2
    phrases_mf = [conflict_mf[u.start : u.end] for u in contras_mf]
    assert any("June 5" in p for p in phrases_mf)
    assert any("June 20" in p for p in phrases_mf)
    assert len([q for q in res_cmf.questions if q.category == "Contradiction"]) == 1

    # 3. Same milestone with conflicting day-first dates (5 January vs 20 January)
    conflict_df = "We need the site ready by 5 January. Actually, let's launch on 20 January."
    res_cdf = run_analysis_pipeline(conflict_df, _make_settings(api_key=""))
    contras_df = [u for u in res_cdf.unclear if u.ambiguity_tag == "Contradiction"]
    assert len(contras_df) == 2
    phrases_df = [conflict_df[u.start : u.end] for u in contras_df]
    assert any("5 January" in p for p in phrases_df)
    assert any("20 January" in p for p in phrases_df)
    assert len([q for q in res_cdf.questions if q.category == "Contradiction"]) == 1


def test_gemini_client_cache_is_bounded_and_hashes_keys():
    from app.services import gemini_analyzer

    gemini_analyzer.clear_gemini_client_cache()
    created_clients = []

    class DummyRealClient:
        def __init__(self, *, api_key, http_options=None):
            self.api_key = api_key
            self.http_options = http_options
            created_clients.append(self)

    with patch.object(gemini_analyzer.genai, "Client", DummyRealClient), patch.object(
        gemini_analyzer, "_REAL_CLIENT_CLS", DummyRealClient
    ):
        c1 = gemini_analyzer._get_or_create_client("secret-key-1", 25.0)
        c1_again = gemini_analyzer._get_or_create_client("secret-key-1", 25.0)
        assert c1 is c1_again
        assert len(created_clients) == 1

        # Insert more than MAX_CLIENT_CACHE_SIZE distinct keys -> bounded eviction
        for idx in range(2, gemini_analyzer.MAX_CLIENT_CACHE_SIZE + 4):
            gemini_analyzer._get_or_create_client(f"secret-key-{idx}", 25.0)

        assert len(gemini_analyzer._CLIENT_CACHE) == gemini_analyzer.MAX_CLIENT_CACHE_SIZE
        # Verify plaintext keys are NEVER stored in cache keys
        for cache_key in gemini_analyzer._CLIENT_CACHE.keys():
            assert "secret-key" not in cache_key[0]

    gemini_analyzer.clear_gemini_client_cache()


def test_supplied_inr_timeline_input_preserves_confirmed_website_unapproved_and_single_contradiction_question():
    supplied_input = (
        "Our budget is ₹25,000. The website should be ready within 10 days. "
        "Actually, we may need 30 days."
    )
    res = run_analysis_pipeline(supplied_input, _make_settings(api_key=""))

    # Draft Confirmed includes BOTH explicit budget and explicit website deliverable, both unapproved
    assert len(res.confirmed) == 2
    assert all(c.approved is False for c in res.confirmed)
    assert any("25,000" in c.requirement for c in res.confirmed)
    assert any("website" in c.requirement.lower() for c in res.confirmed)

    # Both contradictory timeline statements preserved under Unclear
    contras = [u for u in res.unclear if u.ambiguity_tag == "Contradiction"]
    assert len(contras) == 2
    assert {supplied_input[u.start : u.end] for u in contras} == {
        "ready within 10 days",
        "need 30 days",
    }

    # Exactly ONE consolidated P1 Contradiction question linking both U1 and U2
    contra_qs = [q for q in res.questions if q.category == "Contradiction"]
    assert len(contra_qs) == 1
    assert contra_qs[0].priority == 1
    assert contra_qs[0].related_item_id == contras[0].id
    assert contra_qs[0].related_item_ids == [contras[0].id, contras[1].id]

    # Unresolved scope decisions remain separate Missing items (no false budget Missing item)
    assert len(res.missing) >= 2
    assert not any("budget" in m.decision.lower() for m in res.missing)
    assert any("page" in m.decision.lower() for m in res.missing)


def test_contradiction_consolidation_pairs_currency_symbols_and_keeps_independent_conflicts_separate():
    text = (
        "Option A: ₹25,000 in React, launch next week. "
        "Option B: ₹50,000 in WordPress, launch June 15. "
        "Also, target audience is B2B only; actually B2C consumers only."
    )
    raw = RawAnalysisOutput(
        confirmed=[],
        unclear=[
            # Currency symbol at start of evidence_phrase without the word "budget"
            RawUnclearItem(id="U1", requirement="Amount A", evidence_phrase="₹25,000", ambiguity_tag="Contradiction", explanation="Conflicts with ₹50,000."),
            RawUnclearItem(id="U2", requirement="Amount B", evidence_phrase="₹50,000", ambiguity_tag="Contradiction", explanation="Conflicts with ₹25,000."),
            RawUnclearItem(id="U3", requirement="Stack A", evidence_phrase="React", ambiguity_tag="Contradiction", explanation="Conflicts with WordPress."),
            RawUnclearItem(id="U4", requirement="Stack B", evidence_phrase="WordPress", ambiguity_tag="Contradiction", explanation="Conflicts with React."),
            RawUnclearItem(id="U5", requirement="Date A", evidence_phrase="launch next week", ambiguity_tag="Contradiction", explanation="Conflicts with June 15."),
            RawUnclearItem(id="U6", requirement="Date B", evidence_phrase="launch June 15", ambiguity_tag="Contradiction", explanation="Conflicts with next week."),
            # Two independent uncategorized contradictions NOT sharing a predefined domain
            RawUnclearItem(id="U7", requirement="Audience B2B", evidence_phrase="B2B only", ambiguity_tag="Contradiction", explanation="Conflicts with B2C."),
            RawUnclearItem(id="U8", requirement="Audience B2C", evidence_phrase="B2C consumers only", ambiguity_tag="Contradiction", explanation="Conflicts with B2B."),
        ],
        missing=[],
        questions=[
            RawQuestionItem(id="Q1", question="Is the budget ₹25,000 or ₹50,000?", related_item_id="U1", priority=1, reason="Wrong budget causes scope overrun.", category="Contradiction"),
            RawQuestionItem(id="Q2", question="Duplicate budget question for U2?", related_item_id="U2", priority=2, reason="Duplicate.", category="Contradiction"),
            RawQuestionItem(id="Q3", question="Should we build in React or WordPress?", related_item_id="U3", priority=1, reason="Wrong stack causes total rework.", category="Contradiction"),
            RawQuestionItem(id="Q4", question="Launch next week or June 15?", related_item_id="U5", priority=1, reason="Timeline shifts staffing.", category="Contradiction"),
            RawQuestionItem(id="Q5", question="Is the target audience B2B or B2C?", related_item_id="U7", related_item_ids=["U7", "U8"], priority=1, reason="Target audience changes messaging and UX.", category="Contradiction"),
        ],
    )
    res = verify_and_normalize_analysis(text, raw, analysis_mode="gemini")
    contra_qs = [q for q in res.questions if q.category == "Contradiction"]
    # Exactly 4 independent contradiction questions: Budget (U1,U2), Tech (U3,U4), Timeline (U5,U6), Audience (U7,U8)
    assert len(contra_qs) == 4
    link_sets = [set(q.related_item_ids) for q in contra_qs]
    assert {"U1", "U2"} in link_sets
    assert {"U3", "U4"} in link_sets
    assert {"U5", "U6"} in link_sets
    assert {"U7", "U8"} in link_sets


def test_dance_academy_promise_rule_hidden_scope_phone_metric_and_question_cap():
    dance_text = (
        "Hi, we run a dance academy and need a new website. Students should be able to book classes online and pay. "
        "The site must load fast and work well on phones. Add a contact form that emails the address Priya will share. "
        "We'll send the logo and photos next week. Our budget is ₹40,000. Launch by May 10. Actually, launch on May 25."
    )
    res = run_analysis_pipeline(dance_text, _make_settings(api_key=""))

    # Contact form & explicit capabilities stay Confirmed; promised address/logo NEVER Confirmed
    assert any("contact form" in c.evidence_phrase.lower() for c in res.confirmed)
    assert any("website" in c.requirement.lower() for c in res.confirmed)
    assert not any("priya" in c.evidence_phrase.lower() or "logo" in c.evidence_phrase.lower() for c in res.confirmed)

    # Third-party email promise & logo/photos promise are Pending Dependency with questions
    pending = [u for u in res.unclear if u.ambiguity_tag == "Pending Dependency"]
    assert any("priya" in u.evidence_phrase.lower() for u in pending)
    assert any("logo" in u.evidence_phrase.lower() for u in pending)

    # Booking & payment Hidden Scope item(s) use full phrase (never bare "and pay") and cover both topics
    hidden = [u for u in res.unclear if u.ambiguity_tag == "Hidden Scope Multiplier"]
    assert len(hidden) >= 1
    for h in hidden:
        assert not h.evidence_phrase.lower().startswith("and ")
    hs_expls = " ".join(h.explanation.lower() for h in hidden)
    assert "book" in hs_expls and "payment" in hs_expls
    assert any("book" in q.question.lower() for q in res.questions)
    assert any("payment" in q.question.lower() for q in res.questions)

    # Phone/mobile requirement has its own question
    assert any("mobile" in q.question.lower() or "phone" in q.question.lower() for q in res.questions)
    # Email address has a question
    assert any("email address" in q.question.lower() for q in res.questions)
    # Max 5 Missing items and at most 11 questions total
    assert len(res.missing) <= 5
    assert len(res.questions) <= 11
    # Budget was stated (₹40,000), so no false Missing budget item
    assert not any("budget" in m.decision.lower() for m in res.missing)

    # Also verify Gemini putting a promise into Confirmed is stripped by the pipeline Promise Rule
    raw_bad_promise = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="Contact form", evidence_phrase="Add a contact form"),
            RawConfirmedItem(id="C2", requirement="Priya's address", evidence_phrase="the address Priya will share"),
        ],
        unclear=[],
        missing=[],
        questions=[],
    )
    res_pr = verify_and_normalize_analysis(dance_text, raw_bad_promise, analysis_mode="gemini")
    assert all("priya" not in c.evidence_phrase.lower() for c in res_pr.confirmed)
    assert any(
        u.ambiguity_tag == "Pending Dependency" and "priya" in u.evidence_phrase.lower()
        for u in res_pr.unclear
    )


def test_generic_promise_detection_across_names_roles_and_wording_without_blocking_confirmed_features():
    text = (
        "The site must include a contact form. "
        "Rahul will email the brand kit on Monday. "
        "I'll share the product list later. "
        "Our manager will confirm the domain. "
        "Final testimonials to be provided later."
    )
    res = run_analysis_pipeline(text, _make_settings(api_key=""))

    # "The site must include a contact form" stays Confirmed
    assert any("contact form" in c.evidence_phrase.lower() for c in res.confirmed)

    # All four promises become Pending Dependency and NEVER appear in Confirmed
    pending_phrases = [
        u.evidence_phrase.lower()
        for u in res.unclear
        if u.ambiguity_tag == "Pending Dependency"
    ]
    assert any("rahul will email the brand kit on monday" in p for p in pending_phrases)
    assert any("i'll share the product list later" in p for p in pending_phrases)
    assert any("our manager will confirm the domain" in p for p in pending_phrases)
    assert any("to be provided later" in p for p in pending_phrases)

    confirmed_joined = " | ".join(
        f"{c.requirement} {c.evidence_phrase}".lower() for c in res.confirmed
    )
    assert "brand kit" not in confirmed_joined
    assert "product list" not in confirmed_joined
    assert "confirm the domain" not in confirmed_joined

    # Even if Gemini mistakenly puts a promise in Confirmed, pipeline strips it
    raw = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="Include a contact form", evidence_phrase="include a contact form"),
            RawConfirmedItem(id="C2", requirement="Brand kit on Monday", evidence_phrase="Rahul will email the brand kit on Monday"),
            RawConfirmedItem(id="C3", requirement="Manager confirms domain", evidence_phrase="Our manager will confirm the domain"),
        ],
        unclear=[],
        missing=[],
        questions=[],
    )
    res_g = verify_and_normalize_analysis(text, raw, analysis_mode="gemini")
    assert [c.evidence_phrase for c in res_g.confirmed] == ["include a contact form"]
    assert len([u for u in res_g.unclear if u.ambiguity_tag == "Pending Dependency"]) >= 3


def test_contradictory_budget_date_and_quantity_values_never_appear_in_confirmed():
    text = (
        "Build a grocery delivery website. Budget is ₹1,50,000 and delivery in 30 days with 6 pages. "
        "Actually, keep the budget at ₹1,00,000, deliver in 15 days, and make it 12 pages."
    )
    # Simulate Gemini mistakenly putting conflicting budget/date/page values into Confirmed
    raw = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="Build a grocery delivery website", evidence_phrase="grocery delivery website"),
            RawConfirmedItem(id="C2", requirement="Project budget of ₹1,50,000", evidence_phrase="Budget is ₹1,50,000"),
            RawConfirmedItem(id="C3", requirement="Delivery in 30 days", evidence_phrase="delivery in 30 days"),
            RawConfirmedItem(id="C4", requirement="Website has 6 pages", evidence_phrase="6 pages"),
        ],
        unclear=[
            RawUnclearItem(id="U1", requirement="Budget ₹1,50,000", evidence_phrase="₹1,50,000", ambiguity_tag="Contradiction", explanation="Conflicts with ₹1,00,000."),
            RawUnclearItem(id="U2", requirement="Budget ₹1,00,000", evidence_phrase="₹1,00,000", ambiguity_tag="Contradiction", explanation="Conflicts with ₹1,50,000."),
            RawUnclearItem(id="U3", requirement="30 days delivery", evidence_phrase="delivery in 30 days", ambiguity_tag="Contradiction", explanation="Conflicts with 15 days."),
            RawUnclearItem(id="U4", requirement="15 days delivery", evidence_phrase="deliver in 15 days", ambiguity_tag="Contradiction", explanation="Conflicts with 30 days."),
            RawUnclearItem(id="U5", requirement="6 pages", evidence_phrase="6 pages", ambiguity_tag="Contradiction", explanation="Conflicts with 12 pages."),
            RawUnclearItem(id="U6", requirement="12 pages", evidence_phrase="12 pages", ambiguity_tag="Contradiction", explanation="Conflicts with 6 pages."),
        ],
        missing=[],
        questions=[],
    )
    res = verify_and_normalize_analysis(text, raw, analysis_mode="gemini")
    # ONLY the non-contradictory deliverable survives in Confirmed
    assert [(c.id, c.requirement) for c in res.confirmed] == [("C1", "Build a grocery delivery website")]
    # Three independent conflicts -> 3 consolidated contradiction questions
    contra_qs = [q for q in res.questions if q.category == "Contradiction"]
    assert len(contra_qs) == 3
    assert len(res.questions) <= 9


def test_dance_academy_three_message_thread_and_grocery_delivery_conflicts():
    dance_thread = (
        "Priya: Hi! We run a dance academy and need a new website. Students should be able to book classes online and pay. "
        "It should load fast and work well on phones. Add a contact form that emails the address Priya will share. "
        "Our budget is ₹60,000 and we want to launch by 5 January.\n"
        "Priya (two days later): We'll send the logo and photos next week. Actually, can we launch by the 10th?\n"
        "Arjun: Please keep it under ₹40,000. The new batch starts 15 January so we must go live by 15 January."
    )
    res_dance = run_analysis_pipeline(dance_thread, _make_settings(api_key=""))
    # No budget figure in Confirmed (₹60,000 vs under ₹40,000 conflict)
    assert not any(
        "60,000" in c.requirement or "40,000" in c.requirement or "budget" in c.requirement.lower()
        for c in res_dance.confirmed
    )
    # Two distinct conflict groups: timeline (5 January / the 10th / 15 January) & budget (₹60,000 / ₹40,000)
    contra_qs = [q for q in res_dance.questions if q.category == "Contradiction"]
    assert len(contra_qs) == 2
    contra_phrases = [u.evidence_phrase.lower() for u in res_dance.unclear if u.ambiguity_tag == "Contradiction"]
    assert any("5 january" in p for p in contra_phrases)
    assert any("the 10th" in p for p in contra_phrases)
    assert any("15 january" in p for p in contra_phrases)
    assert any("60,000" in p for p in contra_phrases)
    assert any("40,000" in p for p in contra_phrases)
    # Email address & logo/photos are Pending Dependency
    pending = [u.evidence_phrase.lower() for u in res_dance.unclear if u.ambiguity_tag == "Pending Dependency"]
    assert any("address" in p for p in pending)
    assert any("logo" in p for p in pending)
    # Phone question present and max 11 questions
    assert any("phone" in q.question.lower() or "mobile" in q.question.lower() for q in res_dance.questions)
    assert len(res_dance.questions) <= 11
    assert res_dance.questions[0].category == "Contradiction"
    assert res_dance.questions[1].category == "Contradiction"

    # Hosting and domain/DNS must appear as separate Missing Decisions on dance academy request
    missing_decisions = [m.decision for m in res_dance.missing]
    assert "Website hosting" in missing_decisions
    assert "Domain name and DNS" in missing_decisions

    # Hidden Scope evidence uses full phrase "book classes online and pay" (no <6-char fragment)
    hidden_dance = [u for u in res_dance.unclear if u.ambiguity_tag == "Hidden Scope Multiplier"]
    assert hidden_dance
    assert all(u.evidence_phrase == "book classes online and pay" for u in hidden_dance)

    # Logo and photos merged into one Pending Dependency question naming both; email stays separate
    pending_qs = [q for q in res_dance.questions if q.category == "Pending Dependency"]
    assert len(pending_qs) == 2
    assert any("email address" in q.question.lower() for q in pending_qs)
    assert any("logo" in q.question.lower() and "photos" in q.question.lower() for q in pending_qs)

    # Also test Gemini-style output where Gemini omitted hosting/domain, split logo+photos,
    # and returned short evidence "pay": pipeline must inject hosting/domain, merge logo+photos,
    # and expand "pay" to "book classes online and pay".
    raw_gemini_dance = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="Build a new website", evidence_phrase="need a new website"),
            RawConfirmedItem(id="C2", requirement="Students can book classes online", evidence_phrase="book classes online"),
            RawConfirmedItem(id="C3", requirement="Students can pay", evidence_phrase="pay"),
            RawConfirmedItem(id="C4", requirement="Add a contact form", evidence_phrase="Add a contact form"),
        ],
        unclear=[
            RawUnclearItem(id="U1", requirement="Budget ₹60,000", evidence_phrase="budget is ₹60,000", ambiguity_tag="Contradiction", explanation="Conflicts with ₹40,000."),
            RawUnclearItem(id="U2", requirement="Budget under ₹40,000", evidence_phrase="keep it under ₹40,000", ambiguity_tag="Contradiction", explanation="Conflicts with ₹60,000."),
            RawUnclearItem(id="U3", requirement="Launch 5 January", evidence_phrase="launch by 5 January", ambiguity_tag="Contradiction", explanation="Conflicts with 10th and 15 January."),
            RawUnclearItem(id="U4", requirement="Launch 10th", evidence_phrase="launch by the 10th", ambiguity_tag="Contradiction", explanation="Conflicts with 5 January and 15 January."),
            RawUnclearItem(id="U5", requirement="Go live 15 January", evidence_phrase="go live by 15 January", ambiguity_tag="Contradiction", explanation="Conflicts with 5 January and 10th."),
            RawUnclearItem(id="U6", requirement="Load fast", evidence_phrase="load fast", ambiguity_tag="Missing Metric", explanation="No target load time."),
            RawUnclearItem(id="U7", requirement="Work well on phones", evidence_phrase="work well on phones", ambiguity_tag="Missing Metric", explanation="No target devices."),
            RawUnclearItem(id="U8", requirement="Email address pending", evidence_phrase="the address Priya will share", ambiguity_tag="Pending Dependency", explanation="Email not yet supplied."),
            RawUnclearItem(id="U9", requirement="Logo pending", evidence_phrase="send the logo", ambiguity_tag="Pending Dependency", explanation="Logo not yet supplied."),
            RawUnclearItem(id="U10", requirement="Photos pending", evidence_phrase="photos next week", ambiguity_tag="Pending Dependency", explanation="Photos not yet supplied."),
            RawUnclearItem(id="U11", requirement="Online booking rules", evidence_phrase="book classes online", ambiguity_tag="Hidden Scope Multiplier", explanation="Booking rules unspecified."),
            RawUnclearItem(id="U12", requirement="Payment provider", evidence_phrase="pay", ambiguity_tag="Hidden Scope Multiplier", explanation="Payment provider unspecified."),
        ],
        missing=[
            RawMissingItem(id="M1", decision="Required website pages", why_it_matters="Determines layout effort."),
            RawMissingItem(id="M2", decision="Content ownership", why_it_matters="Determines who writes copy."),
        ],
        questions=[
            RawQuestionItem(id="Q1", question="Should the budget be ₹60,000 or under ₹40,000?", related_item_id="U1", related_item_ids=["U1", "U2"], priority=1, reason="Wrong budget causes re-estimation.", category="Contradiction"),
            RawQuestionItem(id="Q2", question="Should we launch by 5 January, 10 January, or 15 January?", related_item_id="U3", related_item_ids=["U3", "U4", "U5"], priority=2, reason="Conflicting deadlines block scheduling.", category="Contradiction"),
            RawQuestionItem(id="Q3", question="What load speed and mobile devices must be supported?", related_item_id="U6", related_item_ids=["U6", "U7"], priority=3, reason="Without metrics QA cannot verify targets.", category="Missing Metric"),
            RawQuestionItem(id="Q4", question="What booking rules and payment provider should be used?", related_item_id="U11", related_item_ids=["U11", "U12"], priority=4, reason="Booking and payment scope affect architecture and cost.", category="Hidden Scope Multiplier"),
            RawQuestionItem(id="Q5", question="Which exact pages should be included?", related_item_id="M1", priority=5, reason="Page count drives design and build hours.", category="Missing Decision"),
            RawQuestionItem(id="Q6", question="Which email address should the contact form send to?", related_item_id="U8", priority=6, reason="Form cannot be configured without the recipient email.", category="Pending Dependency"),
            RawQuestionItem(id="Q7", question="In what format will you send the logo?", related_item_id="U9", priority=7, reason="Design depends on receiving the logo.", category="Pending Dependency"),
            RawQuestionItem(id="Q8", question="In what format will you send the photos?", related_item_id="U10", priority=8, reason="Layout depends on receiving the photos.", category="Pending Dependency"),
        ],
    )
    res_gem = verify_and_normalize_analysis(
        dance_thread, raw_gemini_dance, analysis_mode="gemini", ensure_web_launch_missing=True
    )
    gem_missing = [m.decision for m in res_gem.missing]
    assert "Required website pages" in gem_missing
    assert "Website hosting" in gem_missing
    assert "Domain name and DNS" in gem_missing
    # "pay" expanded to full phrase "book classes online and pay" everywhere
    assert all(len(c.evidence_phrase) >= 6 for c in res_gem.confirmed)
    gem_hs = [u for u in res_gem.unclear if u.ambiguity_tag == "Hidden Scope Multiplier"]
    assert all(u.evidence_phrase == "book classes online and pay" for u in gem_hs)
    # Logo & photos merged into ONE Pending Dependency question naming both; email stays separate
    gem_pending_qs = [q for q in res_gem.questions if q.category == "Pending Dependency"]
    assert len(gem_pending_qs) == 2
    assert any("logo" in q.question.lower() and "photos" in q.question.lower() for q in gem_pending_qs)
    assert any("email address" in q.question.lower() for q in gem_pending_qs)
    assert len(res_gem.questions) <= 11
    assert res_gem.questions[0].category == "Contradiction"
    assert res_gem.questions[1].category == "Contradiction"

    # Grocery delivery sample: 30 vs 15 days and ₹1,50,000 vs ₹1,00,000
    grocery_text = (
        "We need a grocery delivery website with online ordering and payments. "
        "Our budget is ₹1,50,000 and it should be ready in 30 days. "
        "Partner: Actually keep the budget at ₹1,00,000 and deliver in 15 days."
    )
    res_groc = run_analysis_pipeline(grocery_text, _make_settings(api_key=""))
    assert not any("1,50,000" in c.requirement or "1,00,000" in c.requirement for c in res_groc.confirmed)
    groc_contras = [q for q in res_groc.questions if q.category == "Contradiction"]
    assert len(groc_contras) == 2
    assert len(res_groc.questions) <= 11


def test_chennai_dance_academy_merged_hidden_scope_confirmed_retention_hosting_wording_and_batch_start_date():
    text = (
        "Hi, we run a dance academy in Chennai and need a proper website. "
        "It should feel energetic and premium. Students should be able to "
        "book classes online and pay. We'll send the logo and class photos "
        "next week. / Sorry, change of plan. We need it live by 5 January "
        "for the new batch. Actually the batch starts on 15 January, so "
        "let's target the 10th. Budget is around ₹60,000, and the website "
        "should be fast and work perfectly on phones. / I think we should "
        "keep it under ₹40,000. Also we want a simple admin login so we can "
        "update the timetable ourselves. The contact form should email us "
        "at the address Priya will share."
    )
    res = run_analysis_pipeline(text, _make_settings(api_key=""))

    # 1. Conflicts: dates (5 January vs the 10th) and budgets (₹60,000 vs ₹40,000);
    # 15 January is the batch start, NOT a conflicting launch deadline.
    contra_qs = [q for q in res.questions if q.category == "Contradiction"]
    assert len(contra_qs) == 2
    contra_items = [u for u in res.unclear if u.ambiguity_tag == "Contradiction"]
    contra_ev = [u.evidence_phrase.lower() for u in contra_items]
    assert any("5 january" in p for p in contra_ev)
    assert any("the 10th" in p for p in contra_ev)
    assert not any("15 january" in p for p in contra_ev)
    assert any("60,000" in p for p in contra_ev)
    assert any("40,000" in p for p in contra_ev)
    assert not any("60,000" in c.requirement or "40,000" in c.requirement for c in res.confirmed)

    # 2. Hidden Scope Multiplier items: booking/payment merged into ONE item naming both topics,
    # plus separate admin login Hidden Scope item.
    hs_items = [u for u in res.unclear if u.ambiguity_tag == "Hidden Scope Multiplier"]
    bp_hs = [u for u in hs_items if u.evidence_phrase == "book classes online and pay"]
    assert len(bp_hs) == 1
    assert "booking rules" in bp_hs[0].explanation.lower()
    assert "payment provider" in bp_hs[0].explanation.lower()
    assert any("admin login" in u.evidence_phrase.lower() for u in hs_items)

    # 3. Explicit requirements stay in Confirmed even when they also produce Hidden Scope items
    assert any("book classes online and pay" in c.evidence_phrase.lower() for c in res.confirmed)
    assert any("admin login" in c.evidence_phrase.lower() for c in res.confirmed)
    assert any("website" in c.requirement.lower() for c in res.confirmed)

    # 4. Missing Decisions MUST still include pages, Website hosting, and Domain name and DNS
    missing_names = [m.decision for m in res.missing]
    assert "Required website pages" in missing_names
    assert "Website hosting" in missing_names
    assert "Domain name and DNS" in missing_names

    # 5. Reworded questions verified (contact email, admin, hosting)
    all_q_texts = [q.question for q in res.questions]
    assert "Which email address should contact-form messages go to?" in all_q_texts
    assert (
        "What should admins be able to change (timetable only, or also prices and photos), "
        "and how many admins will there be?"
    ) in all_q_texts
    assert "Do you already have a hosting provider, or should we recommend one?" in all_q_texts

    # 6. Question cap <= 11, strict ranking (Contradiction -> Metric -> Hidden Scope -> Pending -> pages/hosting/domain -> Subjective)
    assert len(res.questions) <= 11
    assert res.questions[0].category == "Contradiction"
    assert res.questions[1].category == "Contradiction"
    assert res.questions[-1].category == "Subjective Adjective"

    # 5. Hosting question wording guard (no unrequested services) + Gemini-path merge & Confirmed retention
    raw_gem = RawAnalysisOutput(
        confirmed=[
            RawConfirmedItem(id="C1", requirement="Build a website for a dance academy in Chennai", evidence_phrase="proper website"),
            RawConfirmedItem(id="C2", requirement="Add a contact form", evidence_phrase="The contact form should email us"),
        ],
        unclear=[
            RawUnclearItem(id="U1", requirement="Booking rules", evidence_phrase="book classes online and pay", ambiguity_tag="Hidden Scope Multiplier", explanation="Booking rules unspecified."),
            RawUnclearItem(id="U2", requirement="Payment provider", evidence_phrase="book classes online and pay", ambiguity_tag="Hidden Scope Multiplier", explanation="Payment provider unspecified."),
            RawUnclearItem(id="U3", requirement="Simple admin login", evidence_phrase="simple admin login", ambiguity_tag="Hidden Scope Multiplier", explanation="Admin roles and security unspecified."),
            RawUnclearItem(id="U4", requirement="Live by 5 January", evidence_phrase="live by 5 January", ambiguity_tag="Contradiction", explanation="Conflicts with target the 10th."),
            RawUnclearItem(id="U5", requirement="Batch starts 15 January", evidence_phrase="batch starts on 15 January", ambiguity_tag="Contradiction", explanation="False event-date contradiction."),
            RawUnclearItem(id="U6", requirement="Target the 10th", evidence_phrase="target the 10th", ambiguity_tag="Contradiction", explanation="Conflicts with live by 5 January."),
            RawUnclearItem(id="U7", requirement="Budget ₹60,000", evidence_phrase="around ₹60,000", ambiguity_tag="Contradiction", explanation="Conflicts with ₹40,000."),
            RawUnclearItem(id="U8", requirement="Budget under ₹40,000", evidence_phrase="keep it under ₹40,000", ambiguity_tag="Contradiction", explanation="Conflicts with ₹60,000."),
        ],
        missing=[
            RawMissingItem(id="M1", decision="Website hosting", why_it_matters="Affects deployment."),
        ],
        questions=[
            RawQuestionItem(id="Q1", question="Should we target ₹60,000 or under ₹40,000?", related_item_id="U7", related_item_ids=["U7", "U8"], priority=1, reason="Wrong budget causes scope overrun.", category="Contradiction"),
            RawQuestionItem(id="Q2", question="Should we launch by 5 January or target the 10th?", related_item_id="U4", related_item_ids=["U4", "U6"], priority=2, reason="Conflicting deadlines block scheduling.", category="Contradiction"),
            RawQuestionItem(id="Q3", question="What booking rules and payment provider should be used?", related_item_id="U1", related_item_ids=["U1", "U2"], priority=3, reason="Booking and payment scope affect backend architecture.", category="Hidden Scope Multiplier"),
            RawQuestionItem(id="Q4", question="Do you already have a hosting provider, or do you need assistance purchasing and configuring hosting?", related_item_id="M1", priority=4, reason="Hosting determines deployment workflow.", category="Missing Decision"),
        ],
    )
    res_gem = verify_and_normalize_analysis(
        text, raw_gem, analysis_mode="gemini", ensure_web_launch_missing=True
    )
    # U1+U2 merged into 1 Hidden Scope item naming both booking rules and payment provider
    gem_bp = [u for u in res_gem.unclear if u.ambiguity_tag == "Hidden Scope Multiplier" and u.evidence_phrase == "book classes online and pay"]
    assert len(gem_bp) == 1
    assert "booking rules" in gem_bp[0].explanation.lower()
    assert "payment provider" in gem_bp[0].explanation.lower()
    # Explicit booking+payment and admin login retained in Confirmed with full verbatim phrase
    assert any(c.evidence_phrase == "book classes online and pay" for c in res_gem.confirmed)
    assert any(c.evidence_phrase == "simple admin login" for c in res_gem.confirmed)
    # 15 January batch start stripped from Contradiction
    assert not any("15 january" in u.evidence_phrase.lower() for u in res_gem.unclear if u.ambiguity_tag == "Contradiction")
    # Hosting and domain/DNS still present in Missing on Gemini path too
    gem_missing = [m.decision for m in res_gem.missing]
    assert "Website hosting" in gem_missing
    assert "Domain name and DNS" in gem_missing
    # Hosting, admin, and contact email questions reworded cleanly
    hosting_qs = [q for q in res_gem.questions if "hosting" in q.question.lower()]
    assert hosting_qs
    assert hosting_qs[0].question == "Do you already have a hosting provider, or should we recommend one?"
    assert any(
        q.question == "Which email address should contact-form messages go to?"
        for q in res_gem.questions
    )
    assert any(
        q.question
        == "What should admins be able to change (timetable only, or also prices and photos), and how many admins will there be?"
        for q in res_gem.questions
    )

