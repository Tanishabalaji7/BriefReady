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
from app.utils.budget_detector import (
    find_budget_mentions,
    find_conflicting_budgets,
    has_explicit_budget,
)

# --- Rule catalogs ---

HIDDEN_SCOPE_PATTERNS: list[tuple[re.Pattern[str], str, str, str]] = [
    (
        re.compile(
            r"\b(?:simple|basic|quick|easy)?\s*admin\s+login\b",
            re.IGNORECASE,
        ),
        "Admin login capability",
        "An admin login implies authentication security, password reset, roles, and content editing interfaces.",
        "What should admins be able to change (timetable only, or also prices and photos), and how many admins will there be?",
    ),
    (
        re.compile(
            r"\b(?:simple|basic|quick|easy)?\s*login\s+system\b|\b(?:simple|basic)\s+login\b|\blogin\b",
            re.IGNORECASE,
        ),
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
        re.compile(
            r"\b(?:book\s+(?:[A-Za-z]+\s+){0,2}online(?:\s+and\s+pay)?|"
            r"booking\s+system|online\s+(?:[A-Za-z]+\s+){0,2}booking|appointment\s+scheduling|reservations?)\b",
            re.IGNORECASE,
        ),
        "Booking capability",
        "Booking involves class capacity, calendar availability, confirmations, cancellations, and waitlists.",
        "What booking rules are required (such as class capacity, cancellations, or calendar sync)?",
    ),
    (
        re.compile(
            r"\b(?:simple|basic)?\s*(?:online\s+payments?|payments?|checkout|stripe|paypal|razorpay)\b",
            re.IGNORECASE,
        ),
        "Payment integration",
        "Payments require gateway selection, supported payment methods, receipts, refund rules, and security compliance.",
        "Which payment provider and payment methods (such as UPI, cards, or bank transfer) should be integrated?",
    ),
    (
        re.compile(r"\b(?:simple|basic)?\s*(?:admin\s+panel|admin\s+dashboard|cms|content\s+management)\b", re.IGNORECASE),
        "Admin panel / content management capability",
        "An admin interface can range from basic text edits to full role-based CRUD, permissions, and audit logs.",
        "What should admins be able to change (timetable only, or also prices and photos), and how many admins will there be?",
    ),
    (
        re.compile(
            r"\b(?:(?:product\s+)?search\s+(?:and\s+filter(?:ing)?|across\s+[A-Za-z0-9-]+|"
            r"bar|feature|functionality|capability|classes|products|filter)|site\s+search|full-?text\s+search)\b",
            re.IGNORECASE,
        ),
        "Search capability",
        "Search scope varies from simple client-side filtering to indexed multi-field search.",
        "What content or items should visitors be able to search and filter by?",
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
        re.compile(r"\b(?:reporting\s+dashboard|custom\s+reports?|analytics\s+tracking)\b", re.IGNORECASE),
        "Analytics and reporting",
        "Reporting can mean a simple analytics tag or custom charts, exports, and scheduled summaries.",
        "Do you need standard web analytics tracking or custom in-app reporting dashboards?",
    ),
    (
        re.compile(r"\bseamless\s+integrations?\b", re.IGNORECASE),
        "Unspecified seamless integration scope",
        "Seamless integration does not specify which external systems, data flows, sync frequency, or authentication methods are required.",
        "Which external systems need to be integrated, and what data should flow between them?",
    ),
    (
        re.compile(r"\b(?:integrations?|api\s+integration|sync\s+with)\b", re.IGNORECASE),
        "Third-party system integration",
        "External integrations depend on API availability, authentication, rate limits, and error handling.",
        "Which exact third-party tools need to be integrated and what data must flow between them?",
    ),
]

# Adjacent aesthetic subjective adjectives grouped as ONE clean phrase (e.g. "modern, clean and professional")
_VISUAL_ADJ_WORD = (
    r"(?:modern|clean|professional|beautiful|stunning|attractive|gorgeous|"
    r"polished|elegant|sleek|minimalist|energetic|premium|vibrant|intuitive)"
)
_GROUPED_VISUAL_ADJ_RE = re.compile(
    rf"\b{_VISUAL_ADJ_WORD}(?:(?:\s*,\s*|\s+and\s+){_VISUAL_ADJ_WORD})+\b",
    re.IGNORECASE,
)

SUBJECTIVE_PATTERNS: list[tuple[re.Pattern[str], str, str, str]] = [
    (
        _GROUPED_VISUAL_ADJ_RE,
        "Desired visual style is subjective",
        "Aesthetic adjectives depend on personal taste and require concrete brand guidelines or visual reference sites.",
        "Do you have brand guidelines or 2–3 reference websites matching the visual style you want?",
    ),
    (
        re.compile(r"\buser-?friendly\b", re.IGNORECASE),
        "User-friendly interface expectation is subjective",
        "User-friendliness is subjective and no usability criteria are provided.",
        "Are there specific accessibility, navigation, or usability expectations?",
    ),
    (
        re.compile(r"\bintuitive\s+(?:design|interface|ui|ux|experience|navigation)\b", re.IGNORECASE),
        "Intuitive design expectation is subjective",
        "Intuitive design is subjective and no usability or navigation criteria are provided.",
        "Are there specific navigation flows, accessibility goals, or reference designs that show the intuitive experience you expect?",
    ),
    (
        re.compile(r"\bsimple\s+to\s+use\b|\beasy\s+to\s+use\b", re.IGNORECASE),
        "Usability should be simple and intuitive",
        "Usability expectations like 'simple to use' are subjective and need concrete user flows or accessibility goals.",
        "Are there specific accessibility, navigation, or usability expectations?",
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
        "Do you have brand guidelines or 2–3 reference websites that represent the 'modern' style you want?",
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
        "What exact calendar date do you need delivery completed by?",
    ),
    (
        re.compile(r"\bsoon\b|\bquickly\b|\bfast\s+turnaround\b|\bin\s+a\s+rush\b", re.IGNORECASE),
        "Unquantified delivery speed",
        "Relative timing phrases ('soon', 'in a rush') leave delivery expectations undefined.",
        "Could you provide a specific target completion date or acceptable timeframe in weeks?",
    ),
    (
        re.compile(
            r"\b(?:works?\s+(?:well|great|smoothly|properly|perfectly)\s+on\s+(?:phones?|mobile(?:\s+devices?)?)|"
            r"looks?\s+(?:good|great)\s+on\s+(?:phones?|mobile)|mobile[- ]?friendly)\b",
            re.IGNORECASE,
        ),
        "Unquantified phone / mobile support requirement",
        "Vague mobile phrasing does not specify target devices, screen widths, or browser testing scope.",
        "Which mobile devices, screen sizes, and browsers must the site be tested on before launch?",
    ),
    (
        re.compile(r"\b(?:work|run|operate|perform)s?\s+efficiently\b|\befficient(?:ly)?\b", re.IGNORECASE),
        "Unquantified efficiency / performance expectation",
        "No measurable performance expectations are specified.",
        "What response time or performance target should the system meet?",
    ),
    (
        re.compile(r"\b(?:highly\s+)?reliable\b|\bhigh\s+reliability\b", re.IGNORECASE),
        "Unquantified reliability / uptime expectation",
        "No uptime, availability, failover, or error-tolerance target is specified.",
        "What uptime percentage, failover, or reliability target must the application meet?",
    ),
    (
        re.compile(r"\b(?:highly\s+)?robust\b", re.IGNORECASE),
        "Unquantified robustness expectation",
        "Robustness is unquantified with no fault-tolerance, error-handling, or load criteria specified.",
        "What load tolerance, recovery, or error-handling standards define a robust platform for you?",
    ),
    (
        re.compile(
            r"\b(?:optimal|peak|maximum|top|superior|excellent|high)\s+performance\b|"
            r"\bloads?\s+(?:super\s+)?fast\b|\bfast\b|\blightweight\b",
            re.IGNORECASE,
        ),
        "Unquantified performance requirement",
        "No measurable performance expectations (response time, throughput, or page load target) are specified.",
        "What response time or performance target should the system meet?",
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
        "No expected user capacity, traffic volume, or scaling target is specified.",
        "What number of concurrent users or expected traffic should the application support?",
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
    rf"(?:in|within|after)\s+\d+\s+(?:days?|weeks?|months?)|"
    rf"\d+\s+(?:days?|weeks?|months?)|"
    rf"Q[1-4](?:\s*20\d{{2}})?|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{_MONTH_NAMES})\.?(?:,?\s*20\d{{2}})?|"
    rf"(?:{_MONTH_NAMES})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s*20\d{{2}})?|"
    rf"(?:in|by|on)\s+(?:{_MONTH_NAMES})\.?(?!\s+\d{{1,2}})\b|"
    rf"the\s+\d{{1,2}}(?:st|nd|rd|th)|"
    rf"\d{{4}}-\d{{2}}-\d{{2}}|"
    rf"\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?)\b",
    re.IGNORECASE,
)

_TIMELINE_CLAUSE_RE = re.compile(
    r"\b(?:launch(?:\s+date)?|ready|live|deliver(?:ed|y)?|deadline|finish(?:ed)?|"
    r"done|ship|go\s+live|due|target|date|need|take|timeline)\b",
    re.IGNORECASE,
)

_SENTENCE_SPLIT_RE = re.compile(r"[^.!?\n;/]+")
_SUBCLAUSE_SPLIT_RE = re.compile(r"(?:,\s+(?:and|but|so|while|whereas)\s+|\s+so\s+)", re.IGNORECASE)

_CLIENT_ASSET_MILESTONE_RE = re.compile(
    r"\b(?:send|provide|share|supply|email|forward|confirm)\s+(?:the\s+|our\s+|my\s+|all\s+)?"
    r"(?:content|copy|text|photos?|images?|assets?|logo|brand(?:ing)?|materials?|"
    r"api\s+(?:credentials|keys?)|credentials|access|menu|list|pdf|links?|domain)\b",
    re.IGNORECASE,
)
_DESIGN_MILESTONE_RE = re.compile(
    r"\b(?:mockup|mockups|wireframe|wireframes|prototype|design\s+(?:draft|review|phase|sign-?off)|figma)\b",
    re.IGNORECASE,
)
_STAGING_MILESTONE_RE = re.compile(
    r"\b(?:beta|staging|test(?:ing)?|qa|soft\s+launch|preview|demo\s+version)\b",
    re.IGNORECASE,
)
_EXTERNAL_EVENT_MILESTONE_RE = re.compile(
    r"\b(?:batch|class(?:es)?|course|term|semester|event|conference|festival|workshop|season|campaign)\s+"
    r"(?:starts?|begins?|opens?)\b",
    re.IGNORECASE,
)


def _date_milestone_bucket(clause: str) -> str:
    """Classify a date clause by milestone type so distinct milestones do not collide as contradictions."""
    if _CLIENT_ASSET_MILESTONE_RE.search(clause):
        return "client_assets"
    if _DESIGN_MILESTONE_RE.search(clause):
        return "design_milestone"
    if _STAGING_MILESTONE_RE.search(clause):
        return "staging_milestone"
    if _EXTERNAL_EVENT_MILESTONE_RE.search(clause) and not re.search(
        r"\b(?:launch|go\s+live|live\s+by|deliver|ready|deadline|target)\b",
        clause,
        re.IGNORECASE,
    ):
        return "external_event"
    return "launch_delivery"

_WEB_PROJECT_RE = re.compile(
    r"\b(?:website|web\s+app|web\s+application|site|landing\s+page|online\s+store|"
    r"e-?commerce|portfolio|portal|webpage|homepage|launch(?:ing|ed)?|go(?:ing)?\s+live)\b",
    re.IGNORECASE,
)

_EXPLICIT_WEB_UI_RE = re.compile(
    r"\b(?:website|web\s+app|web\s+application|landing\s+page|online\s+store|"
    r"e-?commerce|portfolio|portal|webpage|homepage|frontend|front-?end|user\s+interface|\bui\b|dashboard|mobile\s+app)\b",
    re.IGNORECASE,
)

_BACKEND_ONLY_SIGNAL_RE = re.compile(
    r"\b(?:backend[- ]?only|back[- ]?end\s+(?:service|api|system)|rest\s+api|rest\s+endpoints?|"
    r"graphql\s+api|api[- ]?only|microservice|python\s+script|cli\s+tool|command[- ]?line\s+tool|"
    r"background\s+worker|cron\s+job|webhook\s+service|etl\s+pipeline|data\s+pipeline|api\s+service)\b",
    re.IGNORECASE,
)

_EXISTING_WEBSITE_RE = re.compile(
    r"\b(?:already\s+have\s+a\s+(?:website|site|store|portal)|"
    r"(?:our|my|the)\s+(?:existing|current|old|live)\s+(?:website|site|store|portal)|"
    r"do\s+not\s+need\s+a\s+new\s+(?:website|site)|don't\s+need\s+a\s+new\s+(?:website|site)|"
    r"on\s+our\s+existing\s+(?:website|site))\b",
    re.IGNORECASE,
)

_REBUILD_SITE_OVERRIDE_RE = re.compile(
    r"\b(?:rebuild|redesign|replace|revamp|remake|overhaul|build\s+a\s+new\s+(?:website|site))\b",
    re.IGNORECASE,
)

_EXISTING_INFRA_RE = re.compile(
    r"\b(?:hosting|hosted\s+on|vercel|netlify|aws|gcp|google\s+cloud|azure|cloudflare|"
    r"shopify|wordpress|squarespace|heroku|render|digitalocean|hostinger|godaddy|bluehost|"
    r"on-?prem(?:ise|ises)?|existing\s+(?:aws|cloud|server|servers|infrastructure|cluster|hosting)|"
    r"our\s+(?:aws|gcp|azure|kubernetes|docker|cloud|server|servers|infrastructure))\b",
    re.IGNORECASE,
)

_EXISTING_DOMAIN_RE = re.compile(r"\b(?:domain|dns)\b", re.IGNORECASE)


@dataclass(frozen=True)
class ProjectContext:
    """Context flags derived from the client request so Missing decisions stay relevant."""

    is_web_project: bool
    is_existing_website: bool
    is_backend_only: bool
    has_existing_infrastructure: bool
    has_existing_domain: bool


def detect_project_context(text: str) -> ProjectContext:
    """Classify high-level project context (new website, existing website, backend-only, existing infra)."""
    has_web_signal = bool(_WEB_PROJECT_RE.search(text))
    has_explicit_ui = bool(_EXPLICIT_WEB_UI_RE.search(text))
    has_backend_signal = bool(_BACKEND_ONLY_SIGNAL_RE.search(text))
    explicitly_no_frontend = bool(
        re.search(r"\b(?:no\s+(?:frontend|front-?end|ui|website)|backend[- ]?only|api[- ]?only)\b", text, re.IGNORECASE)
    )
    is_backend_only = has_backend_signal and (explicitly_no_frontend or not has_explicit_ui)

    negated_new_site = bool(
        re.search(r"\b(?:do\s+not|don't|dont)\s+need\s+a\s+new\s+(?:website|site)\b", text, re.IGNORECASE)
    )
    is_existing_website = bool(_EXISTING_WEBSITE_RE.search(text)) and (
        negated_new_site or not bool(_REBUILD_SITE_OVERRIDE_RE.search(text))
    )
    has_existing_infra = bool(_EXISTING_INFRA_RE.search(text))
    has_existing_domain = bool(_EXISTING_DOMAIN_RE.search(text))

    return ProjectContext(
        is_web_project=has_web_signal and not is_backend_only,
        is_existing_website=is_existing_website,
        is_backend_only=is_backend_only,
        has_existing_infrastructure=has_existing_infra,
        has_existing_domain=has_existing_domain,
    )


@dataclass
class _SpanRecord:
    start: int
    end: int
    phrase: str


@dataclass
class _ContradictionGroup:
    items: list[tuple[int, int, str, str, str]]  # (start, end, phrase, req, explanation)
    question: str
    reason: str


def _overlaps_any(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(start < e and end > s for s, e in spans)


def _clean_phrase(raw: str) -> str:
    return raw.strip(" \t\r\n.,;:!?\"'/")


def _extract_contradiction_groups(text: str) -> list[_ContradictionGroup]:
    """Return grouped contradiction records so each conflict generates ONE consolidated question."""
    groups: list[_ContradictionGroup] = []

    # 1. Conflicting dates / delivery timelines within the SAME milestone bucket
    dates_by_bucket: dict[str, list[_SpanRecord]] = {}
    seen_tokens_by_bucket: dict[str, set[str]] = {}
    for sent_match in _SENTENCE_SPLIT_RE.finditer(text):
        raw_sentence = sent_match.group(0)
        sent_offset = sent_match.start()
        speaker_m = re.match(r"^\s*[A-Za-z][A-Za-z0-9 _.-]{0,20}:\s*", raw_sentence)
        body = raw_sentence[speaker_m.end():] if speaker_m else raw_sentence
        body_offset = sent_offset + (speaker_m.end() if speaker_m else 0)

        # Split compound sentences (", and ...") into milestone subclauses
        subclauses: list[tuple[int, str]] = []
        cursor = 0
        for split_m in _SUBCLAUSE_SPLIT_RE.finditer(body):
            subclauses.append((body_offset + cursor, body[cursor : split_m.start()]))
            cursor = split_m.end()
        subclauses.append((body_offset + cursor, body[cursor:]))

        for clause_offset, clause in subclauses:
            bucket = _date_milestone_bucket(clause)
            bucket_seen = seen_tokens_by_bucket.setdefault(bucket, set())
            bucket_matches = dates_by_bucket.setdefault(bucket, [])

            for token_match in _SPECIFIC_DATE_TOKEN_RE.finditer(clause):
                raw_tok = token_match.group(0)
                if re.fullmatch(
                    r"\d+\s+(?:days?|weeks?|months?)|the\s+\d{1,2}(?:st|nd|rd|th)",
                    raw_tok,
                    re.IGNORECASE,
                ):
                    if not _TIMELINE_CLAUSE_RE.search(clause):
                        continue
                norm_token = re.sub(r"\s+", " ", raw_tok.strip().lower())
                if norm_token in bucket_seen:
                    continue
                bucket_seen.add(norm_token)

                kw_matches = [
                    m for m in _TIMELINE_CLAUSE_RE.finditer(clause) if m.start() <= token_match.start()
                ]
                if kw_matches:
                    phrase_start_in_clause = kw_matches[-1].start()
                    phrase_end_in_clause = token_match.end()
                    phrase = _clean_phrase(clause[phrase_start_in_clause:phrase_end_in_clause])
                    abs_start = text.find(phrase, clause_offset + phrase_start_in_clause)
                else:
                    phrase = _clean_phrase(clause) if len(clause.strip()) <= 70 else _clean_phrase(raw_tok)
                    abs_start = text.find(phrase, clause_offset)

                if phrase and abs_start != -1:
                    bucket_matches.append(_SpanRecord(abs_start, abs_start + len(phrase), phrase))

    for _bucket, date_matches in dates_by_bucket.items():
        if len(date_matches) >= 2:
            phrases_summary = " vs. ".join(f'"{m.phrase}"' for m in date_matches[:3])
            explanation = f"The request contains conflicting timeline/launch statements ({phrases_summary})."
            groups.append(
                _ContradictionGroup(
                    items=[
                        (rec.start, rec.end, rec.phrase, f"Conflicting timeline statement: {rec.phrase}", explanation)
                        for rec in date_matches[:3]
                    ],
                    question=f"Which single delivery deadline is final — {phrases_summary}?",
                    reason="Proceeding before resolving conflicting timelines risks missed milestones, rush trade-offs, or rework.",
                )
            )

    # 2. Conflicting project budgets (supports ₹, INR, Rs., lakh, crore, $, €, £)
    conflicting_budgets = find_conflicting_budgets(text)
    if len(conflicting_budgets) >= 2:
        summary = " vs. ".join(f'"{b.phrase}"' for b in conflicting_budgets[:3])
        explanation = f"Multiple irreconcilable project budget amounts appear in the request ({summary})."
        groups.append(
            _ContradictionGroup(
                items=[
                    (b.start, b.end, b.phrase, f"Conflicting budget figure: {b.phrase}", explanation)
                    for b in conflicting_budgets[:2]
                ],
                question=f"Which project budget figure is approved — {summary}?",
                reason="Quoting or building against the wrong budget causes immediate scope mismatch and re-estimation.",
            )
        )

    # 3. Direct feature negation vs inclusion (e.g., "no login" vs "add login")
    toggle_features = ["login", "payment", "payments", "blog", "mobile app", "checkout", "e-commerce", "ecommerce"]
    for feat in toggle_features:
        neg_match = re.search(
            rf"\b(?:no|without|don't\s+need|do\s+not\s+need|skip|remove)\s+(?:a\s+|any\s+)?{re.escape(feat)}\b",
            text,
            re.IGNORECASE,
        )
        pos_match = re.search(
            rf"\b(?:add|include|need|want|require|with)\s+(?:a\s+|simple\s+|basic\s+)?{re.escape(feat)}\b",
            text,
            re.IGNORECASE,
        )
        if neg_match and pos_match:
            neg_phrase = neg_match.group(0)
            pos_phrase = pos_match.group(0)
            explanation = f'The request both requests ("{pos_phrase}") and excludes ("{neg_phrase}") {feat}.'
            groups.append(
                _ContradictionGroup(
                    items=[
                        (neg_match.start(), neg_match.end(), neg_phrase, f"Conflicting {feat} requirement: {neg_phrase}", explanation),
                        (pos_match.start(), pos_match.end(), pos_phrase, f"Conflicting {feat} requirement: {pos_phrase}", explanation),
                    ],
                    question=f'Should {feat} be included in scope? The messages state both "{pos_phrase}" and "{neg_phrase}".',
                    reason=f"Building or omitting {feat} without resolving this conflict risks wasted development hours or missing scope.",
                )
            )

    # 4. Technology stack contradictions (e.g., React vs WordPress / Webflow / Shopify)
    tech_conflict_pairs = [
        (r"\bReact\b", r"\bWordPress\b"),
        (r"\bNext\.?js\b", r"\bWordPress\b"),
        (r"\bVue(?:\.?js)?\b", r"\bWordPress\b"),
        (r"\bShopify\b", r"\bWordPress\b"),
        (r"\bWebflow\b", r"\bReact\b"),
    ]
    for pat_a, pat_b in tech_conflict_pairs:
        ma = re.search(pat_a, text, re.IGNORECASE)
        mb = re.search(pat_b, text, re.IGNORECASE)
        if ma and mb:
            pa, pb = ma.group(0), mb.group(0)
            explanation = f'The request mentions conflicting platforms/technologies ("{pa}" vs. "{pb}").'
            groups.append(
                _ContradictionGroup(
                    items=[
                        (ma.start(), ma.end(), pa, f"Conflicting technology choice: {pa}", explanation),
                        (mb.start(), mb.end(), pb, f"Conflicting technology choice: {pb}", explanation),
                    ],
                    question=f'Should the project be built with {pa} or {pb}?',
                    reason="Choosing the wrong tech stack affects architecture, hosting, cost, and cannot be swapped mid-build without rework.",
                )
            )

    # 5. Conflicting page counts (e.g., "4 pages" vs "10 pages")
    page_counts: list[tuple[int, int, str, int]] = []
    seen_counts: set[int] = set()
    for pm in re.finditer(r"\b(\d{1,3})\s*-?\s*pages?\b", text, re.IGNORECASE):
        num = int(pm.group(1))
        if num not in seen_counts:
            seen_counts.add(num)
            page_counts.append((pm.start(), pm.end(), pm.group(0), num))
    if len(page_counts) >= 2:
        summary = " vs. ".join(f'"{p[2]}"' for p in page_counts[:2])
        explanation = f"The request states conflicting page counts ({summary})."
        groups.append(
            _ContradictionGroup(
                items=[
                    (p[0], p[1], p[2], f"Conflicting page count: {p[2]}", explanation)
                    for p in page_counts[:2]
                ],
                question=f"How many pages should be included in the initial build ({summary})?",
                reason="Page count directly changes layout, copy integration, and QA hours in the estimate.",
            )
        )

    return groups


def _extract_confirmed_items(text: str, unclear_spans: list[tuple[int, int]]) -> list[tuple[str, str]]:
    """Extract explicit, factual core requirements directly supported by verbatim text.

    Never allows an adjacent subjective adjective to suppress an independently
    confirmed high-level deliverable (e.g. 'need a modern website' -> Confirmed website).
    """
    confirmed: list[tuple[str, str]] = []
    seen_norm: set[str] = set()
    has_website_deliverable = False

    def add_if_valid(requirement: str, phrase: str) -> None:
        cleaned = _clean_phrase(phrase)
        if len(cleaned) < 4:
            return
        norm_key = re.sub(r"\s+", " ", cleaned.lower())
        if norm_key in seen_norm:
            return
        seen_norm.add(norm_key)
        confirmed.append((requirement, cleaned))

    def _is_negated_or_existing(match_start: int) -> bool:
        """Return True if the preceding clause negates the deliverable or describes an existing site."""
        left = match_start
        while left > 0 and text[left - 1] not in ".!?\n,;":
            left -= 1
        prefix = text[left:match_start]
        # Explicit rebuild/replace request overrides "old/existing" description
        if re.search(
            r"\b(?:rebuild|redesign|replace|revamp|remake|overhaul|build\s+a\s+new)\b",
            prefix,
            re.IGNORECASE,
        ):
            return False
        if re.search(
            r"\b(?:do\s+not|don't|dont|not|no|never|without|skip)\s+(?:need|want|require|build|create)?\s*(?:a|an|the|any|new)?\s*$",
            prefix,
            re.IGNORECASE,
        ):
            return True
        if re.search(
            r"\b(?:already\s+have|have\s+(?:a|an|the)?|existing|current|old|previous|legacy)\s*(?:a|an|the)?\s*$",
            prefix,
            re.IGNORECASE,
        ):
            return True
        return False

    # Pattern 0: Unambiguous project budget (single reconciled budget -> Confirmed)
    budget_mentions = find_budget_mentions(text)
    if budget_mentions and not find_conflicting_budgets(text):
        first_b = budget_mentions[0]
        add_if_valid(f"Project budget of {first_b.phrase}", first_b.phrase)

    # Pattern 1: Core deliverable with explicit subject ("website for my bakery", "website for our yoga studio", "4-page portfolio website")
    deliverable_for_re = re.compile(
        r"\b((?:website|web\s+app|web\s+application|landing\s+page|online\s+store|e-?commerce\s+site|"
        r"portfolio(?:\s+website)?|portal|platform|dashboard|mobile\s+app|app)\s+for\s+"
        r"(?:my|our|a|the)?\s*[A-Za-z0-9][A-Za-z0-9\s&-]{1,40}?)(?=[.,;!?\n]|$)",
        re.IGNORECASE,
    )
    for match in deliverable_for_re.finditer(text):
        if _is_negated_or_existing(match.start()):
            continue
        phrase = _clean_phrase(match.group(1))
        add_if_valid(f"Build a {phrase}", phrase)
        if "website" in phrase.lower() or "site" in phrase.lower():
            has_website_deliverable = True

    deliverable_prefix_re = re.compile(
        r"\b([A-Za-z0-9-]+(?:\s+[A-Za-z0-9-]+)?\s+(?:website|web\s+app|landing\s+page|online\s+store|portfolio|portal|dashboard))\b",
        re.IGNORECASE,
    )
    non_deliverable_prefixes = {
        "modern", "beautiful", "simple", "clean", "fast", "professional",
        "nice", "good", "great", "sleek", "attractive", "a", "an", "the",
        "my", "our", "this", "that", "their", "your",
        "have", "has", "had", "need", "needs", "want", "wants", "not", "no",
        "dont", "don't", "old", "current", "existing", "previous", "legacy",
        "already", "slow", "ugly", "broken", "build", "create", "develop",
        "make", "improve", "fix", "update", "review", "check", "on", "for", "of",
    }
    for match in deliverable_prefix_re.finditer(text):
        if _is_negated_or_existing(match.start()):
            continue
        phrase = _clean_phrase(match.group(1))
        tokens = phrase.split()
        # Reject phrases explicitly describing an existing/old/negated site
        if any(
            tok.lower() in {"old", "current", "existing", "previous", "legacy", "have", "not", "no", "dont", "don't"}
            for tok in tokens[:-1]
        ):
            continue
        while len(tokens) > 1 and tokens[0].lower() in non_deliverable_prefixes:
            tokens.pop(0)
        factual_phrase = " ".join(tokens)
        if len(tokens) >= 2 and factual_phrase.lower() != "new website":
            add_if_valid(f"Build a {factual_phrase}", factual_phrase)
            if "website" in factual_phrase.lower():
                has_website_deliverable = True

    # Pattern 1b: High-level website/app deliverable even when modified by "new" or a subjective adjective
    # Handles: "I need a new website", "I need a modern website", "We need a professional website",
    # "I run a small yoga studio and need a new website", "We do not need a website, we need a mobile app."
    if not has_website_deliverable:
        high_level_re = re.compile(
            r"\b(?:(?:I|we)\s+(?:run\s+(?:a|an|the)?\s*(?P<biz>[A-Za-z0-9\s&-]{2,45}?)\s+and\s+)?)?"
            r"(?P<verb>need|want|require|build|create|develop|rebuild|redesign|replace|looking\s+for)\s+(?:a|an|the)?\s*"
            r"(?:(?:modern|clean|professional|beautiful|sleek|simple|fast|attractive|nice|great|proper|energetic|premium)\s+)*"
            r"(?P<deliv>(?:new\s+)?(?:website|web\s+app|web\s+application|landing\s+page|online\s+store|portfolio|portal|dashboard|mobile\s+app))\b",
            re.IGNORECASE,
        )
        for m_hl in high_level_re.finditer(text):
            if _is_negated_or_existing(m_hl.start("verb")):
                continue
            deliv_phrase = _clean_phrase(m_hl.group("deliv"))
            biz = _clean_phrase(m_hl.group("biz") or "")
            if biz:
                req = f"Build a {deliv_phrase} for a {biz}"
            else:
                req = f"Build a {deliv_phrase}"
            add_if_valid(req, deliv_phrase)
            has_website_deliverable = True
            break
        if not has_website_deliverable:
            # Handle declarative delivery references like "The website should be ready within 10 days."
            # Never matches existing-site complaints like "Our old website is slow and ugly."
            subj_web = re.search(
                r"\b((?:the|our|my)\s+(?:website|web\s+app|online\s+store|portal))\s+"
                r"(?:should\s+(?:be\s+(?:ready|live|launched|built|completed)|launch|go\s+live)|"
                r"must\s+(?:go\s+live|be\s+ready|launch)|"
                r"needs?\s+to\s+(?:be\s+(?:ready|live|launched|built|completed)|launch|go\s+live)|"
                r"will\s+be\s+ready|is\s+needed)\b",
                text,
                re.IGNORECASE,
            )
            if subj_web and not _is_negated_or_existing(subj_web.start()):
                add_if_valid("Build a website", subj_web.group(1))
                has_website_deliverable = True

    # Pattern 2: Explicit capability statements
    capability_re = re.compile(
        r"\b((?:customers|users|visitors|clients|members|admins|staff|buyers|patients|students)\s+"
        r"(?:should\s+be\s+able\s+to|must\s+be\s+able\s+to|need\s+to\s+be\s+able\s+to|can|will\s+be\s+able\s+to)\s+"
        r"[^.!?\n]{3,90}?)(?=[.!?\n]|$)",
        re.IGNORECASE,
    )
    for match in capability_re.finditer(text):
        phrase = _clean_phrase(match.group(1))
        req = phrase[0].upper() + phrase[1:]
        add_if_valid(req, phrase)

    # Pattern 3: Explicit feature/section inclusion
    explicit_action_re = re.compile(
        r"\b((?:show|display|list|showcase|feature|include|have|add)\s+(?:our|my|the|a)?\s*"
        r"(?:[A-Za-z0-9&-]+\s+){0,4}(?:products?|menu|services?|portfolio|gallery|contact\s+form|"
        r"hours|location|pricing|team|testimonials|catalog|photos?|images?))\b",
        re.IGNORECASE,
    )
    for match in explicit_action_re.finditer(text):
        phrase = _clean_phrase(match.group(1))
        if any(phrase.lower() in existing_phrase.lower() for _, existing_phrase in confirmed):
            continue
        req = phrase[0].upper() + phrase[1:]
        add_if_valid(req, phrase)

    # Pattern 3b: Explicit functional actions even when one detail is pending
    functional_action_re = re.compile(
        r"\b(contact\s+form\s+(?:should|must|will|needs\s+to)\s+(?:email|send\s+(?:an?\s+)?email\s+to)\s+(?:me|us|the\s+client))\b",
        re.IGNORECASE,
    )
    for match in functional_action_re.finditer(text):
        phrase = _clean_phrase(match.group(1))
        add_if_valid("Contact form that emails the client", phrase)

    # Pattern 3c: Explicit CSV reports/exports, analytics dashboards, online appointment booking, and backend APIs
    explicit_artifact_re = re.compile(
        r"\b("
        r"csv\s+(?:exports?|reports?|sales\s+reports?|downloads?)|"
        r"export\s+(?:data\s+|reports?\s+)?to\s+csv|"
        r"(?:analytics|reporting|sales|admin|executive)?\s*dashboards?|"
        r"online\s+appointment\s+booking|"
        r"(?:fastapi|rest|graphql|backend)\s+(?:api|microservice|service)(?:\s+with\s+[^.!?\n,;]{3,45})?"
        r")\b",
        re.IGNORECASE,
    )
    for match in explicit_artifact_re.finditer(text):
        if _is_negated_or_existing(match.start()):
            continue
        phrase = _clean_phrase(match.group(1))
        if any(phrase.lower() in existing_phrase.lower() for _, existing_phrase in confirmed):
            continue
        req = phrase[0].upper() + phrase[1:]
        add_if_valid(req, phrase)

    # Pattern 4: Generic explicit need fallback if nothing matched yet
    if not confirmed:
        fallback_need_re = re.compile(
            r"\b(?:I\s+need|We\s+need|Need|Looking\s+for|Build|Create|Develop)\s+(?:a|an|the)?\s*([^.!?\n]{4,80}?)(?=[.!?\n]|$)",
            re.IGNORECASE,
        )
        for match in fallback_need_re.finditer(text):
            if _is_negated_or_existing(match.start()):
                continue
            phrase = _clean_phrase(match.group(1))
            if not _overlaps_any(match.start(1), match.end(1), unclear_spans):
                add_if_valid(f"Deliver: {phrase}", phrase)

    return confirmed


# Generic structural promise detection (zero hardcoded names or test phrases).
# Matches grammatical structures where a person, team, or role promises to provide,
# send, share, give, email, confirm, or get back with something later.
_PROMISE_NON_HUMAN_SUBJECTS: frozenset[str] = frozenset({
    "site", "website", "app", "application", "system", "form", "page", "pages",
    "button", "server", "api", "tool", "script", "plugin", "portal", "platform",
    "store", "shop", "dashboard", "users", "user", "customers", "customer",
    "students", "student", "visitors", "visitor", "buyers", "buyer",
    "patients", "patient", "members", "member", "it", "this", "that", "which",
    "contact", "checkout", "booking", "payment",
})

_PROMISE_SUBJECT_RE = (
    r"(?P<subj>"
    r"I'll|[Ww]e'll|[Tt]hey'll|[Hh]e'll|[Ss]he'll|"
    r"(?:I|[Ww]e|[Hh]e|[Ss]he|[Tt]hey)\s+will|"
    r"(?:[Mm]y|[Oo]ur|[Tt]he)\s+(?P<role>[A-Za-z]{2,20}(?:\s+[A-Za-z]{2,20}){0,2})\s+will|"
    r"(?P<name>[A-Z][a-z]{1,24})\s+will"
    r")"
)

_PROMISE_VERB_RE = (
    r"(?:share(?:\s+with)?|send|provide|give(?:\s+you|\s+us)?|email|forward|"
    r"confirm|supply|upload|pass\s+along|get\s+back\s+(?:to\s+(?:you|us)\s+)?with)"
)

_GENERIC_PROMISE_PATTERNS: list[re.Pattern[str]] = [
    # 1. Relative-clause deferred noun: "the address <someone> will share", "the address I give you"
    re.compile(
        r"\b(?:the\s+(?:[a-z]+\s+){0,2}(?:address|email|link|url|details?|list|files?|assets?|"
        r"credentials?|domain|copy|content|photos?|images?|logo|info|information))\s+"
        r"(?:that\s+)?(?:(?P<rel_subj>I|we|he|she|they|(?:my|our|the)\s+[a-z]{2,24}(?:\s+[a-z]{2,24})?|[A-Z][a-z]{1,24})\s+"
        r"(?:(?:will|'ll)\s+)?"
        r"(?:share(?:\s+with)?|send|provide|give|email|confirm|forward)(?:\s+(?:you|us))?)\b",
        re.IGNORECASE,
    ),
    # 2. Subject + future promise verb + promised object: "<someone> will send/share/email/confirm <thing>"
    re.compile(
        rf"\b{_PROMISE_SUBJECT_RE}\s+{_PROMISE_VERB_RE}\s+"
        r"(?:(?:you|us)\s+)?(?P<obj>[^.!?\n,;]{2,80}?)(?=[.!?\n,;]|$)",
    ),
    # 3. Passive / explicit deferred markers: "to be provided", "will be shared later"
    re.compile(
        r"\b(?:[a-z]+\s+){0,3}(?:to\s+be\s+(?:provided|shared|sent|confirmed|supplied)(?:\s+later)?|"
        r"will\s+be\s+(?:provided|shared|sent|confirmed|supplied)\s+"
        r"(?:later|soon|shortly|tomorrow|next\s+week|on\s+(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)))\b",
        re.IGNORECASE,
    ),
]


def _classify_promise_phrase(phrase: str) -> tuple[str, str, str]:
    """Build (requirement, explanation, focused_question) generically from a promise phrase."""
    lower = phrase.lower()
    if any(k in lower for k in ("credential", "api key", "secret", "token", "access")):
        return (
            "System credentials or access pending delivery",
            "Integration setup and testing are blocked until the promised credentials or access details are provided.",
            "Which system credentials or access details are needed, and when will they be shared?",
        )
    if any(k in lower for k in ("email", "address")) and not any(k in lower for k in ("brand", "logo", "photo", "list", "domain")):
        return (
            "Recipient email address pending client input",
            "The contact workflow cannot be configured and tested until the destination email address is supplied.",
            "Which email address should contact-form messages go to?",
        )
    if "domain" in lower:
        return (
            "Domain confirmation pending client input",
            "Launch DNS configuration cannot be completed until the final domain name is confirmed.",
            "Which domain name should be used, and when will it be confirmed?",
        )
    if any(k in lower for k in ("logo", "brand", "photo", "image", "kit", "asset")):
        assets: list[str] = []
        if "logo" in lower:
            assets.append("the logo")
        if "brand kit" in lower:
            assets.append("the brand kit")
        if any(k in lower for k in ("photo", "image")):
            assets.append("the photos")
        if not assets:
            assets.append("the assets")
        joined = " and ".join(assets) if len(assets) <= 2 else ", ".join(assets[:-1]) + f" and {assets[-1]}"
        has_exact_date = bool(
            re.search(
                r"\b(?:\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*|"
                r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2})\b",
                phrase,
                re.IGNORECASE,
            )
        )
        q_str = (
            f"In what format will you send {joined}?"
            if has_exact_date
            else f"In what format and by when will you send {joined}?"
        )
        return (
            "Client-supplied visual/brand assets pending delivery",
            "Design and layout implementation depend on receiving the promised files in usable format.",
            q_str,
        )
    if any(k in lower for k in ("content", "copy", "text", "list", "catalog")):
        return (
            "Client-supplied content or list pending delivery",
            "Page assembly and QA are blocked until the promised content arrives in usable format.",
            f'In what format will the material mentioned in "{phrase}" be provided?',
        )
    return (
        "Promised client input pending delivery",
        "Project work or configuration depending on this promised item is blocked until it is received.",
        f'What exact details will be provided for "{phrase}"?',
    )


def detect_pending_dependency_promises(text: str) -> list[tuple[int, int, str, str, str, str]]:
    """Detect generic client/third-party promises to provide, send, share, or confirm something later."""
    found: list[tuple[int, int, str, str, str, str]] = []
    claimed: list[tuple[int, int]] = []

    for pattern in _GENERIC_PROMISE_PATTERNS:
        for match in pattern.finditer(text):
            # Exclude non-human subjects (e.g. "The site will send emails", "The form will share...")
            role = (match.groupdict().get("role") or "").strip().lower()
            name = (match.groupdict().get("name") or "").strip().lower()
            rel_subj = (match.groupdict().get("rel_subj") or "").strip().lower()
            role_last = role.split()[-1] if role else ""
            if role in _PROMISE_NON_HUMAN_SUBJECTS or role_last in _PROMISE_NON_HUMAN_SUBJECTS or name in _PROMISE_NON_HUMAN_SUBJECTS:
                continue
            if rel_subj:
                rel_last = rel_subj.split()[-1]
                if rel_last in _PROMISE_NON_HUMAN_SUBJECTS:
                    continue

            start, end = match.start(), match.end()
            phrase = match.group(0).strip(" \t\r\n.,;:")
            if not phrase or len(phrase) < 6:
                continue
            adj_start = text.find(phrase, start)
            if adj_start == -1:
                continue
            adj_end = adj_start + len(phrase)
            if _overlaps_any(adj_start, adj_end, claimed):
                continue
            claimed.append((adj_start, adj_end))
            req, explanation, q_text = _classify_promise_phrase(phrase)
            found.append((adj_start, adj_end, phrase, req, explanation, q_text))

    found.sort(key=lambda item: item[0])
    return found


def _extract_missing_decisions(
    text: str,
    *,
    has_visual_subjective_unclear: bool = False,
) -> list[tuple[str, str, str]]:
    """Return neutral, context-aware, single-decision missing items without assuming industry conventions."""
    lower = text.lower()
    ctx = detect_project_context(text)
    is_new_web_project = ctx.is_web_project and not ctx.is_existing_website and not ctx.is_backend_only
    missing: list[tuple[str, str, str]] = []

    # 1. Project budget (only when no explicit INR or international budget is present)
    if not has_explicit_budget(text):
        missing.append(
            (
                "Project budget",
                "Without a budget range, the proposal may over-engineer features or require re-scoping after work begins.",
                "What is your target budget range for this project?",
            )
        )

    # 2. Required website pages (only for NEW web projects when pages aren't explicitly listed)
    if is_new_web_project:
        if not re.search(
            r"\b(?:\d+-?page|pages?\s*:|home\s*,\s*about|home\s+page|about\s+page|contact\s+page|sitemap)\b",
            lower,
        ):
            missing.append(
                (
                    "Required website pages",
                    "Each additional page adds design, layout, and QA work, directly changing both timeline and estimate.",
                    "Which exact pages should be included in the initial launch?",
                )
            )

    # 3. Neutral core functionality scope (never assume booking/payments/schedules for studios or shops)
    if is_new_web_project:
        has_explicit_interactivity = bool(
            re.search(
                r"\b(?:static\s+only|informational\s+only|brochure\s+site|contact\s+form|"
                r"order(?:ing)?|cart|checkout|booking|login)\b",
                lower,
            )
        )
        if not has_explicit_interactivity:
            missing.append(
                (
                    "Core website functionality",
                    "Interactive features add backend, security, and testing hours compared to a static informational site.",
                    "Should the website be informational only, or do you need any interactive features?",
                )
            )

    # 4. Login capabilities (skip when admin login is already covered by its Hidden Scope item)
    if re.search(r"\b(?:login|sign\s*in|account|auth)\b", lower):
        if not re.search(
            r"\b(?:admin\s+login|password\s+reset|oauth|google\s+login|role|admin\s+only|registration)\b",
            lower,
        ):
            missing.append(
                (
                    "Expected login capabilities",
                    "Adding full registration, password recovery, and roles instead of basic access can double backend effort.",
                    "Who needs to log in (customers, staff, or admin), and what should they access?",
                )
            )

    # 5. Hosting & Domain ONLY for new web/launch projects (never for existing sites or backend-only APIs)
    if is_new_web_project:
        if not ctx.has_existing_infrastructure:
            missing.append(
                (
                    "Website hosting",
                    "Hosting choice changes build configuration, form-handling options, and ongoing monthly fees for the client.",
                    "Do you already have a hosting provider, or should we recommend one?",
                )
            )

        if not ctx.has_existing_domain:
            missing.append(
                (
                    "Domain name and DNS",
                    "Missing domain ownership or DNS access on launch day will prevent pointing the live site to your URL on schedule.",
                    "Do you already own a domain name, and who will manage its DNS?",
                )
            )
    elif ctx.is_backend_only:
        # Context-appropriate backend Missing items (never frontend/pages/domain)
        if not ctx.has_existing_infrastructure:
            missing.append(
                (
                    "Deployment environment",
                    "Knowing where the backend service will run determines packaging, environment setup, and deployment effort.",
                    "Where should this backend service be deployed (for example, your existing cloud account or a managed server)?",
                )
            )
        if not re.search(r"\b(?:auth|api\s+key|jwt|oauth|token|internal\s+network|public\s+api)\b", lower):
            missing.append(
                (
                    "API authentication method",
                    "Leaving authentication unspecified can delay security setup and integration testing.",
                    "How should callers authenticate with the API (for example, API keys, OAuth, or internal network only)?",
                )
            )

    # 6. Content ownership (skip for backend-only projects, existing-site speed/fix tasks, or if client already sends content)
    if not ctx.is_backend_only and not ctx.is_existing_website and not re.search(
        r"\b(?:send\s+(?:the\s+|our\s+|my\s+)?(?:content|copy|photos?)|provide\s+(?:the\s+)?content|copywriting)\b",
        lower,
    ):
        missing.append(
            (
                "Content ownership",
                "If copywriting or photography falls on the developer instead of the client, both project cost and delivery time increase.",
                "Will you supply the finished text and photos, or should I handle content creation?",
            )
        )

    # 7. Design direction (skip for backend-only, existing sites, or when logo/brand or visual subjective adjectives already exist)
    if (
        not ctx.is_backend_only
        and not ctx.is_existing_website
        and not has_visual_subjective_unclear
        and not re.search(
            r"\b(?:logo|brand(?:\s+guide|ing)?|figma|mockup|wireframe|design\s+system)\b", lower
        )
    ):
        missing.append(
            (
                "Design direction",
                "Creating branding and custom visual design from scratch adds significant design hours compared to following existing guidelines.",
                "Do you have a logo, colours or brand guidelines I should follow?",
            )
        )

    # 8. Post-launch maintenance (when not stated)
    if not re.search(r"\b(?:maintain|maintenance|ongoing\s+support|updates?\s+after\s+launch|manage\s+updates?)\b", lower):
        missing.append(
            (
                "Post-launch maintenance",
                "Unclear ownership of post-launch updates can cause unexpected ongoing support expectations.",
                "Who will handle updates and technical maintenance after delivery?",
            )
        )

    return missing[:5]


def analyze_with_fallback(text: str) -> RawAnalysisOutput:
    """Run deterministic rule-based analysis returning RawAnalysisOutput."""
    unclear_items: list[RawUnclearItem] = []
    questions: list[RawQuestionItem] = []
    claimed_unclear_spans: list[tuple[int, int]] = []
    unclear_idx = 1
    question_idx = 1

    # 1. Contradictions FIRST (highest priority; ONE consolidated question per conflict group)
    contradiction_groups = _extract_contradiction_groups(text)
    for group in contradiction_groups:
        group_item_ids: list[str] = []
        for start, end, phrase, req, explanation in group.items:
            item_id = f"U{unclear_idx}"
            unclear_idx += 1
            group_item_ids.append(item_id)
            unclear_items.append(
                RawUnclearItem(
                    id=item_id,
                    requirement=req,
                    evidence_phrase=phrase,
                    ambiguity_tag="Contradiction",
                    explanation=explanation,
                )
            )
            claimed_unclear_spans.append((start, end))

        if group_item_ids:
            questions.append(
                RawQuestionItem(
                    id=f"Q{question_idx}",
                    question=group.question,
                    related_item_id=group_item_ids[0],
                    related_item_ids=group_item_ids,
                    priority=1,
                    reason=group.reason,
                    category="Contradiction",
                )
            )
            question_idx += 1

    # 2. Hidden Scope Multipliers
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
                    related_item_ids=[item_id],
                    priority=2,
                    reason=explanation,
                    category="Hidden Scope Multiplier",
                )
            )
            question_idx += 1

            # When a single phrase covers both booking and payment (e.g. "book classes online and pay"),
            # also add a payment Hidden Scope Multiplier citing the FULL phrase (never bare "and pay").
            if req == "Booking capability" and re.search(r"\band\s+pay\b", phrase, re.IGNORECASE):
                pay_id = f"U{unclear_idx}"
                unclear_idx += 1
                pay_expl = "Payment handling requires choosing a payment provider, supported methods, receipts, and refund rules."
                unclear_items.append(
                    RawUnclearItem(
                        id=pay_id,
                        requirement="Payment capability",
                        evidence_phrase=phrase,
                        ambiguity_tag="Hidden Scope Multiplier",
                        explanation=pay_expl,
                    )
                )
                questions.append(
                    RawQuestionItem(
                        id=f"Q{question_idx}",
                        question="Which payment provider and payment methods (such as UPI, cards, or bank transfer) should be integrated?",
                        related_item_id=pay_id,
                        related_item_ids=[pay_id],
                        priority=2,
                        reason=pay_expl,
                        category="Hidden Scope Multiplier",
                    )
                )
                question_idx += 1

    # 3. Missing Metrics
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
                    related_item_ids=[item_id],
                    priority=3,
                    reason=explanation,
                    category="Missing Metric",
                )
            )
            question_idx += 1

    # 3b. Pending Dependencies (generic structural promise detector)
    seen_dep_phrases: set[str] = set()
    for start, end, phrase, req, explanation, q_text in detect_pending_dependency_promises(text):
        if _overlaps_any(start, end, claimed_unclear_spans):
            continue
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
                related_item_ids=[item_id],
                priority=4,
                reason=explanation,
                category="Pending Dependency",
            )
        )
        question_idx += 1

    # 4. Subjective Adjectives (grouped adjacent aesthetic terms + deduplicated visual questions)
    seen_subj_phrases: set[str] = set()
    has_visual_subjective = False
    visual_adj_ids: list[str] = []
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
            is_usability_phrase = bool(
                re.search(r"\b(?:user-?friendly|intuitive\s+(?:design|interface|ui|ux|experience|navigation)|simple\s+to\s+use|easy\s+to\s+use)\b", phrase, re.IGNORECASE)
            )
            is_visual = bool(re.search(_VISUAL_ADJ_WORD, phrase, re.IGNORECASE)) and not is_usability_phrase
            if is_visual:
                has_visual_subjective = True
                visual_adj_ids.append(item_id)
            else:
                questions.append(
                    RawQuestionItem(
                        id=f"Q{question_idx}",
                        question=q_text,
                        related_item_id=item_id,
                        related_item_ids=[item_id],
                        priority=5,
                        reason=explanation,
                        category="Subjective Adjective",
                    )
                )
                question_idx += 1

    if visual_adj_ids:
        adj_phrases = [
            u.evidence_phrase for u in unclear_items if u.id in visual_adj_ids
        ]
        summary_phrase = ", ".join(adj_phrases)
        questions.append(
            RawQuestionItem(
                id=f"Q{question_idx}",
                question=f'Do you have brand guidelines or 2–3 reference websites matching the "{summary_phrase}" style you want?',
                related_item_id=visual_adj_ids[0],
                related_item_ids=visual_adj_ids,
                priority=5,
                reason="Without concrete visual references or brand guidelines, the first design pass may miss your taste and require unpaid revision rounds.",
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

    # 6. Missing decisions (neutral, no project-type assumptions, max 5; pipeline enforces question cap)
    missing_items: list[RawMissingItem] = []
    for idx, (decision, why_it_matters, q_text) in enumerate(
        _extract_missing_decisions(text, has_visual_subjective_unclear=has_visual_subjective)[:5],
        start=1,
    ):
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
                related_item_ids=[m_id],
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
