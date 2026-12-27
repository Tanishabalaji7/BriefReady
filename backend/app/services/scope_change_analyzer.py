"""Scope-change detection engine (Gemini structured JSON + deterministic verifier + fallback).

Compares a follow-up client message against an analysis's current approved and open items:
  - new:       new features, deliverables, or requirements introduced in the message
  - changed:   proposed modifications to existing items (requires human re-approval)
  - conflicts: statements that directly contradict an existing approved or open item

Core safeguards:
  - Every evidence phrase MUST exist verbatim in message_text (verified via span_matcher).
  - Unverified evidence or nonexistent item_ids are dropped and counted in dropped_count.
  - An item_id can never appear in both changed and conflicts (conflicts wins).
  - A deterministic check flags value conflicts (amounts, dates/durations, quantities)
    against approved items even if the AI misses them.
  - Invalid Gemini JSON/schema retries at most once before falling back safely.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Optional

from google.genai import types
from pydantic import ValidationError

from app.config import Settings
from app.schemas.scope_change import (
    RawScopeChangedItem,
    RawScopeComparisonOutput,
    RawScopeConflictItem,
    RawScopeNewItem,
    ScopeChangedItem,
    ScopeComparisonResult,
    ScopeConflictItem,
    ScopeNewItem,
    SuggestedScopeTag,
)
from app.services.gemini_analyzer import (
    GeminiAnalysisError,
    TRANSIENT_RETRY_DELAY_SECONDS,
    _extract_http_status,
    _get_or_create_client,
    _is_permanent_api_error,
    _strip_json_fences,
)
from app.utils.budget_detector import (
    BudgetMention,
    _budgets_conflict,
    find_budget_mentions,
)
from app.utils.span_matcher import match_evidence_span, normalize_with_index_map

logger = logging.getLogger(__name__)

MAX_SCOPE_OUTPUT_TOKENS = 2048
MAX_SCOPE_RETRIES = 1

_VALID_SUGGESTED_TAGS: set[str] = {
    "Subjective Adjective",
    "Missing Metric",
    "Hidden Scope Multiplier",
    "Pending Dependency",
    "Missing Decision",
}

SCOPE_SYSTEM_INSTRUCTION = """You are BriefReady's scope-change detector for freelancers.

You are given:
1. APPROVED_ITEMS: requirements already approved by the freelancer (each has id, requirement, evidence).
2. OPEN_ITEMS: requirements/decisions still open (each has id, title).
3. NEW_CLIENT_MESSAGE: a new follow-up message from the client.

Your task is to compare NEW_CLIENT_MESSAGE against APPROVED_ITEMS and OPEN_ITEMS and return ONLY valid JSON matching:
{
  "new": [
    {"title": "...", "evidence": "...", "explanation": "...", "suggested_tag": "Hidden Scope Multiplier"}
  ],
  "changed": [
    {"item_id": "C1", "evidence": "...", "explanation": "...", "proposed_wording": "..."}
  ],
  "conflicts": [
    {"item_id": "C2", "evidence": "...", "explanation": "..."}
  ]
}

STRICT RULES:
1. VERBATIM EVIDENCE ONLY: Every "evidence" string MUST be copied verbatim from NEW_CLIENT_MESSAGE. Never invent or paraphrase evidence.
2. VALID ITEM IDS ONLY: Every "item_id" in "changed" and "conflicts" MUST exactly match an id from APPROVED_ITEMS or OPEN_ITEMS.
3. MUTUAL EXCLUSION: Never put the same item_id in both "changed" and "conflicts".
   - Use "changed" when the client proposes updating, rescheduling, or adjusting an existing item (e.g., moving a launch date, changing wording/scope of an item) and provide a clear "proposed_wording".
   - Use "conflicts" when the message directly contradicts an approved budget, deadline, quantity, technology, or feature inclusion (e.g., stating a lower budget cap than an approved budget, contradicting a fixed constraint, or removing an approved feature).
4. NEW ITEMS: Use "new" ONLY for genuinely new features, deliverables, pages, integrations, or constraints NOT already covered by APPROVED_ITEMS or OPEN_ITEMS.
   - "suggested_tag" MUST be one of: "Subjective Adjective", "Missing Metric", "Hidden Scope Multiplier", "Pending Dependency", "Missing Decision".
5. UNRELATED MESSAGES: If the message is purely conversational (e.g., "Thanks!", "Sounds good", "Let's chat tomorrow") with no scope additions, changes, or conflicts, return empty arrays: {"new": [], "changed": [], "conflicts": []}.
6. Return ONLY the JSON object. No markdown fences or commentary.
"""

# --- Regex patterns for deterministic conflict detection & fallback analysis ---

_MONTHS_PATTERN = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)

_DATE_RE = re.compile(
    rf"\b(?:"
    rf"(?P<day1>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<mon1>{_MONTHS_PATTERN})(?:\s+\d{{4}})?|"
    rf"(?P<mon2>{_MONTHS_PATTERN})\s+(?P<day2>\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,?\s*\d{{4}})?|"
    rf"(?P<rel>next\s+week|this\s+week|tomorrow|end\s+of\s+(?:this|next)\s+month|next\s+month|"
    rf"within\s+\d+\s+(?:days?|weeks?|months?)|\d+\s+(?:days?|weeks?|months?))"
    rf")\b",
    re.IGNORECASE,
)

_QUANTITY_RE = re.compile(
    r"\b(?P<num>\d+)\s*[-\s]?(?P<unit>pages?|sections?|screens?|admins?|users?|languages?|products?|revisions?|items?)\b",
    re.IGNORECASE,
)

_CHANGE_VERB_RE = re.compile(
    r"\b(?:move|push|shift|reschedule|extend|delay|postpone|change|update|adjust|switch|bump|revise|modify|expand)\b",
    re.IGNORECASE,
)

_CONFLICT_CUE_RE = re.compile(
    r"\b(?:actually|instead|contradict|cannot|can't|won't|under|below|max(?:imum)?|cut|reduce|slash|drop|remove|no\s+longer|forget|cancel|cap(?:ped)?)\b",
    re.IGNORECASE,
)

_NEW_FEATURE_CLAUSE_RE = re.compile(
    r"(?:"
    r"(?:we\s+(?:also|would\s+also|'d\s+also)\s+(?:need|want|like)|"
    r"(?:can|could)\s+we\s+(?:also\s+)?(?:add|include|have|build)|"
    r"(?:let'?s|please)\s+(?:also\s+)?(?:add|include|build)|"
    r"also\s+(?:add|include|need|want|build)|"
    r"add\s+(?:a|an|some|support\s+for)?\s+)"
    r"[^.!?\n;]{3,110})",
    re.IGNORECASE,
)

_HIDDEN_SCOPE_KEYWORDS_RE = re.compile(
    r"\b(?:blog|cms|booking|payment|checkout|cart|shop|store|e-?commerce|login|auth|account|"
    r"admin|dashboard|search|filter|chat|whatsapp|newsletter|email\s+marketing|analytics|"
    r"multilingual|translation|crm|calendar|integration|api|notifications?|reviews?|testimonials?|"
    r"gallery|portfolio\s+filter|dark\s+mode|seo|subscription|membership)\b",
    re.IGNORECASE,
)

_TIMELINE_KEYWORDS_RE = re.compile(
    r"\b(?:launch|live|deadline|due|delivery|deliver|finish|ready|timeline|schedule|date|"
    r"complete|done|ship|release|target|milestone|by|days?|weeks?|months?)\b",
    re.IGNORECASE,
)

_CASUAL_TIME_MENTION_RE = re.compile(
    r"\b(?:speak|talk|chat|catch\s+up|call|meet|see\s+you|touch\s+base|circle\s+back|reply|email\s+you)\s+"
    r"(?:again\s+)?(?:tomorrow|this\s+week|next\s+week|next\s+month)\b",
    re.IGNORECASE,
)

_RELATIVE_DATE_RE = re.compile(
    r"^(?:tomorrow|this\s+week|next\s+week|next\s+month)$",
    re.IGNORECASE,
)

_BUDGET_KEYWORDS_RE = re.compile(
    r"\b(?:budget|cost|price|spend|₹|rs\.?|inr|\$|€|£|usd|eur|gbp|lakh|crore)\b",
    re.IGNORECASE,
)

_STOP_WORDS = {
    "the", "and", "for", "that", "this", "with", "from", "have", "should", "must",
    "need", "needs", "will", "would", "could", "can", "are", "was", "were", "not",
    "but", "into", "about", "our", "your", "their", "also", "please", "let", "lets",
    "want", "like", "make", "sure", "new", "site", "website", "project", "page",
}

_MONTH_NORM: dict[str, str] = {
    "jan": "january", "january": "january",
    "feb": "february", "february": "february",
    "mar": "march", "march": "march",
    "apr": "april", "april": "april",
    "may": "may",
    "jun": "june", "june": "june",
    "jul": "july", "july": "july",
    "aug": "august", "august": "august",
    "sep": "september", "sept": "september", "september": "september",
    "oct": "october", "october": "october",
    "nov": "november", "november": "november",
    "dec": "december", "december": "december",
}


def _normalize_date_token(match: re.Match[str]) -> str:
    if match.group("day1") and match.group("mon1"):
        mon = _MONTH_NORM.get(match.group("mon1").lower(), match.group("mon1").lower())
        return f"{int(match.group('day1'))} {mon}"
    if match.group("mon2") and match.group("day2"):
        mon = _MONTH_NORM.get(match.group("mon2").lower(), match.group("mon2").lower())
        return f"{int(match.group('day2'))} {mon}"
    rel = (match.group("rel") or match.group(0)).strip().lower()
    rel = re.sub(r"^within\s+", "", rel)
    rel = re.sub(r"\s+", " ", rel)
    # Canonicalize plural units
    rel = re.sub(r"\bdays\b", "day", rel)
    rel = re.sub(r"\bweeks\b", "week", rel)
    rel = re.sub(r"\bmonths\b", "month", rel)
    return rel


def _is_timeline_relevant_date(sentence: str, raw_date: str) -> bool:
    """Reject casual conversational time references like 'speak tomorrow' or 'chat next week'."""
    if _CASUAL_TIME_MENTION_RE.search(sentence) and not re.search(
        r"\b(?:launch|live|deadline|due|deliver|delivery|finish|ready|timeline|schedule|ship|release|milestone)\b",
        sentence,
        re.IGNORECASE,
    ):
        return False
    if _RELATIVE_DATE_RE.match(raw_date.strip()) and not _TIMELINE_KEYWORDS_RE.search(sentence):
        return False
    return True


def _extract_dates(text: str) -> list[tuple[str, str, int, int]]:
    """Return list of (canonical_date, raw_phrase, start, end)."""
    out: list[tuple[str, str, int, int]] = []
    for m in _DATE_RE.finditer(text):
        raw = m.group(0).strip()
        canon = _normalize_date_token(m)
        out.append((canon, raw, m.start(), m.end()))
    return out


def _extract_quantities(text: str) -> list[tuple[str, int, str, int, int]]:
    """Return list of (singular_unit, number, raw_phrase, start, end)."""
    out: list[tuple[str, int, str, int, int]] = []
    for m in _QUANTITY_RE.finditer(text):
        num = int(m.group("num"))
        unit = m.group("unit").lower().rstrip("s")
        out.append((unit, num, m.group(0).strip(), m.start(), m.end()))
    return out


def _split_sentences(text: str) -> list[tuple[str, int, int]]:
    """Split text into (sentence_text, start, end) spans preserving original offsets."""
    results: list[tuple[str, int, int]] = []
    for m in re.finditer(r"[^.!?\n;]+", text):
        raw = m.group(0)
        stripped = raw.strip()
        if not stripped:
            continue
        lead = len(raw) - len(raw.lstrip())
        s = m.start() + lead
        e = s + len(stripped)
        results.append((stripped, s, e))
    return results


def _keywords(text: str) -> set[str]:
    tokens = set(re.findall(r"[a-z0-9]{3,}", text.lower()))
    return {t for t in tokens if t not in _STOP_WORDS}


def _normalize_suggested_tag(raw_tag: Optional[str], text_hint: str = "") -> SuggestedScopeTag:
    if raw_tag and raw_tag.strip() in _VALID_SUGGESTED_TAGS:
        return raw_tag.strip()  # type: ignore[return-value]
    if re.search(r"\b(?:will\s+(?:send|share|provide|email)|i'll\s+(?:send|share|give)|to\s+be\s+provided)\b", text_hint, re.IGNORECASE):
        return "Pending Dependency"
    if re.search(r"\b(?:asap|fast|soon|urgent|quickly|high\s+performance)\b", text_hint, re.IGNORECASE):
        return "Missing Metric"
    if re.search(r"\b(?:modern|clean|premium|beautiful|sleek|minimal|energetic)\b", text_hint, re.IGNORECASE):
        return "Subjective Adjective"
    if _HIDDEN_SCOPE_KEYWORDS_RE.search(text_hint):
        return "Hidden Scope Multiplier"
    return "Hidden Scope Multiplier"


def _build_summary(new_count: int, changed_count: int, conflict_count: int) -> str:
    if new_count == 0 and changed_count == 0 and conflict_count == 0:
        return "No scope changes found."
    parts: list[str] = []
    parts.append(f"{new_count} new")
    parts.append(f"{changed_count} changed")
    parts.append(f"{conflict_count} {'conflict' if conflict_count == 1 else 'conflicts'}")
    return ", ".join(parts)


def _format_scope_prompt(
    approved_items: list[dict[str, Any]],
    open_items: list[dict[str, Any]],
    message_text: str,
    extra_reminder: Optional[str] = None,
) -> str:
    approved_payload = [
        {
            "id": str(item.get("id") or ""),
            "requirement": str(item.get("requirement") or ""),
            "evidence": item.get("evidence_phrase") or "",
        }
        for item in approved_items
        if item.get("id") and item.get("requirement")
    ]
    open_payload = [
        {
            "id": str(item.get("id") or ""),
            "title": str(item.get("requirement") or item.get("decision") or item.get("title") or ""),
        }
        for item in open_items
        if item.get("id") and (item.get("requirement") or item.get("decision") or item.get("title"))
    ]
    reminder_block = (
        f"\n\nIMPORTANT CORRECTION REQUIRED:\n{extra_reminder}\n"
        if extra_reminder
        else ""
    )
    return (
        "Compare the NEW_CLIENT_MESSAGE against APPROVED_ITEMS and OPEN_ITEMS. "
        "Return ONLY the strict JSON object."
        f"{reminder_block}\n\n"
        f"APPROVED_ITEMS:\n{json.dumps(approved_payload, ensure_ascii=False, indent=2)}\n\n"
        f"OPEN_ITEMS:\n{json.dumps(open_payload, ensure_ascii=False, indent=2)}\n\n"
        "--- NEW_CLIENT_MESSAGE START ---\n"
        f"{message_text}\n"
        "--- NEW_CLIENT_MESSAGE END ---"
    )


def _build_scope_generate_config() -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        system_instruction=SCOPE_SYSTEM_INSTRUCTION,
        temperature=0.1,
        max_output_tokens=MAX_SCOPE_OUTPUT_TOKENS,
        response_mime_type="application/json",
        response_schema=RawScopeComparisonOutput,
    )


def _call_scope_gemini_once(
    client: Any,
    model: str,
    approved_items: list[dict[str, Any]],
    open_items: list[dict[str, Any]],
    message_text: str,
    extra_reminder: Optional[str] = None,
) -> RawScopeComparisonOutput:
    prompt = _format_scope_prompt(approved_items, open_items, message_text, extra_reminder)
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=_build_scope_generate_config(),
    )

    parsed_obj = getattr(response, "parsed", None)
    if isinstance(parsed_obj, RawScopeComparisonOutput):
        return parsed_obj
    if isinstance(parsed_obj, dict):
        try:
            return RawScopeComparisonOutput.model_validate(parsed_obj)
        except ValidationError as exc:
            logger.warning(
                "Gemini scope-change parsed response failed Pydantic validation (%d errors)",
                len(exc.errors()),
            )
            raise GeminiAnalysisError(
                "Gemini scope-change response did not match required schema."
            ) from exc

    output_text = getattr(response, "text", None)
    if not output_text or not isinstance(output_text, str):
        raise GeminiAnalysisError("Gemini returned an empty scope-change response.")

    cleaned = _strip_json_fences(output_text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        logger.warning("Gemini scope-change returned malformed JSON: %s", exc.msg)
        raise GeminiAnalysisError("Gemini returned malformed JSON.") from exc

    if not isinstance(parsed, dict):
        raise GeminiAnalysisError("Gemini scope-change JSON root must be an object.")

    try:
        return RawScopeComparisonOutput.model_validate(parsed)
    except ValidationError as exc:
        logger.warning(
            "Gemini scope-change JSON failed Pydantic validation (%d errors)",
            len(exc.errors()),
        )
        raise GeminiAnalysisError(
            "Gemini scope-change response did not match required schema."
        ) from exc


def analyze_scope_change_with_gemini(
    approved_items: list[dict[str, Any]],
    open_items: list[dict[str, Any]],
    message_text: str,
    settings: Settings,
) -> RawScopeComparisonOutput:
    """Call Gemini for scope-change comparison with max 1 bounded retry on invalid JSON."""
    if not settings.has_gemini_key:
        raise GeminiAnalysisError("GEMINI_API_KEY is not configured.")

    try:
        client = _get_or_create_client(
            settings.gemini_api_key, settings.gemini_timeout_seconds
        )
    except Exception as exc:
        logger.warning("Failed to initialize Gemini client for scope change: %s", type(exc).__name__)
        raise GeminiAnalysisError("Failed to initialize Gemini client.") from exc

    total_attempts = 1 + MAX_SCOPE_RETRIES
    extra_reminder: Optional[str] = None
    last_error: Optional[GeminiAnalysisError] = None

    for attempt in range(1, total_attempts + 1):
        try:
            return _call_scope_gemini_once(
                client,
                settings.gemini_model,
                approved_items,
                open_items,
                message_text,
                extra_reminder=extra_reminder,
            )
        except GeminiAnalysisError as exc:
            last_error = exc
            if attempt < total_attempts:
                logger.info("Retrying Gemini scope-change once after invalid output: %s", exc)
                extra_reminder = (
                    "Your previous output was empty, malformed JSON, or failed schema validation. "
                    "Return ONLY a valid JSON object with keys 'new', 'changed', and 'conflicts'."
                )
                continue
            raise
        except Exception as exc:
            status_code = _extract_http_status(exc)
            if status_code is not None:
                logger.warning(
                    "Gemini scope-change API failed: %s (HTTP %d)",
                    type(exc).__name__,
                    status_code,
                )
            else:
                logger.warning("Gemini scope-change API failed: %s", type(exc).__name__)

            if _is_permanent_api_error(exc):
                raise GeminiAnalysisError(
                    f"Gemini API error ({type(exc).__name__}"
                    f"{f' HTTP {status_code}' if status_code else ''})."
                ) from exc

            last_error = GeminiAnalysisError(
                f"Gemini API error ({type(exc).__name__}"
                f"{f' HTTP {status_code}' if status_code else ''})."
            )
            if attempt < total_attempts:
                time.sleep(TRANSIENT_RETRY_DELAY_SECONDS)
                continue
            raise last_error from exc

    raise last_error or GeminiAnalysisError("Gemini scope-change analysis failed.")


def _item_text(item: dict[str, Any]) -> str:
    parts = [
        str(item.get("requirement") or item.get("decision") or item.get("title") or ""),
        str(item.get("evidence_phrase") or ""),
        str(item.get("client_answer") or ""),
    ]
    return " ".join(p for p in parts if p).strip()


def _detect_deterministic_conflicts(
    approved_items: list[dict[str, Any]],
    message_text: str,
    *,
    already_conflicted_ids: set[str],
    already_changed_ids: set[str],
) -> list[RawScopeConflictItem]:
    """Deterministically detect amount, date/duration, and quantity conflicts against approved items."""
    detected: list[RawScopeConflictItem] = []
    msg_budgets = find_budget_mentions(message_text)
    msg_dates = _extract_dates(message_text)
    msg_quantities = _extract_quantities(message_text)

    for item in approved_items:
        item_id = str(item.get("id") or "").strip()
        if not item_id or item_id in already_conflicted_ids:
            continue
        combined_item = _item_text(item)
        if not combined_item:
            continue

        # 1. Monetary / budget conflict against approved item
        item_budgets = find_budget_mentions(combined_item)
        if item_budgets and msg_budgets:
            conflict_pair: Optional[tuple[BudgetMention, BudgetMention]] = None
            for ib in item_budgets:
                for mb in msg_budgets:
                    if _budgets_conflict(ib, mb):
                        conflict_pair = (ib, mb)
                        break
                if conflict_pair:
                    break
            if conflict_pair:
                ib, mb = conflict_pair
                # Grab the full clause around the budget mention if concise, else the exact budget phrase
                clause_phrase = _best_clause_for_span(message_text, mb.start, mb.end, mb.phrase)
                detected.append(
                    RawScopeConflictItem(
                        item_id=item_id,
                        evidence=clause_phrase,
                        explanation=(
                            f"New message states {mb.phrase}, which conflicts with approved "
                            f"requirement {item_id} ({ib.phrase})."
                        ),
                    )
                )
                already_conflicted_ids.add(item_id)
                continue

        # If the item was already explicitly captured as a proposed change (e.g. "move launch to 30 Jan"),
        # do not duplicate it into conflicts unless it was a budget conflict handled above.
        if item_id in already_changed_ids:
            continue

        # 2. Date / duration conflict against approved item
        item_dates = _extract_dates(combined_item)
        if item_dates and msg_dates:
            item_canons = {d[0] for d in item_dates}
            for canon, raw_phrase, d_start, d_end in msg_dates:
                if canon not in item_canons:
                    clause_phrase = _best_clause_for_span(message_text, d_start, d_end, raw_phrase)
                    if not _is_timeline_relevant_date(clause_phrase, raw_phrase):
                        continue
                    detected.append(
                        RawScopeConflictItem(
                            item_id=item_id,
                            evidence=clause_phrase,
                            explanation=(
                                f"New message mentions '{raw_phrase}', which conflicts with the "
                                f"approved timeline in {item_id} ('{item_dates[0][1]}')."
                            ),
                        )
                    )
                    already_conflicted_ids.add(item_id)
                    break
            if item_id in already_conflicted_ids:
                continue

        # 3. Numeric quantity conflict (e.g. 4 pages vs 8 pages) against approved item
        item_quants = _extract_quantities(combined_item)
        if item_quants and msg_quantities:
            item_by_unit = {u: (n, raw) for u, n, raw, _, _ in item_quants}
            for unit, num, raw_phrase, q_start, q_end in msg_quantities:
                if unit in item_by_unit and item_by_unit[unit][0] != num:
                    old_raw = item_by_unit[unit][1]
                    clause_phrase = _best_clause_for_span(message_text, q_start, q_end, raw_phrase)
                    detected.append(
                        RawScopeConflictItem(
                            item_id=item_id,
                            evidence=clause_phrase,
                            explanation=(
                                f"New message specifies '{raw_phrase}', which conflicts with "
                                f"approved {item_id} ('{old_raw}')."
                            ),
                        )
                    )
                    already_conflicted_ids.add(item_id)
                    break

    return detected


def _best_clause_for_span(text: str, start: int, end: int, fallback_phrase: str) -> str:
    """Return the enclosing sentence/clause if short (<= 110 chars), else the exact span."""
    for sent, s_start, s_end in _split_sentences(text):
        if s_start <= start and end <= s_end:
            if len(sent) <= 110:
                return sent
            break
    return fallback_phrase


def analyze_scope_change_with_fallback(
    approved_items: list[dict[str, Any]],
    open_items: list[dict[str, Any]],
    message_text: str,
) -> RawScopeComparisonOutput:
    """Deterministic rule-based scope-change checker used when Gemini is unavailable or invalid."""
    new_items: list[RawScopeNewItem] = []
    changed_items: list[RawScopeChangedItem] = []
    conflict_items: list[RawScopeConflictItem] = []

    all_items = list(approved_items) + list(open_items)
    existing_corpus = " ".join(_item_text(it) for it in all_items).lower()
    claimed_changed_ids: set[str] = set()
    claimed_conflict_ids: set[str] = set()
    used_sentences: set[str] = set()

    sentences = _split_sentences(message_text)

    # Pass 1: Detect budget conflicts against approved/open budget items first
    msg_budgets = find_budget_mentions(message_text)
    if msg_budgets:
        budget_targets = [
            it for it in approved_items if find_budget_mentions(_item_text(it))
        ] or [
            it for it in open_items if find_budget_mentions(_item_text(it))
        ]
        for target in budget_targets:
            tid = str(target.get("id") or "").strip()
            if not tid or tid in claimed_conflict_ids:
                continue
            target_budgets = find_budget_mentions(_item_text(target))
            for tb in target_budgets:
                for mb in msg_budgets:
                    if _budgets_conflict(tb, mb):
                        clause = _best_clause_for_span(message_text, mb.start, mb.end, mb.phrase)
                        conflict_items.append(
                            RawScopeConflictItem(
                                item_id=tid,
                                evidence=clause,
                                explanation=(
                                    f"New message states {mb.phrase}, which conflicts with "
                                    f"existing budget item {tid} ({tb.phrase})."
                                ),
                            )
                        )
                        claimed_conflict_ids.add(tid)
                        used_sentences.add(clause.lower())
                        break
                if tid in claimed_conflict_ids:
                    break

    # Pass 2: Detect proposed changes (rescheduled deadline / updated scope) vs direct conflicts
    timeline_targets = [
        it for it in approved_items
        if _extract_dates(_item_text(it)) or _TIMELINE_KEYWORDS_RE.search(_item_text(it))
    ] + [
        it for it in open_items
        if _extract_dates(_item_text(it))
    ]

    for sent, s_start, s_end in sentences:
        if sent.lower() in used_sentences:
            continue
        sent_dates = [
            d for d in _extract_dates(sent) if _is_timeline_relevant_date(sent, d[1])
        ]
        if sent_dates and timeline_targets:
            # Find first matching timeline target whose date differs
            for target in timeline_targets:
                tid = str(target.get("id") or "").strip()
                if not tid or tid in claimed_changed_ids or tid in claimed_conflict_ids:
                    continue
                target_dates = _extract_dates(_item_text(target))
                target_canons = {d[0] for d in target_dates}
                diff_date = next((d for d in sent_dates if d[0] not in target_canons), None)
                if diff_date is None and target_dates:
                    continue
                chosen_raw = diff_date[1] if diff_date else sent_dates[0][1]
                is_explicit_change = bool(_CHANGE_VERB_RE.search(sent))
                if is_explicit_change:
                    base_req = str(target.get("requirement") or target.get("decision") or target.get("title") or "Timeline")
                    if target_dates:
                        proposed = re.sub(
                            re.escape(target_dates[0][1]),
                            chosen_raw,
                            base_req,
                            flags=re.IGNORECASE,
                        )
                        if proposed == base_req:
                            proposed = f"Target timeline updated to {chosen_raw}"
                    else:
                        proposed = f"{base_req} (updated to {chosen_raw})"
                    changed_items.append(
                        RawScopeChangedItem(
                            item_id=tid,
                            evidence=sent,
                            explanation=(
                                f"Client proposed changing the timeline for {tid} to '{chosen_raw}'."
                            ),
                            proposed_wording=proposed,
                        )
                    )
                    claimed_changed_ids.add(tid)
                    used_sentences.add(sent.lower())
                    break
                elif target in approved_items:
                    conflict_items.append(
                        RawScopeConflictItem(
                            item_id=tid,
                            evidence=sent,
                            explanation=(
                                f"New message mentions '{chosen_raw}', conflicting with "
                                f"approved timeline {tid}."
                            ),
                        )
                    )
                    claimed_conflict_ids.add(tid)
                    used_sentences.add(sent.lower())
                    break

    # Pass 3: Detect quantity modifications / conflicts (e.g. "expand to 6 pages", "make it 8 pages")
    for sent, _, _ in sentences:
        if sent.lower() in used_sentences:
            continue
        sent_quants = _extract_quantities(sent)
        if not sent_quants:
            continue
        for target in all_items:
            tid = str(target.get("id") or "").strip()
            if not tid or tid in claimed_changed_ids or tid in claimed_conflict_ids:
                continue
            target_quants = _extract_quantities(_item_text(target))
            target_by_unit = {u: (n, raw) for u, n, raw, _, _ in target_quants}
            for unit, num, raw_q, _, _ in sent_quants:
                if unit in target_by_unit and target_by_unit[unit][0] != num:
                    old_raw = target_by_unit[unit][1]
                    if _CHANGE_VERB_RE.search(sent) and not _CONFLICT_CUE_RE.search(sent):
                        base_req = str(target.get("requirement") or target.get("title") or "")
                        proposed = re.sub(
                            re.escape(old_raw),
                            raw_q,
                            base_req,
                            flags=re.IGNORECASE,
                        )
                        if proposed == base_req:
                            proposed = f"{base_req} (updated to {raw_q})"
                        changed_items.append(
                            RawScopeChangedItem(
                                item_id=tid,
                                evidence=sent,
                                explanation=f"Client proposed changing {old_raw} to {raw_q} for {tid}.",
                                proposed_wording=proposed,
                            )
                        )
                        claimed_changed_ids.add(tid)
                    else:
                        conflict_items.append(
                            RawScopeConflictItem(
                                item_id=tid,
                                evidence=sent,
                                explanation=f"New message states {raw_q}, conflicting with {old_raw} in {tid}.",
                            )
                        )
                        claimed_conflict_ids.add(tid)
                    used_sentences.add(sent.lower())
                    break

    # Pass 4: Detect genuinely NEW requested features / scope additions
    seen_new_phrases: set[str] = set()
    for sent, _, _ in sentences:
        if sent.lower() in used_sentences:
            continue
        # Skip pure budget or date modification sentences
        if _BUDGET_KEYWORDS_RE.search(sent) and find_budget_mentions(sent):
            continue
        match = _NEW_FEATURE_CLAUSE_RE.search(sent)
        if not match:
            continue
        evidence = match.group(0).strip(" .,;:")
        if len(evidence) < 6 or evidence.lower() in seen_new_phrases:
            continue

        # Ensure it introduces something not already covered in existing items
        ev_kws = _keywords(evidence)
        # Strip generic action verbs to check substantive feature words
        feature_kws = ev_kws - {"add", "include", "build", "have", "section", "feature", "support", "option"}
        if feature_kws and all(kw in existing_corpus for kw in feature_kws):
            continue

        # Clean a readable title from the evidence clause
        cleaned_title = re.sub(
            r"^(?:(?:we\s+(?:also|would\s+also|'d\s+also)\s+(?:need|want|like)|"
            r"(?:can|could)\s+we\s+(?:also\s+)?(?:add|include|have|build)|"
            r"(?:let'?s|please)\s+(?:also\s+)?(?:add|include|build)|"
            r"also\s+(?:add|include|need|want|build)|"
            r"add)\s+(?:to\s+)?(?:a|an|the)?\s*)",
            "",
            evidence,
            flags=re.IGNORECASE,
        ).strip(" .,;:")
        if not cleaned_title:
            cleaned_title = evidence
        title = f"Add {cleaned_title}" if not cleaned_title.lower().startswith("add ") else cleaned_title
        title = title[0].upper() + title[1:]

        tag = _normalize_suggested_tag(None, evidence)
        new_items.append(
            RawScopeNewItem(
                title=title[:120],
                evidence=evidence,
                explanation=(
                    f"Follow-up message introduces '{cleaned_title}', which is not part of the "
                    "currently approved or open scope."
                ),
                suggested_tag=tag,
            )
        )
        seen_new_phrases.add(evidence.lower())
        used_sentences.add(sent.lower())

    return RawScopeComparisonOutput(
        new=new_items,
        changed=changed_items,
        conflicts=conflict_items,
    )


def verify_scope_comparison(
    raw_output: RawScopeComparisonOutput,
    *,
    approved_items: list[dict[str, Any]],
    open_items: list[dict[str, Any]],
    message_text: str,
    analysis_mode: str,
    fallback_reason: Optional[str] = None,
) -> ScopeComparisonResult:
    """Verify every evidence span verbatim against message_text, validate item_ids,
    enforce mutual exclusion (conflicts > changed), and run deterministic conflict checks."""
    norm_source = normalize_with_index_map(message_text)
    dropped_count = 0

    item_lookup: dict[str, dict[str, Any]] = {}
    for it in approved_items:
        iid = str(it.get("id") or "").strip()
        if iid:
            item_lookup[iid] = it
    for it in open_items:
        iid = str(it.get("id") or "").strip()
        if iid and iid not in item_lookup:
            item_lookup[iid] = it

    approved_ids = {str(it.get("id") or "").strip() for it in approved_items if it.get("id")}
    used_spans: list[tuple[int, int]] = []

    # 1. Verify Conflicts first (conflicts take precedence over changed on mutual exclusion)
    verified_conflicts: list[ScopeConflictItem] = []
    conflicted_item_ids: set[str] = set()

    for raw_c in raw_output.conflicts:
        iid = raw_c.item_id.strip()
        target = item_lookup.get(iid)
        if target is None:
            dropped_count += 1
            continue
        span = match_evidence_span(
            message_text,
            raw_c.evidence,
            normalized_source=norm_source,
            context_text=raw_c.explanation,
            used_spans=used_spans,
        )
        if span is None:
            dropped_count += 1
            continue
        if iid in conflicted_item_ids:
            continue
        used_spans.append(span)
        conflicted_item_ids.add(iid)
        exact_evidence = message_text[span[0]:span[1]]
        rel_req = str(target.get("requirement") or target.get("decision") or target.get("title") or iid)
        verified_conflicts.append(
            ScopeConflictItem(
                id=f"SC{len(verified_conflicts) + 1}",
                item_id=iid,
                related_requirement=rel_req,
                evidence=exact_evidence,
                start=span[0],
                end=span[1],
                explanation=raw_c.explanation.strip(),
            )
        )

    # 2. Verify Changed items (drop if item_id missing, evidence invalid, or already in conflicts)
    verified_changed: list[ScopeChangedItem] = []
    changed_item_ids: set[str] = set()

    for raw_ch in raw_output.changed:
        iid = raw_ch.item_id.strip()
        target = item_lookup.get(iid)
        if target is None:
            dropped_count += 1
            continue
        span = match_evidence_span(
            message_text,
            raw_ch.evidence,
            normalized_source=norm_source,
            context_text=f"{raw_ch.explanation} {raw_ch.proposed_wording}",
            used_spans=used_spans,
        )
        if span is None:
            dropped_count += 1
            continue
        if iid in conflicted_item_ids or iid in changed_item_ids:
            continue

        # If this is an approved budget item and the new message states a conflicting budget
        # with contradiction cues, promote it to conflicts.
        target_budgets = find_budget_mentions(_item_text(target)) if iid in approved_ids else []
        ev_text = message_text[span[0]:span[1]]
        ev_budgets = find_budget_mentions(ev_text) or find_budget_mentions(message_text)
        if (
            iid in approved_ids
            and target_budgets
            and ev_budgets
            and any(_budgets_conflict(tb, mb) for tb in target_budgets for mb in ev_budgets)
            and _CONFLICT_CUE_RE.search(ev_text)
        ):
            used_spans.append(span)
            conflicted_item_ids.add(iid)
            rel_req = str(target.get("requirement") or target.get("decision") or target.get("title") or iid)
            verified_conflicts.append(
                ScopeConflictItem(
                    id=f"SC{len(verified_conflicts) + 1}",
                    item_id=iid,
                    related_requirement=rel_req,
                    evidence=ev_text,
                    start=span[0],
                    end=span[1],
                    explanation=raw_ch.explanation.strip(),
                )
            )
            continue

        used_spans.append(span)
        changed_item_ids.add(iid)
        rel_req = str(target.get("requirement") or target.get("decision") or target.get("title") or iid)
        verified_changed.append(
            ScopeChangedItem(
                id=f"SG{len(verified_changed) + 1}",
                item_id=iid,
                related_requirement=rel_req,
                evidence=ev_text,
                start=span[0],
                end=span[1],
                explanation=raw_ch.explanation.strip(),
                proposed_wording=raw_ch.proposed_wording.strip(),
            )
        )

    # 3. Deterministic value-conflict safeguard against approved items (amounts, dates, quantities)
    det_conflicts = _detect_deterministic_conflicts(
        approved_items,
        message_text,
        already_conflicted_ids=set(conflicted_item_ids),
        already_changed_ids=set(changed_item_ids),
    )
    for det_c in det_conflicts:
        iid = det_c.item_id
        target = item_lookup.get(iid)
        if target is None or iid in conflicted_item_ids:
            continue
        span = match_evidence_span(
            message_text,
            det_c.evidence,
            normalized_source=norm_source,
            context_text=det_c.explanation,
            used_spans=used_spans,
        )
        if span is None:
            continue
        # Ensure strict mutual exclusion if a deterministic budget conflict supersedes a changed entry
        if iid in changed_item_ids:
            verified_changed = [c for c in verified_changed if c.item_id != iid]
            changed_item_ids.discard(iid)
        used_spans.append(span)
        conflicted_item_ids.add(iid)
        exact_evidence = message_text[span[0]:span[1]]
        rel_req = str(target.get("requirement") or target.get("decision") or target.get("title") or iid)
        verified_conflicts.append(
            ScopeConflictItem(
                id=f"SC{len(verified_conflicts) + 1}",
                item_id=iid,
                related_requirement=rel_req,
                evidence=exact_evidence,
                start=span[0],
                end=span[1],
                explanation=det_c.explanation,
            )
        )

    # Re-index changed & conflict IDs cleanly after any promotion
    for idx, ch in enumerate(verified_changed, start=1):
        ch.id = f"SG{idx}"
    for idx, cf in enumerate(verified_conflicts, start=1):
        cf.id = f"SC{idx}"

    # 4. Verify New items
    verified_new: list[ScopeNewItem] = []
    seen_new_spans: set[tuple[int, int]] = set()

    for raw_n in raw_output.new:
        span = match_evidence_span(
            message_text,
            raw_n.evidence,
            normalized_source=norm_source,
            context_text=f"{raw_n.title} {raw_n.explanation}",
            used_spans=used_spans,
        )
        if span is None:
            dropped_count += 1
            continue
        if span in seen_new_spans:
            continue
        seen_new_spans.add(span)
        used_spans.append(span)
        exact_evidence = message_text[span[0]:span[1]]
        tag = _normalize_suggested_tag(raw_n.suggested_tag, f"{raw_n.title} {exact_evidence}")
        verified_new.append(
            ScopeNewItem(
                id=f"SN{len(verified_new) + 1}",
                title=raw_n.title.strip(),
                evidence=exact_evidence,
                start=span[0],
                end=span[1],
                explanation=raw_n.explanation.strip(),
                suggested_tag=tag,
            )
        )

    summary = _build_summary(len(verified_new), len(verified_changed), len(verified_conflicts))
    mode_val: str = "gemini" if analysis_mode == "gemini" else "fallback"
    return ScopeComparisonResult(
        new=verified_new,
        changed=verified_changed,
        conflicts=verified_conflicts,
        dropped_count=dropped_count,
        analysis_mode=mode_val,  # type: ignore[arg-type]
        fallback_reason=fallback_reason,
        summary=summary,
    )


def run_scope_change_analysis(
    *,
    approved_items: list[dict[str, Any]],
    open_items: list[dict[str, Any]],
    message_text: str,
    settings: Settings,
) -> ScopeComparisonResult:
    """Run Gemini scope-change comparison with 1 retry and automatic rule-based fallback."""
    analysis_mode = "gemini"
    fallback_reason: Optional[str] = None

    if settings.has_gemini_key:
        try:
            raw_output = analyze_scope_change_with_gemini(
                approved_items,
                open_items,
                message_text,
                settings,
            )
        except GeminiAnalysisError as exc:
            logger.info("Falling back to deterministic scope-change checker: %s", exc)
            analysis_mode = "fallback"
            fallback_reason = (
                "AI scope comparison was unavailable or returned invalid output; "
                "using the rule-based fallback checker."
            )
            raw_output = analyze_scope_change_with_fallback(
                approved_items, open_items, message_text
            )
    else:
        analysis_mode = "fallback"
        fallback_reason = (
            "GEMINI_API_KEY is not configured; using the rule-based fallback checker."
        )
        raw_output = analyze_scope_change_with_fallback(
            approved_items, open_items, message_text
        )

    return verify_scope_comparison(
        raw_output,
        approved_items=approved_items,
        open_items=open_items,
        message_text=message_text,
        analysis_mode=analysis_mode,
        fallback_reason=fallback_reason,
    )
