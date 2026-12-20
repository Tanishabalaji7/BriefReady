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
from app.services.fallback_analyzer import (
    analyze_with_fallback,
    detect_pending_dependency_promises,
)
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
_COMBINED_SPLIT_RE = re.compile(
    r"\s*,\s*(?:and|or)\s+|\s*,\s*|\s+\bor\b\s+|\s+\band\b\s+", re.IGNORECASE
)
_LEADING_FILLER_RE = re.compile(
    r"^(?:whether\s+(?:customers|users|visitors|clients|you)\s+(?:need|want|require)\s+|"
    r"needed\s+|required\s+|specific\s+)",
    re.IGNORECASE,
)
_TRAILING_NOISE_RE = re.compile(
    r"\s+(?:needs|requirements|preferences|details)$", re.IGNORECASE
)

# Domain ownership + DNS management explicitly count as ONE decision
_DOMAIN_DNS_SINGLE_RE = re.compile(
    r"^\s*domain(?:\s+(?:name|ownership|registration))?\s+and\s+dns(?:\s+(?:management|setup|configuration))?\s*$",
    re.IGNORECASE,
)

# Forbidden generic template phrasing in questions
_TEMPLATE_QUESTION_RE = re.compile(
    r"(?:could\s+you\s+clarify\s+(?:your\s+)?(?:decision|requirements?|preferences?)\s+(?:regarding|about|for)"
    r"|please\s+clarify\s+(?:your\s+)?(?:decision|requirements?)\s+(?:regarding|about))",
    re.IGNORECASE,
)

# Weak restatement reasons that do not explain what goes wrong or changes without the answer
_WEAK_REASON_RE = re.compile(
    r"^(?:clarif(?:ies|y|ying)|identif(?:ies|y|ying)|resolv(?:es|e|ing)|"
    r"establish(?:es|ing)|address(?:es|ing)|confirm(?:s|ing)|determin(?:es|ing))\s+"
    r"(?:the\s+|your\s+|this\s+|a\s+)?(?:missing|pending|subjective|project|overall|unclear|"
    r"conflicting|hosting|domain|budget|visual|design|content|required|specific|contact)\b",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_Q_STOP_WORDS = {
    "the", "and", "for", "that", "this", "with", "you", "your", "will", "should",
    "would", "could", "have", "need", "want", "what", "which", "where", "who",
    "how", "does", "are", "already", "any", "site", "website", "project",
}


def _canonical_missing_group(decision: str, why_it_matters: str = "") -> Optional[tuple[str, str]]:
    """Map equivalent Missing decisions to (group_key, canonical_label) to eliminate duplicates.

    Keeps 'Website hosting' and 'Domain name and DNS' strictly separate.
    Merges overlapping design/branding items into one 'Design direction' item.
    """
    d_lower = decision.lower()
    combined = f"{decision} {why_it_matters}".lower()

    if any(k in d_lower for k in ("budget", "cost", "price", "pricing", "spend")):
        return ("budget", "Project budget")

    # Separate domain/DNS from hosting cleanly
    has_domain = any(k in d_lower for k in ("domain", "dns"))
    has_hosting = any(k in d_lower for k in ("host", "deploy", "server", "vercel", "netlify"))
    if has_domain and not has_hosting:
        return ("domain", "Domain name and DNS")
    if has_hosting and not has_domain:
        return ("hosting", "Website hosting")

    # Merge design assets, branding, logo, visual style, colours, UI mockups -> Design direction
    if any(
        k in d_lower
        for k in (
            "design",
            "brand",
            "branding",
            "logo",
            "visual",
            "colour",
            "color",
            "typography",
            "style guide",
            "aesthetic",
            "mockup",
            "wireframe",
            "theme",
            "look and feel",
        )
    ):
        return ("design_direction", "Design direction")

    if any(k in d_lower for k in ("page", "sitemap", "navigation")):
        return ("pages", "Required website pages")

    if any(k in d_lower for k in ("payment", "checkout", "stripe", "paypal")):
        return ("payments", "Online payment processing")

    if any(k in d_lower for k in ("booking", "appointment", "reservation")):
        return ("booking", "Online booking")

    if any(k in d_lower for k in ("schedule", "timetable", "calendar")):
        return ("schedule", "Class schedule display")

    if any(k in d_lower for k in ("login", "authentication", "user account")):
        return ("login", "User authentication")

    if any(k in d_lower for k in ("content ownership", "copywriting", "photo", "content creation")):
        return ("content_ownership", "Content ownership")

    if any(k in d_lower for k in ("email service", "form backend", "form handling", "smtp", "contact form")):
        return ("form_backend", "Contact form email delivery")

    if any(k in d_lower for k in ("analytics", "tracking")):
        return ("analytics", "Website analytics")

    if any(k in d_lower for k in ("seo", "search engine")):
        return ("seo", "SEO requirements")

    if any(k in d_lower for k in ("maintenance", "ongoing support", "updates after launch")):
        return ("maintenance", "Post-launch maintenance")

    # Fallback check on combined text for budget
    if "budget" in combined and "cost" in combined:
        return ("budget", "Project budget")

    return None


def _split_combined_decision(decision: str) -> list[str]:
    """Split a Missing item if it combines multiple decisions via commas, 'and', or 'or'.

    Ignores separators inside parenthetical clarifications and keeps
    'Domain name and DNS' / 'Domain ownership and DNS management' as one decision.
    """
    cleaned = decision.strip().rstrip(".")
    if not cleaned:
        return []

    if _DOMAIN_DNS_SINGLE_RE.match(cleaned):
        return ["Domain name and DNS"]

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

    # Re-combine adjacent "domain" + "dns" parts if they were split out of a larger list
    merged_parts: list[str] = []
    idx = 0
    while idx < len(raw_parts):
        curr = raw_parts[idx]
        if (
            idx + 1 < len(raw_parts)
            and "domain" in curr.lower()
            and "dns" in raw_parts[idx + 1].lower()
        ):
            merged_parts.append("Domain name and DNS")
            idx += 2
            continue
        merged_parts.append(curr)
        idx += 1

    normalized_parts: list[str] = []
    seen_keys: set[str] = set()
    for part in merged_parts:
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
            "form backend",
            "email service",
            "feature",
        )
    ):
        return 2
    if any(
        k in haystack
        for k in ("design", "brand", "logo", "visual", "colour", "color", "content", "copy", "photo")
    ):
        return 3
    if any(k in haystack for k in ("host", "deploy", "domain", "dns")):
        return 4
    return 5


def _normalize_missing_items(
    original_text: str,
    raw_missing: list[RawMissingItem],
) -> tuple[list[MissingItem], dict[str, str]]:
    """Split combined Missing items, merge semantic duplicates, ensure budget, and cap at 6."""
    # Each entry: [list_of_orig_ids, decision, why_it_matters, group_key_or_none]
    deduped: list[list] = []
    group_to_index: dict[str, int] = {}
    seen_text_keys: dict[str, int] = {}

    for raw_item in raw_missing:
        parts = _split_combined_decision(raw_item.decision)
        for idx, part_decision in enumerate(parts):
            orig_id = raw_item.id if idx == 0 else None
            canonical = _canonical_missing_group(part_decision, raw_item.why_it_matters)

            if canonical is not None:
                group_key, canonical_label = canonical
                if group_key in group_to_index:
                    # Merge duplicate Missing item into the existing canonical item
                    existing_idx = group_to_index[group_key]
                    if orig_id:
                        deduped[existing_idx][0].append(orig_id)
                    continue
                group_to_index[group_key] = len(deduped)
                # Use canonical label when merging design/branding/hosting/domain/budget cleanly
                final_label = (
                    canonical_label
                    if group_key in ("design_direction", "hosting", "domain", "budget")
                    else part_decision
                )
                deduped.append([[orig_id] if orig_id else [], final_label, raw_item.why_it_matters.strip(), group_key])
            else:
                text_key = re.sub(
                    r"\s+", " ", _LEADING_FILLER_RE.sub("", part_decision.lower()).strip()
                )
                if text_key in seen_text_keys:
                    existing_idx = seen_text_keys[text_key]
                    if orig_id:
                        deduped[existing_idx][0].append(orig_id)
                    continue
                seen_text_keys[text_key] = len(deduped)
                deduped.append([[orig_id] if orig_id else [], part_decision, raw_item.why_it_matters.strip(), None])

    # Always include a dedicated budget decision when budget is not specified in original_text
    if not _BUDGET_MENTION_RE.search(original_text) and "budget" not in group_to_index:
        deduped.insert(
            0,
            [
                [],
                "Project budget",
                "Knowing your target budget determines feasible scope, design depth, and technology choices.",
                "budget",
            ],
        )

    # Sort by scope/cost relevance (stable sort preserves original order within each rank)
    indexed = list(enumerate(deduped))
    indexed.sort(
        key=lambda pair: (
            _missing_relevance_rank(pair[1][1], pair[1][2]),
            pair[0],
        )
    )
    capped = [entry for _, entry in indexed[:MAX_MISSING_ITEMS]]

    missing_items: list[MissingItem] = []
    missing_id_remap: dict[str, str] = {}
    for idx, (orig_ids, decision, why, _group) in enumerate(capped, start=1):
        new_id = f"M{idx}"
        for oid in orig_ids:
            if oid:
                missing_id_remap[oid] = new_id
        missing_items.append(
            MissingItem(
                id=new_id,
                decision=decision,
                why_it_matters=why,
            )
        )

    return missing_items, missing_id_remap


def synthesize_unclear_question_text(
    ambiguity_tag: str,
    evidence_phrase: str,
    requirement: str = "",
) -> str:
    """Build a direct, one-sentence client question with zero template wording."""
    tag = ambiguity_tag.strip()
    phrase = evidence_phrase.strip()
    combined = f"{phrase} {requirement}".lower()

    if tag == "Contradiction":
        return f'Which option is final regarding "{phrase}" so we can lock the scope?'
    if tag == "Missing Metric":
        if any(k in combined for k in ("asap", "soon", "rush", "urgent", "quick")):
            return f'What exact calendar date do you need the site launched by (instead of "{phrase}")?'
        if any(k in combined for k in ("fast", "performance", "speed", "load")):
            return "Do you have a specific page-load speed or traffic target the site must meet?"
        if any(k in combined for k in ("affordable", "cheap", "budget")):
            return "What is your target budget range for this project?"
        return f'What exact number, target, or deadline defines "{phrase}"?'
    if tag == "Hidden Scope Multiplier":
        if any(k in combined for k in ("login", "account", "auth")):
            return "Who needs to log in (customers, staff, or admin), and what should they be able to do once signed in?"
        if any(k in combined for k in ("payment", "checkout")):
            return "Which payment provider and currencies do you want integrated at checkout?"
        return f'Which exact features should be included in "{phrase}" for this first release?'
    if tag == "Pending Dependency":
        if any(k in combined for k in ("email", "address", "contact")):
            return "Which email address should the contact form send to?"
        if any(k in combined for k in ("content", "text", "copy", "photo", "image")):
            return (
                "In what format (finished text or rough notes, and ready-to-use photos) "
                "and by which delivery method will you send the content and photos?"
            )
        if any(k in combined for k in ("logo", "brand", "asset", "design")):
            return "In what file format, delivery method, and by which date will you share those brand assets?"
        return f'What exact details will you provide for "{phrase}", how will you send them, and when will they be ready?'
    # Subjective Adjective
    if any(k in combined for k in ("modern", "clean", "beautiful", "professional", "sleek", "attractive")):
        return f'Can you share 2–3 reference websites that match the "{phrase}" look you want?'
    if any(k in combined for k in ("simple to use", "easy to use", "user-friendly", "intuitive")):
        return "Which main visitor task should be the fastest and easiest to complete on the site?"
    if "perfect" in combined:
        return "Which devices and browsers must we test against before launch sign-off?"
    return f'Can you share an example or concrete preference showing what "{phrase}" means to you?'


def synthesize_missing_question_text(decision: str, why_it_matters: str = "") -> str:
    """Build a direct, one-sentence client question for a Missing decision (no template wording)."""
    canonical = _canonical_missing_group(decision, why_it_matters)
    group_key = canonical[0] if canonical else None

    if group_key == "budget":
        return "What is your target budget range for this project?"
    if group_key == "design_direction":
        return "Do you have a logo, colours or brand guidelines I should follow?"
    if group_key == "hosting":
        return "Where should the site be hosted?"
    if group_key == "domain":
        return "Do you already own a domain name, and who will manage its DNS?"
    if group_key == "pages":
        return "Which exact pages should be included in the initial launch?"
    if group_key == "content_ownership":
        return "Will you supply the finished text and photos, or should I handle content creation?"
    if group_key == "booking":
        return "Should visitors book directly on the website or through an external booking link?"
    if group_key == "payments":
        return "Will customers pay online through the website, and if so which payment provider do you prefer?"
    if group_key == "schedule":
        return "Should the class schedule be edited manually on the site or synced from an external calendar?"
    if group_key == "login":
        return "Who needs to log in (customers, staff, or admin), and what should they access?"
    if group_key == "form_backend":
        return "Which email service or form handler should deliver submissions from the contact form?"
    if group_key == "analytics":
        return "Which analytics tool (such as Google Analytics or Plausible) would you like installed?"
    if group_key == "seo":
        return "Do you need basic meta tags only, or full keyword research and SEO copywriting?"
    if group_key == "maintenance":
        return "Who will handle content updates and technical maintenance after launch?"

    clean_topic = decision.strip().rstrip(".?").lower()
    return f"What specific setup or preference do you want for {clean_topic}?"


def _is_near_duplicate_question(q1: str, q2: str) -> bool:
    """Return True if two questions ask for essentially the same answer."""
    t1 = {w for w in _WORD_RE.findall(q1.lower()) if w not in _Q_STOP_WORDS}
    t2 = {w for w in _WORD_RE.findall(q2.lower()) if w not in _Q_STOP_WORDS}
    if not t1 or not t2:
        return False
    overlap = len(t1 & t2) / min(len(t1), len(t2))
    return overlap >= 0.78


_CONSEQUENCE_WORD_RE = re.compile(
    r"\b(?:without|otherwise|risks?|delays?|delayed|blocks?|blocked|cannot|can't|"
    r"rework|cost|costs|overrun|fails?|stall|stalls|extra|changes?|slip|prevent|prevents)\b",
    re.IGNORECASE,
)


def _is_weak_reason(reason: str) -> bool:
    cleaned = reason.strip()
    if len(cleaned) < 20:
        return True
    if _WEAK_REASON_RE.search(cleaned):
        if not _CONSEQUENCE_WORD_RE.search(cleaned):
            return True
    return False


def synthesize_impact_reason(
    category: str,
    topic_text: str,
    fallback_explanation: str = "",
) -> str:
    """Return a consequence-based reason stating what goes wrong or changes without the answer."""
    cat_lower = category.strip().lower()
    lower = f"{topic_text} {fallback_explanation}".lower()

    if cat_lower == "contradiction":
        return "Proceeding before resolving this conflict risks building to the wrong deadline, budget, or scope and triggering rework."
    if cat_lower == "missing metric":
        if any(k in lower for k in ("asap", "rush", "soon", "deadline", "launch", "date")):
            return "Without a fixed target date, milestone scheduling and rush-fee estimates cannot be confirmed and launch expectations may slip."
        return "Without a measurable target, acceptance criteria remain untestable and could cause post-delivery disputes."
    if cat_lower == "hidden scope multiplier":
        if any(k in lower for k in ("login", "account", "auth")):
            return "Adding full registration, password recovery, and roles instead of basic access can double backend effort and delay launch."
        return "Unscoped supporting features hidden inside this request can expand development hours and cost unexpectedly."
    if cat_lower == "pending dependency":
        if any(k in lower for k in ("email", "address", "contact")):
            return "Without the destination email address, contact form delivery cannot be configured or end-to-end tested before launch."
        if any(k in lower for k in ("content", "copy", "text", "photo", "image")):
            return "If raw notes or unedited photos arrive late or in an unexpected format, extra copywriting and media prep will delay the build."
        return "Work depending on this promised client input will stall and compress testing time if delivery format or timing slips."
    if cat_lower == "subjective adjective":
        return "Without concrete visual references, the first design pass may miss your taste and require unpaid revision rounds."

    # Missing Decision consequences
    if any(k in lower for k in ("budget", "cost", "price", "spend")):
        return "Without a budget range, the proposal may over-engineer features or require re-scoping after work begins."
    if any(k in lower for k in ("design", "brand", "logo", "colour", "color", "visual")):
        return "Creating branding and custom visual design from scratch adds significant design hours compared to following existing guidelines."
    if any(k in lower for k in ("page", "sitemap")):
        return "Each additional page adds design, layout, and QA work, directly changing both timeline and estimate."
    if any(k in lower for k in ("booking", "payment", "checkout", "order", "schedule")):
        return "Integrating third-party booking or payment flows adds backend, security, and testing scope compared to an informational site."
    if any(k in lower for k in ("host", "deploy", "server")):
        return "Hosting choice changes build configuration, form-handling options, and ongoing monthly fees for the client."
    if any(k in lower for k in ("domain", "dns")):
        return "Missing domain ownership or DNS access on launch day will prevent pointing the live site to your URL on schedule."
    if any(k in lower for k in ("content", "copy", "photo")):
        return "If copywriting or photography falls on the developer instead of the client, both project cost and delivery time increase."

    return "Leaving this decision open risks scope assumptions that can trigger mid-project rework or schedule delays."


def question_urgency_sort_key(
    category: str,
    related_text: str = "",
    original_index: int = 0,
) -> tuple[int, int, int]:
    """Return strict urgency ordering:
    1. Contradiction (always first)
    2. Project budget (P1 whenever budget is missing and no contradictions exist)
    3. Items that change scope or cost (design, features, pages, hidden scope multipliers, missing metrics)
    4. Pending Dependencies
    5. Hosting and Domain (Website hosting, then Domain name and DNS)
    6. Other Missing Decisions
    7. Subjective Adjectives
    8. Other
    """
    cat_lower = category.strip().lower()
    lower_rel = related_text.lower()

    if cat_lower == "contradiction":
        return (1, 0, original_index)

    if cat_lower in ("missing decision", "missing"):
        canonical = _canonical_missing_group(related_text, "")
        group_key = canonical[0] if canonical else None
        if group_key == "budget" or any(k in lower_rel for k in ("budget", "cost range", "allocated budget")):
            return (2, 0, original_index)
        if group_key in ("design_direction",):
            return (3, 2, original_index)
        if group_key in ("pages", "booking", "payments", "schedule", "login", "form_backend"):
            return (3, 3, original_index)
        if group_key in ("content_ownership",):
            return (3, 4, original_index)
        if group_key == "hosting" or ("host" in lower_rel and "domain" not in lower_rel):
            return (5, 0, original_index)
        if group_key == "domain" or ("domain" in lower_rel or "dns" in lower_rel):
            return (5, 1, original_index)
        # Other scope-affecting missing decisions before hosting/domain if feature-like, else tier 6
        if _missing_relevance_rank(related_text, "") <= 3:
            return (3, 5, original_index)
        return (6, 0, original_index)

    if cat_lower == "missing metric":
        return (3, 0, original_index)
    if cat_lower == "hidden scope multiplier":
        return (3, 1, original_index)
    if cat_lower == "pending dependency":
        return (4, 0, original_index)
    if cat_lower == "subjective adjective":
        return (7, 0, original_index)
    return (8, 0, original_index)


def _find_missing_pending_promises(
    original_text: str,
    unclear_items: list[UnclearItem],
) -> list[tuple[int, int, str, str, str, str]]:
    """Return any detected 'provide later' promise phrases not covered by a Pending Dependency item."""
    promises = detect_pending_dependency_promises(original_text)
    if not promises:
        return []

    pending_spans = [
        (u.start, u.end)
        for u in unclear_items
        if u.ambiguity_tag == "Pending Dependency"
    ]
    missing: list[tuple[int, int, str, str, str, str]] = []
    for promise in promises:
        p_start, p_end = promise[0], promise[1]
        covered = any(p_start < u_end and p_end > u_start for u_start, u_end in pending_spans)
        if not covered:
            missing.append(promise)
    return missing


def verify_and_normalize_analysis(
    original_text: str,
    raw_output: RawAnalysisOutput,
    *,
    analysis_mode: str,
    fallback_reason: Optional[str] = None,
    enforce_pending_dependencies: bool = True,
) -> AnalyzeResponse:
    """Verify every Confirmed and Unclear item against original_text and compute exact offsets.

    - Any Confirmed or Unclear item whose evidence_phrase cannot be located in
      original_text is removed and counted in dropped_count.
    - Missing items are split to one decision per item, deduplicated/merged by
      canonical topic, guaranteed to include budget if absent, and capped at 6.
    - Template question wording is replaced with direct, one-sentence questions.
    - Every open Unclear (U#) and Missing (M#) item is guaranteed a linked question
      with no duplicates.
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

    # Never-empty check: if the request contains a promise to provide something later,
    # ensure a "Pending Dependency" Unclear item exists for each detected promise.
    if enforce_pending_dependencies:
        missing_promises = _find_missing_pending_promises(original_text, unclear)
        for p_start, p_end, _phrase, req, explanation, _q_text in missing_promises:
            new_id = f"U{len(unclear) + 1}"
            unclear.append(
                UnclearItem(
                    id=new_id,
                    requirement=req,
                    evidence_phrase=original_text[p_start:p_end],
                    ambiguity_tag="Pending Dependency",
                    explanation=explanation,
                    start=p_start,
                    end=p_end,
                )
            )

    # Normalize Missing items: split combined, merge duplicates, ensure budget, max 6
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
    seen_related_ids: set[str] = set()

    for raw_q in raw_output.questions:
        related_id: Optional[str] = None
        if raw_q.related_item_id:
            remapped = id_remap.get(raw_q.related_item_id, raw_q.related_item_id)
            if remapped in valid_ids:
                related_id = remapped
            else:
                # Skip questions tied strictly to dropped (hallucinated) or pruned items
                continue

        # Avoid duplicate questions pointing at the same merged/deduped item
        if related_id and related_id in seen_related_ids:
            continue

        category = raw_q.category.strip()
        q_text = raw_q.question.strip()
        q_reason = raw_q.reason.strip()
        topic_for_reason = q_text
        fallback_expl = ""

        if related_id and related_id in unclear_by_id:
            u_item = unclear_by_id[related_id]
            category = u_item.ambiguity_tag
            topic_for_reason = f"{u_item.requirement} {u_item.evidence_phrase}"
            fallback_expl = u_item.explanation
            if _TEMPLATE_QUESTION_RE.search(q_text):
                q_text = synthesize_unclear_question_text(
                    u_item.ambiguity_tag, u_item.evidence_phrase, u_item.requirement
                )
        elif related_id and related_id in missing_by_id:
            m_item = missing_by_id[related_id]
            category = "Missing Decision"
            topic_for_reason = f"{m_item.decision} {m_item.why_it_matters}"
            fallback_expl = m_item.why_it_matters
            if _TEMPLATE_QUESTION_RE.search(q_text):
                q_text = synthesize_missing_question_text(
                    m_item.decision, m_item.why_it_matters
                )

        if _is_weak_reason(q_reason):
            q_reason = synthesize_impact_reason(category, topic_for_reason, fallback_expl)

        # Skip near-duplicate questions that ask for the exact same answer
        if any(_is_near_duplicate_question(q_text, existing.question) for existing in normalized_questions):
            continue

        if related_id:
            seen_related_ids.add(related_id)

        normalized_questions.append(
            ClarificationQuestion(
                id=f"Q{len(normalized_questions) + 1}",
                question=q_text,
                related_item_id=related_id,
                priority=max(1, raw_q.priority),
                reason=q_reason,
                category=category,
            )
        )

    # Validation step: guarantee EVERY Unclear (U#) and Missing (M#) item has a linked question
    covered_ids = {q.related_item_id for q in normalized_questions if q.related_item_id}
    for u_item in unclear:
        if u_item.id not in covered_ids:
            u_reason = (
                synthesize_impact_reason(
                    u_item.ambiguity_tag,
                    f"{u_item.requirement} {u_item.evidence_phrase}",
                    u_item.explanation,
                )
                if _is_weak_reason(u_item.explanation)
                else u_item.explanation
            )
            normalized_questions.append(
                ClarificationQuestion(
                    id="Q_TMP",
                    question=synthesize_unclear_question_text(
                        u_item.ambiguity_tag, u_item.evidence_phrase, u_item.requirement
                    ),
                    related_item_id=u_item.id,
                    priority=1,
                    reason=u_reason,
                    category=u_item.ambiguity_tag,
                )
            )
            covered_ids.add(u_item.id)
    for m_item in missing:
        if m_item.id not in covered_ids:
            m_reason = (
                synthesize_impact_reason(
                    "Missing Decision",
                    f"{m_item.decision} {m_item.why_it_matters}",
                    m_item.why_it_matters,
                )
                if _is_weak_reason(m_item.why_it_matters)
                else m_item.why_it_matters
            )
            normalized_questions.append(
                ClarificationQuestion(
                    id="Q_TMP",
                    question=synthesize_missing_question_text(
                        m_item.decision, m_item.why_it_matters
                    ),
                    related_item_id=m_item.id,
                    priority=1,
                    reason=m_reason,
                    category="Missing Decision",
                )
            )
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
            # Never-empty check: if the request promises to provide something later and
            # Gemini omitted any Pending Dependency item (or returned empty unclear), regenerate once.
            preliminary = verify_and_normalize_analysis(
                text,
                raw_output,
                analysis_mode="gemini",
                enforce_pending_dependencies=False,
            )
            missing_promises = _find_missing_pending_promises(text, preliminary.unclear)
            if missing_promises:
                missed_phrases = ", ".join(f'"{p[2]}"' for p in missing_promises)
                logger.info(
                    "Regenerating Gemini analysis: missed Pending Dependency promise(s): %s",
                    missed_phrases,
                )
                reminder = (
                    f"The client text contains explicit promise(s) to provide something later: {missed_phrases}. "
                    'Your "unclear" list MUST include a "Pending Dependency" item with exact verbatim evidence_phrase '
                    "for EACH of these promises, plus a concrete linked question asking for each."
                )
                try:
                    raw_output = analyze_with_gemini(text, settings, extra_reminder=reminder)
                except GeminiAnalysisError as regen_exc:
                    logger.warning(
                        "Gemini regeneration failed (%s); keeping initial response and enforcing Pending Dependency coverage.",
                        regen_exc,
                    )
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
        enforce_pending_dependencies=True,
    )
