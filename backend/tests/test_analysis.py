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

