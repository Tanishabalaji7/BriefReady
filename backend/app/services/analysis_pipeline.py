"""Orchestration pipeline connecting Gemini/Fallback, span matching, and normalization."""

from __future__ import annotations

import logging
from typing import Optional

from app.config import Settings
from app.schemas.analysis import (
    AnalyzeResponse,
    ClarificationQuestion,
    ConfirmedItem,
    MissingItem,
    RawAnalysisOutput,
    UnclearItem,
)
from app.services.fallback_analyzer import analyze_with_fallback
from app.services.gemini_analyzer import GeminiAnalysisError, analyze_with_gemini
from app.utils.span_matcher import match_evidence_span, normalize_with_index_map

logger = logging.getLogger(__name__)


def verify_and_normalize_analysis(
    original_text: str,
    raw_output: RawAnalysisOutput,
    *,
    analysis_mode: str,
    fallback_reason: Optional[str] = None,
) -> AnalyzeResponse:
    """Verify every Confirmed and Unclear item against original_text and compute exact offsets.

    Any Confirmed or Unclear item whose evidence_phrase cannot be located in
    original_text is removed and counted in dropped_count.
    """
    normalized_source = normalize_with_index_map(original_text)
    dropped_count = 0
    id_remap: dict[str, str] = {}
    used_spans: list[tuple[int, int]] = []

    confirmed: list[ConfirmedItem] = []
    for raw_item in raw_output.confirmed:
        context = " ".join(
            part for part in (raw_item.context_hint, raw_item.requirement) if part
        )
        span = match_evidence_span(
            original_text,
            raw_item.evidence_phrase,
            normalized_source=normalized_source,
            context_text=context,
            used_spans=used_spans,
        )
        if span is None:
            dropped_count += 1
            continue

        start, end = span
        used_spans.append(span)
        new_id = f"C{len(confirmed) + 1}"
        if raw_item.id:
            id_remap[raw_item.id] = new_id

        confirmed.append(
            ConfirmedItem(
                id=new_id,
                requirement=raw_item.requirement.strip(),
                evidence_phrase=original_text[start:end],
                start=start,
                end=end,
                approved=False,  # Enforced server-side: never auto-approved
            )
        )

    unclear: list[UnclearItem] = []
    unclear_spans_used: list[tuple[int, int]] = []
    for raw_item in raw_output.unclear:
        context = " ".join(
            part
            for part in (raw_item.context_hint, raw_item.requirement, raw_item.explanation)
            if part
        )
        span = match_evidence_span(
            original_text,
            raw_item.evidence_phrase,
            normalized_source=normalized_source,
            context_text=context,
            used_spans=unclear_spans_used,
        )
        if span is None:
            dropped_count += 1
            continue

        start, end = span
        unclear_spans_used.append(span)
        new_id = f"U{len(unclear) + 1}"
        if raw_item.id:
            id_remap[raw_item.id] = new_id

        unclear.append(
            UnclearItem(
                id=new_id,
                requirement=raw_item.requirement.strip(),
                evidence_phrase=original_text[start:end],
                ambiguity_tag=raw_item.ambiguity_tag,
                explanation=raw_item.explanation.strip(),
                start=start,
                end=end,
            )
        )

    missing: list[MissingItem] = []
    for raw_item in raw_output.missing:
        new_id = f"M{len(missing) + 1}"
        if raw_item.id:
            id_remap[raw_item.id] = new_id
        missing.append(
            MissingItem(
                id=new_id,
                decision=raw_item.decision.strip(),
                why_it_matters=raw_item.why_it_matters.strip(),
            )
        )

    valid_ids = (
        {item.id for item in confirmed}
        | {item.id for item in unclear}
        | {item.id for item in missing}
    )
    unclear_tag_by_id = {item.id: item.ambiguity_tag for item in unclear}

    normalized_questions: list[ClarificationQuestion] = []
    for raw_q in raw_output.questions:
        related_id: Optional[str] = None
        if raw_q.related_item_id:
            remapped = id_remap.get(raw_q.related_item_id, raw_q.related_item_id)
            if remapped in valid_ids:
                related_id = remapped
            else:
                # Skip questions tied strictly to dropped (hallucinated) items
                continue

        category = raw_q.category.strip()
        priority = raw_q.priority
        if related_id and unclear_tag_by_id.get(related_id) == "Contradiction":
            category = "Contradiction"
            priority = 1
        elif category.lower() == "contradiction":
            category = "Contradiction"
            priority = 1

        normalized_questions.append(
            ClarificationQuestion(
                id=f"Q{len(normalized_questions) + 1}",
                question=raw_q.question.strip(),
                related_item_id=related_id,
                priority=priority,
                reason=raw_q.reason.strip(),
                category=category,
            )
        )

    # Sort questions: Contradictions always first, then priority ascending
    normalized_questions.sort(
        key=lambda q: (0 if q.category.lower() == "contradiction" else 1, q.priority)
    )
    # Reassign clean sequential Q1..Qn after sorting
    sorted_questions = [
        q.model_copy(update={"id": f"Q{idx}"})
        for idx, q in enumerate(normalized_questions, start=1)
    ]

    return AnalyzeResponse(
        original_text=original_text,
        confirmed=confirmed,
        unclear=unclear,
        missing=missing,
        questions=sorted_questions,
        dropped_count=dropped_count,
        analysis_mode=analysis_mode,
        fallback_reason=fallback_reason,
    )


def run_analysis_pipeline(text: str, settings: Settings) -> AnalyzeResponse:
    """Analyze raw client text using Gemini when available, falling back deterministically."""
    analysis_mode = "gemini"
    fallback_reason: Optional[str] = None

    if not settings.has_gemini_key:
        logger.info("GEMINI_API_KEY not configured; running deterministic fallback analyzer.")
        raw_output = analyze_with_fallback(text)
        analysis_mode = "fallback"
        fallback_reason = "GEMINI_API_KEY is not configured; deterministic rule-based analysis was used."
    else:
        try:
            raw_output = analyze_with_gemini(text, settings)
        except GeminiAnalysisError as exc:
            logger.warning("Falling back to rule-based analyzer: %s", exc)
            raw_output = analyze_with_fallback(text)
            analysis_mode = "fallback"
            fallback_reason = f"{exc} Deterministic rule-based analysis was used instead."

    return verify_and_normalize_analysis(
        text,
        raw_output,
        analysis_mode=analysis_mode,
        fallback_reason=fallback_reason,
    )

