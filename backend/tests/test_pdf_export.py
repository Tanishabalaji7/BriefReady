"""Backend tests for POST /api/export-pdf using ReportLab and pypdf inspection."""

from __future__ import annotations

from io import BytesIO

from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.main import app

client = TestClient(app)


def test_export_pdf_generates_valid_document_with_expected_sections():
    payload = {
        "project_title": "Artisan Bakery Website — Scope Brief",
        "summary_notes": "Phase 1 showcase website with café menu & unicode €15 pricing.",
        "original_request": (
            "I need a modern website for my café & bakery — “La Boulangerie”. "
            "Customers should see our products. Launch next week or June 15."
        ),
        "analysis_mode": "fallback",
        "approved_requirements": [
            {
                "id": "C1",
                "requirement": "Build a bakery showcase website",
                "evidence_phrase": "website for my café & bakery",
                "source_type": "original",
            },
            {
                "id": "C2",
                "requirement": "Target launch date confirmed as June 15",
                "evidence_phrase": "Launch next week",
                "source_type": "clarification_unclear",
                "client_answer": "Confirmed: launch on June 15.",
            },
            {
                "id": "C3",
                "requirement": "Required pages: Home, Menu, Contact",
                "source_type": "clarification_missing",
                "original_question": "Required pages and site structure",
                "client_answer": "Home, Menu, and Contact pages only.",
            },
        ],
        "deliverables": [
            {"text": "Responsive Bakery Showcase Website (Home, Menu, Contact)", "completed": False},
            {"text": "Product Gallery Section", "completed": True},
        ],
        "unresolved_items": [
            {
                "id": "U1",
                "requirement": "Modern visual style",
                "evidence_phrase": "modern",
                "ambiguity_tag": "Subjective Adjective",
                "explanation": "Visual direction requires brand references.",
            }
        ],
        "missing_decisions": [
            {
                "id": "M1",
                "decision": "Whether online payments are required",
                "why_it_matters": "Determines if payment gateway integration is needed.",
            }
        ],
        "questions": [
            {
                "id": "Q1",
                "question": "Could you share 2-3 visual reference websites?",
                "related_item_id": "U1",
                "priority": 5,
                "category": "Subjective Adjective",
                "reason": "Clarifies 'modern'.",
            }
        ],
    }

    res = client.post("/api/export-pdf", json=payload)
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/pdf"
    assert "attachment;" in res.headers["content-disposition"]
    assert res.content.startswith(b"%PDF")

    reader = PdfReader(BytesIO(res.content))
    assert len(reader.pages) >= 1
    extracted = "\n".join(page.extract_text() or "" for page in reader.pages)

    assert "Artisan Bakery Website" in extracted
    assert "Original Client Request" in extracted
    assert "Approved Confirmed Requirements" in extracted
    assert "Deliverables Checklist" in extracted
    # Deliverables taken strictly from approved requirements (3 approved -> no extra unapproved deliverables)
    assert "Build a bakery showcase website" in extracted
    assert "Target launch date confirmed as June 15" in extracted
    assert "Required pages: Home, Menu, Contact" in extracted
    assert "Product Gallery Section" not in extracted
    # Questions table legend, Linked item column, P1/P2 gap-free numbering, and auto-synthesized question for M1
    assert "P1 = ask first. Lower numbers block scoping or estimating." in extracted
    assert "Linked item" in extracted
    assert "P1" in extracted
    assert "P2" in extracted
    assert "M1" in extracted
    assert "U1" in extracted
    assert "To Be Confirmed" in extracted
    assert "To be confirmed" in extracted
    assert "not a legal contract" in extracted
    assert "Page 1 of" in extracted
    assert "Approved client clarification" in extracted


def test_export_pdf_empty_approved_shows_exact_deliverables_message():
    payload = {
        "project_title": "Yoga Studio Brief",
        "original_request": "Hi, we run a small yoga studio and need a new website ASAP.",
        "analysis_mode": "gemini",
        "approved_requirements": [],
        "deliverables": [{"text": "Should not appear when nothing is approved", "completed": False}],
        "unresolved_items": [
            {
                "id": "U1",
                "requirement": "Urgent delivery",
                "evidence_phrase": "ASAP",
                "ambiguity_tag": "Missing Metric",
                "explanation": "No date specified.",
            }
        ],
        "missing_decisions": [
            {
                "id": "M1",
                "decision": "Project budget range",
                "why_it_matters": "Guides scope.",
            }
        ],
        "questions": [],
    }

    res = client.post("/api/export-pdf", json=payload)
    assert res.status_code == 200
    reader = PdfReader(BytesIO(res.content))
    extracted = "\n".join(page.extract_text() or "" for page in reader.pages)

    assert (
        "No deliverables yet. This checklist is filled in from approved requirements as they are confirmed."
        in extracted
    )
    assert "Should not appear when nothing is approved" not in extracted
    assert "P1 = ask first. Lower numbers block scoping or estimating." in extracted
    assert "Linked item" in extracted
    assert "P1" in extracted and "P2" in extracted
    assert "U1" in extracted and "M1" in extracted


def test_export_pdf_long_original_request_flows_across_multiple_pages():
    long_paragraphs = "\n".join(
        f"Message {i}: The client requested detailed catalog pages, seasonal pastries, "
        f"opening hours, allergen notes, and bakery location details for branch #{i}."
        for i in range(1, 75)
    )

    payload = {
        "project_title": "Multi-Page Long Request Stress Test",
        "original_request": long_paragraphs,
        "analysis_mode": "gemini",
        "approved_requirements": [],
        "deliverables": [],
        "unresolved_items": [],
        "missing_decisions": [],
        "questions": [],
    }

    res = client.post("/api/export-pdf", json=payload)
    assert res.status_code == 200
    assert res.content.startswith(b"%PDF")

    reader = PdfReader(BytesIO(res.content))
    assert len(reader.pages) >= 2
    full_text = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert "Message 1:" in full_text
    assert "Message 74:" in full_text
    assert f"Page {len(reader.pages)} of {len(reader.pages)}" in full_text


def test_export_pdf_section4_empty_state_wording_distinguishes_never_detected_vs_resolved():
    # Case 1: No unresolved items AND none were ever resolved -> never claim "have been resolved"
    payload_clean = {
        "project_title": "Clean Scope Brief",
        "original_request": "Build a 3-page static brochure site with Home, About, and Contact.",
        "analysis_mode": "gemini",
        "approved_requirements": [
            {
                "id": "C1",
                "requirement": "Build a 3-page static brochure site",
                "evidence_phrase": "3-page static brochure site",
                "source_type": "original",
            }
        ],
        "deliverables": [],
        "unresolved_items": [],
        "missing_decisions": [],
        "questions": [],
    }
    res_clean = client.post("/api/export-pdf", json=payload_clean)
    assert res_clean.status_code == 200
    text_clean = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(res_clean.content)).pages)
    assert "No ambiguous or contradictory wording was detected in the original request." in text_clean
    assert "have been resolved" not in text_clean

    # Case 2: Unclear items existed and were approved via clarification -> OK to say resolved
    payload_resolved = {
        "project_title": "Resolved Brief",
        "original_request": "Build a modern brochure site.",
        "analysis_mode": "gemini",
        "approved_requirements": [
            {
                "id": "C1",
                "requirement": "Minimalist typography and navy palette",
                "evidence_phrase": "modern",
                "source_type": "clarification_unclear",
                "client_answer": "Use minimalist typography and navy palette.",
            }
        ],
        "deliverables": [],
        "unresolved_items": [],
        "missing_decisions": [],
        "questions": [],
    }
    res_resolved = client.post("/api/export-pdf", json=payload_resolved)
    assert res_resolved.status_code == 200
    text_resolved = "\n".join(
        p.extract_text() or "" for p in PdfReader(BytesIO(res_resolved.content)).pages
    )
    assert "All previously identified ambiguities and contradictions have been resolved." in text_resolved
    assert "No ambiguous or contradictory wording was detected" not in text_resolved


def test_export_pdf_rejects_empty_original_request():
    res = client.post(
        "/api/export-pdf",
        json={
            "project_title": "Invalid",
            "original_request": "   ",
        },
    )
    assert res.status_code == 422


def test_export_pdf_consolidates_paired_contradiction_without_duplicate_p2_and_preserves_independent_conflicts():
    # Exact supplied input: U1 + U2 paired timeline contradiction must produce ONE P1 question linking U1, U2
    # (even if related_item_ids is omitted or empty, e.g. from legacy payloads)
    supplied_input = (
        "Our budget is ₹25,000. The website should be ready within 10 days. "
        "Actually, we may need 30 days."
    )
    payload = {
        "project_title": "INR Budget & Timeline Conflict Brief",
        "original_request": supplied_input,
        "analysis_mode": "gemini",
        "approved_requirements": [
            {
                "id": "C1",
                "requirement": "Project budget of ₹25,000",
                "evidence_phrase": "budget is ₹25,000",
                "source_type": "original",
            }
        ],
        "deliverables": [],
        "unresolved_items": [
            {
                "id": "U1",
                "requirement": "Conflicting delivery timeline (within 10 days)",
                "evidence_phrase": "ready within 10 days",
                "ambiguity_tag": "Contradiction",
                "explanation": "Conflicts with 30 days.",
            },
            {
                "id": "U2",
                "requirement": "Conflicting delivery timeline (30 days)",
                "evidence_phrase": "may need 30 days",
                "ambiguity_tag": "Contradiction",
                "explanation": "Conflicts with 10 days.",
            },
        ],
        "missing_decisions": [
            {
                "id": "M1",
                "decision": "Required website pages",
                "why_it_matters": "Page count determines scope.",
            }
        ],
        "questions": [
            {
                "id": "Q1",
                "question": "Should we plan for a 10-day delivery deadline or a 30-day timeline?",
                "related_item_id": "U1",
                "related_item_ids": ["U1", "U2"],
                "priority": 1,
                "category": "Contradiction",
                "reason": "Timeline changes scheduling and effort.",
            }
        ],
    }

    res = client.post("/api/export-pdf", json=payload)
    assert res.status_code == 200
    text = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(res.content)).pages)

    # Both contradiction evidence phrases preserved in Unresolved section
    assert "ready within 10 days" in text
    assert "may need 30 days" in text
    # Single consolidated P1 contradiction question linking U1, U2 — NO duplicate P2 question
    assert "P1 U1, U2 Contradiction Should we plan for a 10-day delivery deadline or a 30-day timeline?" in text
    assert 'Which option is final regarding "may need 30 days"' not in text
    assert "P2 M1 Missing Decision" in text
    # Only explicitly approved C1 appears in Approved Scope; unapproved website deliverable is not auto-approved
    assert "Project budget of" in text

    # Also verify legacy payload omitting related_item_ids still consolidates U1 & U2 cleanly
    legacy_payload = {
        **payload,
        "questions": [
            {
                "id": "Q1",
                "question": "Should we plan for a 10-day delivery deadline or a 30-day timeline?",
                "related_item_id": "U1",
                "priority": 1,
                "category": "Contradiction",
                "reason": "Timeline changes scheduling.",
            }
        ],
    }
    res_legacy = client.post("/api/export-pdf", json=legacy_payload)
    assert res_legacy.status_code == 200
    text_legacy = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(res_legacy.content)).pages)
    assert "P1 U1, U2 Contradiction" in text_legacy
    assert 'Which option is final regarding "may need 30 days"' not in text_legacy

    # Verify independent contradictions (budget + technology) stay separate questions in PDF
    independent_payload = {
        "project_title": "Independent Contradictions Brief",
        "original_request": "Budget ₹25,000 or ₹50,000. Build in React or WordPress.",
        "analysis_mode": "gemini",
        "approved_requirements": [],
        "deliverables": [],
        "unresolved_items": [
            {
                "id": "U1",
                "requirement": "Budget option 1",
                "evidence_phrase": "₹25,000",
                "ambiguity_tag": "Contradiction",
                "explanation": "Conflicts with ₹50,000.",
            },
            {
                "id": "U2",
                "requirement": "Budget option 2",
                "evidence_phrase": "₹50,000",
                "ambiguity_tag": "Contradiction",
                "explanation": "Conflicts with ₹25,000.",
            },
            {
                "id": "U3",
                "requirement": "Tech option 1",
                "evidence_phrase": "React",
                "ambiguity_tag": "Contradiction",
                "explanation": "Conflicts with WordPress.",
            },
            {
                "id": "U4",
                "requirement": "Tech option 2",
                "evidence_phrase": "WordPress",
                "ambiguity_tag": "Contradiction",
                "explanation": "Conflicts with React.",
            },
        ],
        "missing_decisions": [],
        "questions": [],  # Let PDF safety synthesis generate consolidated questions
    }
    res_ind = client.post("/api/export-pdf", json=independent_payload)
    assert res_ind.status_code == 200
    text_ind = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(res_ind.content)).pages)
    assert "P1 U1, U2 Contradiction" in text_ind
    assert "P2 U3, U4 Contradiction" in text_ind
    assert "P3" not in text_ind

