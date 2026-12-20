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
    assert any("hosted" in q.question.lower() for q in res.questions)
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
        res = run_analysis_pipeline(text, _make_settings(api_key="test-fake-key"))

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
        res = run_analysis_pipeline("I need a new website.", _make_settings(api_key="test-key"))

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
        res_fb = run_analysis_pipeline("I need a new website.", _make_settings(api_key="test-key"))
    assert res_fb.analysis_mode == "fallback"
    assert fake_fail.models.generate_content.call_count == 2

    # 3. Verify permanent HTTP 401/403/404 errors are NOT retried (fail fast in 1 attempt)
    perm_exc = genai_errors.ClientError(401, {"error": {"message": "Invalid API key", "status": "UNAUTHENTICATED"}})
    fake_perm = MagicMock()
    fake_perm.models.generate_content.side_effect = perm_exc
    with patch("app.services.gemini_analyzer.genai.Client", return_value=fake_perm):
        res_perm = run_analysis_pipeline("I need a new website.", _make_settings(api_key="bad-key"))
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
        res_ok = run_analysis_pipeline("I need a website.", _make_settings(api_key="test-key"))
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
        res_fb = run_analysis_pipeline("I need a website.", _make_settings(api_key="test-key"))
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

