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


def test_export_pdf_rejects_empty_original_request():
    res = client.post(
        "/api/export-pdf",
        json={
            "project_title": "Invalid",
            "original_request": "   ",
        },
    )
    assert res.status_code == 422

