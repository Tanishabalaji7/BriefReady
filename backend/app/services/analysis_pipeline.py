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
    detect_project_context,
)
from app.services.gemini_analyzer import GeminiAnalysisError, analyze_with_gemini
from app.services.verification_auditor import run_second_pass_verification
from app.utils.budget_detector import has_explicit_budget
from app.utils.span_matcher import match_evidence_span, normalize_with_index_map

logger = logging.getLogger(__name__)

MAX_MISSING_ITEMS = 5
MAX_QUESTIONS = 11
RULES_VERSION = "v2.2"

# Web/launch detection for automatic Hosting & Domain/DNS Missing Decisions
_WEB_LAUNCH_TRIGGER_RE = re.compile(
    r"\b(?:website|web\s+app|web\s+application|site|landing\s+page|online\s+store|"
    r"e-?commerce|portfolio|portal|webpage|homepage|launch(?:ing|ed)?|go(?:ing)?\s+live)\b",
    re.IGNORECASE,
)
_EXPLICIT_WEB_NOUN_RE = re.compile(
    r"\b(?:website|web\s+app|web\s+application|site|landing\s+page|online\s+store|"
    r"e-?commerce|portfolio|portal|webpage|homepage)\b",
    re.IGNORECASE,
)
_NON_NEW_SITE_OR_API_ONLY_RE = re.compile(
    r"\b(?:already\s+have\s+a\s+(?:website|site)|do\s+not\s+need\s+a\s+new\s+(?:website|site)|"
    r"don't\s+need\s+a\s+new\s+(?:website|site)|microservice|rest\s+endpoints?|python\s+script)\b",
    re.IGNORECASE,
)
_REBUILD_OVERRIDE_RE = re.compile(
    r"\b(?:rebuild|redesign|replace|revamp|new\s+website)\b",
    re.IGNORECASE,
)
_HOSTING_STATED_RE = re.compile(
    r"\b(?:hosting|vercel|netlify|aws|cloudflare|shopify|wordpress|squarespace|"
    r"heroku|render|digitalocean|hostinger|godaddy|bluehost)\b",
    re.IGNORECASE,
)
_DOMAIN_STATED_RE = re.compile(r"\b(?:domain|dns)\b", re.IGNORECASE)

# Evidence-span length/completeness guards: avoid <6-char phrases unless number/date/amount/code
_SHORT_ALLOWED_EVIDENCE_RE = re.compile(
    r"(?:\d|[₹$€£]|^(?:asap|ios|vue|sql|api|cms|seo|dns|aws|gcp|mvp|sla|b2b|b2c|react|clean|nice)$)",
    re.IGNORECASE,
)
_LEADING_CONNECTOR_RE = re.compile(r"^(?:and|or|to|with|for|at|by|in|on)\s+", re.IGNORECASE)
_BOOK_AND_PAY_CLAUSE_RE = re.compile(
    r"\b(book\s+(?:[A-Za-z]+\s+){0,3}online\s+and\s+pay(?:\s+online)?)\b",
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

# Valid compound noun phrases that must NEVER be fragmented on "and"
_PROTECTED_COMPOUND_RE = re.compile(
    r"\b(?:"
    r"pages?\s+(?:and|or)\s+sections?|"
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
    if re.search(r"\b(?:pages?|sections?|sitemap|navigation)\b", d_lower) and not re.search(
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
    """Rank Missing items by cap priority (lower = kept first under the 5-item cap).

    Priority for web-launch projects:
      budget (if missing) > pages > core interactive scope > hosting > domain/DNS > content ownership > maintenance.
    """
    d_lower = decision.lower()
    haystack = f"{decision} {why_it_matters}".lower()
    if any(k in d_lower for k in ("budget", "cost range", "pricing", "spend")):
        return 0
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
    if any(k in d_lower for k in ("host", "deploy", "server")):
        return 3
    if any(k in d_lower for k in ("domain", "dns")):
        return 4
    if any(
        k in haystack
        for k in ("content", "copy", "photo", "design", "brand", "logo", "visual", "colour", "color")
    ):
        return 5
    if any(k in d_lower for k in ("maintenance", "ongoing support", "updates after launch")):
        return 6
    return 7


def _normalize_missing_items(
    original_text: str,
    raw_missing: list[RawMissingItem],
    *,
    ensure_web_launch_missing: bool = False,
) -> tuple[list[MissingItem], dict[str, str], set[str]]:
    """Split combined Missing items, merge semantic duplicates, ensure budget/hosting/domain, and cap at 5.

    Returns (missing_items, missing_id_remap, dropped_missing_ids) so questions
    referencing filtered or capped raw Missing IDs never collide with renumbered survivors.
    """
    deduped: list[list] = []
    group_to_index: dict[str, int] = {}
    seen_text_keys: dict[str, int] = {}
    all_raw_missing_ids: set[str] = {item.id for item in raw_missing if item.id}
    budget_explicit = has_explicit_budget(original_text)
    project_ctx = detect_project_context(original_text)

    _BACKEND_IRRELEVANT_GROUPS = {"pages", "domain", "design_direction", "functionality", "seo"}
    _BACKEND_IRRELEVANT_TEXT_RE = re.compile(
        r"\b(?:frontend|front-?end|website\s+pages?|ui\s+design|visual\s+design|brand(?:ing)?|logo|"
        r"domain\s+name|dns|browser\s+support|responsive\s+layout)\b",
        re.IGNORECASE,
    )

    for raw_item in raw_missing:
        parts = _split_combined_decision(raw_item.decision)
        for idx, part_decision in enumerate(parts):
            orig_id = raw_item.id if idx == 0 else None
            canonical = _canonical_missing_group(part_decision, raw_item.why_it_matters)

            # Context guard: drop irrelevant frontend/pages/domain items on backend-only requests
            if project_ctx.is_backend_only:
                if (canonical and canonical[0] in _BACKEND_IRRELEVANT_GROUPS) or _BACKEND_IRRELEVANT_TEXT_RE.search(part_decision):
                    continue
            # Context guard: drop redundant hosting/domain Missing items when already stated or existing site
            if canonical and canonical[0] == "hosting" and (
                project_ctx.has_existing_infrastructure or project_ctx.is_existing_website
            ):
                continue
            if canonical and canonical[0] == "domain" and (
                project_ctx.has_existing_domain or project_ctx.is_existing_website
            ):
                continue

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
        group_to_index["budget"] = 0

    # Ensure Required website pages, Website hosting & Domain name and DNS appear as Missing Decisions
    # (one each) ONLY for NEW web/launch projects — never for existing websites or backend-only projects.
    should_inject_web_missing = (
        ensure_web_launch_missing
        and project_ctx.is_web_project
        and not project_ctx.is_existing_website
        and not project_ctx.is_backend_only
    )
    if should_inject_web_missing:
        if "pages" not in group_to_index and not re.search(
            r"\b(?:\d+-?page|pages?\s*:|home\s*,\s*about|home\s+page|about\s+page|contact\s+page|sitemap|landing\s+page)\b",
            original_text,
            re.IGNORECASE,
        ):
            group_to_index["pages"] = len(deduped)
            deduped.append(
                [
                    [],
                    "Required website pages",
                    "Each additional page adds design, layout, and QA work, directly changing both timeline and estimate.",
                    "pages",
                ]
            )
        if "hosting" not in group_to_index and not project_ctx.has_existing_infrastructure:
            group_to_index["hosting"] = len(deduped)
            deduped.append(
                [
                    [],
                    "Website hosting",
                    "Hosting choice changes build configuration, form-handling options, and ongoing monthly fees for the client.",
                    "hosting",
                ]
            )
        if "domain" not in group_to_index and not project_ctx.has_existing_domain:
            group_to_index["domain"] = len(deduped)
            deduped.append(
                [
                    [],
                    "Domain name and DNS",
                    "Missing domain ownership or DNS access on launch day will prevent pointing the live site to your URL on schedule.",
                    "domain",
                ]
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
        if any(k in combined for k in ("phone", "mobile", "device", "screen", "tablet", "responsive")):
            return "Which mobile devices, screen sizes, and browsers must the site be tested on before launch?"
        if any(k in combined for k in ("scalable", "scalability", "capacity", "high traffic", "concurrent")):
            return "What number of concurrent users or expected traffic should the application support?"
        if any(k in combined for k in ("reliable", "reliability", "uptime", "availability", "failover")):
            return "What uptime percentage, failover, or reliability target must the application meet?"
        if "robust" in combined:
            return "What load tolerance, recovery, or error-handling standards define a robust platform for you?"
        if any(k in combined for k in ("efficient", "fast", "performance", "speed", "load")):
            return "What response time or performance target should the system meet?"
        if any(k in combined for k in ("affordable", "cheap", "budget")):
            return "What is your target budget range for this project?"
        return f'What exact number, target, or deadline defines "{phrase}"?'
    if tag == "Hidden Scope Multiplier":
        if "admin" in combined:
            return "What should admins be able to change (timetable only, or also prices and photos), and how many admins will there be?"
        if any(k in combined for k in ("login", "account", "auth")):
            return "Who needs to log in (customers, staff, or admin), and what should they access?"
        if any(k in combined for k in ("booking", "book", "appointment", "reservation")):
            return "What booking rules are required (such as capacity, time slots, cancellations, or calendar sync)?"
        if any(k in combined for k in ("payment", "pay", "checkout")):
            return "Which payment provider and payment methods (such as UPI, cards, or bank transfer) should be integrated?"
        if any(k in combined for k in ("integration", "sync with", "seamless")):
            return "Which external systems need to be integrated, and what data should flow between them?"
        if any(k in combined for k in ("cms", "manage")):
            return "Who will manage site updates, and which records do they need to edit?"
        if "search" in combined:
            return "What items should users be able to search and filter by?"
        return f'Which exact features should be included in "{phrase}" for this first release?'
    if tag == "Pending Dependency":
        if any(k in combined for k in ("credential", "api key", "secret", "token", "access")):
            return "Which system credentials or access details are needed, and when will they be shared?"
        if any(k in combined for k in ("email", "address", "contact")):
            return "Which email address should contact-form messages go to?"
        if "domain" in combined:
            return "Which domain name should be used, and when will it be confirmed?"
        if any(k in combined for k in ("logo", "brand", "photo", "image", "content", "text", "copy", "asset", "kit", "list")):
            return f'In what format will the files mentioned in "{phrase}" be provided?'
        return f'What exact details will be provided for "{phrase}"?'
    # Subjective Adjective
    if any(k in combined for k in ("user-friendly", "user friendly", "simple to use", "easy to use")):
        return "Are there specific accessibility, navigation, or usability expectations?"
    if any(k in combined for k in ("intuitive design", "intuitive interface", "intuitive ui", "intuitive ux", "intuitive navigation")):
        return "Are there specific navigation flows, accessibility goals, or reference designs that show the intuitive experience you expect?"
    if _VISUAL_SUBJECTIVE_RE.search(combined):
        return f'Do you have brand guidelines or 2–3 reference examples matching the "{phrase}" style you want?'
    if "intuitive" in combined:
        return "Are there specific accessibility, navigation, or usability expectations?"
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
        return "Do you already have a hosting provider, or should we recommend one?"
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


def _question_semantic_topic(q_text: str) -> Optional[str]:
    """Identify high-confidence semantic question buckets for duplicate detection."""
    low = q_text.lower()
    if re.search(r"\b(?:budget\s+range|target\s+budget|how\s+much.*(?:spend|budget))\b", low) and "vs." not in low:
        return "budget"
    if re.search(r"\b(?:brand\s+guidelines|reference\s+websites|reference\s+examples|logo,\s*colours)\b", low):
        return "visual_style"
    if re.search(r"\b(?:hosting\s+provider|where\s+should\s+the\s+site\s+be\s+hosted)\b", low):
        return "hosting"
    if re.search(r"\b(?:own\s+a\s+domain|domain\s+name.*dns|manage\s+its\s+dns)\b", low):
        return "domain"
    if re.search(r"\b(?:response\s+time\s+or\s+performance|page-?load\s+speed|performance\s+target)\b", low):
        return "performance"
    if re.search(r"\b(?:concurrent\s+users|expected\s+traffic|scaling\s+target)\b", low):
        return "scalability"
    if re.search(r"\b(?:uptime\s+percentage|reliability\s+target|failover)\b", low):
        return "reliability"
    if re.search(r"\b(?:accessibility,\s*navigation|usability\s+expectations)\b", low):
        return "usability"
    return None


def _is_near_duplicate_question(q1: str, q2: str) -> bool:
    """Return True if two questions ask for essentially the same decision/answer."""
    s1 = _question_semantic_topic(q1)
    s2 = _question_semantic_topic(q2)
    if s1 is not None and s1 == s2:
        return True
    t1 = {w for w in _WORD_RE.findall(q1.lower()) if w not in _Q_STOP_WORDS}
    t2 = {w for w in _WORD_RE.findall(q2.lower()) if w not in _Q_STOP_WORDS}
    if not t1 or not t2:
        return False
    overlap = len(t1 & t2) / min(len(t1), len(t2))
    return overlap >= 0.65


def validate_question_quality(
    questions: list[ClarificationQuestion],
    open_ids: set[str],
) -> dict[str, object]:
    """Validate clarification questions for linkage, non-duplication, specificity, and actionability."""
    unlinked_ids: list[str] = []
    template_ids: list[str] = []
    duplicate_pairs: list[tuple[str, str]] = []
    weak_reason_ids: list[str] = []
    non_question_ids: list[str] = []

    for idx, q in enumerate(questions):
        links = set(q.related_item_ids)
        if q.related_item_id:
            links.add(q.related_item_id)
        if not (links & open_ids):
            unlinked_ids.append(q.id)
        if _TEMPLATE_QUESTION_RE.search(q.question):
            template_ids.append(q.id)
        if not q.question.strip().endswith("?"):
            non_question_ids.append(q.id)
        if _is_weak_reason(q.reason):
            weak_reason_ids.append(q.id)
        for prev in questions[:idx]:
            if q.category.lower() == "contradiction" and prev.category.lower() == "contradiction":
                if _is_near_duplicate_question(q.question, prev.question):
                    duplicate_pairs.append((prev.id, q.id))
            elif _is_near_duplicate_question(q.question, prev.question):
                duplicate_pairs.append((prev.id, q.id))

    return {
        "valid": not (unlinked_ids or template_ids or duplicate_pairs or weak_reason_ids or non_question_ids),
        "unlinked_ids": unlinked_ids,
        "template_ids": template_ids,
        "duplicate_pairs": duplicate_pairs,
        "weak_reason_ids": weak_reason_ids,
        "non_question_ids": non_question_ids,
    }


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
    3. Missing Metric, Hidden Scope Multiplier, Design/Core scope
    4. Pending Dependencies
    5. Pages, Hosting, Domain/DNS
    6. Content ownership, Maintenance, Other Missing Decisions
    7. Subjective Adjectives (subjective wording)
    8. Other
    """
    cat_lower = category.strip().lower()
    lower_rel = related_text.lower()

    if cat_lower == "contradiction":
        return (1, 0, original_index)

    if cat_lower in ("missing decision", "missing"):
        canonical = _canonical_missing_group(related_text, "")
        group_key = canonical[0] if canonical else None
        if group_key == "budget" or (
            group_key is None
            and any(k in lower_rel for k in ("budget", "cost range", "allocated budget"))
        ):
            return (2, 0, original_index)
        if group_key in ("design_direction",):
            return (3, 2, original_index)
        if group_key in ("functionality", "booking", "payments", "schedule", "login", "form_backend"):
            return (3, 3, original_index)
        if group_key == "pages":
            return (5, 0, original_index)
        if group_key == "hosting" or ("host" in lower_rel and "domain" not in lower_rel):
            return (5, 1, original_index)
        if group_key == "domain" or ("domain" in lower_rel or "dns" in lower_rel):
            return (5, 2, original_index)
        if group_key == "content_ownership":
            return (6, 0, original_index)
        if group_key == "maintenance":
            return (6, 1, original_index)
        return (6, 2, original_index)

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


_EXTERNAL_EVENT_DATE_RE = re.compile(
    r"\b(?:batch|class(?:es)?|course|term|semester|event|conference|festival|workshop|season|campaign)\s+"
    r"(?:starts?|begins?|opens?)\b",
    re.IGNORECASE,
)
_DELIVERY_VERB_RE = re.compile(
    r"\b(?:launch(?:ing|ed)?|go(?:ing)?\s+live|live\s+by|ready\s+(?:by|within|in)|"
    r"deliver(?:ed|y)?\s+(?:by|within|in)|deadline|target(?:ing)?\s+the)\b",
    re.IGNORECASE,
)
_UNREQUESTED_HOSTING_SERVICE_RE = re.compile(
    r"\b(?:purchas(?:e|ing)|buy(?:ing)?|configur(?:e|ing)|assist(?:ance)?|"
    r"set\s*up\s+for\s+you|manage\s+(?:the\s+)?hosting|provide\s+and\s+configure|"
    r"help\s+(?:you\s+)?(?:set|buy|purchase|configure))\b",
    re.IGNORECASE,
)


def _refine_evidence_span(original_text: str, start: int, end: int) -> tuple[int, int]:
    """Ensure verbatim evidence spans avoid <6-char non-numeric/date fragments and bare connectors.

    Always returns valid indices directly slicing `original_text`.
    """
    phrase = original_text[start:end]
    # Find enclosing clause bounds
    c_start = start
    while c_start > 0 and original_text[c_start - 1] not in ".!?\n,;":
        c_start -= 1
    c_end = end
    while c_end < len(original_text) and original_text[c_end] not in ".!?\n,;":
        c_end += 1
    clause = original_text[c_start:c_end]

    # 1. Combined booking + payment full-phrase rule ("book classes online and pay")
    if re.search(r"\b(?:pay|book)\b", phrase, re.IGNORECASE):
        m_bp = _BOOK_AND_PAY_CLAUSE_RE.search(clause)
        if m_bp:
            bp_start = c_start + m_bp.start(1)
            bp_end = c_start + m_bp.end(1)
            if start < bp_end and end > bp_start:
                return (bp_start, bp_end)

    # 2. Short (<6 chars, not number/date/amount/code) or bare leading connector ("and pay")
    needs_expand = bool(_LEADING_CONNECTOR_RE.match(phrase)) or (
        len(phrase.strip()) < 6 and not _SHORT_ALLOWED_EVIDENCE_RE.search(phrase.strip())
    )
    if not needs_expand:
        return (start, end)

    # Expand left within the same clause up to 3 words (stopping before auxiliary helper verbs)
    rel_start = start - c_start
    rel_end = end - c_start
    left_text = clause[:rel_start]
    left_words = list(re.finditer(r"[A-Za-z0-9'₹$€£-]+", left_text))
    stop_helpers = {"to", "should", "must", "will", "can", "could", "would", "be", "able", "that", "which"}
    new_rel_start = rel_start
    for w_match in reversed(left_words[-3:]):
        w_low = w_match.group(0).lower()
        if w_low in stop_helpers and (rel_end - new_rel_start) >= 6 and not _LEADING_CONNECTOR_RE.match(clause[new_rel_start:rel_end]):
            break
        candidate_start = w_match.start()
        candidate = clause[candidate_start:rel_end].strip()
        new_rel_start = candidate_start
        if len(candidate) >= 6 and not _LEADING_CONNECTOR_RE.match(candidate):
            break

    # If still short or starts with a bare connector, expand right within the clause
    new_rel_end = rel_end
    if len(clause[new_rel_start:new_rel_end].strip()) < 6 or _LEADING_CONNECTOR_RE.match(
        clause[new_rel_start:new_rel_end].strip()
    ):
        right_words = list(re.finditer(r"[A-Za-z0-9'₹$€£-]+", clause[rel_end:]))
        for w_match in right_words[:2]:
            new_rel_end = rel_end + w_match.end()
            if len(clause[new_rel_start:new_rel_end].strip()) >= 6:
                break

    refined_start = c_start + new_rel_start
    refined_end = c_start + new_rel_end
    refined = original_text[refined_start:refined_end].strip(" \t\r\n.,;:")
    if refined:
        adj = original_text.find(refined, refined_start)
        if adj != -1:
            return (adj, adj + len(refined))
    return (start, end)


def _pending_dependency_kind(item: UnclearItem) -> str:
    """Group Pending Dependencies of the same kind (e.g. logo + photos -> visual_assets)
    while keeping distinct dependencies (such as recipient email address) separate."""
    combo = f"{item.requirement} {item.evidence_phrase}".lower()
    if any(k in combo for k in ("email", "address", "recipient")) and not any(
        k in combo for k in ("logo", "brand", "photo", "image", "kit", "domain")
    ):
        return "contact_email"
    if any(k in combo for k in ("domain", "dns")):
        return "domain"
    if any(k in combo for k in ("logo", "brand", "photo", "image", "picture", "asset", "kit", "media", "video", "graphic")):
        return "visual_assets"
    if any(k in combo for k in ("content", "copy", "text", "list", "catalog", "catalogue", "menu", "testimonial", "document")):
        return "written_content"
    return f"other_{item.id}"


def _extract_pending_asset_labels(items: list[UnclearItem]) -> list[str]:
    """Extract clean noun labels (e.g. ['the logo', 'the photos']) from Pending Dependency items."""
    catalog = [
        (r"\blogo\b", "the logo"),
        (r"\bbrand\s+kit\b", "the brand kit"),
        (r"\bbrand(?:ing)?\s+(?:assets?|guidelines?)\b", "the brand assets"),
        (r"\bphotos?\b|\bimages?\b|\bpictures?\b", "the photos"),
        (r"\bvideos?\b", "the videos"),
        (r"\bproduct\s+list\b", "the product list"),
        (r"\bcatalog(?:ue)?\b", "the catalog"),
        (r"\btestimonials?\b", "the testimonials"),
        (r"\bcontent\b|\bcopy\b|\btext\b", "the content"),
    ]
    combined = " ".join(f"{u.evidence_phrase} {u.requirement}" for u in items)
    labels: list[str] = []
    for pattern, label in catalog:
        if re.search(pattern, combined, re.IGNORECASE) and label not in labels:
            labels.append(label)
    return labels


def _build_merged_pending_question(items: list[UnclearItem]) -> str:
    """Build one concise question covering all same-kind Pending Dependency items."""
    kind = _pending_dependency_kind(items[0])
    if kind == "contact_email":
        return "Which email address should contact-form messages go to?"
    if kind == "domain":
        return "Which domain name should be used, and when will it be confirmed?"
    labels = _extract_pending_asset_labels(items)
    combined_ev = " ".join(u.evidence_phrase for u in items)
    has_exact_date = bool(
        re.search(
            r"\b(?:\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*|"
            r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2})\b",
            combined_ev,
            re.IGNORECASE,
        )
    )
    if labels:
        if len(labels) == 1:
            joined = labels[0]
        elif len(labels) == 2:
            joined = f"{labels[0]} and {labels[1]}"
        else:
            joined = ", ".join(labels[:-1]) + f" and {labels[-1]}"
        if has_exact_date:
            return f"In what format will you send {joined}?"
        return f"In what format and by when will you send {joined}?"
    return synthesize_unclear_question_text(
        "Pending Dependency", items[0].evidence_phrase, items[0].requirement
    )


def verify_and_normalize_analysis(
    original_text: str,
    raw_output: RawAnalysisOutput,
    *,
    analysis_mode: str,
    fallback_reason: Optional[str] = None,
    enforce_pending_dependencies: bool = True,
    ensure_web_launch_missing: bool = False,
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

    detected_promise_spans = [
        (p[0], p[1]) for p in detect_pending_dependency_promises(original_text)
    ]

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

        start, end = _refine_evidence_span(original_text, span[0], span[1])
        # Promise rule: a promised future input ("the address X will share", "we'll send the logo")
        # must NEVER appear as a Confirmed requirement (it belongs in Unclear -> Pending Dependency).
        if any(p_start <= start and end <= p_end for p_start, p_end in detected_promise_spans):
            if raw_item.id:
                dropped_raw_ids.add(raw_item.id)
            continue

        # Also trim any swallowed trailing promise clause (e.g. "The contact form should email us
        # at the address Priya will share" -> "The contact form should email us") so promised
        # details never leak into Confirmed evidence.
        for p_start, p_end in detected_promise_spans:
            if start < p_start < end:
                trimmed = original_text[start:p_start].rstrip(" \t\r\n.,;:-")
                trimmed = re.sub(r"\s+(?:at|to|with|for|on|by|using|via)$", "", trimmed, flags=re.IGNORECASE).rstrip(" \t\r\n.,;:-")
                if len(trimmed) >= 6:
                    end = start + len(trimmed)
                else:
                    start = end
                    break
        if start >= end:
            if raw_item.id:
                dropped_raw_ids.add(raw_item.id)
            continue

        # Merge duplicate Confirmed items that refine to the exact same span (e.g. "book classes online" + "pay")
        dup_idx = next(
            (idx for idx, existing in enumerate(confirmed) if existing.start == start and existing.end == end),
            None,
        )
        if dup_idx is not None:
            existing = confirmed[dup_idx]
            if raw_item.id:
                id_remap[raw_item.id] = existing.id
            if (
                "pay" in raw_item.requirement.lower()
                and "pay" not in existing.requirement.lower()
                and "book" in existing.requirement.lower()
            ):
                confirmed[dup_idx] = existing.model_copy(
                    update={"requirement": f"{existing.requirement.rstrip('.')} and pay"}
                )
            continue

        used_spans.append((start, end))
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

        start, end = _refine_evidence_span(original_text, span[0], span[1])

        # Event-date guard: a business/external event date (e.g. "the batch starts on 15 January")
        # without a website delivery verb is NOT a conflicting launch deadline.
        ev_text = original_text[start:end]
        if (
            raw_item.ambiguity_tag == "Contradiction"
            and _EXTERNAL_EVENT_DATE_RE.search(ev_text)
            and not _DELIVERY_VERB_RE.search(ev_text)
        ):
            if raw_item.id:
                dropped_raw_ids.add(raw_item.id)
            continue

        unclear_spans_used.append((start, end))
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

    # Contradiction Exclusion Rule: a value that appears in a Contradiction
    # (budget, date/deadline, technology, or quantity) MUST NEVER be included in Confirmed.
    contra_items = [u for u in unclear if u.ambiguity_tag == "Contradiction"]
    if contra_items and confirmed:
        contra_spans = [(u.start, u.end) for u in contra_items]
        contra_topics = {
            topic for topic in (_contradiction_topic(u) for u in contra_items) if topic is not None
        }
        non_budget_price_cue = re.compile(
            r"\b(?:per\s+(?:class|session|month|user|ticket|item)|gift\s+card|cashback|shipping|discount|coupon)\b",
            re.IGNORECASE,
        )

        def _conflicts_with_contradiction(c: ConfirmedItem) -> bool:
            # Direct overlap with any Contradiction span
            if any(c.start < u_end and c.end > u_start for u_start, u_end in contra_spans):
                return True
            combo = f"{c.requirement} {c.evidence_phrase}".lower()
            if "budget" in contra_topics:
                if (
                    re.search(
                        r"(?:₹|\$|€|£|\b(?:budget|rs\.?|inr|usd|eur|gbp|lakh|lakhs|lac|crore|crores)\b)",
                        combo,
                    )
                    and not non_budget_price_cue.search(combo)
                ):
                    return True
            if "timeline" in contra_topics:
                if re.search(
                    r"\b(?:launch(?:\s+date)?|deadline|ready\s+(?:by|within)|go\s+live|"
                    r"deliver(?:y|ed)?\s+(?:by|within|in)|timeline|the\s+\d{1,2}(?:st|nd|rd|th)|"
                    r"\d+\s+(?:days?|weeks?|months?))\b",
                    combo,
                ) and not re.search(r"\b(?:build\s+a\s+(?:new\s+)?website|contact\s+form)\b", combo):
                    return True
            if "page_count" in contra_topics and re.search(r"\b\d{1,3}\s*-?\s*pages?\b", combo):
                return True
            if "technology" in contra_topics:
                contra_tech_tokens = set(
                    re.findall(
                        r"\b(?:react|wordpress|vue|angular|next\.?js|shopify|webflow|django|flask|node|ios|android|flutter)\b",
                        " ".join(f"{u.evidence_phrase} {u.requirement}" for u in contra_items).lower(),
                    )
                )
                if any(re.search(rf"\b{re.escape(tok)}\b", combo) for tok in contra_tech_tokens):
                    return True
            return False

        kept_confirmed: list[ConfirmedItem] = []
        old_to_new_c: dict[str, str] = {}
        removed_c_ids: set[str] = set()
        for c in confirmed:
            if _conflicts_with_contradiction(c):
                removed_c_ids.add(c.id)
                continue
            new_cid = f"C{len(kept_confirmed) + 1}"
            old_to_new_c[c.id] = new_cid
            kept_confirmed.append(c.model_copy(update={"id": new_cid}))

        if removed_c_ids:
            # Update id_remap & dropped_raw_ids for any removed Confirmed items
            for raw_k, mapped_v in list(id_remap.items()):
                if mapped_v in removed_c_ids:
                    del id_remap[raw_k]
                    dropped_raw_ids.add(raw_k)
                elif mapped_v in old_to_new_c:
                    id_remap[raw_k] = old_to_new_c[mapped_v]
            confirmed = kept_confirmed

    # Preserve explicit requirements in Confirmed even when they also produce a Hidden Scope Multiplier
    # (e.g. "book classes online and pay", "simple admin login") using the full verbatim phrase as evidence.
    if ensure_web_launch_missing:
        contra_or_pending_spans = [
            (u.start, u.end)
            for u in unclear
            if u.ambiguity_tag in ("Contradiction", "Pending Dependency")
        ]
        for u in unclear:
            if u.ambiguity_tag != "Hidden Scope Multiplier":
                continue
            if any(c.start < u.end and c.end > u.start for c in confirmed):
                continue
            if any(u.start < e and u.end > s for s, e in contra_or_pending_spans):
                continue
            # Inspect enclosing clause for negation or tentative wording
            c_left = u.start
            while c_left > 0 and original_text[c_left - 1] not in ".!?\n;":
                c_left -= 1
            clause_prefix = original_text[c_left : u.start].lower()
            if re.search(
                r"\b(?:do\s+not|don't|dont|no|without|skip|maybe|might|optional|if\s+possible|nice\s+to\s+have|later\s+phase)\b",
                clause_prefix,
            ):
                continue
            ev = original_text[u.start : u.end]
            ev_low = ev.lower()
            # Never auto-promote vague quality/unspecified integration phrases (e.g. "seamless integration") into Confirmed
            if re.search(r"\bseamless\s+integrations?\b", ev_low):
                continue
            if "book" in ev_low and "pay" in ev_low:
                c_req = f"Students should be able to {ev}" if "students" in clause_prefix else _smart_capitalize(ev)
            else:
                c_req = _smart_capitalize(ev)
            confirmed.append(
                ConfirmedItem(
                    id=f"C{len(confirmed) + 1}",
                    requirement=c_req,
                    evidence_phrase=ev,
                    start=u.start,
                    end=u.end,
                    approved=False,
                )
            )

    visual_subjective_ids = [u.id for u in unclear if _is_visual_subjective(u)]

    for raw_m in raw_output.missing:
        if raw_m.id:
            seen_raw_ids.add(raw_m.id)

    # Normalize Missing items: protect compound phrases, deduplicate, ensure budget/hosting/domain, max 5
    missing, missing_id_remap, dropped_missing_ids = _normalize_missing_items(
        original_text,
        raw_output.missing,
        ensure_web_launch_missing=ensure_web_launch_missing,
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
    # contradictions, same-kind pending dependencies, or grouped visual/aesthetic items
    # without spawning duplicates.
    contradiction_groups: dict[str, list[str]] = {}
    pending_kind_groups: dict[str, list[str]] = {}
    for u in unclear:
        if u.ambiguity_tag == "Contradiction":
            topic = _contradiction_topic(u)
            if topic is not None:
                contradiction_groups.setdefault(topic, []).append(u.id)
        elif u.ambiguity_tag == "Pending Dependency":
            p_kind = _pending_dependency_kind(u)
            pending_kind_groups.setdefault(p_kind, []).append(u.id)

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
                elif u.ambiguity_tag == "Pending Dependency":
                    p_kind = _pending_dependency_kind(u)
                    if len(pending_kind_groups.get(p_kind, [])) > 1:
                        for peer_id in pending_kind_groups[p_kind]:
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

        # If Gemini emitted an unlinked question (empty related_item_id/ids), match it to its
        # corresponding Missing item by canonical topic; if still unlinked, drop it so we never
        # spawn unlinked duplicates alongside synthesized linked questions.
        if not mapped_links:
            q_canon = _canonical_missing_group(raw_q.question, raw_q.reason)
            if q_canon is not None:
                for m_cand in missing:
                    m_canon = _canonical_missing_group(m_cand.decision, m_cand.why_it_matters)
                    if m_canon and m_canon[0] == q_canon[0] and m_cand.id not in covered_ids:
                        mapped_links = [m_cand.id]
                        break
            if not mapped_links:
                continue

        # Skip if every item this question covers is already resolved by an earlier consolidated question
        if mapped_links and all(lid in covered_ids for lid in mapped_links):
            continue

        # Never allow a single Missing Decision question to swallow unrelated Missing items
        # (e.g. a Domain question claiming to cover Content ownership and Maintenance).
        missing_links = [lid for lid in mapped_links if lid in missing_by_id]
        if len(missing_links) > 1:
            mapped_links = [
                lid for lid in mapped_links if lid not in missing_by_id or lid == missing_links[0]
            ]

        # Never bundle DIFFERENT Pending Dependency kinds (e.g. contact email + visual assets)
        # into one question; same-kind promises (e.g. logo + photos) DO merge cleanly.
        pending_links = [
            lid
            for lid in mapped_links
            if lid in unclear_by_id and unclear_by_id[lid].ambiguity_tag == "Pending Dependency"
        ]
        if len(pending_links) > 1:
            distinct_pending_kinds = {
                _pending_dependency_kind(unclear_by_id[lid]) for lid in pending_links
            }
            if len(distinct_pending_kinds) > 1:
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
            elif u_item.ambiguity_tag == "Pending Dependency":
                p_kind_single = _pending_dependency_kind(u_item)
                if p_kind_single == "contact_email":
                    q_text = "Which email address should contact-form messages go to?"
                else:
                    # If a single-asset raw question was expanded to cover sibling same-kind assets
                    # (e.g. logo + photos), ensure the merged question names ALL assets in the group.
                    group_items = [
                        unclear_by_id[lid]
                        for lid in expanded_links
                        if lid in unclear_by_id and unclear_by_id[lid].ambiguity_tag == "Pending Dependency"
                    ]
                    if len(group_items) > 1:
                        expected_labels = _extract_pending_asset_labels(group_items)
                        q_low = q_text.lower()
                        if any(lbl.removeprefix("the ") not in q_low for lbl in expected_labels):
                            q_text = _build_merged_pending_question(group_items)
            elif u_item.ambiguity_tag == "Hidden Scope Multiplier" and "admin" in topic_for_reason.lower():
                q_text = "What should admins be able to change (timetable only, or also prices and photos), and how many admins will there be?"
        elif primary_id and primary_id in missing_by_id:
            m_item = missing_by_id[primary_id]
            category = "Missing Decision"
            topic_for_reason = f"{m_item.decision} {m_item.why_it_matters}"
            fallback_expl = m_item.why_it_matters
            m_canon = _canonical_missing_group(m_item.decision, m_item.why_it_matters)
            if _TEMPLATE_QUESTION_RE.search(q_text):
                q_text = synthesize_missing_question_text(
                    m_item.decision, m_item.why_it_matters
                )
            elif m_canon and m_canon[0] == "hosting" and _UNREQUESTED_HOSTING_SERVICE_RE.search(q_text):
                q_text = "Do you already have a hosting provider, or should we recommend one?"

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

        if u_item.ambiguity_tag == "Pending Dependency":
            p_kind = _pending_dependency_kind(u_item)
            peer_ids = pending_kind_groups.get(p_kind, [u_item.id])
            group_ids = [uid for uid in peer_ids if uid not in covered_ids]
            if not group_ids:
                continue
            group_items = [unclear_by_id[uid] for uid in group_ids]
            q_text = (
                _build_merged_pending_question(group_items)
                if len(group_items) > 1 or p_kind in ("visual_assets", "written_content")
                else synthesize_unclear_question_text(
                    u_item.ambiguity_tag, u_item.evidence_phrase, u_item.requirement
                )
            )
            u_reason = (
                synthesize_impact_reason(
                    u_item.ambiguity_tag,
                    " ".join(f"{it.requirement} {it.evidence_phrase}" for it in group_items),
                    u_item.explanation,
                )
                if _is_weak_reason(u_item.explanation)
                else u_item.explanation
            )
            covered_ids.update(group_ids)
            normalized_questions.append(
                ClarificationQuestion(
                    id="Q_TMP",
                    question=q_text,
                    related_item_id=group_ids[0],
                    related_item_ids=group_ids,
                    priority=1,
                    reason=u_reason,
                    category="Pending Dependency",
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

    # Final duplicate-question consolidation pass (covers both raw and synthesized questions)
    deduped_questions: list[ClarificationQuestion] = []
    for q in normalized_questions:
        merged = False
        for idx_ex, ex in enumerate(deduped_questions):
            # Never merge distinct contradiction questions or distinct pending dependency kinds
            if q.category.lower() == "contradiction" or ex.category.lower() == "contradiction":
                if q.category.lower() != ex.category.lower():
                    continue
                if q.related_item_id and ex.related_item_id and q.related_item_id in unclear_by_id and ex.related_item_id in unclear_by_id:
                    t_q = _contradiction_topic(unclear_by_id[q.related_item_id])
                    t_ex = _contradiction_topic(unclear_by_id[ex.related_item_id])
                    if t_q != t_ex:
                        continue
            if _is_near_duplicate_question(q.question, ex.question):
                merged_ids = list(dict.fromkeys(ex.related_item_ids + q.related_item_ids))
                deduped_questions[idx_ex] = ex.model_copy(
                    update={"related_item_ids": merged_ids}
                )
                merged = True
                break
        if not merged:
            deduped_questions.append(q)

    # Sort strictly by urgency order and assign dense gap-free priorities P1, P2, P3...
    indexed_questions = list(enumerate(deduped_questions))

    def _sort_key(pair: tuple[int, ClarificationQuestion]) -> tuple[int, int, int]:
        orig_idx, q = pair
        related_text = q.question
        if q.related_item_id and q.related_item_id in missing_by_id:
            m = missing_by_id[q.related_item_id]
            related_text = m.decision
        elif q.related_item_id and q.related_item_id in unclear_by_id:
            u = unclear_by_id[q.related_item_id]
            related_text = f"{u.requirement} {u.evidence_phrase}"
        return question_urgency_sort_key(q.category, related_text, orig_idx)

    indexed_questions.sort(key=_sort_key)

    sorted_questions = [
        q.model_copy(update={"id": f"Q{idx}", "priority": idx})
        for idx, (_, q) in enumerate(indexed_questions, start=1)
    ]

    # Enforce maximum 9 questions gracefully:
    # Step A: drop lowest-cap-priority Missing Decision items (rank > 4: content ownership, maintenance, other)
    #         BEFORE ever touching pages (1), hosting (3), or domain/DNS (4).
    # Step B: if still > 9, consolidate split Missing Metric questions (naming all topics, e.g. speed + phones)
    #         and same-evidence Hidden Scope Multiplier questions (e.g. booking + payment on "book classes online and pay")
    #         so high-priority web-launch Missing decisions (pages, hosting, domain/DNS) survive cleanly.
    # Step C: if still > 9, trim remaining Missing items from highest cap rank down (never Budget or Contradictions).
    if len(sorted_questions) > MAX_QUESTIONS:
        dropped_m_ids: set[str] = set()
        kept_qs = list(sorted_questions)

        def _missing_cap_rank_for_q(q: ClarificationQuestion) -> Optional[int]:
            if (
                q.category != "Missing Decision"
                or q.related_item_id not in missing_by_id
                or not all(rid in missing_by_id for rid in (q.related_item_ids or [q.related_item_id]))
            ):
                return None
            m = missing_by_id[q.related_item_id]
            return _missing_relevance_rank(m.decision, m.why_it_matters)

        # Step A: trim low-cap Missing items (rank > 4, highest rank first)
        while len(kept_qs) > MAX_QUESTIONS:
            candidates = [
                (rank, idx)
                for idx, q in enumerate(kept_qs)
                for rank in [_missing_cap_rank_for_q(q)]
                if rank is not None and rank > 4
            ]
            if not candidates:
                break
            candidates.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
            _, drop_idx = candidates[0]
            q_drop = kept_qs.pop(drop_idx)
            dropped_m_ids.update(q_drop.related_item_ids or [q_drop.related_item_id])

        # Step B1: consolidate multiple separate Missing Metric questions into one question naming all topics
        if len(kept_qs) > MAX_QUESTIONS:
            metric_indices = [
                idx for idx, q in enumerate(kept_qs) if q.category == "Missing Metric"
            ]
            if len(metric_indices) >= 2:
                first_idx = metric_indices[0]
                metric_qs = [kept_qs[i] for i in metric_indices]
                all_metric_ids: list[str] = []
                for mq in metric_qs:
                    for rid in (mq.related_item_ids or ([mq.related_item_id] if mq.related_item_id else [])):
                        if rid and rid not in all_metric_ids:
                            all_metric_ids.append(rid)
                combined_m_text = " ".join(
                    f"{unclear_by_id[rid].evidence_phrase} {unclear_by_id[rid].requirement}"
                    for rid in all_metric_ids
                    if rid in unclear_by_id
                ).lower()
                parts_needed: list[str] = []
                if any(k in combined_m_text for k in ("fast", "speed", "performance", "load")):
                    parts_needed.append("target page load time")
                if any(k in combined_m_text for k in ("phone", "mobile", "device", "screen")):
                    parts_needed.append("target mobile devices and screen sizes")
                if any(k in combined_m_text for k in ("asap", "soon", "rush", "urgent", "deadline")):
                    parts_needed.append("exact target launch date")
                if len(parts_needed) >= 2:
                    joined_topics = " and ".join(parts_needed)
                    merged_q_text = f"What specific {joined_topics} must the site meet before launch?"
                else:
                    phrases_list = [
                        f'"{unclear_by_id[rid].evidence_phrase}"'
                        for rid in all_metric_ids
                        if rid in unclear_by_id
                    ]
                    merged_q_text = f"What measurable targets define {' and '.join(phrases_list)}?"
                merged_reason = (
                    "Without concrete performance and device targets, optimization and QA sign-off cannot be scoped or verified."
                )
                kept_qs[first_idx] = kept_qs[first_idx].model_copy(
                    update={
                        "question": merged_q_text,
                        "related_item_id": all_metric_ids[0] if all_metric_ids else kept_qs[first_idx].related_item_id,
                        "related_item_ids": all_metric_ids,
                        "reason": merged_reason,
                    }
                )
                for drop_i in reversed(metric_indices[1:]):
                    kept_qs.pop(drop_i)

        # Step B2: consolidate Hidden Scope Multiplier questions sharing the same verbatim evidence phrase
        if len(kept_qs) > MAX_QUESTIONS:
            span_to_hs_indices: dict[tuple[int, int], list[int]] = {}
            for idx, q in enumerate(kept_qs):
                if q.category != "Hidden Scope Multiplier" or not q.related_item_id:
                    continue
                u = unclear_by_id.get(q.related_item_id)
                if u is not None:
                    span_to_hs_indices.setdefault((u.start, u.end), []).append(idx)
            indices_to_pop: list[int] = []
            for _span, hs_indices in span_to_hs_indices.items():
                if len(hs_indices) < 2 or len(kept_qs) - len(indices_to_pop) <= MAX_QUESTIONS:
                    continue
                first_idx = hs_indices[0]
                all_hs_ids: list[str] = []
                for h_i in hs_indices:
                    hq = kept_qs[h_i]
                    for rid in (hq.related_item_ids or ([hq.related_item_id] if hq.related_item_id else [])):
                        if rid and rid not in all_hs_ids:
                            all_hs_ids.append(rid)
                combo_hs = " ".join(
                    f"{unclear_by_id[rid].requirement} {unclear_by_id[rid].evidence_phrase}"
                    for rid in all_hs_ids
                    if rid in unclear_by_id
                ).lower()
                if "book" in combo_hs and "pay" in combo_hs:
                    merged_hs_q = (
                        "What booking rules (capacity, cancellations) and payment provider/methods "
                        "(such as UPI or cards) are required?"
                    )
                    merged_hs_reason = (
                        "Undefined booking workflows and payment gateway requirements directly change backend architecture, "
                        "compliance work, and total cost."
                    )
                else:
                    merged_hs_q = kept_qs[first_idx].question
                    merged_hs_reason = kept_qs[first_idx].reason
                kept_qs[first_idx] = kept_qs[first_idx].model_copy(
                    update={
                        "question": merged_hs_q,
                        "related_item_id": all_hs_ids[0] if all_hs_ids else kept_qs[first_idx].related_item_id,
                        "related_item_ids": all_hs_ids,
                        "reason": merged_hs_reason,
                    }
                )
                indices_to_pop.extend(hs_indices[1:])
            for drop_i in sorted(set(indices_to_pop), reverse=True):
                kept_qs.pop(drop_i)

        # Step C: never trim hosting or domain/DNS before subjective-wording or pending-dependency questions.
        while len(kept_qs) > MAX_QUESTIONS:
            subj_idx = next(
                (i for i in range(len(kept_qs) - 1, -1, -1) if kept_qs[i].category == "Subjective Adjective"),
                None,
            )
            if subj_idx is not None:
                kept_qs.pop(subj_idx)
                continue
            pend_idx = next(
                (i for i in range(len(kept_qs) - 1, -1, -1) if kept_qs[i].category == "Pending Dependency"),
                None,
            )
            if pend_idx is not None:
                kept_qs.pop(pend_idx)
                continue
            candidates = [
                (rank, idx)
                for idx, q in enumerate(kept_qs)
                for rank in [_missing_cap_rank_for_q(q)]
                if rank is not None and rank > 0
            ]
            if not candidates:
                break
            candidates.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
            _, drop_idx = candidates[0]
            q_drop = kept_qs.pop(drop_idx)
            dropped_m_ids.update(q_drop.related_item_ids or [q_drop.related_item_id])

        surviving_missing: list[MissingItem] = []
        m_renumber: dict[str, str] = {}
        for m in missing:
            if m.id in dropped_m_ids:
                continue
            new_mid = f"M{len(surviving_missing) + 1}"
            m_renumber[m.id] = new_mid
            surviving_missing.append(m.model_copy(update={"id": new_mid}))
        missing = surviving_missing

        remapped_qs: list[ClarificationQuestion] = []
        for idx, q in enumerate(kept_qs, start=1):
            new_links = [
                m_renumber.get(rid, rid)
                for rid in q.related_item_ids
                if rid not in dropped_m_ids
            ]
            new_primary = (
                m_renumber.get(q.related_item_id, q.related_item_id)
                if q.related_item_id and q.related_item_id not in dropped_m_ids
                else (new_links[0] if new_links else None)
            )
            remapped_qs.append(
                q.model_copy(
                    update={
                        "id": f"Q{idx}",
                        "priority": idx,
                        "related_item_id": new_primary,
                        "related_item_ids": new_links,
                    }
                )
            )
        sorted_questions = remapped_qs

    # Merge Hidden Scope Multiplier items that share BOTH the exact same evidence span
    # and the exact same linked question into ONE item whose explanation names both topics.
    q_by_unclear_id: dict[str, set[str]] = {}
    for q in sorted_questions:
        for rid in (q.related_item_ids or ([q.related_item_id] if q.related_item_id else [])):
            if rid:
                q_by_unclear_id.setdefault(rid, set()).add(q.id)

    hs_merge_buckets: dict[tuple[int, int, tuple[str, ...]], list[UnclearItem]] = {}
    for u in unclear:
        if u.ambiguity_tag == "Hidden Scope Multiplier":
            q_sig = tuple(sorted(q_by_unclear_id.get(u.id, set())))
            if q_sig:
                hs_merge_buckets.setdefault((u.start, u.end, q_sig), []).append(u)

    merge_into: dict[str, str] = {}
    merged_updates: dict[str, UnclearItem] = {}
    for _key, bucket in hs_merge_buckets.items():
        if len(bucket) < 2:
            continue
        keeper = bucket[0]
        all_reqs = [it.requirement for it in bucket]
        all_expls = [it.explanation for it in bucket]
        combined_low = " ".join(all_reqs + all_expls + [keeper.evidence_phrase]).lower()
        if "book" in combined_low and "pay" in combined_low:
            merged_req = "Online class booking and payment capability"
            merged_expl = (
                "Online booking requires unspecified booking rules (schedules, capacity, cancellations), "
                "and payments require choosing a payment provider, supported methods, and refund rules."
            )
        else:
            merged_req = " and ".join(dict.fromkeys(r.rstrip(".") for r in all_reqs))
            merged_expl = " ".join(dict.fromkeys(e.strip() for e in all_expls if e.strip()))
        merged_updates[keeper.id] = keeper.model_copy(
            update={"requirement": merged_req, "explanation": merged_expl}
        )
        for dup in bucket[1:]:
            merge_into[dup.id] = keeper.id

    if merge_into:
        new_unclear: list[UnclearItem] = []
        u_renumber: dict[str, str] = {}
        for u in unclear:
            if u.id in merge_into:
                continue
            item = merged_updates.get(u.id, u)
            new_uid = f"U{len(new_unclear) + 1}"
            u_renumber[u.id] = new_uid
            new_unclear.append(item.model_copy(update={"id": new_uid}))
        for dup_id, keeper_id in merge_into.items():
            u_renumber[dup_id] = u_renumber[keeper_id]
        unclear = new_unclear

        updated_qs: list[ClarificationQuestion] = []
        for q in sorted_questions:
            remapped_links: list[str] = []
            for rid in (q.related_item_ids or ([q.related_item_id] if q.related_item_id else [])):
                mapped = u_renumber.get(rid, rid)
                if mapped not in remapped_links:
                    remapped_links.append(mapped)
            new_primary = (
                u_renumber.get(q.related_item_id, q.related_item_id)
                if q.related_item_id
                else None
            )
            if new_primary is None and remapped_links:
                new_primary = remapped_links[0]
            updated_qs.append(
                q.model_copy(
                    update={"related_item_id": new_primary, "related_item_ids": remapped_links}
                )
            )
        sorted_questions = updated_qs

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


def run_analysis_pipeline(
    text: str,
    settings: Settings,
    *,
    include_verification: bool = True,
) -> AnalyzeResponse:
    """Analyze raw client text using Gemini when available, falling back deterministically.

    When include_verification is True (the default for all production/API routes), runs the
    second-pass verification auditor immediately after first-pass normalization without ever
    silently altering first-pass items or moving items into Confirmed.
    """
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
            err_low = str(exc).lower()
            if "429" in err_low or "rate" in err_low or "quota" in err_low:
                fallback_reason = (
                    "The AI service is temporarily busy (rate limit reached). "
                    "BriefReady switched to its built-in rule-based analyzer so you can continue smoothly."
                )
            elif "malformed json" in err_low:
                fallback_reason = (
                    "The AI service returned an unreadable response (malformed JSON). "
                    "BriefReady switched to its built-in rule-based analyzer so you can continue smoothly."
                )
            else:
                fallback_reason = (
                    "The AI service is temporarily unavailable. "
                    "BriefReady switched to its built-in rule-based analyzer so you can continue smoothly."
                )

    first_pass = verify_and_normalize_analysis(
        text,
        raw_output,
        analysis_mode=analysis_mode,
        fallback_reason=fallback_reason,
        enforce_pending_dependencies=True,
        ensure_web_launch_missing=True,
    )

    if not include_verification:
        return first_pass

    verification = run_second_pass_verification(text, first_pass, settings)
    return first_pass.model_copy(update={"verification": verification})
