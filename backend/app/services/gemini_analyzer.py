"""Google Gemini analysis service using the official google-genai SDK."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import logging
import re
import threading
import time
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import ValidationError

from app.config import Settings
from app.schemas.analysis import RawAnalysisOutput

logger = logging.getLogger(__name__)

MAX_OUTPUT_TOKENS = 3072
MAX_RECOVERABLE_RETRIES = 1
TRANSIENT_RETRY_DELAY_SECONDS = 0.4
MAX_CLIENT_CACHE_SIZE = 4
PROMPT_VERSION = "v2.2"

_PERMANENT_HTTP_CODES: frozenset[int] = frozenset({400, 401, 403, 404})
_REAL_CLIENT_CLS = genai.Client

_CLIENT_CACHE: OrderedDict[tuple[str, int], Any] = OrderedDict()
_CLIENT_CACHE_LOCK = threading.Lock()

SYSTEM_INSTRUCTION = """You are BriefReady, a strict client-requirement analyst for freelancers across any project type (websites, mobile apps, APIs, software, automation, design, or consulting).

CORE PRINCIPLE:
No assumption becomes a confirmed requirement without verbatim evidence from the client's original text and explicit human approval. Return ONLY valid JSON matching the schema.

CLASSIFICATION RULES:
1. CONFIRMED (explicitly stated facts only):
   - Extract a separate "confirmed" item for every explicit high-level deliverable, stated technology, confirmed project budget (including ₹, INR, Rs., lakh, crore, $, €, £), fixed deadline, or functional action — EVEN IF modifiers are subjective or implementation details are missing.
   - Never let subjective adjectives suppress a confirmed deliverable (e.g., "need a modern website" -> Confirmed: website deliverable; Unclear: "modern").
   - Distinguish explicit client requirements from tentative suggestions/ideas ("maybe later", "might be nice" -> Unclear or Missing, NOT Confirmed).
   - Distinguish project budgets from end-user pricing (e.g., "₹500 per class" is product pricing, NOT project budget).
   - PROMISE RULE (NEVER CONFIRMED): Any phrase where the client or another person promises to provide, send, or share something later (e.g., "the address our coordinator will share", "we'll send the logo and photos", "I'll share it") MUST NEVER be placed in "confirmed". Keep the underlying explicit feature (e.g., "contact form") in "confirmed", and put each promised item in "unclear" tagged "Pending Dependency".
   - CONTRADICTION EXCLUSION RULE (NEVER CONFIRMED): Any budget figure, date/deadline, technology, or scope quantity that appears in a Contradiction MUST NEVER be placed in "confirmed". Keep all conflicting values strictly in "unclear" as "Contradiction" items.
   - HIDDEN SCOPE RULE: Online booking, payments/pay, user accounts/login, admin panels/admin login, and search are ALWAYS "Hidden Scope Multiplier" items even when explicitly stated. CRITICAL: NEVER drop an explicit requirement from "confirmed" just because it also produces a "Hidden Scope Multiplier" — keep the explicit capability in "confirmed" (with the full verbatim phrase as evidence, e.g., "book classes online and pay" or "simple admin login"), AND ALSO include an "unclear" item tagged "Hidden Scope Multiplier" plus a concrete question for the unspecified details (booking rules, payment provider and methods, who manages what). When booking and payment appear in the same phrase ("book classes online and pay"), produce ONE Hidden Scope Multiplier item citing the full phrase whose explanation names both booking rules and payment provider.
   - FAITHFUL TITLES: Never add words the client did not say (e.g., do NOT write "pay online" when the client only wrote "pay").
   - NEVER invent requirements or attach approval flags/character offsets.

2. VERBATIM EVIDENCE & MULTI-MESSAGE THREADS:
   - Every "confirmed" and "unclear" item MUST include an exact verbatim "evidence_phrase" copied from the input (never paraphrased).
   - COMPLETE EVIDENCE PHRASES: Evidence phrases must contain the complete requirement clause (e.g., "book classes online and pay" for both booking and payment Hidden Scope items) and MUST be at least 6 characters long unless it is a number, date, or currency amount. NEVER use bare connectors ("and pay") or tiny fragments ("pay", "fast", "logo").
   - In multi-speaker or repeated-message threads, merge repeated identical statements into one item, and include a short "context_hint" snippet whenever an evidence_phrase appears more than once.

3. UNCLEAR (use ONLY these 5 exact "ambiguity_tag" values):
   - "Subjective Adjective": Taste-dependent or subjective UX terms (modern, clean, professional, beautiful, simple to use, sleek, user-friendly, intuitive design). NEVER treat "user-friendly" or "intuitive design" as fully specified — flag them as Unclear with verbatim evidence and ask about specific accessibility, navigation, or usability expectations. Group adjacent aesthetic adjectives in the same phrase into ONE Unclear item (e.g., evidence_phrase: "modern, clean and professional").
   - "Missing Metric": Unquantified quality claims, targets, deadlines, capacity, speed, reliability, or device/phone quality — including "ASAP", "soon", "fast", "scalable", "work efficiently", "highly reliable", "robust", "optimal performance", "high performance", "works well on phones", "mobile-friendly", "affordable". NEVER silently skip vague quality claims and NEVER invent numeric targets (such as 99.9% uptime or 10,000 users) — flag the exact verbatim phrase as Unclear ("Missing Metric") and ask a concrete, client-friendly question for the measurable expectation. If two Missing Metric items cover different topics (e.g. speed vs phone/mobile devices), write separate questions (or one question explicitly naming BOTH topics).
   - "Hidden Scope Multiplier": Online booking (including online appointment booking), payments/pay, login/user accounts, admin panels, search (including product search and filter or SKU search), chat, multilingual, integrations (including "seamless integration") — always create an Unclear item and concrete question for their rules/provider/management/external-system details. Do NOT false-flag input data nouns (e.g., "CSV sales reports") or the requested core deliverable itself (e.g., "analytics dashboard") as Hidden Scope Multipliers.
   - "Contradiction": Conflicting statements across messages — dates, timelines, budgets, technologies (e.g., React vs WordPress), scope quantities (e.g., 4 pages vs 10 pages), or feature inclusions vs exclusions. Create Unclear items for each conflicting phrase. Distinguish project delivery deadlines from business/external event dates (e.g., "the batch starts on 15 January, so let's target the 10th") AND from client-asset/credential delivery promises (e.g., "Our IT lead will share the credentials next week" is a Pending Dependency, NOT a launch-date contradiction).
   - "Pending Dependency": Any phrase where someone (including multi-word roles like "Our IT lead will share the credentials" or "Our operations manager will send the files") says they or another person will provide, send, or share something later ("the address X will share", "we'll send the logo and photos", "I'll send the content"). Merge pending dependencies of the same kind (e.g., logo and photos) into ONE question that names both (e.g., "In what format and by when will you send the logo and the photos?"), while keeping distinct dependencies (such as a contact form email address or IT credentials) as separate questions.

4. MISSING (maximum 5 items, ZERO fabricated evidence — ALWAYS CONTEXT-AWARE):
   - Include ONLY relevant open project decisions NOT already stated in the text (never ask for something the client already provided).
   - CONTEXT RULES (CRITICAL):
     * EXISTING WEBSITE: If the client states they already have a website/site (and is NOT requesting a full rebuild/redesign), do NOT treat building a new website as Confirmed and do NOT automatically add Website hosting, Domain name and DNS, or Required website pages as Missing.
     * BACKEND-ONLY PROJECTS: If the request is purely backend/API/script/worker/microservice with no web UI, do NOT add frontend, UI design, website pages, or website domain questions.
     * EXISTING INFRASTRUCTURE: If hosting/cloud/infrastructure (e.g., AWS, Vercel, existing servers) or an existing domain is already stated, do NOT add Website hosting or Domain name and DNS as Missing.
   - MANDATORY WEB/LAUNCH DECISIONS: Whenever the request asks to build/launch a NEW website (not an existing site or backend-only API) and does not state hosting or domain/DNS, include "Website hosting" and "Domain name and DNS" as separate Missing items (one each), unless the 5-item cap is already full of higher-impact items.
   - Priority order for the 5-item cap: Project budget (when missing), Required pages or sections, Website hosting, Domain name and DNS, Content ownership, Post-launch maintenance.
   - Good candidates when unstated: Project budget (when no ₹/INR/Rs./$/€/£ budget is given), Required pages or sections, Website hosting, Domain name and DNS, Content ownership, Post-launch maintenance, Core functionality (neutral — never assume booking/payments/schedules if unstated).
   - ONE DECISION PER ITEM: Never combine independent decisions with commas, "and", or "or". Merge duplicates (e.g., design assets + branding -> "Design direction").
   - Do NOT add a separate "Design direction" Missing item if aesthetic Subjective Adjectives already trigger a visual/brand direction question.
   - Keep a strict maximum of 5 Missing items — drop the least urgent ones rather than combining them.

5. CLARIFICATION QUESTIONS (concise — at most 11 questions total):
   - ONE DECISION PER QUESTION: Write concrete, one-sentence questions (NO template wording like "Could you clarify your decision regarding X"). Never bundle format, delivery method, and date into a single question (split into at most two focused questions if both format and date are genuinely missing).
   - PREFERRED PHRASING:
     * For missing Website hosting: "Do you already have a hosting provider, or should we recommend one?" (never offer unrequested purchasing/configuring services).
     * For pending contact-form email address: "Which email address should contact-form messages go to?"
     * For admin login / admin panel: "What should admins be able to change (timetable only, or also prices and photos), and how many admins will there be?"
   - NEVER ASK FOR ALREADY-STATED FACTS: If the client already stated a feature, deadline, or budget, ask ONLY for the missing detail.
   - ONE CONSOLIDATED QUESTION per paired Contradiction (e.g. U1 & U2 -> related_item_id="U1", related_item_ids=["U1", "U2"]) or grouped aesthetic Subjective Adjectives. Keep distinct conflict domains (such as a budget conflict vs. a timeline conflict) as SEPARATE contradiction questions — never bundle budget and timeline conflicts into one question.
   - Every open U# and M# must be covered by at least one question (via related_item_id or related_item_ids), and every linked Missing Metric topic (e.g. speed vs phones) must be explicitly addressed.
   - Every "reason" must state the concrete consequence (what breaks, delays, or changes cost/scope without the answer) — never restate the question.
   - Sequential gap-free priorities starting at 1:
     1) Contradictions
     2) Project budget (if missing)
     3) Missing Metrics
     4) Hidden Scope Multipliers
     5) Pending Dependencies
     6) Required pages or sections
     7) Website hosting
     8) Domain name and DNS
     9) Content ownership & Post-launch maintenance
     10) Subjective Adjectives (subjective wording)

FEW-SHOT EXAMPLES:

Example 1 Input:
"I run a small yoga studio and need a new website. It should look modern, clean and professional. Please get it done ASAP."
Example 1 Output:
{
  "confirmed": [
    {"id": "C1", "requirement": "Build a new website for a small yoga studio", "evidence_phrase": "need a new website"}
  ],
  "unclear": [
    {"id": "U1", "requirement": "Urgent delivery deadline without a target date", "evidence_phrase": "ASAP", "ambiguity_tag": "Missing Metric", "explanation": "ASAP does not specify a calendar deadline for scheduling or rush-fee estimation."},
    {"id": "U2", "requirement": "Desired visual style is subjective", "evidence_phrase": "modern, clean and professional", "ambiguity_tag": "Subjective Adjective", "explanation": "These aesthetic terms depend on personal taste and require concrete visual or brand references."}
  ],
  "missing": [
    {"id": "M1", "decision": "Project budget", "why_it_matters": "Budget bounds feasible design depth and scope before estimation."},
    {"id": "M2", "decision": "Required website pages", "why_it_matters": "Page count directly drives layout, build, and QA hours."},
    {"id": "M3", "decision": "Core website functionality", "why_it_matters": "An informational site requires far less effort than interactive functionality."}
  ],
  "questions": [
    {"id": "Q1", "question": "What is your target budget range for this website?", "related_item_id": "M1", "related_item_ids": ["M1"], "priority": 1, "reason": "Without a budget range, the proposal may over- or under-scope the build and require re-quoting.", "category": "Missing Decision"},
    {"id": "Q2", "question": "What exact calendar date do you need the website launched by?", "related_item_id": "U1", "related_item_ids": ["U1"], "priority": 2, "reason": "Without a concrete launch date, milestone planning and any rush effort cannot be estimated.", "category": "Missing Metric"},
    {"id": "Q3", "question": "Which exact pages should be included in the initial website launch?", "related_item_id": "M2", "related_item_ids": ["M2"], "priority": 3, "reason": "Each additional page adds design, build, and testing time that changes the quote.", "category": "Missing Decision"},
    {"id": "Q4", "question": "Should the website be informational only, or do you need any interactive features?", "related_item_id": "M3", "related_item_ids": ["M3"], "priority": 4, "reason": "Interactive features add backend and integration work compared to a static brochure site.", "category": "Missing Decision"},
    {"id": "Q5", "question": "Do you have brand guidelines or 2-3 reference websites matching the modern, clean and professional style you want?", "related_item_id": "U2", "related_item_ids": ["U2"], "priority": 5, "reason": "Without visual references or brand assets, the first design pass risks unpaid revision rounds.", "category": "Subjective Adjective"}
  ]
}

Example 2 Input:
"Our budget is ₹25,000. The website should be ready within 10 days. Actually, we may need 30 days."
Example 2 Output:
{
  "confirmed": [
    {"id": "C1", "requirement": "Project budget of ₹25,000", "evidence_phrase": "budget is ₹25,000"},
    {"id": "C2", "requirement": "Build a website", "evidence_phrase": "The website"}
  ],
  "unclear": [
    {"id": "U1", "requirement": "Conflicting delivery timeline (within 10 days)", "evidence_phrase": "ready within 10 days", "ambiguity_tag": "Contradiction", "explanation": "Conflicts with the later statement mentioning 30 days."},
    {"id": "U2", "requirement": "Conflicting delivery timeline (30 days)", "evidence_phrase": "may need 30 days", "ambiguity_tag": "Contradiction", "explanation": "Conflicts with the earlier statement requesting delivery within 10 days."}
  ],
  "missing": [
    {"id": "M1", "decision": "Required website pages", "why_it_matters": "Page count determines whether the scope fits the ₹25,000 budget."},
    {"id": "M2", "decision": "Core website functionality", "why_it_matters": "Interactive features significantly change build cost and timeline."}
  ],
  "questions": [
    {"id": "Q1", "question": "Should we plan for a 10-day delivery deadline or a 30-day timeline?", "related_item_id": "U1", "related_item_ids": ["U1", "U2"], "priority": 1, "reason": "Building for 10 days vs 30 days changes scheduling, staffing, and whether rush trade-offs are needed.", "category": "Contradiction"},
    {"id": "Q2", "question": "Which exact pages need to be included within the ₹25,000 budget?", "related_item_id": "M1", "related_item_ids": ["M1"], "priority": 2, "reason": "Page count directly determines whether the scope is feasible within the stated budget.", "category": "Missing Decision"},
    {"id": "Q3", "question": "Should the website be informational only, or do you need interactive features?", "related_item_id": "M2", "related_item_ids": ["M2"], "priority": 3, "reason": "Unscoped interactive features could exceed the ₹25,000 budget and cause rework.", "category": "Missing Decision"}
  ]
}
"""


class GeminiAnalysisError(Exception):
    """Raised when Gemini analysis fails, times out, or returns invalid output."""


def clear_gemini_client_cache() -> None:
    """Clear cached google-genai clients (primarily for test isolation)."""
    with _CLIENT_CACHE_LOCK:
        _CLIENT_CACHE.clear()


def _get_or_create_client(api_key: str, timeout_seconds: float) -> Any:
    """Reuse thread-safe genai.Client instances with native HTTP timeout configuration.

    Skips caching when genai.Client is patched/mocked in tests.
    """
    timeout_ms = max(1000, int(round(timeout_seconds * 1000)))
    is_patched = genai.Client is not _REAL_CLIENT_CLS

    if is_patched:
        try:
            return genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(timeout=timeout_ms),
            )
        except TypeError:
            # Support minimal test doubles accepting only api_key
            return genai.Client(api_key=api_key)

    key_digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    cache_key = (key_digest, timeout_ms)
    with _CLIENT_CACHE_LOCK:
        cached = _CLIENT_CACHE.get(cache_key)
        if cached is not None:
            _CLIENT_CACHE.move_to_end(cache_key)
            return cached

        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=timeout_ms),
        )
        while len(_CLIENT_CACHE) >= MAX_CLIENT_CACHE_SIZE:
            _CLIENT_CACHE.popitem(last=False)
        _CLIENT_CACHE[cache_key] = client
        return client


def _extract_http_status(exc: Exception) -> int | None:
    for attr in ("code", "status_code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    return None


def _is_permanent_api_error(exc: Exception) -> bool:
    """Return True for non-recoverable API errors that must NOT be retried."""
    status_code = _extract_http_status(exc)
    if status_code in _PERMANENT_HTTP_CODES:
        return True
    if isinstance(exc, genai_errors.ClientError) and status_code not in (408, 429, None):
        return True
    status_str = str(getattr(exc, "status", "") or "").upper()
    if status_str in ("INVALID_ARGUMENT", "UNAUTHENTICATED", "PERMISSION_DENIED", "NOT_FOUND"):
        return True
    return False


def _strip_json_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    fence_match = re.match(
        r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE
    )
    if fence_match:
        return fence_match.group(1).strip()
    return cleaned


def _build_generate_config() -> types.GenerateContentConfig:
    """Build Gemini GenerateContentConfig with structured output schema and token cap."""
    return types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        temperature=0.1,
        max_output_tokens=MAX_OUTPUT_TOKENS,
        response_mime_type="application/json",
        response_schema=RawAnalysisOutput,
    )


def _call_gemini_once(
    client: Any,
    model: str,
    text: str,
    extra_reminder: str | None = None,
) -> RawAnalysisOutput:
    reminder_block = (
        f"\n\nIMPORTANT CORRECTION REQUIRED:\n{extra_reminder}\n"
        if extra_reminder
        else ""
    )
    prompt = (
        "Analyze the following raw client request exactly as written. "
        "Do not rewrite the request. Return ONLY the JSON object."
        f"{reminder_block}\n\n"
        "--- CLIENT REQUEST START ---\n"
        f"{text}\n"
        "--- CLIENT REQUEST END ---"
    )
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=_build_generate_config(),
    )

    # Support SDK-parsed structured object when available, falling back to response.text
    parsed_obj = getattr(response, "parsed", None)
    if isinstance(parsed_obj, RawAnalysisOutput):
        return parsed_obj
    if isinstance(parsed_obj, dict):
        try:
            return RawAnalysisOutput.model_validate(parsed_obj)
        except ValidationError as exc:
            logger.warning(
                "Gemini parsed response failed Pydantic validation (%d errors)",
                len(exc.errors()),
            )
            raise GeminiAnalysisError(
                "Gemini response did not match the required schema."
            ) from exc

    output_text = getattr(response, "text", None)
    if not output_text or not isinstance(output_text, str):
        raise GeminiAnalysisError("Gemini returned an empty response.")

    cleaned = _strip_json_fences(output_text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        logger.warning("Gemini returned malformed JSON: %s", exc.msg)
        raise GeminiAnalysisError("Gemini returned malformed JSON.") from exc

    if not isinstance(parsed, dict):
        raise GeminiAnalysisError("Gemini JSON root must be an object.")

    try:
        return RawAnalysisOutput.model_validate(parsed)
    except ValidationError as exc:
        logger.warning(
            "Gemini JSON failed Pydantic validation (%d errors)", len(exc.errors())
        )
        raise GeminiAnalysisError("Gemini response did not match the required schema.") from exc


def analyze_with_gemini(
    text: str,
    settings: Settings,
    *,
    extra_reminder: str | None = None,
) -> RawAnalysisOutput:
    """Call Google Gemini via google-genai SDK with structured output and max 1 bounded retry."""
    if not settings.has_gemini_key:
        raise GeminiAnalysisError("GEMINI_API_KEY is not configured.")

    try:
        client = _get_or_create_client(
            settings.gemini_api_key, settings.gemini_timeout_seconds
        )
    except Exception as exc:
        logger.warning("Failed to initialize Gemini client: %s", type(exc).__name__)
        raise GeminiAnalysisError("Failed to initialize Gemini client.") from exc

    total_attempts = 1 + MAX_RECOVERABLE_RETRIES
    current_reminder = extra_reminder
    last_error: GeminiAnalysisError | None = None

    for attempt in range(1, total_attempts + 1):
        try:
            return _call_gemini_once(
                client,
                settings.gemini_model,
                text,
                extra_reminder=current_reminder,
            )
        except GeminiAnalysisError as exc:
            last_error = exc
            if attempt < total_attempts:
                logger.info(
                    "Retrying Gemini analysis once after recoverable output error: %s",
                    exc,
                )
                correction = (
                    "Your previous output was empty, malformed JSON, or failed schema validation. "
                    "Return ONLY a valid JSON object matching the exact schema with valid ambiguity_tag values."
                )
                current_reminder = (
                    f"{extra_reminder}\n{correction}" if extra_reminder else correction
                )
                continue
            raise
        except Exception as exc:
            status_code = _extract_http_status(exc)
            # Log exception type + numeric HTTP code only (never keys, headers, or credentials)
            if status_code is not None:
                logger.warning(
                    "Gemini API request failed: %s (HTTP %d)",
                    type(exc).__name__,
                    status_code,
                )
            else:
                logger.warning("Gemini API request failed: %s", type(exc).__name__)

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
                logger.info(
                    "Retrying Gemini analysis once after transient error (%s).",
                    type(exc).__name__,
                )
                time.sleep(TRANSIENT_RETRY_DELAY_SECONDS)
                continue
            raise last_error from exc

    raise last_error or GeminiAnalysisError("Gemini analysis failed.")
