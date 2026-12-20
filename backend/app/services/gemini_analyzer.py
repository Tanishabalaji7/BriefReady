"""Google Gemini analysis service using the official google-genai SDK."""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Any

from google import genai
from google.genai import types
from pydantic import ValidationError

from app.config import Settings
from app.schemas.analysis import RawAnalysisOutput

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = """You are BriefReady, a strict client-requirement analyst for freelancers.

CORE PRINCIPLE:
No assumption becomes a confirmed requirement without direct verbatim evidence from the client's original text and explicit human approval.

Analyze the raw client request (which may be a single message, multiple pasted messages, or a multi-speaker conversation with conflicting statements) and return ONLY valid JSON matching the exact schema below.

STRICT RULES:
1. Extract ONLY requirements explicitly stated in the request.
2. NEVER invent client requirements or convert assumptions into confirmed requirements.
3. For EVERY item in "confirmed" and "unclear", include an exact verbatim "evidence_phrase" copied directly from the client's request text. Do not paraphrase evidence_phrase.
4. Keep "evidence_phrase" concise and specific (the exact phrase supporting that item).
5. Classify every ambiguous, vague, risky, or conflicting statement into "unclear" using ONLY one of these EXACT four "ambiguity_tag" values:
   - "Subjective Adjective": Words depending on personal taste/interpretation (e.g., modern, beautiful, professional, attractive, clean, simple to use, sleek, perfectly).
   - "Missing Metric": Requirements lacking measurable targets, deadlines, budgets, or bounds (e.g., ASAP, soon, fast, high performance, affordable).
   - "Hidden Scope Multiplier": Small-sounding requests that imply major unstated work (e.g., simple login, simple login system, user accounts, admin panel, payments, chat, booking). Treat these as scope risks to clarify, NOT confirmed features.
   - "Contradiction": Two or more statements in the request that conflict with each other (e.g., conflicting launch dates, budgets, platforms, or feature toggles). Create unclear items highlighting the conflicting phrases so the user sees the conflict clearly.
6. For "missing", identify only relevant project decisions that are NOT provided in the request (e.g., required pages, ordering/payment needs, login capabilities, budget, target audience, content ownership). NEVER attach evidence phrases to "missing" items.
7. Generate practical, concise, client-ready clarification "questions".
   - Prioritize "Contradiction" questions FIRST with priority = 1.
   - Use priority 2 for Hidden Scope Multipliers, 3 for Missing Metrics, 4 for Missing Decisions, and 5 for Subjective Adjectives.
   - Link each question via "related_item_id" to the corresponding item ID (e.g., "U1", "M1") when applicable.
   - Set "category" to the matching ambiguity tag (e.g., "Contradiction", "Hidden Scope Multiplier", "Missing Metric", "Subjective Adjective") or "Missing Decision".
8. Use sequential IDs: C1, C2... for confirmed; U1, U2... for unclear; M1, M2... for missing; Q1, Q2... for questions.
9. Do NOT include approval flags or character offsets — the server computes offsets and enforces approval state.

OUTPUT JSON SCHEMA:
{
  "confirmed": [
    {
      "id": "C1",
      "requirement": "Clear factual requirement explicitly supported by the text",
      "evidence_phrase": "exact verbatim substring from the input",
      "context_hint": "optional short surrounding snippet if phrase repeats"
    }
  ],
  "unclear": [
    {
      "id": "U1",
      "requirement": "What the vague/conflicting statement is asking for",
      "evidence_phrase": "exact verbatim substring from the input",
      "ambiguity_tag": "Subjective Adjective | Missing Metric | Hidden Scope Multiplier | Contradiction",
      "explanation": "Why this is ambiguous, risky, or contradictory",
      "context_hint": "optional short surrounding snippet if phrase repeats"
    }
  ],
  "missing": [
    {
      "id": "M1",
      "decision": "Decision not yet specified by the client",
      "why_it_matters": "Concrete impact on scope, timeline, or cost"
    }
  ],
  "questions": [
    {
      "id": "Q1",
      "question": "Polite, direct question to send to the client",
      "related_item_id": "U1",
      "priority": 1,
      "reason": "Why this clarification is needed",
      "category": "Contradiction"
    }
  ]
}
"""


class GeminiAnalysisError(Exception):
    """Raised when Gemini analysis fails, times out, or returns invalid output."""


def _strip_json_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    fence_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return cleaned


def _call_gemini_sync(client: Any, model: str, text: str) -> str:
    prompt = (
        "Analyze the following raw client request exactly as written. "
        "Do not rewrite the request. Return ONLY the JSON object.\n\n"
        "--- CLIENT REQUEST START ---\n"
        f"{text}\n"
        "--- CLIENT REQUEST END ---"
    )
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.1,
            response_mime_type="application/json",
        ),
    )
    output_text = getattr(response, "text", None)
    if not output_text or not isinstance(output_text, str):
        raise GeminiAnalysisError("Gemini returned an empty response.")
    return output_text


def analyze_with_gemini(text: str, settings: Settings) -> RawAnalysisOutput:
    """Call Google Gemini via google-genai SDK and strictly validate the JSON output."""
    if not settings.has_gemini_key:
        raise GeminiAnalysisError("GEMINI_API_KEY is not configured.")

    try:
        client = genai.Client(api_key=settings.gemini_api_key)
    except Exception as exc:
        logger.warning("Failed to initialize Gemini client: %s", type(exc).__name__)
        raise GeminiAnalysisError("Failed to initialize Gemini client.") from exc

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(_call_gemini_sync, client, settings.gemini_model, text)
    try:
        raw_text = future.result(timeout=settings.gemini_timeout_seconds)
    except FuturesTimeoutError as exc:
        future.cancel()
        logger.warning(
            "Gemini request timed out after %.1fs", settings.gemini_timeout_seconds
        )
        raise GeminiAnalysisError("Gemini request timed out.") from exc
    except GeminiAnalysisError:
        raise
    except Exception as exc:
        # Log exception type only to avoid accidentally printing API keys in tracebacks
        logger.warning("Gemini API request failed: %s", type(exc).__name__)
        raise GeminiAnalysisError(f"Gemini API error ({type(exc).__name__}).") from exc
    finally:
        executor.shutdown(wait=False)

    cleaned = _strip_json_fences(raw_text)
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
        logger.warning("Gemini JSON failed Pydantic validation (%d errors)", len(exc.errors()))
        raise GeminiAnalysisError("Gemini response did not match the required schema.") from exc

