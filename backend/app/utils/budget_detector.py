"""Reusable currency and project-budget detection helper for BriefReady.

Supports Indian currency formats (₹, INR, Rs., Rs, lakh/lac, crore/cr, Indian
comma grouping such as 1,50,000) alongside international currencies ($, €, £,
USD, EUR, GBP, CAD, AUD) and range expressions (e.g. ₹30,000–₹50,000).

Distinguishes project budget mentions from end-user product/service prices
(e.g. "sell cakes for ₹500" or "₹999 per month subscription") using clause
context so non-budget amounts are never falsely treated as project budgets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_CURRENCY_PREFIX = r"(?:₹|Rs\.?\s*|INR\s*|\$|€|£|USD\s*|EUR\s*|GBP\s*|CAD\s*|AUD\s*)"
_CURRENCY_SUFFIX = r"(?:INR|Rs\.?|USD|EUR|GBP|CAD|AUD)"
_NUMBER_TOKEN = r"\d+(?:,\d{2,3})*(?:\.\d{1,2})?"
_SCALE_TOKEN = r"(?:\s*(?:k|K|lakh|lakhs|lac|lacs|crore|crores|cr|million|mn|m|thousand))?"

# Matches either:
# 1. Range with prefix currency: ₹30,000–₹50,000, Rs. 20k to 40k, $2,000-$3,500
# 2. Single amount with prefix currency: ₹50,000, INR 75,000, Rs. 40,000, Rs 1.5 lakh, ₹25k
# 3. Range with suffix currency: 30k-50k INR, 20,000 to 40,000 Rs
# 4. Single amount with suffix currency: 50k INR, 1.5 lakh INR, 75,000 Rs.
# 5. Explicit budget phrase with bare number: "budget is 50000", "budget of 25k", "budget around 1.5 lakh"
_AMOUNT_WITH_PREFIX_RE = re.compile(
    rf"(?<!\w)(?P<curr1>{_CURRENCY_PREFIX})\s*(?P<num1>{_NUMBER_TOKEN})(?P<scale1>{_SCALE_TOKEN})"
    rf"(?:\s*(?:[-–—]|to)\s*(?P<curr2>{_CURRENCY_PREFIX})?\s*(?P<num2>{_NUMBER_TOKEN})(?P<scale2>{_SCALE_TOKEN}))?(?!\w)",
    re.IGNORECASE,
)

_AMOUNT_WITH_SUFFIX_RE = re.compile(
    rf"(?<!\w)(?P<num1>{_NUMBER_TOKEN})(?P<scale1>{_SCALE_TOKEN})"
    rf"(?:\s*(?:[-–—]|to)\s*(?P<num2>{_NUMBER_TOKEN})(?P<scale2>{_SCALE_TOKEN}))?\s*(?P<curr1>{_CURRENCY_SUFFIX})(?!\w)",
    re.IGNORECASE,
)

_BARE_BUDGET_RE = re.compile(
    rf"\bbudget(?:\s+(?:is|of|around|about|approx\.?|approximately|up\s+to|max(?:imum)?|under|below|within|near|at|set\s+to|:))+\s*"
    rf"(?P<num1>{_NUMBER_TOKEN})(?P<scale1>{_SCALE_TOKEN})"
    rf"(?:\s*(?:[-–—]|to)\s*(?P<num2>{_NUMBER_TOKEN})(?P<scale2>{_SCALE_TOKEN}))?(?!\w)",
    re.IGNORECASE,
)

# Bare cap/revision amounts without currency symbol (e.g. "keep it under 40,000", "under 40,000")
# accepted ONLY when a budget/currency context already exists elsewhere in the text.
_BARE_CAP_BUDGET_RE = re.compile(
    rf"\b(?:keep\s+(?:it|costs?|spending|expenses|this)\s+)?(?:under|below|max(?:imum)?|up\s+to)\s+"
    rf"(?P<num1>\d{{1,3}}(?:,\d{{2,3}})+|\d+(?:\.\d{{1,2}})?(?=\s*(?:k|lakh|lakhs|lac|lacs|crore|crores|cr)\b))"
    rf"(?P<scale1>{_SCALE_TOKEN})(?!\w)",
    re.IGNORECASE,
)

# Positive clause cues indicating a project budget (not end-user product/item pricing)
_BUDGET_CONTEXT_RE = re.compile(
    r"\b(?:budget|spend|spending|cost\s+cap|project\s+cost|total\s+cost|"
    r"keep\s+(?:it|costs?|spending|this)\s+(?:under|below|within)|"
    r"quote|quotation|estimate|max(?:imum)?\s+(?:budget|spend|cost|is|of|around|about)?|"
    r"up\s+to|under\s+(?:₹|rs\.?|inr|\$|€|£)|below\s+(?:₹|rs\.?|inr|\$|€|£)|"
    r"cap|capped|limit|allocated|allocation|afford|willing\s+to\s+pay|"
    r"total\s+price|project\s+price|total\b|"
    r"for\s+(?:the\s+|this\s+)?(?:whole\s+|entire\s+)?"
    r"(?:site|website|app|application|project|build|portal|platform|store|redesign|script|tool))\b",
    re.IGNORECASE,
)

# Follow-up budget revision cues valid only when "budget" was mentioned earlier in the text
_BUDGET_REVISION_RE = re.compile(
    r"\b(?:make\s+it|changed?\s+(?:it\s+)?to|set\s+(?:it\s+)?to|bump(?:ed)?\s+(?:it\s+)?to|"
    r"increas(?:e|ed)\s+(?:it\s+)?to|reduc(?:e|ed)\s+(?:it\s+)?to|actually|instead)\b",
    re.IGNORECASE,
)

_NON_BUDGET_PRICE_RE = re.compile(
    r"\b(?:per\s+(?:class|session|month|week|day|year|user|seat|ticket|item|product|order|hour|cake|lesson|member)|"
    r"/\s*(?:mo|month|yr|year|class|user|item|hr|hour)|"
    r"subscription\s+(?:plan|fee|tier)|membership\s+(?:fee|plan|price)|"
    r"sell(?:ing)?\s+(?:items?|products?|cakes?|goods?|tickets?|courses?)\s+(?:for|at)|"
    r"priced\s+at|product\s+prices?|item\s+prices?|menu\s+prices?|prices?\s+like|"
    r"ticket\s+price|class\s+fee|delivery\s+(?:fee|charge)|"
    r"free\s+shipping|shipping\s+(?:fee|cost|threshold|above|over)|"
    r"orders?\s+(?:above|over|under)|minimum\s+order(?:\s+value)?|min\.?\s+order|"
    r"gift\s+cards?|cashback|discounts?|coupons?|vouchers?|promo\s+codes?|rewards?|"
    r"tips?|tipping|donat(?:e|ions?|ing)|refunds?|"
    r"charges?\s+(?:customers?|patients?|users?|clients?|members?|students?)|"
    r"(?:customers?|patients?|users?|visitors?|buyers?|members?)\s+(?:can\s+)?(?:pay|spend|tip|donate|get|receive|earn)|"
    r"each\b|a\s+month\b|a\s+class\b|a\s+ticket\b|starting\s+at\b)",
    re.IGNORECASE,
)

_SENTENCE_BOUNDARY_RE = re.compile(r"[.!?\n]")
_CLAUSE_SPLIT_RE = re.compile(r"[.!?\n;]|,\s+|\s+\b(?:and|but|while|whereas)\b\s+", re.IGNORECASE)
_STANDALONE_FILLER_RE = re.compile(
    r"\b(?:around|about|approx\.?|approximately|roughly|nearly|max|maximum|under|within|up|to|only|is|of|our|my|the|total|budget)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class BudgetMention:
    start: int
    end: int
    phrase: str
    low_value: float
    high_value: float
    currency: str
    is_range: bool


def _normalize_currency(raw: Optional[str]) -> str:
    if not raw:
        return "UNKNOWN"
    cleaned = raw.strip().rstrip(".").upper()
    if cleaned in ("₹", "RS", "INR"):
        return "INR"
    if cleaned in ("$", "USD"):
        return "USD"
    if cleaned in ("€", "EUR"):
        return "EUR"
    if cleaned in ("£", "GBP"):
        return "GBP"
    return cleaned


def _scale_multiplier(scale_raw: Optional[str]) -> float:
    if not scale_raw:
        return 1.0
    s = scale_raw.strip().lower()
    if s in ("k", "thousand"):
        return 1_000.0
    if s in ("lakh", "lakhs", "lac", "lacs"):
        return 100_000.0
    if s in ("crore", "crores", "cr"):
        return 10_000_000.0
    if s in ("m", "mn", "million"):
        return 1_000_000.0
    return 1.0


def _parse_numeric(num_str: str, scale_str: Optional[str]) -> Optional[float]:
    try:
        base = float(num_str.replace(",", ""))
    except ValueError:
        return None
    val = base * _scale_multiplier(scale_str)
    return val if val > 0 else None


def _sentence_window(text: str, start: int, end: int) -> str:
    left = start
    while left > 0 and not _SENTENCE_BOUNDARY_RE.match(text[left - 1]):
        left -= 1
    right = end
    text_len = len(text)
    while right < text_len and not _SENTENCE_BOUNDARY_RE.match(text[right]):
        right += 1
    return text[left:right]


def _clause_window(text: str, start: int, end: int) -> str:
    """Return the narrowest clause containing [start, end]."""
    sentence = _sentence_window(text, start, end)
    # Locate sentence start offset
    sent_start = start
    while sent_start > 0 and not _SENTENCE_BOUNDARY_RE.match(text[sent_start - 1]):
        sent_start -= 1
    rel_start = start - sent_start
    rel_end = end - sent_start

    clause_start = 0
    clause_end = len(sentence)
    for m in _CLAUSE_SPLIT_RE.finditer(sentence):
        if m.end() <= rel_start:
            clause_start = m.end()
        elif m.start() >= rel_end:
            clause_end = m.start()
            break
    return sentence[clause_start:clause_end]


def _is_standalone_budget_message(text: str, start: int, end: int) -> bool:
    """Return True if the entire text is a short standalone budget-only statement (e.g. '₹50,000' or 'Around ₹25k')."""
    if len(text.strip()) > 60:
        return False
    outside = f"{text[:start]} {text[end:]}"
    cleaned = _STANDALONE_FILLER_RE.sub(" ", outside)
    remaining_words = re.findall(r"[a-zA-Z]{2,}", cleaned)
    return len(remaining_words) == 0


def _is_project_budget_context(text: str, start: int, end: int) -> bool:
    """Return True ONLY when there is positive project-budget context for [start, end].

    Never classifies an amount as a project budget merely because no exclusion regex matched.
    """
    sentence = _sentence_window(text, start, end)
    clause = _clause_window(text, start, end)

    # 1. Non-budget pricing cue in the same clause immediately rejects unless clause explicitly says "budget"
    if _NON_BUDGET_PRICE_RE.search(clause) and not re.search(r"\bbudget\b", clause, re.IGNORECASE):
        return False

    # 2. Explicit positive budget cue in the clause
    if _BUDGET_CONTEXT_RE.search(clause):
        return True

    # 3. Non-budget cue elsewhere in the sentence rejects unless sentence has explicit "budget"
    if _NON_BUDGET_PRICE_RE.search(sentence) and not re.search(r"\bbudget\b", sentence, re.IGNORECASE):
        return False

    # 4. Explicit positive budget cue in the surrounding sentence (when clause has no non-budget cue)
    if _BUDGET_CONTEXT_RE.search(sentence):
        return True

    # 5. Follow-up revision phrase (e.g. "Actually, make it ₹35,000") when "budget" appeared earlier
    if _BUDGET_REVISION_RE.search(sentence) and re.search(r"\bbudget\b", text[:start], re.IGNORECASE):
        return True

    # 6. Short standalone budget-only message (e.g. "₹50,000", "Around ₹25k", "INR 75,000")
    if _is_standalone_budget_message(text, start, end):
        return True

    return False


def _overlaps(start: int, end: int, claimed: list[tuple[int, int]]) -> bool:
    return any(start < e and end > s for s, e in claimed)


def find_budget_mentions(text: str) -> list[BudgetMention]:
    """Find all contextually valid project-budget mentions in original text order."""
    if not text:
        return []

    mentions: list[BudgetMention] = []
    claimed: list[tuple[int, int]] = []

    def _add_match(
        start: int,
        end: int,
        phrase: str,
        curr: str,
        num1: str,
        scale1: Optional[str],
        num2: Optional[str],
        scale2: Optional[str],
        *,
        require_context_check: bool = True,
    ) -> None:
        if _overlaps(start, end, claimed):
            return
        if require_context_check and not _is_project_budget_context(text, start, end):
            return

        # Propagate scale across shorthand ranges like "₹20–30k" or "Rs 1–1.5 lakh"
        eff_scale1 = scale1 if (scale1 and scale1.strip()) else (scale2 if (num2 and scale2 and scale2.strip()) else None)
        low = _parse_numeric(num1, eff_scale1)
        if low is None:
            return
        if num2:
            high = _parse_numeric(num2, scale2 or eff_scale1)
            if high is None:
                return
            lo, hi = (low, high) if low <= high else (high, low)
            is_range = True
        else:
            lo, hi = low, low
            is_range = False

        cleaned = phrase.strip(" \t\r\n.,;:")
        adj_start = text.find(cleaned, start)
        if adj_start == -1:
            return
        adj_end = adj_start + len(cleaned)
        claimed.append((adj_start, adj_end))
        mentions.append(
            BudgetMention(
                start=adj_start,
                end=adj_end,
                phrase=cleaned,
                low_value=lo,
                high_value=hi,
                currency=curr,
                is_range=is_range,
            )
        )

    for m in _AMOUNT_WITH_PREFIX_RE.finditer(text):
        _add_match(
            m.start(),
            m.end(),
            m.group(0),
            _normalize_currency(m.group("curr1")),
            m.group("num1"),
            m.group("scale1"),
            m.group("num2"),
            m.group("scale2"),
            require_context_check=True,
        )

    for m in _AMOUNT_WITH_SUFFIX_RE.finditer(text):
        _add_match(
            m.start(),
            m.end(),
            m.group(0),
            _normalize_currency(m.group("curr1")),
            m.group("num1"),
            m.group("scale1"),
            m.group("num2"),
            m.group("scale2"),
            require_context_check=True,
        )

    for m in _BARE_BUDGET_RE.finditer(text):
        # Extract the numeric portion for clean evidence phrasing
        num_start = m.start("num1")
        num_end = m.end("scale2") if m.group("num2") else m.end("scale1")
        _add_match(
            num_start,
            num_end,
            text[num_start:num_end],
            "UNKNOWN",
            m.group("num1"),
            m.group("scale1"),
            m.group("num2"),
            m.group("scale2"),
            require_context_check=False,
        )

    # Bare cap mentions (e.g. "keep it under 40,000") ONLY when budget context already exists
    if mentions or re.search(r"\bbudget\b", text, re.IGNORECASE):
        inferred_curr = mentions[0].currency if mentions else "UNKNOWN"
        for m in _BARE_CAP_BUDGET_RE.finditer(text):
            clause = _clause_window(text, m.start(), m.end())
            if _NON_BUDGET_PRICE_RE.search(clause):
                continue
            _add_match(
                m.start(),
                m.end(),
                m.group(0),
                inferred_curr,
                m.group("num1"),
                m.group("scale1"),
                None,
                None,
                require_context_check=False,
            )

    mentions.sort(key=lambda item: item.start)
    return mentions


def has_explicit_budget(text: str) -> bool:
    """Return True if the request explicitly provides a project budget."""
    return len(find_budget_mentions(text)) > 0


def _budgets_conflict(a: BudgetMention, b: BudgetMention) -> bool:
    """Return True if two budget mentions cannot reasonably be reconciled."""
    # Different explicit currencies (e.g. $5,000 vs ₹50,000) are conflicting
    if a.currency != "UNKNOWN" and b.currency != "UNKNOWN" and a.currency != b.currency:
        return True

    # Identical value or overlapping range (e.g. "₹50,000" and "50k INR", or "₹30k-₹50k" and "₹40k")
    if a.low_value <= b.high_value and b.low_value <= a.high_value:
        return False

    # Disjoint numeric amounts (e.g. ₹20,000 vs ₹35,000 or $2,000 vs $5,000)
    return True


def find_conflicting_budgets(text: str) -> list[BudgetMention]:
    """Return conflicting project-budget mentions when >= 2 irreconcilable budgets exist."""
    mentions = find_budget_mentions(text)
    if len(mentions) < 2:
        return []

    distinct: list[BudgetMention] = []
    for candidate in mentions:
        if any(not _budgets_conflict(candidate, existing) for existing in distinct):
            continue
        distinct.append(candidate)

    return distinct if len(distinct) >= 2 else []
