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
from app.utils.budget_detector import has_explicit_budget
from app.utils.span_matcher import match_evidence_span, normalize_with_index_map

logger = logging.getLogger(__name__)

MAX_MISSING_ITEMS = 6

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

# Valid compound noun phrases that must NEVER be fragmented on "and"
_PROTECTED_COMPOUND_RE = re.compile(
    r"\b(?:"
    r"terms\s+and\s+conditions(?:\s+page)?|"
    r"content\s+and\s+photos?(?:\s+ownership|\s+creation|\s+supply|\s+delivery)?|"
    r"(?:copy|text)\s+and\s+(?:photos?|images?)(?:\s+ownership)?|"
    r"ios\s+and\s+android(?:\s+(?:support|apps?|compatibility))?|"
    r"search\s+and\s+filter(?:ing)?(?:\s+functionality|\s+capabilities)?|"
    r"roles?\s+and\s+permissions?|"
    r"backup\s+and\s+recovery|"
    r"privacy\s+and\s+security|"
    r"security\s+and\s+compliance|"
    r"colo(?:u)?rs?\s+and\s+typography|"
    r"logo\s+and\s+brand(?:ing)?|"
    r"brand(?:ing)?\s+and\s+logo|"
    r"sign[- ]?up\s+and\s+login|"
    r"login\s+and\s+registration|"
    r"domain(?:\s+(?:name|ownership|registration))?\s+and\s+dns(?:\s+(?:management|setup|configuration))?"
    r")\b",
    re.IGNORECASE,
)

# Forbidden generic template phrasing in questions
_TEMPLATE_QUESTION_RE = re.compile(
    r"(?:could\s+you\s+clarify\s+(?:your\s+)?(?:decision|requirements?|preferences?)\s+(?:regarding|about|for)"
    r"|please\s+clarify\s+(?:your\s+)?(?:decision|requirements?)\s+(?:regarding|about)"
    r"|(?:can|could)\s+you\s+(?:provide|share|give)\s+more\s+(?:details|info|information)\s+(?:about|on|regarding)"
    r"|please\s+(?:provide|share)\s+more\s+(?:details|information)\s+(?:about|on|regarding))",
    re.IGNORECASE,
)

# Weak restatement reasons that do not explain what goes wrong or changes without the answer
_WEAK_REASON_RE = re.compile(
    r"^(?:clarif(?:ies|y|ying)|identif(?:ies|y|ying)|resolv(?:es|e|ing)|"
    r"establish(?:es|ing)|address(?:es|ing)|confirm(?:s|ing)|determin(?:es|ing)|"
    r"helps?\s+(?:plan|guide|understand)|needed\s+for\s+(?:development|planning)|"
    r"to\s+understand)\b",
    re.IGNORECASE,
)

_CONSEQUENCE_WORD_RE = re.compile(
    r"\b(?:without|otherwise|risks?|delays?|delayed|blocks?|blocked|cannot|can't|"
    r"rework|cost|costs|overrun|fails?|stall|stalls|extra|changes?|slip|prevent|prevents|"
    r"hours|effort|quote|estimate|timeline|schedule|scope)\b",
    re.IGNORECASE,
)

_VISUAL_SUBJECTIVE_RE = re.compile(
    r"\b(?:modern|clean|professional|beautiful|attractive|sleek|minimalist|polished|"
    r"elegant|stunning|gorgeous|visual|aesthetic|style|look|design|nice|great)\b",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_Q_STOP_WORDS = {
    "the", "and", "for", "that", "this", "with", "you", "your", "will", "should",
    "would", "could", "have", "need", "want", "what", "which", "where", "who",
    "how", "does", "are", "already", "any", "site", "website", "project",
}

_PRESERVE_CASE_PREFIXES = ("iOS", "iPhone", "iPad", "macOS", "e-commerce", "eCommerce")


def _smart_capitalize(text: str) -> str:
    if not text:
        return text
    for prefix in _PRESERVE_CASE_PREFIXES:
        if text.lower().startswith(prefix.lower()):
            return prefix + text[len(prefix):]
    return text[0].upper() + text[1:]


def _canonical_missing_group(decision: str, why_it_matters: str = "") -> Optional[tuple[str, str]]:
    """Map equivalent Missing decisions to (group_key, canonical_label) to eliminate duplicates.

    Checks specific topics (copywriting/photography, form delivery, budget) before
    broad words like 'page' or 'design' to prevent misclassifications such as
    'Landing page copywriting' -> 'Required website pages'.
    """
    d_lower = decision.lower()
    combined = f"{decision} {why_it_matters}".lower()

    if re.search(r"\b(?:budget|cost\s+range|pricing|spend)\b", d_lower):
        return ("budget", "Project budget")

    # Content & media ownership BEFORE 'page' so 'Landing page copywriting' / 'Homepage photography' map here
    if re.search(
        r"\b(?:content\s+ownership|content\s+creation|content\s+and\s+photo|copywriting|copywriter|"
        r"photography|photos?|images?\s+supply|media\s+assets?)\b",
        d_lower,
    ):
        return ("content_ownership", "Content ownership")

    # Contact form delivery / email backend BEFORE generic words
    if re.search(
        r"\b(?:email\s+service|form\s+backend|form\s+handling|smtp|contact\s+form|email\s+delivery)\b",
        d_lower,
    ):
        return ("form_backend", "Contact form email delivery")

    # Separate domain/DNS from hosting cleanly
    has_domain = bool(re.search(r"\b(?:domain|dns)\b", d_lower))
    has_hosting = bool(re.search(r"\b(?:host(?:ing)?|deploy(?:ment)?|server|vercel|netlify)\b", d_lower))
    if has_domain and not has_hosting:
        return ("domain", "Domain name and DNS")
    if has_hosting and not has_domain:
        return ("hosting", "Website hosting")

    # Merge design assets, branding, logo, visual style, colours, UI mockups -> Design direction
    if re.search(
        r"\b(?:design|brand(?:ing)?|logo|visual|colo(?:u)?rs?|typography|"
        r"style\s+guide|aesthetic|mockup|wireframe|theme|look\s+and\s+feel)\b",
        d_lower,
    ):
        return ("design_direction", "Design direction")

    # Core functionality / interactive scope
    if re.search(
        r"\b(?:core\s+(?:website\s+)?functionality|website\s+functionality|"
        r"interactive\s+features?|key\s+features?|functional\s+scope)\b",
        d_lower,
    ):
        return ("functionality", "Core website functionality")

    # Required pages (checked AFTER copywriting/photography and legal pages like terms & conditions)
    if re.search(r"\b(?:pages?|sitemap|navigation)\b", d_lower) and not re.search(
        r"\b(?:terms\s+and\s+conditions|privacy\s+policy)\b", d_lower
    ):
        return ("pages", "Required website pages")

    if re.search(r"\b(?:payment|payments|checkout|stripe|paypal|razorpay|upi)\b", d_lower):
        return ("payments", "Online payment processing")

    if re.search(r"\b(?:booking|appointment|reservation)\b", d_lower):
        return ("booking", "Online booking")

    if re.search(r"\b(?:schedule|timetable|calendar)\b", d_lower):
        return ("schedule", "Class schedule display")

    if re.search(r"\b(?:login|authentication|user\s+account)\b", d_lower):
        return ("login", "User authentication")

    if re.search(r"\b(?:analytics|tracking)\b", d_lower):
        return ("analytics", "Website analytics")

    if re.search(r"\b(?:seo|search\s+engine)\b", d_lower):
        return ("seo", "SEO requirements")

    if re.search(r"\b(?:maintenance|ongoing\s+support|updates\s+after\s+launch)\b", d_lower):
        return ("maintenance", "Post-launch maintenance")

    if "budget" in combined and "cost" in combined:
        return ("budget", "Project budget")

    return None


def _split_combined_decision(decision: str) -> list[str]:
    """Split a Missing item ONLY if it combines genuinely independent decisions.

    Protects parenthetical clarifications and valid compound noun phrases
    ('Terms and conditions', 'Content and photo ownership', 'iOS and Android',
    'Search and filter functionality', 'Domain name and DNS').
    """
    cleaned = decision.strip().rstrip(".")
    if not cleaned:
        return []

    if _DOMAIN_DNS_SINGLE_RE.match(cleaned):
        return ["Domain name and DNS"]

    masked_groups: list[str] = []

    def _mask(match: re.Match[str]) -> str:
        masked_groups.append(match.group(0))
        return f"__MASK_{len(masked_groups) - 1}__"

    # 1. Mask parenthetical groups first
    masked = re.sub(r"\([^)]*\)", _mask, cleaned)
    # 2. Mask valid compound noun phrases so they are never fragmented
    masked = _PROTECTED_COMPOUND_RE.sub(_mask, masked)

    has_separator = bool(
        re.search(r",|\s+\bor\b\s+|\s+\band\b\s+", masked, re.IGNORECASE)
    )
    if not has_separator:
        return [_smart_capitalize(cleaned)]

    raw_parts = [p.strip(" \t\r\n,;-") for p in _COMBINED_SPLIT_RE.split(masked)]
    raw_parts = [p for p in raw_parts if len(p) >= 3]
    if len(raw_parts) <= 1:
        return [_smart_capitalize(cleaned)]

    # Re-combine adjacent "domain" + "dns" parts if split out of a larger list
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
        # Restore masks in reverse order in case a compound mask contained a paren mask
        for i in range(len(masked_groups) - 1, -1, -1):
            part = part.replace(f"__MASK_{i}__", masked_groups[i])
        item = _TRAILING_NOISE_RE.sub("", part).strip(" \t\r\n,;-")
        if len(item) < 3:
            continue
        item = _smart_capitalize(item)
        key = re.sub(r"\s+", " ", item.lower())
        if key not in seen_keys:
            seen_keys.add(key)
            normalized_parts.append(item)

    return normalized_parts if normalized_parts else [_smart_capitalize(cleaned)]


def _missing_relevance_rank(decision: str, why_it_matters: str) -> int:
    """Rank Missing items by impact on scoping & cost estimation (lower = higher priority)."""
    d_lower = decision.lower()
    haystack = f"{decision} {why_it_matters}".lower()
    if any(k in d_lower for k in ("budget", "cost range", "pricing", "spend")):
        return 0
    if any(k in d_lower for k in ("host", "deploy", "domain", "dns")):
        return 4
    if any(k in d_lower for k in ("page", "sitemap", "navigation", "section")):
        return 1
    if any(
        k in d_lower
        for k in (
            "functionality",
            "interactive",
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
            "platform",
            "ios",
            "android",
        )
    ):
        return 2
    if any(
        k in haystack
        for k in ("design", "brand", "logo", "visual", "colour", "color", "content", "copy", "photo")
    ):
        return 3
    return 5


def _normalize_missing_items(
    original_text: str,
    raw_missing: list[RawMissingItem],
) -> tuple[list[MissingItem], dict[str, str], set[str]]:
    """Split combined Missing items, merge semantic duplicates, ensure budget, and cap at 6.

    Returns (missing_items, missing_id_remap, dropped_missing_ids) so questions
    referencing filtered or capped raw Missing IDs never collide with renumbered survivors.
    """
    deduped: list[list] = []
    group_to_index: dict[str, int] = {}
    seen_text_keys: dict[str, int] = {}
    all_raw_missing_ids: set[str] = {item.id for item in raw_missing if item.id}
    budget_explicit = has_explicit_budget(original_text)

    for raw_item in raw_missing:
        parts = _split_combined_decision(raw_item.decision)
        for idx, part_decision in enumerate(parts):
            orig_id = raw_item.id if idx == 0 else None
            canonical = _canonical_missing_group(part_decision, raw_item.why_it_matters)

            if canonical is not None:
                group_key, canonical_label = canonical
                # Never inject or keep a false Missing budget item when budget is explicitly stated
                if group_key == "budget" and budget_explicit:
                    continue
                if group_key in group_to_index:
                    existing_idx = group_to_index[group_key]
                    if orig_id:
                        deduped[existing_idx][0].append(orig_id)
                    continue
                group_to_index[group_key] = len(deduped)
                final_label = (
                    canonical_label
                    if group_key in ("design_direction", "hosting", "domain", "budget")
                    else part_decision
                )
                deduped.append(
                    [[orig_id] if orig_id else [], final_label, raw_item.why_it_matters.strip(), group_key]
                )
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
                deduped.append(
                    [[orig_id] if orig_id else [], part_decision, raw_item.why_it_matters.strip(), None]
                )

    # Always include a dedicated budget decision ONLY when budget is NOT explicitly specified
    if not budget_explicit and "budget" not in group_to_index:
        deduped.insert(
            0,
            [
                [],
                "Project budget",
                "Knowing your target budget determines feasible scope, design depth, and technology choices.",
                "budget",
            ],
        )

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

    dropped_missing_ids = all_raw_missing_ids - set(missing_id_remap.keys())
    return missing_items, missing_id_remap, dropped_missing_ids


def _is_visual_subjective(item: UnclearItem) -> bool:
    if item.ambiguity_tag != "Subjective Adjective":
        return False
    return bool(_VISUAL_SUBJECTIVE_RE.search(f"{item.evidence_phrase} {item.requirement}"))


def contradiction_topic_for_fields(
    evidence_phrase: Optional[str],
    requirement: str,
    explanation: str = "",
) -> Optional[str]:
    """Classify a contradiction item into its conflict domain for safe pairing.

    Returns None for uncategorized/general contradictions so genuinely independent
    conflicts are never accidentally merged unless explicitly linked via related_item_ids.
    """
    combined = f"{evidence_phrase or ''} {requirement} {explanation}".lower()
    if re.search(
        r"(?:₹|\$|€|£|\b(?:budget|cost|price|rs\.?|inr|usd|eur|gbp|lakh|lakhs|lac|crore|crores)\b)",
        combined,
    ):
        return "budget"
    if re.search(
        r"\b(?:launch|deadline|date|week|weeks|month|months|day|days|june|july|january|february|march|"
        r"april|may|august|september|october|november|december|timeline|ready|live|tomorrow)\b",
        combined,
    ):
        return "timeline"
    if re.search(
        r"\b(?:react|wordpress|vue|angular|next\.?js|shopify|webflow|django|flask|node|ios|android|flutter)\b",
        combined,
    ):
        return "technology"
    if re.search(r"\b(?:\d+\s*-?\s*pages?|page\s+count)\b", combined):
        return "page_count"
    for feat in ("login", "payment", "payments", "blog", "mobile app", "checkout", "e-commerce", "ecommerce"):
        if feat in combined:
            return f"feature:{feat}"
    return None


def _contradiction_topic(item: UnclearItem) -> Optional[str]:
    return contradiction_topic_for_fields(
        item.evidence_phrase, item.requirement, item.explanation
    )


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
            return f'What exact calendar date do you need delivery completed by (instead of "{phrase}")?'
        if any(k in combined for k in ("fast", "performance", "speed", "load")):
            return "Do you have a specific page-load speed or traffic target the solution must meet?"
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
    if _VISUAL_SUBJECTIVE_RE.search(combined):
        return f'Do you have brand guidelines or 2–3 reference examples matching the "{phrase}" style you want?'
    if any(k in combined for k in ("simple to use", "easy to use", "user-friendly", "intuitive")):
        return "Which main user task should be the fastest and easiest to complete?"
    if "perfect" in combined:
        return "Which devices, browsers, and acceptance checks must we test against before launch sign-off?"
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
    if group_key == "functionality":
        return "Should the website be informational only, or do you need any interactive features?"
    if group_key == "content_ownership":
        return "Will you supply the finished text and photos, or should I handle content creation?"
    if group_key == "booking":
        return "Do you need online booking at launch, or should visitors inquire via a simple contact method?"
    if group_key == "payments":
        return "Do you need online payment processing at launch, and if so which provider do you prefer?"
    if group_key == "schedule":
        return "Do you need a class schedule displayed on the site, and if so should it be static or synced?"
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
    return overlap >= 0.72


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

    if any(k in lower for k in ("budget", "cost", "price", "spend")):
        return "Without a budget range, the proposal may over-engineer features or require re-scoping after work begins."
    if any(k in lower for k in ("design", "brand", "logo", "colour", "color", "visual")):
        return "Creating branding and custom visual design from scratch adds significant design hours compared to following existing guidelines."
    if any(k in lower for k in ("functionality", "interactive")):
        return "Interactive features add backend, security, and testing hours compared to a static informational site."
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
    3. Items that change scope or cost (missing metrics, hidden scope multipliers, design, pages/functionality/features)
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
        if group_key in ("pages", "functionality", "booking", "payments", "schedule", "login", "form_backend"):
            return (3, 3, original_index)
        if group_key in ("content_ownership",):
            return (3, 4, original_index)
        if group_key == "hosting" or ("host" in lower_rel and "domain" not in lower_rel):
            return (5, 0, original_index)
        if group_key == "domain" or ("domain" in lower_rel or "dns" in lower_rel):
            return (5, 1, original_index)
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

    - Unverifiable Confirmed/Unclear items are dropped and counted in dropped_count.
    - Missing items are split safely (protecting compound phrases), deduplicated,
      checked against Indian + international currency budgets, and capped at 6.
    - Paired contradictions and grouped visual subjective adjectives are consolidated
      into single questions with related_item_ids so zero duplicate questions appear,
      while preserving related_item_id for full API backward compatibility.
    - Every unresolved item is guaranteed coverage, with dense P1..PN priorities.
    """
    normalized_source = normalize_with_index_map(original_text)
    dropped_count = 0
    id_remap: dict[str, str] = {}
    dropped_raw_ids: set[str] = set()
    seen_raw_ids: set[str] = set()
    used_spans: list[tuple[int, int]] = []

    confirmed: list[ConfirmedItem] = []
    for raw_item in raw_output.confirmed:
        if raw_item.id:
            seen_raw_ids.add(raw_item.id)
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
            if raw_item.id:
                dropped_raw_ids.add(raw_item.id)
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
                approved=False,
            )
        )

    unclear: list[UnclearItem] = []
    unclear_spans_used: list[tuple[int, int]] = []
    for raw_item in raw_output.unclear:
        if raw_item.id:
            seen_raw_ids.add(raw_item.id)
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
            if raw_item.id:
                dropped_raw_ids.add(raw_item.id)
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

    # Never-empty check: ensure a Pending Dependency item exists for each detected promise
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

    visual_subjective_ids = [u.id for u in unclear if _is_visual_subjective(u)]

    for raw_m in raw_output.missing:
        if raw_m.id:
            seen_raw_ids.add(raw_m.id)

    # Normalize Missing items: protect compound phrases, deduplicate, check INR/global budget, max 6
    missing, missing_id_remap, dropped_missing_ids = _normalize_missing_items(
        original_text,
        raw_output.missing,
    )
    id_remap.update(missing_id_remap)
    dropped_raw_ids.update(dropped_missing_ids)

    valid_ids = (
        {item.id for item in confirmed}
        | {item.id for item in unclear}
        | {item.id for item in missing}
    )
    unclear_by_id = {item.id: item for item in unclear}
    missing_by_id = {item.id: item for item in missing}

    # Pre-compute grouping maps so a single consolidated question resolves paired
    # contradictions or grouped visual/aesthetic items without spawning duplicates.
    contradiction_groups: dict[str, list[str]] = {}
    for u in unclear:
        if u.ambiguity_tag == "Contradiction":
            topic = _contradiction_topic(u)
            if topic is not None:
                contradiction_groups.setdefault(topic, []).append(u.id)

    design_missing_ids = [
        m.id
        for m in missing
        if (_canonical_missing_group(m.decision, m.why_it_matters) or ("", ""))[0] == "design_direction"
    ]
    # Combined aesthetic group (only links design_missing + visual adjectives when BOTH exist,
    # or multiple visual adjectives together)
    aesthetic_group_ids = list(dict.fromkeys(design_missing_ids + visual_subjective_ids))

    normalized_questions: list[ClarificationQuestion] = []
    covered_ids: set[str] = set()

    def _expand_group_ids(seed_ids: list[str]) -> list[str]:
        expanded = list(seed_ids)
        for item_id in list(seed_ids):
            if item_id in unclear_by_id:
                u = unclear_by_id[item_id]
                if u.ambiguity_tag == "Contradiction":
                    topic = _contradiction_topic(u)
                    if topic is not None:
                        for peer_id in contradiction_groups.get(topic, []):
                            if peer_id not in expanded:
                                expanded.append(peer_id)
                elif _is_visual_subjective(u) and len(aesthetic_group_ids) > 1:
                    for peer_id in aesthetic_group_ids:
                        if peer_id not in expanded:
                            expanded.append(peer_id)
            elif item_id in design_missing_ids and len(aesthetic_group_ids) > 1:
                for peer_id in aesthetic_group_ids:
                    if peer_id not in expanded:
                        expanded.append(peer_id)
        return expanded

    for raw_q in raw_output.questions:
        raw_links: list[str] = []
        if raw_q.related_item_id:
            raw_links.append(raw_q.related_item_id)
        for extra_id in raw_q.related_item_ids:
            if extra_id and extra_id not in raw_links:
                raw_links.append(extra_id)

        mapped_links: list[str] = []
        for raw_link in raw_links:
            if raw_link in dropped_raw_ids:
                continue
            if raw_link in id_remap:
                remapped = id_remap[raw_link]
            elif not seen_raw_ids and raw_link in valid_ids:
                remapped = raw_link
            else:
                # Unknown or dropped raw ID — never fall back to raw_link
                continue
            if remapped in valid_ids and remapped not in mapped_links:
                mapped_links.append(remapped)

        if raw_links and not mapped_links:
            # All referenced items were dropped/pruned -> remove orphaned question
            continue

        # Skip if every item this question covers is already resolved by an earlier consolidated question
        if mapped_links and all(lid in covered_ids for lid in mapped_links):
            continue

        expanded_links = (
            [eid for eid in _expand_group_ids(mapped_links) if eid in valid_ids]
            if mapped_links
            else []
        )
        primary_id = expanded_links[0] if expanded_links else None

        category = raw_q.category.strip()
        q_text = raw_q.question.strip()
        q_reason = raw_q.reason.strip()
        topic_for_reason = q_text
        fallback_expl = ""

        if primary_id and primary_id in unclear_by_id:
            u_item = unclear_by_id[primary_id]
            category = u_item.ambiguity_tag
            topic_for_reason = f"{u_item.requirement} {u_item.evidence_phrase}"
            fallback_expl = u_item.explanation
            if _TEMPLATE_QUESTION_RE.search(q_text):
                q_text = synthesize_unclear_question_text(
                    u_item.ambiguity_tag, u_item.evidence_phrase, u_item.requirement
                )
        elif primary_id and primary_id in missing_by_id:
            m_item = missing_by_id[primary_id]
            category = "Missing Decision"
            topic_for_reason = f"{m_item.decision} {m_item.why_it_matters}"
            fallback_expl = m_item.why_it_matters
            if _TEMPLATE_QUESTION_RE.search(q_text):
                q_text = synthesize_missing_question_text(
                    m_item.decision, m_item.why_it_matters
                )

        if _is_weak_reason(q_reason):
            q_reason = synthesize_impact_reason(category, topic_for_reason, fallback_expl)

        # Merge into existing near-duplicate question rather than adding a redundant duplicate
        merged_dup = False
        for existing_idx, existing in enumerate(normalized_questions):
            if _is_near_duplicate_question(q_text, existing.question):
                if expanded_links:
                    merged_ids = list(dict.fromkeys(existing.related_item_ids + expanded_links))
                    normalized_questions[existing_idx] = existing.model_copy(
                        update={"related_item_ids": merged_ids}
                    )
                    covered_ids.update(expanded_links)
                merged_dup = True
                break
        if merged_dup:
            continue

        covered_ids.update(expanded_links)
        normalized_questions.append(
            ClarificationQuestion(
                id=f"Q{len(normalized_questions) + 1}",
                question=q_text,
                related_item_id=primary_id,
                related_item_ids=expanded_links,
                priority=max(1, raw_q.priority),
                reason=q_reason,
                category=category,
            )
        )

    # Validation step: guarantee EVERY open Unclear (U#) and Missing (M#) item is covered,
    # consolidating paired contradictions and grouped visual subjective adjectives cleanly.
    for u_item in unclear:
        if u_item.id in covered_ids:
            continue

        if u_item.ambiguity_tag == "Contradiction":
            topic = _contradiction_topic(u_item)
            peer_ids = contradiction_groups.get(topic, [u_item.id]) if topic is not None else [u_item.id]
            group_ids = [uid for uid in peer_ids if uid not in covered_ids]
            if not group_ids:
                continue
            phrases = [f'"{unclear_by_id[uid].evidence_phrase}"' for uid in group_ids[:3]]
            phrases_summary = " vs. ".join(phrases)
            q_text = f"Which statement is final — {phrases_summary}?"
            q_reason = synthesize_impact_reason("Contradiction", phrases_summary, u_item.explanation)
            covered_ids.update(group_ids)
            normalized_questions.append(
                ClarificationQuestion(
                    id="Q_TMP",
                    question=q_text,
                    related_item_id=group_ids[0],
                    related_item_ids=group_ids,
                    priority=1,
                    reason=q_reason,
                    category="Contradiction",
                )
            )
            continue

        if _is_visual_subjective(u_item):
            group_ids = [gid for gid in aesthetic_group_ids if gid not in covered_ids]
            if not group_ids:
                continue
            adj_phrases = [
                unclear_by_id[gid].evidence_phrase
                for gid in group_ids
                if gid in unclear_by_id
            ]
            combined_phrase = ", ".join(adj_phrases) if adj_phrases else u_item.evidence_phrase
            q_text = (
                f'Do you have brand guidelines or 2–3 reference examples matching the '
                f'"{combined_phrase}" style you want?'
            )
            q_reason = synthesize_impact_reason("Subjective Adjective", combined_phrase, u_item.explanation)
            covered_ids.update(group_ids)
            normalized_questions.append(
                ClarificationQuestion(
                    id="Q_TMP",
                    question=q_text,
                    related_item_id=group_ids[0],
                    related_item_ids=group_ids,
                    priority=1,
                    reason=q_reason,
                    category="Subjective Adjective",
                )
            )
            continue

        u_reason = (
            synthesize_impact_reason(
                u_item.ambiguity_tag,
                f"{u_item.requirement} {u_item.evidence_phrase}",
                u_item.explanation,
            )
            if _is_weak_reason(u_item.explanation)
            else u_item.explanation
        )
        covered_ids.add(u_item.id)
        normalized_questions.append(
            ClarificationQuestion(
                id="Q_TMP",
                question=synthesize_unclear_question_text(
                    u_item.ambiguity_tag, u_item.evidence_phrase, u_item.requirement
                ),
                related_item_id=u_item.id,
                related_item_ids=[u_item.id],
                priority=1,
                reason=u_reason,
                category=u_item.ambiguity_tag,
            )
        )

    for m_item in missing:
        if m_item.id in covered_ids:
            continue
        m_reason = (
            synthesize_impact_reason(
                "Missing Decision",
                f"{m_item.decision} {m_item.why_it_matters}",
                m_item.why_it_matters,
            )
            if _is_weak_reason(m_item.why_it_matters)
            else m_item.why_it_matters
        )
        covered_ids.add(m_item.id)
        normalized_questions.append(
            ClarificationQuestion(
                id="Q_TMP",
                question=synthesize_missing_question_text(
                    m_item.decision, m_item.why_it_matters
                ),
                related_item_id=m_item.id,
                related_item_ids=[m_item.id],
                priority=1,
                reason=m_reason,
                category="Missing Decision",
            )
        )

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
            # Gemini omitted any Pending Dependency item, regenerate once.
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
