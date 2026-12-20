"""ReportLab A4 PDF exporter for BriefReady project briefs."""

from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Tuple
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.schemas.export import ExportPdfRequest, ExportQuestionItem
from app.services.analysis_pipeline import (
    contradiction_topic_for_fields,
    question_urgency_sort_key,
    synthesize_impact_reason,
    synthesize_missing_question_text,
    synthesize_unclear_question_text,
)

# BriefReady Visual Identity (Consistent Deep Burgundy, Mocha Cream & Cosmic Latte)
NAVY = colors.HexColor("#4A1428")        # Brand primary: Deep Burgundy
PERIWINKLE = colors.HexColor("#4A1428")  # Accent bar: Deep Burgundy
STEEL_BLUE = colors.HexColor("#64748B")  # Neutral Slate for Missing & secondary tables
ICE_BLUE = colors.HexColor("#E8D5C4")    # Mocha Cream dividers & header metadata
SOFT_BEIGE = colors.HexColor("#FFF8E7")  # Cosmic Latte notice tint
PALE_AQUA = colors.HexColor("#F5ECE2")   # Subtle warm mocha striping
WARM_CREAM = colors.HexColor("#FFF8E7")

TEXT_DARK = colors.HexColor("#240A14")
TEXT_MUTED = colors.HexColor("#56303E")
BORDER_SUBTLE = colors.HexColor("#D6C3B5")
GREEN_TEXT = colors.HexColor("#123D2C")
GREEN_BG = colors.HexColor("#E9FDF3")
AMBER_TEXT = colors.HexColor("#513500")
AMBER_BG = colors.HexColor("#FFF6DC")
RED_TEXT = colors.HexColor("#5A0B1E")
RED_BG = colors.HexColor("#FFE8EE")

_FONT_CACHE: Tuple[str, str] | None = None


def _resolve_fonts() -> Tuple[str, str]:
    """Register a Unicode-capable TrueType font pair if available, else Helvetica."""
    global _FONT_CACHE
    if _FONT_CACHE is not None:
        return _FONT_CACHE

    candidate_pairs = [
        # Linux (DejaVu)
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "BriefReadySans",
            "BriefReadySans-Bold",
        ),
        # Linux (Liberation)
        (
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "BriefReadySans",
            "BriefReadySans-Bold",
        ),
        # macOS (Arial with full Latin/Unicode coverage)
        (
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "BriefReadySans",
            "BriefReadySans-Bold",
        ),
        # macOS fallback (Arial Unicode MS)
        (
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
            "BriefReadyUnicode",
            "BriefReadyUnicode",
        ),
    ]

    for reg_path, bold_path, reg_name, bold_name in candidate_pairs:
        if Path(reg_path).is_file() and Path(bold_path).is_file():
            try:
                if reg_name not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont(reg_name, reg_path))
                if bold_name not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont(bold_name, bold_path))
                pdfmetrics.registerFontFamily(
                    reg_name,
                    normal=reg_name,
                    bold=bold_name,
                    italic=reg_name,
                    boldItalic=bold_name,
                )
                _FONT_CACHE = (reg_name, bold_name)
                return _FONT_CACHE
            except Exception:
                continue

    _FONT_CACHE = ("Helvetica", "Helvetica-Bold")
    return _FONT_CACHE


def _safe(text: str | None) -> str:
    """XML-escape arbitrary Unicode text for safe ReportLab Paragraph rendering."""
    if not text:
        return ""
    return escape(text).replace("\r\n", "\n").replace("\r", "\n")


class _NumberedCanvas(canvas.Canvas):
    """Canvas subclass that renders page numbers and a scoping disclaimer on every page."""

    def __init__(self, *args, font_regular: str = "Helvetica", **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []
        self._font_regular = font_regular

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(total_pages)
            super().showPage()
        super().save()

    def _draw_footer(self, total_pages: int):
        page_width, _ = A4
        self.saveState()
        self.setStrokeColor(ICE_BLUE)
        self.setLineWidth(0.6)
        self.line(18 * mm, 16 * mm, page_width - 18 * mm, 16 * mm)

        self.setFont(self._font_regular, 7.5)
        self.setFillColor(TEXT_MUTED)
        self.drawString(
            18 * mm,
            11.5 * mm,
            "BriefReady Project Brief — Working scoping document only; not a legal contract.",
        )
        self.drawRightString(
            page_width - 18 * mm,
            11.5 * mm,
            f"Page {self._pageNumber} of {total_pages}",
        )
        self.restoreState()


def generate_brief_pdf(payload: ExportPdfRequest) -> bytes:
    """Build and return the A4 BriefReady project brief as PDF bytes."""
    font_regular, font_bold = _resolve_fonts()
    buffer = BytesIO()
    page_width, _ = A4
    margin_x = 18 * mm
    usable_width = page_width - 2 * margin_x

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=margin_x,
        rightMargin=margin_x,
        topMargin=18 * mm,
        bottomMargin=22 * mm,
        title=f"BriefReady — {payload.project_title}",
        author="BriefReady",
    )

    base = getSampleStyleSheet()
    styles = {
        "brand": ParagraphStyle(
            "Brand",
            parent=base["Normal"],
            fontName=font_bold,
            fontSize=9,
            leading=12,
            textColor=ICE_BLUE,
            spaceAfter=2,
        ),
        "title": ParagraphStyle(
            "DocTitle",
            parent=base["Title"],
            fontName=font_bold,
            fontSize=19,
            leading=24,
            textColor=colors.white,
            alignment=TA_LEFT,
            spaceAfter=4,
        ),
        "subtitle": ParagraphStyle(
            "DocSubtitle",
            parent=base["Normal"],
            fontName=font_regular,
            fontSize=9,
            leading=13,
            textColor=ICE_BLUE,
        ),
        "h2": ParagraphStyle(
            "SectionHeading",
            parent=base["Heading2"],
            fontName=font_bold,
            fontSize=12.5,
            leading=16,
            textColor=NAVY,
            spaceBefore=12,
            spaceAfter=4,
            keepWithNext=True,
        ),
        "body": ParagraphStyle(
            "Body",
            parent=base["Normal"],
            fontName=font_regular,
            fontSize=9.5,
            leading=14,
            textColor=TEXT_DARK,
            spaceAfter=4,
            wordWrap="CJK",
        ),
        "muted": ParagraphStyle(
            "Muted",
            parent=base["Normal"],
            fontName=font_regular,
            fontSize=8.5,
            leading=12,
            textColor=TEXT_MUTED,
            spaceAfter=4,
        ),
        "section_intro": ParagraphStyle(
            "SectionIntro",
            parent=base["Normal"],
            fontName=font_regular,
            fontSize=8.5,
            leading=12,
            textColor=TEXT_MUTED,
            spaceAfter=4,
            keepWithNext=True,
        ),
        "quote_line": ParagraphStyle(
            "QuoteLine",
            parent=base["Normal"],
            fontName=font_regular,
            fontSize=9.2,
            leading=13.5,
            textColor=TEXT_DARK,
            leftIndent=8,
            rightIndent=6,
            spaceAfter=3,
        ),
        "table_header": ParagraphStyle(
            "TableHeader",
            parent=base["Normal"],
            fontName=font_bold,
            fontSize=8.5,
            leading=11.5,
            textColor=colors.white,
        ),
        "table_cell": ParagraphStyle(
            "TableCell",
            parent=base["Normal"],
            fontName=font_regular,
            fontSize=8.7,
            leading=12.5,
            textColor=TEXT_DARK,
        ),
        "table_cell_bold": ParagraphStyle(
            "TableCellBold",
            parent=base["Normal"],
            fontName=font_bold,
            fontSize=8.7,
            leading=12.5,
            textColor=NAVY,
        ),
    }

    story = []
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    mode_label = (
        "Gemini AI Analysis"
        if payload.analysis_mode == "gemini"
        else "Deterministic Fallback Analysis"
    )

    # 1. Header Banner
    header_content = [
        [Paragraph("BRIEFREADY • EVIDENCE-BACKED PROJECT BRIEF", styles["brand"])],
        [Paragraph(_safe(payload.project_title), styles["title"])],
        [
            Paragraph(
                f"Generated {generated_at} &nbsp;|&nbsp; Source Mode: {mode_label} &nbsp;|&nbsp; "
                f"Approved Scope Items: {len(payload.approved_requirements)} &nbsp;|&nbsp; "
                f"Open Items (To Be Confirmed): {len(payload.unresolved_items) + len(payload.missing_decisions)}",
                styles["subtitle"],
            )
        ],
    ]
    header_table = Table(header_content, colWidths=[usable_width])
    header_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), NAVY),
                ("LEFTPADDING", (0, 0), (-1, -1), 14),
                ("RIGHTPADDING", (0, 0), (-1, -1), 14),
                ("TOPPADDING", (0, 0), (0, 0), 12),
                ("BOTTOMPADDING", (0, -1), (-1, -1), 12),
                ("TOPPADDING", (0, 1), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -2), 2),
            ]
        )
    )
    story.append(header_table)
    story.append(Spacer(1, 5))

    # Non-legal-contract notice box
    notice_table = Table(
        [
            [
                Paragraph(
                    "<b>Scope Discipline Notice:</b> Only explicitly human-approved requirements appear in "
                    "the Approved Scope section below. All unresolved ambiguities and missing decisions are "
                    "marked <b>To be confirmed</b>. This brief is a working alignment draft, not a legal contract.",
                    styles["muted"],
                )
            ]
        ],
        colWidths=[usable_width],
    )
    notice_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), SOFT_BEIGE),
                ("LINEBEFORE", (0, 0), (0, -1), 3, PERIWINKLE),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(notice_table)

    if payload.summary_notes and payload.summary_notes.strip():
        story.append(Spacer(1, 6))
        story.append(Paragraph("Project Overview & Notes", styles["h2"]))
        notes_hr = HRFlowable(width="100%", thickness=0.8, color=ICE_BLUE, spaceAfter=6)
        notes_hr.keepWithNext = True
        story.append(notes_hr)
        for para_line in payload.summary_notes.strip().split("\n"):
            if para_line.strip():
                story.append(Paragraph(_safe(para_line), styles["body"]))

    def add_section_heading(title: str):
        story.append(Paragraph(title, styles["h2"]))
        hr = HRFlowable(width="100%", thickness=1.0, color=STEEL_BLUE, spaceAfter=6)
        hr.keepWithNext = True
        story.append(hr)

    # 2. Original Client Request (preserved verbatim; split cleanly across paragraphs for multi-page flow)
    add_section_heading("1. Original Client Request (Verbatim)")
    story.append(
        Paragraph(
            "Preserved exactly as received from the client. Highlighted evidence and clarifications below reference this source record.",
            styles["section_intro"],
        )
    )
    raw_lines = payload.original_request.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # Build one flowable row per paragraph/line so arbitrarily long requests split smoothly across pages
    for raw_line in raw_lines:
        display_line = _safe(raw_line) if raw_line.strip() else "&nbsp;"
        line_box = Table(
            [[Paragraph(display_line, styles["quote_line"])]],
            colWidths=[usable_width],
        )
        line_box.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                    ("LINEBEFORE", (0, 0), (0, -1), 2.5, STEEL_BLUE),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 2),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ]
            )
        )
        story.append(line_box)
    story.append(Spacer(1, 4))

    # 3. Approved Confirmed Requirements
    add_section_heading("2. Approved Confirmed Requirements")
    if not payload.approved_requirements:
        story.append(
            Paragraph(
                "<i>No requirements have been explicitly approved yet. Unapproved draft items are excluded from agreed scope.</i>",
                styles["muted"],
            )
        )
    else:
        rows = [
            [
                Paragraph("ID", styles["table_header"]),
                Paragraph("Approved Requirement", styles["table_header"]),
                Paragraph("Basis & Evidence Distinction", styles["table_header"]),
            ]
        ]
        for item in payload.approved_requirements:
            if item.source_type == "original":
                evidence_html = (
                    f"<b>Source:</b> Original request<br/>"
                    f"<b>Verbatim evidence:</b> &ldquo;{_safe(item.evidence_phrase or '')}&rdquo;"
                )
            elif item.source_type == "clarification_unclear":
                parts = ["<b>Source:</b> Approved client clarification (resolved ambiguity)"]
                if item.evidence_phrase:
                    parts.append(
                        f"<b>Original wording:</b> &ldquo;{_safe(item.evidence_phrase)}&rdquo;"
                    )
                if item.client_answer:
                    parts.append(f"<b>Client clarification:</b> {_safe(item.client_answer)}")
                evidence_html = "<br/>".join(parts)
            else:
                parts = [
                    "<b>Source:</b> Approved client clarification (decision absent from original request)"
                ]
                if item.original_question:
                    parts.append(f"<b>Original decision:</b> {_safe(item.original_question)}")
                if item.client_answer:
                    parts.append(f"<b>Client clarification:</b> {_safe(item.client_answer)}")
                evidence_html = "<br/>".join(parts)

            rows.append(
                [
                    Paragraph(_safe(item.id), styles["table_cell_bold"]),
                    Paragraph(_safe(item.requirement), styles["table_cell"]),
                    Paragraph(evidence_html, styles["table_cell"]),
                ]
            )

        approved_table = Table(
            rows,
            colWidths=[16 * mm, usable_width * 0.44, usable_width - 16 * mm - usable_width * 0.44],
            repeatRows=1,
        )
        approved_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, GREEN_BG]),
                    ("GRID", (0, 0), (-1, -1), 0.5, BORDER_SUBTLE),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(approved_table)

    # 4. Deliverables Checklist (strictly derived from approved requirements only)
    add_section_heading("3. Deliverables Checklist")
    if not payload.approved_requirements:
        story.append(
            Paragraph(
                "No deliverables yet. This checklist is filled in from approved requirements as they are confirmed.",
                styles["muted"],
            )
        )
    else:
        completed_by_text = {
            d.text.strip().lower(): d.completed for d in payload.deliverables if d.text.strip()
        }
        deliv_rows = [
            [
                Paragraph("Status", styles["table_header"]),
                Paragraph("Deliverable (from Approved Scope)", styles["table_header"]),
            ]
        ]
        for req_item in payload.approved_requirements:
            req_text = req_item.requirement.strip()
            is_done = completed_by_text.get(req_text.lower(), False)
            mark = "[x] Ready" if is_done else "[ ] Planned"
            deliv_rows.append(
                [
                    Paragraph(mark, styles["table_cell_bold"]),
                    Paragraph(_safe(req_text), styles["table_cell"]),
                ]
            )
        deliv_table = Table(
            deliv_rows,
            colWidths=[24 * mm, usable_width - 24 * mm],
            repeatRows=1,
        )
        deliv_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), STEEL_BLUE),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PALE_AQUA]),
                    ("GRID", (0, 0), (-1, -1), 0.5, BORDER_SUBTLE),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(deliv_table)

    # 5. Unresolved Requirements (To be confirmed)
    add_section_heading("4. Unresolved Requirements (To Be Confirmed)")
    if not payload.unresolved_items:
        had_resolved_unclear = any(
            item.source_type == "clarification_unclear"
            for item in payload.approved_requirements
        )
        empty_unclear_msg = (
            "<i>All previously identified ambiguities and contradictions have been resolved.</i>"
            if had_resolved_unclear
            else "No ambiguous or contradictory wording was detected in the original request."
        )
        story.append(Paragraph(empty_unclear_msg, styles["muted"]))
    else:
        story.append(
            Paragraph(
                "These items were mentioned in the original request but remain ambiguous, risky, or contradictory. "
                "Status: <b>To be confirmed</b>.",
                styles["section_intro"],
            )
        )
        unclear_rows = [
            [
                Paragraph("ID & Status", styles["table_header"]),
                Paragraph("Ambiguity Tag", styles["table_header"]),
                Paragraph("Item, Original Wording & Explanation", styles["table_header"]),
            ]
        ]
        row_styles = [
            ("BACKGROUND", (0, 0), (-1, 0), NAVY),
            ("GRID", (0, 0), (-1, -1), 0.5, BORDER_SUBTLE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]
        for idx, item in enumerate(payload.unresolved_items, start=1):
            is_contradiction = item.ambiguity_tag.lower() == "contradiction"
            bg = RED_BG if is_contradiction else AMBER_BG
            row_styles.append(("BACKGROUND", (0, idx), (-1, idx), bg))

            details_parts = [f"<b>{_safe(item.requirement)}</b>"]
            if item.evidence_phrase:
                details_parts.append(
                    f"<b>Original wording:</b> &ldquo;{_safe(item.evidence_phrase)}&rdquo;"
                )
            details_parts.append(f"<b>Why unclear:</b> {_safe(item.explanation)}")

            unclear_rows.append(
                [
                    Paragraph(f"<b>{_safe(item.id)}</b><br/>To be confirmed", styles["table_cell"]),
                    Paragraph(f"<b>{_safe(item.ambiguity_tag)}</b>", styles["table_cell"]),
                    Paragraph("<br/>".join(details_parts), styles["table_cell"]),
                ]
            )

        unclear_table = Table(
            unclear_rows,
            colWidths=[28 * mm, 36 * mm, usable_width - 64 * mm],
            repeatRows=1,
        )
        unclear_table.setStyle(TableStyle(row_styles))
        story.append(unclear_table)

    # 6. Missing Decisions (To be confirmed)
    add_section_heading("5. Missing Decisions (To Be Confirmed)")
    if not payload.missing_decisions:
        story.append(
            Paragraph(
                "<i>No open missing decisions remain.</i>",
                styles["muted"],
            )
        )
    else:
        story.append(
            Paragraph(
                "The following project decisions were not provided in the original request. "
                "They are open questions — <b>not</b> confirmed requirements. Status: <b>To be confirmed</b>.",
                styles["section_intro"],
            )
        )
        missing_rows = [
            [
                Paragraph("ID & Status", styles["table_header"]),
                Paragraph("Missing Decision", styles["table_header"]),
                Paragraph("Why It Matters", styles["table_header"]),
            ]
        ]
        for item in payload.missing_decisions:
            missing_rows.append(
                [
                    Paragraph(f"<b>{_safe(item.id)}</b><br/>To be confirmed", styles["table_cell"]),
                    Paragraph(f"<b>{_safe(item.decision)}</b>", styles["table_cell"]),
                    Paragraph(_safe(item.why_it_matters), styles["table_cell"]),
                ]
            )
        missing_table = Table(
            missing_rows,
            colWidths=[28 * mm, usable_width * 0.34, usable_width - 28 * mm - usable_width * 0.34],
            repeatRows=1,
        )
        missing_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), STEEL_BLUE),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                    ("GRID", (0, 0), (-1, -1), 0.5, BORDER_SUBTLE),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(missing_table)

    # 7. Questions Requiring Client Clarification
    add_section_heading("6. Questions Requiring Client Clarification")

    # Safety validation before building PDF:
    # - Respect multi-item consolidation via related_item_ids AND paired contradiction topics.
    # - Never synthesize a duplicate question for the second half of an already-covered conflict.
    # - Ensure every open U# and M# item is covered by at least one question.
    unresolved_by_id = {u.id: u for u in payload.unresolved_items}
    missing_by_id = {m.id: m for m in payload.missing_decisions}

    pdf_contradiction_groups: dict[str, list[str]] = {}
    for u in payload.unresolved_items:
        if u.ambiguity_tag.lower() == "contradiction":
            topic = contradiction_topic_for_fields(
                u.evidence_phrase, u.requirement, u.explanation
            )
            if topic is not None:
                pdf_contradiction_groups.setdefault(topic, []).append(u.id)

    prepared_questions: list[ExportQuestionItem] = []
    covered_ids: set[str] = set()

    def _collect_question_links(q: ExportQuestionItem) -> list[str]:
        links: list[str] = []
        if q.related_item_id:
            links.append(q.related_item_id)
        for extra in q.related_item_ids:
            if extra and extra not in links:
                links.append(extra)
        # Expand paired contradiction topics so a single conflict question covers both halves
        for lid in list(links):
            u_ref = unresolved_by_id.get(lid)
            if u_ref and u_ref.ambiguity_tag.lower() == "contradiction":
                topic = contradiction_topic_for_fields(
                    u_ref.evidence_phrase, u_ref.requirement, u_ref.explanation
                )
                if topic is not None:
                    for peer_id in pdf_contradiction_groups.get(topic, []):
                        if peer_id not in links:
                            links.append(peer_id)
        return links

    for q in payload.questions:
        links = _collect_question_links(q)
        if links and all(lid in covered_ids for lid in links):
            # Already fully covered by an earlier consolidated question (e.g. paired contradiction)
            continue
        covered_ids.update(links)
        primary_id = links[0] if links else q.related_item_id
        prepared_questions.append(
            q.model_copy(
                update={
                    "related_item_id": primary_id,
                    "related_item_ids": links,
                }
            )
        )

    for u in payload.unresolved_items:
        if u.id in covered_ids:
            continue
        if u.ambiguity_tag.lower() == "contradiction":
            topic = contradiction_topic_for_fields(
                u.evidence_phrase, u.requirement, u.explanation
            )
            peer_ids = (
                pdf_contradiction_groups.get(topic, [u.id])
                if topic is not None
                else [u.id]
            )
            group_ids = [uid for uid in peer_ids if uid not in covered_ids]
            if not group_ids:
                continue
            phrases = [
                f'"{unresolved_by_id[uid].evidence_phrase or unresolved_by_id[uid].requirement}"'
                for uid in group_ids[:3]
            ]
            phrases_summary = " vs. ".join(phrases)
            q_text = f"Which statement is final — {phrases_summary}?"
            q_reason = synthesize_impact_reason(
                "Contradiction", phrases_summary, u.explanation
            )
            covered_ids.update(group_ids)
            prepared_questions.append(
                ExportQuestionItem(
                    id=f"Q{len(prepared_questions) + 1}",
                    question=q_text,
                    related_item_id=group_ids[0],
                    related_item_ids=group_ids,
                    priority=1,
                    category="Contradiction",
                    reason=q_reason,
                )
            )
            continue

        q_text = synthesize_unclear_question_text(
            u.ambiguity_tag,
            u.evidence_phrase or u.requirement,
            u.requirement,
        )
        prepared_questions.append(
            ExportQuestionItem(
                id=f"Q{len(prepared_questions) + 1}",
                question=q_text,
                related_item_id=u.id,
                related_item_ids=[u.id],
                priority=1,
                category=u.ambiguity_tag,
                reason=u.explanation,
            )
        )
        covered_ids.add(u.id)

    for m in payload.missing_decisions:
        if m.id not in covered_ids:
            q_text = synthesize_missing_question_text(m.decision, m.why_it_matters)
            prepared_questions.append(
                ExportQuestionItem(
                    id=f"Q{len(prepared_questions) + 1}",
                    question=q_text,
                    related_item_id=m.id,
                    related_item_ids=[m.id],
                    priority=1,
                    category="Missing Decision",
                    reason=m.why_it_matters,
                )
            )
            covered_ids.add(m.id)

    if not prepared_questions:
        story.append(
            Paragraph(
                "<i>No open clarification questions remain.</i>",
                styles["muted"],
            )
        )
    else:
        story.append(
            Paragraph(
                "P1 = ask first. Lower numbers block scoping or estimating.",
                styles["section_intro"],
            )
        )

        def _pdf_q_sort_key(pair: tuple[int, ExportQuestionItem]) -> tuple[int, int, int]:
            orig_idx, q = pair
            rel_text = q.question
            if q.related_item_id and q.related_item_id in missing_by_id:
                m_ref = missing_by_id[q.related_item_id]
                rel_text = f"{m_ref.decision} {m_ref.why_it_matters}"
            elif q.related_item_id and q.related_item_id in unresolved_by_id:
                u_ref = unresolved_by_id[q.related_item_id]
                rel_text = f"{u_ref.requirement} {u_ref.evidence_phrase or ''}"
            return question_urgency_sort_key(q.category, rel_text, orig_idx)

        sorted_qs = [
            q for _, q in sorted(enumerate(prepared_questions), key=_pdf_q_sort_key)
        ]

        q_rows = [
            [
                Paragraph("Priority", styles["table_header"]),
                Paragraph("Linked item", styles["table_header"]),
                Paragraph("Category", styles["table_header"]),
                Paragraph("Question & Context", styles["table_header"]),
            ]
        ]
        q_styles = [
            ("BACKGROUND", (0, 0), (-1, 0), NAVY),
            ("GRID", (0, 0), (-1, -1), 0.5, BORDER_SUBTLE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]
        for idx, q in enumerate(sorted_qs, start=1):
            if q.category.lower() == "contradiction":
                q_styles.append(("BACKGROUND", (0, idx), (-1, idx), RED_BG))
            elif idx % 2 == 0:
                q_styles.append(("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#F8FAFC")))

            q_body = f"<b>{_safe(q.question)}</b>"
            if q.reason:
                q_body += f"<br/><font color='#475569'>Reason: {_safe(q.reason)}</font>"
            display_links = q.related_item_ids or ([q.related_item_id] if q.related_item_id else [])
            linked_label = _safe(", ".join(display_links)) if display_links else "—"
            q_rows.append(
                [
                    Paragraph(f"<b>P{idx}</b>", styles["table_cell"]),
                    Paragraph(f"<b>{linked_label}</b>", styles["table_cell"]),
                    Paragraph(_safe(q.category), styles["table_cell"]),
                    Paragraph(q_body, styles["table_cell"]),
                ]
            )
        q_table = Table(
            q_rows,
            colWidths=[21 * mm, 22 * mm, 33 * mm, usable_width - 76 * mm],
            repeatRows=1,
        )
        q_table.setStyle(TableStyle(q_styles))
        story.append(q_table)

    doc.build(
        story,
        canvasmaker=lambda *args, **kwargs: _NumberedCanvas(
            *args, font_regular=font_regular, **kwargs
        ),
    )
    return buffer.getvalue()

