"""Deterministic rule-based fallback analyzer for BriefReady.

Activates automatically whenever Gemini is unavailable, unconfigured, times out,
or returns malformed output. Produces the exact same RawAnalysisOutput schema so
it flows through the identical normalized evidence span matcher and validation
pipeline as Gemini responses.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.analysis import (
    RawAnalysisOutput,
    RawConfirmedItem,
    RawMissingItem,
    RawQuestionItem,
    RawUnclearItem,
)

# --- Rule catalogs ---

HIDDEN_SCOPE_PATTERNS: list[tuple[re.Pattern[str], str, str, str]] = [
    (
        re.compile(r"\b(?:simple|basic|quick|easy)?\s*login\s+system\b|\b(?:simple|basic)\s+login\b|\blogin\b", re.IGNORECASE),
        "User authentication / login capability",
        "A login request often implies registration, password reset, session security, user roles, and account management.",
        "What exact authentication features are needed (e.g., sign-up, password reset, social login, user roles, or admin access)?",
    ),
    (
        re.compile(r"\b(?:simple|basic)?\s*(?:user\s+accounts?|account\s+management)\b", re.IGNORECASE),
        "User account management",
        "User accounts introduce registration flows, profile editing, privacy rules, and account recovery.",
        "What actions should users be able to perform inside their accounts?",
    ),
    (
        re.compile(r"\b(?:simple|basic)?\s*(?:payment|payments|checkout|stripe|paypal)\b", re.IGNORECASE),
        "Payment / checkout integration",
        "Online payments require gateway setup, taxes/shipping rules, receipts, refund workflows, and security compliance.",
        "Which payment provider, currencies, and checkout features (such as taxes, discounts, or invoices) are required?",
    ),
    (
        re.compile(r"\b(?:simple|basic)?\s*(?:admin\s+panel|admin\s+dashboard|cms|content\s+management)\b", re.IGNORECASE),
        "Admin panel / content management capability",
        "An admin interface can range from basic text edits to full role-based CRUD, permissions, and audit logs.",
        "What content or records should administrators be able to create, edit, or delete?",
    ),
    (
        re.compile(r"\b(?:booking\s+system|online\s+booking|appointment\s+scheduling|reservations?)\b", re.IGNORECASE),
        "Booking / scheduling system",
        "Booking involves calendar availability, time zones, confirmations, cancellations, and potential deposits.",
        "What booking rules are required (calendar sync, time slots, reminders, cancellations, or deposits)?",
    ),
    (
        re.compile(r"\b(?:live\s+chat|chat\s+feature|messaging\s+system)\b", re.IGNORECASE),
        "Chat / messaging functionality",
        "Messaging may require real-time sockets, notifications, message history, moderation, or third-party widget embedding.",
        "Do you need a third-party chat widget or a custom real-time messaging system?",
    ),
    (
        re.compile(r"\b(?:multi-?language|multilingual|translations?)\b", re.IGNORECASE),
        "Multi-language support",
        "Supporting multiple languages impacts content workflows, URL routing, SEO, and potentially RTL layouts.",
        "Which languages must be supported at launch, and who will supply the translations?",
    ),
    (
        re.compile(r"\b(?:notifications?|email\s+alerts?|push\s+notifications?)\b", re.IGNORECASE),
        "Automated notifications",
        "Notifications require trigger rules, delivery channels (email/SMS/push), templates, and opt-out settings.",
        "Which events should trigger notifications and through which channels (email, SMS, in-app)?",
    ),
    (
        re.compile(r"\b(?:mobile\s+app|ios\s+and\s+android)\b", re.IGNORECASE),
        "Mobile application development",
        "A mobile app introduces platform choices (native vs cross-platform), app store review, and separate release cycles.",
        "Do you need a responsive web app or native iOS/Android store applications?",
    ),
    (
        re.compile(r"\b(?:analytics|reporting\s+dashboard|reports?)\b", re.IGNORECASE),
        "Analytics and reporting",
        "Reporting can mean a simple Google Analytics tag or custom charts, exports, and scheduled summaries.",
        "Do you need standard web analytics tracking or custom in-app reporting dashboards?",
    ),
    (
        re.compile(r"\b(?:integrations?|api\s+integration|sync\s+with)\b", re.IGNORECASE),
        "Third-party system integration",
        "External integrations depend on API availability, authentication, rate limits, and error handling.",
        "Which exact third-party tools need to be integrated and what data must flow between them?",
    ),
]

SUBJECTIVE_PATTERNS: list[tuple[re.Pattern[str], str, str, str]] = [
    (
        re.compile(r"\bsimple\s+to\s+use\b|\beasy\s+to\s+use\b|\buser-?friendly\b", re.IGNORECASE),
        "Usability should be simple and intuitive",
        "Usability expectations like 'simple to use' are subjective and need concrete user flows or accessibility goals.",
        "Which key user journeys must be prioritized for simplicity, and are there example sites whose UX you like?",
    ),
    (
        re.compile(r"\bworks\s+perfectly\b|\bperfectly\b", re.IGNORECASE),
        "Quality expectation ('works perfectly')",
        "'Works perfectly' does not define testable acceptance criteria, target browsers, or error-handling standards.",
        "What acceptance criteria, supported devices/browsers, and testing standards define a successful launch?",
    ),
    (
        re.compile(r"\bmodern\b", re.IGNORECASE),
        "The design should look modern",
        "'Modern' is subjective and can mean minimalist, bold, editorial, or corporate depending on preference.",
        "Could you share 2–3 reference websites or brand guidelines that represent the 'modern' style you want?",
    ),
    (
        re.compile(r"\bbeautiful\b|\bstunning\b|\battractive\b|\bgorgeous\b", re.IGNORECASE),
        "Visually appealing design",
        "Aesthetic adjectives are subjective and cannot be verified without visual references or design approval.",
        "Do you have existing brand colors, photography, or visual references that define the look you want?",
    ),
    (
        re.compile(r"\bprofessional\b|\bpolished\b|\belegant\b|\bsleek\b", re.IGNORECASE),
        "Professional visual presentation",
        "Terms like 'professional' or 'sleek' vary widely across industries and audiences.",
        "What visual tone and reference examples best reflect the professional feel you expect?",
    ),
    (
        re.compile(r"\bclean\b|\bminimalist\b|\bintuitive\b|\bnice\b|\bgreat\b", re.IGNORECASE),
        "Subjective design or experience quality",
        "Subjective visual or UX terms need concrete layout, typography, or reference examples to avoid rework.",
        "Could you share examples or preferences for layout density, colors, and typography?",
    ),
    (
        re.compile(r"\bsimple\b", re.IGNORECASE),
        "Keep the solution simple",
        "'Simple' does not define which features are in scope versus intentionally excluded.",
        "Which specific features should be included in the initial release and which should be left out?",
    ),
]

MISSING_METRIC_PATTERNS: list[tuple[re.Pattern[str], str, str, str]] = [
    (
        re.compile(r"\bASAP\b|\bas\s+soon\s+as\s+possible\b|\burgent(?:ly)?\b|\bright\s+away\b", re.IGNORECASE),
        "Urgent delivery timeline without a specific date",
        "Urgency terms like 'ASAP' do not establish a concrete deadline or milestone schedule.",
        "What is the exact target launch date and are there interim milestones we need to hit?",
    ),
    (
        re.compile(r"\bsoon\b|\bquickly\b|\bfast\s+turnaround\b", re.IGNORECASE),
        "Unquantified delivery speed",
        "Relative timing words ('soon', 'quickly') leave delivery expectations undefined.",
        "Could you provide a specific target completion date or acceptable timeframe in weeks?",
    ),
    (
        re.compile(r"\bhigh\s+performance\b|\bloads?\s+fast\b|\bfast\b|\blightweight\b", re.IGNORECASE),
        "Unquantified performance requirement",
        "Performance goals require measurable targets (e.g., page load time, Lighthouse score, or concurrent users).",
        "Are there specific performance targets (such as page load time or expected traffic volume)?",
    ),
    (
        re.compile(r"\baffordable\b|\bcheap\b|\bbudget-?friendly\b|\blow\s+cost\b|\breasonable\s+price\b", re.IGNORECASE),
        "Unquantified budget expectation",
        "Terms like 'affordable' do not define a usable budget range to guide scope decisions.",
        "What is your target budget range for this project?",
    ),
    (
        re.compile(r"\bscalable\b|\bhigh\s+traffic\b|\blots\s+of\s+users\b|\bmany\s+users\b", re.IGNORECASE),
        "Unquantified scale / capacity requirement",
        "Scalability needs expected user numbers, data volume, or growth targets to size architecture appropriately.",
        "How many concurrent users or monthly visitors should the system support at launch and over the next year?",
    ),
    (
        re.compile(r"\bgood\s+seo\b|\bseo-?friendly\b", re.IGNORECASE),
        "Unquantified SEO requirement",
        "SEO expectations could mean basic meta tags and semantic HTML or ongoing keyword/content strategy.",
        "Does SEO mean technical on-page basics (meta tags, sitemap, headings) or a full SEO strategy?",
    ),
]

# Timeline / date detection for Contradiction checking
_MONTH_NAMES = (
    "January|February|March|April|May|June|July|August|September|October|November|December|"
    "Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
)
_SPECIFIC_DATE_TOKEN_RE = re.compile(
    rf"\b(?:"
    rf"next\s+week|this\s+week|tomorrow|today|next\s+month|end\s+of\s+(?:this\s+|the\s+)?(?:week|month|year)|"
    rf"in\s+\d+\s+(?:days?|weeks?|months?)|"
    rf"Q[1-4](?:\s*20\d{{2}})?|"
    rf"(?:{_MONTH_NAMES})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s*20\d{{2}})?|"
    rf"(?:in|by|on)\s+(?:{_MONTH_NAMES})\b|"
    rf"\d{{4}}-\d{{2}}-\d{{2}}|"
    rf"\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?)\b",
    re.IGNORECASE,
)

_TIMELINE_CLAUSE_RE = re.compile(
    r"\b(?:launch(?:\s+date)?|ready|live|deliver(?:ed|y)?|deadline|finish(?:ed)?|done|ship|go\s+live|due|target|date)\b",
    re.IGNORECASE,
)

_SENTENCE_SPLIT_RE = re.compile(r"[^.!?\n]+")

_BUDGET_RE = re.compile(r"(?:\$|€|£|USD\s*)\s?\d[\d,]*(?:\.\d{1,2})?(?:\s?[kK])?")


@dataclass
class _SpanRecord:
    start: int
    end: int
    phrase: str


def _overlaps_any(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    for s, e in spans:
        if start < e and end > s:
            return True
    return False


def _clean_phrase(raw: str) -> str:
    return raw.strip(" \t\r\n.,;:!?\"'")


def _extract_contradictions(text: str) -> list[tuple[str, str, str, str]]:
    """Return list of (evidence_phrase, requirement, explanation, question) for contradictions."""
    contradictions: list[tuple[str, str, str, str]] = []

    # 1. Conflicting dates / deadlines across clauses (always word-boundary clean)
    date_matches: list[_SpanRecord] = []
    seen_tokens: set[str] = set()
    for sent_match in _SENTENCE_SPLIT_RE.finditer(text):
        raw_sentence = sent_match.group(0)
        sent_offset = sent_match.start()
        # Strip leading speaker prefix like "Client:" or "Alex:"
        speaker_m = re.match(r"^\s*[A-Za-z][A-Za-z0-9 _.-]{0,20}:\s*", raw_sentence)
        clause = raw_sentence[speaker_m.end():] if speaker_m else raw_sentence
        clause_offset = sent_offset + (speaker_m.end() if speaker_m else 0)

        for token_match in _SPECIFIC_DATE_TOKEN_RE.finditer(clause):
            norm_token = re.sub(r"\s+", " ", token_match.group(0).strip().lower())
            if norm_token in seen_tokens:
                continue
            seen_tokens.add(norm_token)

            # Prefer the tightest meaningful timeline phrase starting from a timeline keyword
            # in the same clause, or the clean clause itself if short.
            kw_matches = [
                m for m in _TIMELINE_CLAUSE_RE.finditer(clause) if m.start() <= token_match.start()
            ]
            if kw_matches:
                phrase_start_in_clause = kw_matches[-1].start()
                phrase_end_in_clause = token_match.end()
                phrase = _clean_phrase(clause[phrase_start_in_clause:phrase_end_in_clause])
            else:
                phrase = _clean_phrase(clause) if len(clause.strip()) <= 70 else _clean_phrase(token_match.group(0))

            if phrase:
                abs_start = text.find(phrase, max(0, clause_offset - 2))
                if abs_start != -1:
                    date_matches.append(_SpanRecord(abs_start, abs_start + len(phrase), phrase))

    if len(date_matches) >= 2:
        phrases_summary = " vs. ".join(f'"{m.phrase}"' for m in date_matches[:3])
        for rec in date_matches[:3]:
            contradictions.append(
                (
                    rec.phrase,
                    f"Conflicting timeline statement: {rec.phrase}",
                    f"The request contains conflicting timeline/launch statements ({phrases_summary}).",
                    f"Could you confirm the single intended launch date or deadline? The request mentions {phrases_summary}.",
                )
            )

    # 2. Conflicting budgets (e.g., "$2,000" and "$5,000")
    budgets: list[_SpanRecord] = []
    seen_budgets: set[str] = set()
    for match in _BUDGET_RE.finditer(text):
        val = match.group(0).strip()
        norm_val = re.sub(r"\s+", "", val.lower())
        if norm_val not in seen_budgets:
            seen_budgets.add(norm_val)
            budgets.append(_SpanRecord(match.start(), match.end(), val))

    if len(budgets) >= 2:
        summary = " vs. ".join(f'"{b.phrase}"' for b in budgets[:3])
        for rec in budgets[:2]:
            contradictions.append(
                (
                    rec.phrase,
                    f"Conflicting budget figure: {rec.phrase}",
                    f"Multiple different budget amounts appear in the request ({summary}).",
                    f"Could you confirm the approved budget? Multiple amounts were mentioned ({summary}).",
                )
            )

    # 3. Direct feature negation vs inclusion (e.g., "no login" vs "add login")
    toggle_features = ["login", "payment", "payments", "blog", "mobile app", "checkout", "e-commerce", "ecommerce"]
    for feat in toggle_features:
        neg_match = re.search(rf"\b(?:no|without|don't\s+need|do\s+not\s+need|skip|remove)\s+(?:a\s+|any\s+)?{re.escape(feat)}\b", text, re.IGNORECASE)
        pos_match = re.search(rf"\b(?:add|include|need|want|require|with)\s+(?:a\s+|simple\s+|basic\s+)?{re.escape(feat)}\b", text, re.IGNORECASE)
        if neg_match and pos_match:
            neg_phrase = neg_match.group(0)
            pos_phrase = pos_match.group(0)
            contradictions.append(
                (
                    neg_phrase,
                    f"Conflicting {feat} requirement: {neg_phrase}",
                    f'The request both requests ("{pos_phrase}") and excludes ("{neg_phrase}") {feat}.',
                    f'Should {feat} be included in scope? The messages mention both "{pos_phrase}" and "{neg_phrase}".',
                )
            )
            contradictions.append(
                (
                    pos_phrase,
                    f"Conflicting {feat} requirement: {pos_phrase}",
                    f'The request both requests ("{pos_phrase}") and excludes ("{neg_phrase}") {feat}.',
                    f'Should {feat} be included in scope? The messages mention both "{pos_phrase}" and "{neg_phrase}".',
                )
            )

    return contradictions


def _extract_confirmed_items(text: str, unclear_spans: list[tuple[int, int]]) -> list[tuple[str, str]]:
    """Extract explicit, factual core requirements directly supported by verbatim text."""
    confirmed: list[tuple[str, str]] = []
    seen_norm: set[str] = set()

    def add_if_valid(requirement: str, phrase: str) -> None:
        cleaned = _clean_phrase(phrase)
        if len(cleaned) < 4:
            return
        norm_key = re.sub(r"\s+", " ", cleaned.lower())
        if norm_key in seen_norm:
            return
        seen_norm.add(norm_key)
        confirmed.append((requirement, cleaned))

    # Pattern 1: Core deliverable ("website for my bakery", "bakery website", "mobile app for ...", etc.)
    deliverable_patterns = [
        re.compile(
            r"\b((?:website|web\s+app|web\s+application|landing\s+page|online\s+store|e-?commerce\s+site|portfolio|portal|platform|dashboard|app)\s+for\s+(?:my|our|a|the)?\s*[A-Za-z0-9][A-Za-z0-9\s&-]{1,40}?)(?=[.,;!?\n]|$)",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b([A-Za-z0-9]+\s+(?:website|web\s+app|landing\s+page|online\s+store|portfolio|portal|dashboard))\b",
            re.IGNORECASE,
        ),
    ]
    vague_prefixes = {"modern", "beautiful", "simple", "clean", "fast", "professional", "new", "nice", "good", "great", "sleek", "attractive"}
    for pattern in deliverable_patterns:
        for match in pattern.finditer(text):
            phrase = _clean_phrase(match.group(1))
            first_word = phrase.split()[0].lower() if phrase.split() else ""
            if first_word in vague_prefixes:
                # Strip leading vague adjective so the confirmed phrase stays strictly factual
                rest = phrase[len(phrase.split()[0]):].strip()
                if len(rest.split()) >= 2:
                    phrase = rest
                else:
                    continue
            if phrase.lower() in {"a website", "the website", "my website", "our website"}:
                continue
            add_if_valid(f"Build a {phrase}", phrase)

    # Pattern 2: Explicit capability statements ("Customers should be able to ...", "Users can ...", "Visitors must be able to ...")
    capability_re = re.compile(
        r"\b((?:customers|users|visitors|clients|members|admins|staff|buyers|patients|students)\s+(?:should\s+be\s+able\s+to|must\s+be\s+able\s+to|need\s+to\s+be\s+able\s+to|can|will\s+be\s+able\s+to)\s+[^.!?\n]{3,90}?)(?=[.!?\n]|$)",
        re.IGNORECASE,
    )
    for match in capability_re.finditer(text):
        phrase = _clean_phrase(match.group(1))
        # Capitalize first letter cleanly for the requirement description
        req = phrase[0].upper() + phrase[1:]
        add_if_valid(req, phrase)

    # Pattern 3: Explicit feature/section inclusion ("include a contact form", "must have a menu page", "display our products")
    explicit_action_re = re.compile(
        r"\b((?:show|display|list|showcase|feature|include|have)\s+(?:our|my|the|a)?\s*(?:[A-Za-z0-9&-]+\s+){0,4}(?:products?|menu|services?|portfolio|gallery|contact\s+form|hours|location|pricing|team|testimonials|catalog|photos?|images?))\b",
        re.IGNORECASE,
    )
    for match in explicit_action_re.finditer(text):
        phrase = _clean_phrase(match.group(1))
        # Avoid duplicating something already covered inside a capability statement
        if any(phrase.lower() in existing_phrase.lower() for _, existing_phrase in confirmed):
            continue
        req = phrase[0].upper() + phrase[1:]
        add_if_valid(req, phrase)

    # Pattern 3b: Explicit functional actions even when one detail is pending (e.g. "Contact form should email me")
    functional_action_re = re.compile(
        r"\b(contact\s+form\s+(?:should|must|will|needs\s+to)\s+(?:email|send\s+(?:an?\s+)?email\s+to)\s+(?:me|us|the\s+client))\b",
        re.IGNORECASE,
    )
    for match in functional_action_re.finditer(text):
        phrase = _clean_phrase(match.group(1))
        add_if_valid("Contact form that emails the client", phrase)

    # Pattern 4: Fallback sentence-level explicit "I need / We need / Build / Create" if nothing matched yet
    if not confirmed:
        fallback_need_re = re.compile(
            r"\b(?:I\s+need|We\s+need|Need|Looking\s+for|Build|Create|Develop)\s+(?:a|an|the)?\s*([^.!?\n]{4,80}?)(?=[.!?\n]|$)",
            re.IGNORECASE,
        )
        for match in fallback_need_re.finditer(text):
            phrase = _clean_phrase(match.group(1))
            if not _overlaps_any(match.start(1), match.end(1), unclear_spans):
                add_if_valid(f"Deliver: {phrase}", phrase)

    return confirmed


PENDING_DEPENDENCY_PATTERNS: list[tuple[re.Pattern[str], str, str, str]] = [
    (
        re.compile(
            r"\b(?:the\s+(?:email\s+)?address\s+I\s+(?:give|send|share\s+with)\s+you|"
            r"email\s+address\s+(?:later|soon|shortly|to\s+follow|to\s+be\s+provided))\b",
            re.IGNORECASE,
        ),
        "Recipient email address for contact form not yet provided",
        "The contact form cannot be configured and tested until the exact destination email address is supplied.",
        "Which email address should the contact form send to?",
    ),
    (
        re.compile(
            r"\b(?:I'll|I\s+will|we'll|we\s+will)\s+(?:send|provide|share|email|forward|give\s+you)\s+"
            r"(?:(?:the|our|my|all)\s+)?(?:content|copy|text|photos?|images?|assets?|materials?)"
            r"(?:\s+and\s+(?:photos?|images?|copy|text|assets?))?(?:\s+(?:later|soon|shortly|by\s+[A-Za-z0-9\s]+?))?(?=[.,;!?\n]|$)",
            re.IGNORECASE,
        ),
        "Client-supplied content and media pending delivery",
        "If rough notes or unedited photos arrive late or via an unexpected method, extra copywriting and media prep will delay the build.",
        "In what format (finished text or rough notes, and ready-to-use photos) and by which delivery method will you send the content and photos?",
    ),
    (
        re.compile(
            r"\b(?:I'll|I\s+will|we'll|we\s+will)\s+(?:send|provide|share|email|give\s+you)\s+"
            r"(?:(?:the|our|my)\s+)?(?:logo|brand(?:ing)?|brand\s+guidelines|colors?|colours?)\b",
            re.IGNORECASE,
        ),
        "Client-supplied brand assets pending delivery",
        "Design implementation depends on receiving usable logo and brand files in the expected format.",
        "In what file format and by which date will you share the logo and brand assets?",
    ),
    (
        re.compile(
            r"\b(?:I'll|I\s+will|we'll|we\s+will)\s+(?:send|share|provide|email|forward|give\s+you)\s+"
            r"(?:it|them|that|those|the\s+details|the\s+info|the\s+credentials|access|more\s+details)"
            r"(?:\s+(?:later|soon|shortly|tomorrow|next\s+week))?\b",
            re.IGNORECASE,
        ),
        "Client promised to provide required details later",
        "Project work or configuration is blocked until the client delivers the promised information.",
        "What exact details will you share, and when can we expect them?",
    ),
]


def detect_pending_dependency_promises(text: str) -> list[tuple[int, int, str, str, str, str]]:
    """Detect all client promises to provide something later.

    Returns non-overlapping tuples of:
      (start, end, verbatim_phrase, requirement, explanation, question)
    """
    found: list[tuple[int, int, str, str, str, str]] = []
    claimed: list[tuple[int, int]] = []
    for pattern, req, explanation, q_text in PENDING_DEPENDENCY_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.start(), match.end()
            phrase = match.group(0).strip(" \t\r\n.,;:")
            if not phrase:
                continue
            adj_start = text.find(phrase, start)
            if adj_start == -1:
                continue
            adj_end = adj_start + len(phrase)
            if _overlaps_any(adj_start, adj_end, claimed):
                continue
            claimed.append((adj_start, adj_end))
            found.append((adj_start, adj_end, phrase, req, explanation, q_text))
    found.sort(key=lambda item: item[0])
    return found


def _extract_missing_decisions(text: str) -> list[tuple[str, str, str]]:
    """Return single-decision relevant missing items as (decision, why_it_matters, question)."""
    lower = text.lower()
    missing: list[tuple[str, str, str]] = []

    # 1. Budget range (always prioritized when absent)
    if not _BUDGET_RE.search(text) and not re.search(r"\bbudget\s+(?:is|of)\b", lower):
        missing.append(
            (
                "Project budget",
                "Knowing the budget range helps prioritize essential features versus future-phase enhancements.",
                "What is your target budget range for this project?",
            )
        )

    # 2. Required website pages (skip if client explicitly listed pages e.g. '4-page ... (Home, About, ...)')
    if any(k in lower for k in ("website", "site", "web app", "portal", "landing page")):
        if not re.search(
            r"\b(?:\d+-?page|pages?\s*:|home\s*,\s*about|home\s+page|about\s+page|contact\s+page|sitemap)\b",
            lower,
        ):
            missing.append(
                (
                    "Required website pages",
                    "The exact list of pages directly determines design and development scope.",
                    "Which exact pages should be included in the initial launch?",
                )
            )

    # 3. Studio / class schedule & booking (if yoga/fitness/studio/classes mentioned)
    if any(k in lower for k in ("yoga", "studio", "fitness", "gym", "pilates", "class", "classes")):
        if not re.search(r"\b(?:schedule|timetable|calendar)\b", lower):
            missing.append(
                (
                    "Class schedule display",
                    "Displaying a static timetable versus a live synced schedule significantly changes implementation effort.",
                    "Should the class schedule be edited manually on the site or synced from an external calendar?",
                )
            )
        if not re.search(r"\b(?:booking|book\s+online|reservations?)\b", lower):
            missing.append(
                (
                    "Online class booking",
                    "Adding class booking introduces third-party integration or custom scheduling complexity.",
                    "Should visitors book classes directly on the website or through an external booking link?",
                )
            )

    # 4. Product ordering & online payments (if products/bakery/store/shop mentioned)
    if any(k in lower for k in ("product", "bakery", "store", "shop", "catalog", "menu", "items")):
        if not re.search(r"\b(?:order(?:ing)?|cart|checkout|buy\s+online|e-?commerce)\b", lower):
            missing.append(
                (
                    "Online product ordering",
                    "A catalog showcase site is significantly smaller in scope than a full online ordering workflow.",
                    "Should visitors only browse products, or should they also place orders online?",
                )
            )

    if any(k in lower for k in ("product", "bakery", "store", "shop", "yoga", "studio", "booking")):
        if not re.search(r"\b(?:payment|pay\s+online|stripe|paypal|credit\s+card|checkout)\b", lower):
            missing.append(
                (
                    "Online payment processing",
                    "Adding payment processing requires gateway setup, security handling, taxes, and receipt workflows.",
                    "Will customers pay online through the website, and if so which payment provider do you prefer?",
                )
            )

    # 5. Login capabilities (if login/account mentioned without detail)
    if re.search(r"\b(?:login|sign\s*in|account|auth)\b", lower):
        if not re.search(r"\b(?:password\s+reset|oauth|google\s+login|role|admin\s+only|registration)\b", lower):
            missing.append(
                (
                    "Expected login capabilities",
                    "Clarifying who logs in and what authenticated users can do prevents unexpected backend scope.",
                    "Who needs to log in (customers, staff, or admin), and what should they access?",
                )
            )

    # 6. Single Design direction decision (if no brand guide/logo/design specified)
    if not re.search(r"\b(?:brand\s+guide|figma|mockup|wireframe|design\s+system)\b", lower):
        missing.append(
            (
                "Design direction",
                "Knowing whether brand guidelines or design references exist determines visual design effort.",
                "Do you have a logo, colours or brand guidelines I should follow?",
            )
        )

    # 7. Separate Website hosting and Domain/DNS decisions
    if not re.search(r"\b(?:hosting|vercel|netlify|aws|cloudflare|shopify|wordpress|squarespace)\b", lower):
        missing.append(
            (
                "Website hosting",
                "Hosting platform choice affects build setup, deployment workflow, and recurring costs.",
                "Where should the site be hosted?",
            )
        )

    if not re.search(r"\b(?:domain|dns)\b", lower):
        missing.append(
            (
                "Domain name and DNS",
                "Confirming domain ownership and DNS access avoids launch-day delays.",
                "Do you already own a domain name, and who will manage its DNS?",
            )
        )

    return missing[:6]


def analyze_with_fallback(text: str) -> RawAnalysisOutput:
    """Run deterministic rule-based analysis returning RawAnalysisOutput."""
    unclear_items: list[RawUnclearItem] = []
    questions: list[RawQuestionItem] = []
    claimed_unclear_spans: list[tuple[int, int]] = []
    unclear_idx = 1
    question_idx = 1

    # 1. Contradictions FIRST (highest priority)
    contradiction_records = _extract_contradictions(text)
    seen_contradiction_questions: set[str] = set()
    for phrase, req, explanation, q_text in contradiction_records:
        item_id = f"U{unclear_idx}"
        unclear_idx += 1
        unclear_items.append(
            RawUnclearItem(
                id=item_id,
                requirement=req,
                evidence_phrase=phrase,
                ambiguity_tag="Contradiction",
                explanation=explanation,
            )
        )
        pos = text.find(phrase)
        if pos != -1:
            claimed_unclear_spans.append((pos, pos + len(phrase)))

        if q_text not in seen_contradiction_questions:
            seen_contradiction_questions.add(q_text)
            questions.append(
                RawQuestionItem(
                    id=f"Q{question_idx}",
                    question=q_text,
                    related_item_id=item_id,
                    priority=1,
                    reason=explanation,
                    category="Contradiction",
                )
            )
            question_idx += 1

    # 2. Hidden Scope Multipliers (priority 2)
    seen_scope_phrases: set[str] = set()
    for pattern, req, explanation, q_text in HIDDEN_SCOPE_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.start(), match.end()
            if _overlaps_any(start, end, claimed_unclear_spans):
                continue
            phrase = match.group(0).strip()
            norm = re.sub(r"\s+", " ", phrase.lower())
            if norm in seen_scope_phrases:
                continue
            seen_scope_phrases.add(norm)
            claimed_unclear_spans.append((start, end))

            item_id = f"U{unclear_idx}"
            unclear_idx += 1
            unclear_items.append(
                RawUnclearItem(
                    id=item_id,
                    requirement=req,
                    evidence_phrase=phrase,
                    ambiguity_tag="Hidden Scope Multiplier",
                    explanation=explanation,
                )
            )
            questions.append(
                RawQuestionItem(
                    id=f"Q{question_idx}",
                    question=q_text,
                    related_item_id=item_id,
                    priority=2,
                    reason=explanation,
                    category="Hidden Scope Multiplier",
                )
            )
            question_idx += 1

    # 3. Missing Metrics (priority 3)
    seen_metric_phrases: set[str] = set()
    for pattern, req, explanation, q_text in MISSING_METRIC_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.start(), match.end()
            if _overlaps_any(start, end, claimed_unclear_spans):
                continue
            phrase = match.group(0).strip()
            norm = re.sub(r"\s+", " ", phrase.lower())
            if norm in seen_metric_phrases:
                continue
            seen_metric_phrases.add(norm)
            claimed_unclear_spans.append((start, end))

            item_id = f"U{unclear_idx}"
            unclear_idx += 1
            unclear_items.append(
                RawUnclearItem(
                    id=item_id,
                    requirement=req,
                    evidence_phrase=phrase,
                    ambiguity_tag="Missing Metric",
                    explanation=explanation,
                )
            )
            questions.append(
                RawQuestionItem(
                    id=f"Q{question_idx}",
                    question=q_text,
                    related_item_id=item_id,
                    priority=3,
                    reason=explanation,
                    category="Missing Metric",
                )
            )
            question_idx += 1

    # 3b. Pending Dependencies (client will provide something later)
    seen_dep_phrases: set[str] = set()
    for pattern, req, explanation, q_text in PENDING_DEPENDENCY_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.start(), match.end()
            if _overlaps_any(start, end, claimed_unclear_spans):
                continue
            phrase = match.group(0).strip()
            norm = re.sub(r"\s+", " ", phrase.lower())
            if norm in seen_dep_phrases:
                continue
            seen_dep_phrases.add(norm)
            claimed_unclear_spans.append((start, end))

            item_id = f"U{unclear_idx}"
            unclear_idx += 1
            unclear_items.append(
                RawUnclearItem(
                    id=item_id,
                    requirement=req,
                    evidence_phrase=phrase,
                    ambiguity_tag="Pending Dependency",
                    explanation=explanation,
                )
            )
            questions.append(
                RawQuestionItem(
                    id=f"Q{question_idx}",
                    question=q_text,
                    related_item_id=item_id,
                    priority=4,
                    reason=explanation,
                    category="Pending Dependency",
                )
            )
            question_idx += 1

    # 4. Subjective Adjectives (priority 6)
    seen_subj_phrases: set[str] = set()
    seen_subj_questions: set[str] = set()
    for pattern, req, explanation, q_text in SUBJECTIVE_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.start(), match.end()
            if _overlaps_any(start, end, claimed_unclear_spans):
                continue
            phrase = match.group(0).strip()
            norm = re.sub(r"\s+", " ", phrase.lower())
            if norm in seen_subj_phrases:
                continue
            seen_subj_phrases.add(norm)
            claimed_unclear_spans.append((start, end))

            item_id = f"U{unclear_idx}"
            unclear_idx += 1
            unclear_items.append(
                RawUnclearItem(
                    id=item_id,
                    requirement=req,
                    evidence_phrase=phrase,
                    ambiguity_tag="Subjective Adjective",
                    explanation=explanation,
                )
            )
            if q_text not in seen_subj_questions:
                seen_subj_questions.add(q_text)
                questions.append(
                    RawQuestionItem(
                        id=f"Q{question_idx}",
                        question=q_text,
                        related_item_id=item_id,
                        priority=5,
                        reason=explanation,
                        category="Subjective Adjective",
                    )
                )
                question_idx += 1

    # 5. Confirmed items (strictly factual, verbatim phrases)
    confirmed_items: list[RawConfirmedItem] = []
    for idx, (req, phrase) in enumerate(_extract_confirmed_items(text, claimed_unclear_spans), start=1):
        confirmed_items.append(
            RawConfirmedItem(
                id=f"C{idx}",
                requirement=req,
                evidence_phrase=phrase,
            )
        )

    # 6. Missing decisions (priority 4)
    missing_items: list[RawMissingItem] = []
    for idx, (decision, why_it_matters, q_text) in enumerate(_extract_missing_decisions(text), start=1):
        m_id = f"M{idx}"
        missing_items.append(
            RawMissingItem(
                id=m_id,
                decision=decision,
                why_it_matters=why_it_matters,
            )
        )
        questions.append(
            RawQuestionItem(
                id=f"Q{question_idx}",
                question=q_text,
                related_item_id=m_id,
                priority=4,
                reason=why_it_matters,
                category="Missing Decision",
            )
        )
        question_idx += 1

    return RawAnalysisOutput(
        confirmed=confirmed_items,
        unclear=unclear_items,
        missing=missing_items,
        questions=questions,
    )
