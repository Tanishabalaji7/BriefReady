"""Orchestration pipeline connecting Gemini/Fallback, span matching, and normalization."""

from __future__ import annotations

import logging
import re
from typing import Optional

from app.config import Settings
from app.schemas.analysis import (
    AnalyzeResponse,
    ClarificationQuestion,
    ConfirmedItem,
    MissingItem,
    RawAnalysisOutput,
    RawMissingItem,
    UnclearItem,
)
from app.services.fallback_analyzer import analyze_with_fallback
from app.services.gemini_analyzer import GeminiAnalysisError, analyze_with_gemini
from app.utils.span_matcher import match_evidence_span, normalize_with_index_map

logger = logging.getLogger(__name__)

MAX_MISSING_ITEMS = 6

_BUDGET_MENTION_RE = re.compile(
    r"(?:\$|€|£|USD\s*|EUR\s*|GBP\s*)\s?\d[\d,]*(?:\.\d{1,2})?(?:\s?[kK])?"
    r"|\bbudget\s+(?:is|of|around|about|up\s+to)\s+\d",
    re.IGNORECASE,
)

# Split combined decisions joined by commas, " or ", or " and "
_COMBINED_SPLIT_RE = re.compile(r"\s*,\s*(?:and|or)\s+|\s*,\s*|\s+\bor\b\s+|\s+\band\b\s+", re.IGNORECASE)
_LEADING_FILLER_RE = re.compile(
    r"^(?:whether\s+(?:customers|users|visitors|clients|you)\s+(?:need|want|require)\s+|"
    r"needed\s+|required\s+|specific\s+)",
    re.IGNORECASE,
)
_TRAILING_NOISE_RE = re.compile(r"\s+(?:needs|requirements|preferences|details)$", re.IGNORECASE)


def _split_combined_decision(decision: str) -> list[str]:
    """Split a Missing item if it combines multiple decisions via commas, 'and', or 'or'.

    Ignores separators inside parenthetical clarifications like 'Content ownership (text and photos)'.
    """
    cleaned = decision.strip().rstrip(".")
    if not cleaned:
        return []

    # Temporarily mask parenthetical groups so we never split inside '(...)'
    masked_groups: list[str] = []

    def _mask(match: re.Match[str]) -> str:
        masked_groups.append(match.group(0))
        return f"__PAREN_{len(masked_groups) - 1}__"

    masked = re.sub(r"\([^)]*\)", _mask, cleaned)

    has_separator = bool(
        re.search(r",|\s+\bor\b\s+|\s+\band\b\s+", masked, re.IGNORECASE)
    )
    if not has_separator:
        return [cleaned]

    raw_parts = [p.strip(" \t\r\n,;-") for p in _COMBINED_SPLIT_RE.split(masked)]
    raw_parts = [p for p in raw_parts if len(p) >= 3]
    if len(raw_parts) <= 1:
        return [cleaned]

    normalized_parts: list[str] = []
    seen_keys: set[str] = set()
    for part in raw_parts:
        # Restore masked parenthetical groups
        for i, grp in enumerate(masked_groups):
            part = part.replace(f"__PAREN_{i}__", grp)
        item = _TRAILING_NOISE_RE.sub("", part).strip(" \t\r\n,;-")
        if len(item) < 3:
            continue
        item = item[0].upper() + item[1:]
        key = re.sub(r"\s+", " ", item.lower())
        if key not in seen_keys:
            seen_keys.add(key)
            normalized_parts.append(item)

    return normalized_parts if normalized_parts else [cleaned]


def _missing_relevance_rank(decision: str, why_it_matters: str) -> int:
    """Rank Missing items by impact on scoping & cost estimation (lower = higher priority)."""
    haystack = f"{decision} {why_it_matters}".lower()
    if any(k in haystack for k in ("budget", "cost", "price", "pricing", "spend")):
        return 0
    if any(k in haystack for k in ("page", "sitemap", "navigation", "section")):
        return 1
    if any(
        k in haystack
        for k in (
            "booking",
            "payment",
            "checkout",
            "order",
            "schedule",
            "login",
            "account",
            "membership",
            "e-commerce",
            "ecommerce",
            "integration",
            "cms",
            "feature",
        )
    ):
        return 2
    if any(
        k in haystack
        for k in ("content", "copy", "photo", "image", "text", "brand", "logo", "asset")
    ):
        return 3
    if any(k in haystack for k in ("host", "domain", "deploy", "audience", "maintenance", "seo")):
        return 4
    return 5


def _has_budget_missing_item(items: list[tuple[Optional[str], str, str]]) -> bool:
    for _, decision, why in items:
        combined = f"{decision} {why}".lower()
        if any(k in combined for k in ("budget", "cost range", "target spend")):
            return True
    return False


def _normalize_missing_items(
    original_text: str,
    raw_missing: list[RawMissingItem],
) -> tuple[list[MissingItem], dict[str, str]]:
    """Enforce one decision per Missing item, ensure budget when absent, and cap at 6."""
    expanded: list[tuple[Optional[str], str, str]] = []
    seen_decisions: set[str] = set()

    for raw_item in raw_missing:
        parts = _split_combined_decision(raw_item.decision)
        for idx, part_decision in enumerate(parts):
            key = re.sub(r"\s+", " ", _LEADING_FILLER_RE.sub("", part_decision.lower()).strip())
            if key in seen_decisions:
                continue
            seen_decisions.add(key)
            # Link original raw ID to the first split item; subsequent split items get fresh questions
            orig_id = raw_item.id if idx == 0 else None
            expanded.append((orig_id, part_decision, raw_item.why_it_matters.strip()))

    # Always include a dedicated budget decision when budget is not specified in original_text
    if not _BUDGET_MENTION_RE.search(original_text) and not _has_budget_missing_item(expanded):
        expanded.insert(
            0,
            (
                None,
                "Project budget range",
                "Knowing the target budget determines feasible scope, design complexity, and technical approach.",
            ),
        )

    # Sort by scope/cost relevance (stable sort preserves original order within each rank)
    indexed = list(enumerate(expanded))
    indexed.sort(
        key=lambda pair: (
            _missing_relevance_rank(pair[1][1], pair[1][2]),
            pair[0],
        )
    )
    capped = [item for _, item in indexed[:MAX_MISSING_ITEMS]]

    missing_items: list[MissingItem] = []
    missing_id_remap: dict[str, str] = {}
    for idx, (orig_id, decision, why) in enumerate(capped, start=1):
        new_id = f"M{idx}"
        if orig_id:
            missing_id_remap[orig_id] = new_id
        missing_items.append(
            MissingItem(
                id=new_id,
                decision=decision,
                why_it_matters=why,
            )
        )

    return missing_items, missing_id_remap


def _synthesize_unclear_question(item: UnclearItem) -> ClarificationQuestion:
    """Create a clear client-ready question for an Unclear item lacking a linked question."""
    tag = item.ambiguity_tag
    phrase = item.evidence_phrase
    if tag == "Contradiction":
        q_text = f'Could you confirm which statement applies regarding "{phrase}" so we resolve the conflict?'
    elif tag == "Missing Metric":
        q_text = f'Could you specify a concrete target, metric, or exact date for "{phrase}"?'
    elif tag == "Hidden Scope Multiplier":
        q_text = f'What specific features and scope should be included for "{phrase}"?'
    else:
        q_text = f'Could you share examples or concrete criteria for what "{phrase}" means for this project?'

    return ClarificationQuestion(
        id="Q_TMP",
        question=q_text,
        related_item_id=item.id,
        priority=1,
        reason=item.explanation,
        category=tag,
    )


def _synthesize_missing_question(item: MissingItem) -> ClarificationQuestion:
    """Create a clear client-ready question for a Missing item lacking a linked question."""
    lower = item.decision.lower()
    if any(k in lower for k in ("budget", "cost", "pricing")):
        q_text = "What is your target budget range for this project?"
    elif any(k in lower for k in ("page", "sitemap")):
        q_text = "Which specific pages or sections should be included in the initial launch?"
    elif any(k in lower for k in ("content", "copy", "photo", "image", "asset")):
        q_text = "Will you provide the website copy, photos, and brand assets, or should content creation be scoped?"
    elif "booking" in lower:
        q_text = "Do visitors need online booking functionality on the website, or only contact/inquiry details?"
    elif "payment" in lower:
        q_text = "Will the website need online payment processing, or will payments happen in person/offline?"
    elif "schedule" in lower:
        q_text = "Should the website display a live or regularly updated schedule, and how will it be managed?"
    else:
        clean_topic = item.decision.strip().rstrip(".?").lower()
        q_text = f"Could you clarify your decision regarding {clean_topic}?"

    return ClarificationQuestion(
        id="Q_TMP",
        question=q_text,
        related_item_id=item.id,
        priority=1,
        reason=item.why_it_matters,
        category="Missing Decision",
    )


def question_urgency_sort_key(
    category: str,
    related_text: str = "",
    original_index: int = 0,
) -> tuple[int, int, int]:
    """Return strict urgency ordering:
    1. Contradiction
    2. Missing Metric / deadline
    3. Hidden Scope Multiplier
    4. Missing decisions (budget -> pages -> features -> content -> other)
    5. Subjective Adjective
    6. Other
    """
    cat_lower = category.strip().lower()
    if cat_lower == "contradiction":
        return (1, 0, original_index)
    if cat_lower == "missing metric":
        return (2, 0, original_index)
    if cat_lower == "hidden scope multiplier":
        return (3, 0, original_index)
    if cat_lower in ("missing decision", "missing"):
        sub_rank = _missing_relevance_rank(related_text, "")
        return (4, sub_rank, original_index)
    if cat_lower == "subjective adjective":
        return (5, 0, original_index)
    return (6, 0, original_index)


def verify_and_normalize_analysis(
    original_text: str,
    raw_output: RawAnalysisOutput,
    *,
    analysis_mode: str,
    fallback_reason: Optional[str] = None,
) -> AnalyzeResponse:
    """Verify every Confirmed and Unclear item against original_text and compute exact offsets.

    - Any Confirmed or Unclear item whose evidence_phrase cannot be located in
      original_text is removed and counted in dropped_count.
    - Missing items are split to one decision per item, include budget if absent,
      and are capped at 6.
    - Every open Unclear (U#) and Missing (M#) item is guaranteed at least one
      linked clarification question.
    - Questions are sorted in strict urgency order and numbered densely P1, P2, P3...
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

    # Normalize Missing items: one decision per item, budget included if missing, max 6
    missing, missing_id_remap = _normalize_missing_items(original_text, raw_output.missing)
    id_remap.update(missing_id_remap)

    valid_ids = (
        {item.id for item in confirmed}
        | {item.id for item in unclear}
        | {item.id for item in missing}
    )
    unclear_by_id = {item.id: item for item in unclear}
    missing_by_id = {item.id: item for item in missing}

    normalized_questions: list[ClarificationQuestion] = []
    for raw_q in raw_output.questions:
        related_id: Optional[str] = None
        if raw_q.related_item_id:
            remapped = id_remap.get(raw_q.related_item_id, raw_q.related_item_id)
            if remapped in valid_ids:
                related_id = remapped
            else:
                # Skip questions tied strictly to dropped (hallucinated) or pruned items
                continue

        category = raw_q.category.strip()
        if related_id and related_id in unclear_by_id:
            category = unclear_by_id[related_id].ambiguity_tag
        elif related_id and related_id in missing_by_id:
            category = "Missing Decision"

        normalized_questions.append(
            ClarificationQuestion(
                id=f"Q{len(normalized_questions) + 1}",
                question=raw_q.question.strip(),
                related_item_id=related_id,
                priority=max(1, raw_q.priority),
                reason=raw_q.reason.strip(),
                category=category,
            )
        )

    # Validation step: guarantee EVERY Unclear (U#) and Missing (M#) item has at least one linked question
    covered_ids = {q.related_item_id for q in normalized_questions if q.related_item_id}
    for u_item in unclear:
        if u_item.id not in covered_ids:
            normalized_questions.append(_synthesize_unclear_question(u_item))
            covered_ids.add(u_item.id)
    for m_item in missing:
        if m_item.id not in covered_ids:
            normalized_questions.append(_synthesize_missing_question(m_item))
            covered_ids.add(m_item.id)

    # Sort strictly by urgency order and assign dense gap-free priorities P1, P2, P3...
    indexed_questions = list(enumerate(normalized_questions))

    def _sort_key(pair: tuple[int, ClarificationQuestion]) -> tuple[int, int, int]:
        orig_idx, q = pair
        related_text = q.question
        if q.related_item_id and q.related_item_id in missing_by_id:
            m = missing_by_id[q.related_item_id]
            related_text = f"{m.decision} {m.why_it_matters}"
        elif q.related_item_id and q.related_item_id in unclear_by_id:
            u = unclear_by_id[q.related_item_id]
            related_text = f"{u.requirement} {u.evidence_phrase}"
        return question_urgency_sort_key(q.category, related_text, orig_idx)

    indexed_questions.sort(key=_sort_key)

    sorted_questions = [
        q.model_copy(update={"id": f"Q{idx}", "priority": idx})
        for idx, (_, q) in enumerate(indexed_questions, start=1)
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
