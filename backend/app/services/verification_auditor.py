"""Second-pass Gemini verification auditor for BriefReady analyses.

Runs after the first-pass analysis is produced and normalized. Calls Gemini a
second time as an independent auditor with a 10-second timeout budget and max 1
retry on invalid JSON.

Strict guarantees:
  - Deterministic verification checks on auditor output:
      * Every item_id in verdicts and overlaps MUST exist in the first-pass items.
      * Every non-empty evidence phrase in missed MUST exist verbatim in original_text.
      * Non-Missing missed items MUST provide verbatim evidence in original_text.
      * Failing items are dropped and counted in verification.dropped_count.
  - Invalid JSON retries once; if still invalid or API fails, returns
    VerificationResult(status="unavailable", reason="Verification unavailable")
    without failing the analysis.
  - NEVER mutates first-pass items silently and NEVER moves any item into Confirmed.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

from google.genai import types
from pydantic import ValidationError

from app.config import Settings
from app.schemas.analysis import (
    AnalyzeResponse,
    RawVerificationOutput,
    VerificationGapTag,
    VerificationMissedItem,
    VerificationOverlap,
    VerificationResult,
    VerificationVerdict,
)
from app.services.gemini_analyzer import (
    GeminiAnalysisError,
    _extract_http_status,
    _get_or_create_client,
    _is_permanent_api_error,
    _strip_json_fences,
)
from app.utils.span_matcher import match_evidence_span, normalize_with_index_map

logger = logging.getLogger(__name__)

VERIFICATION_TIMEOUT_SECONDS = 10.0
MAX_VERIFICATION_OUTPUT_TOKENS = 1536
MAX_VERIFICATION_RETRIES = 1

_VALID_GAP_TAGS: dict[str, VerificationGapTag] = {
    "subjective adjective": "Subjective Adjective",
    "missing metric": "Missing Metric",
    "hidden scope multiplier": "Hidden Scope Multiplier",
    "contradiction": "Contradiction",
    "pending dependency": "Pending Dependency",
    "missing decision": "Missing Decision",
    "missing": "Missing Decision",
}

AUDITOR_SYSTEM_INSTRUCTION = """You are BriefReady's second-pass requirement auditor.

You are given:
1. ORIGINAL_REQUEST: the untouched client request text.
2. FIRST_PASS_ITEMS: the confirmed, unclear, and missing items produced by the first-pass analysis.

Your job is ONLY to audit — NEVER rewrite or approve items, and NEVER suggest moving an item into Confirmed.
Return ONLY valid JSON matching this exact structure:
{
  "verdicts": [
    {"item_id": "C1", "verdict": "supported", "reason": "Explicitly stated verbatim in the request."}
  ],
  "missed": [
    {"title": "...", "evidence": "verbatim phrase from ORIGINAL_REQUEST", "tag_or_missing": "Pending Dependency", "reason": "..."}
  ],
  "overlaps": [
    {"item_ids": ["U1", "U2"], "reason": "Both refer to the same requirement or ambiguity."}
  ]
}

STRICT AUDIT RULES:
1. VERDICTS (evaluate each item_id in FIRST_PASS_ITEMS):
   - "supported": the item is genuinely backed by verbatim text (or is a clearly relevant unstated Missing decision) with no unwarranted assumption.
   - "weak": the evidence is tenuous, over-interpreted, bundles multiple ideas, or relies on soft inference (e.g. assuming industry features not requested).
   - "unsupported": the item is contradicted by the text, misclassifies a promise/conflict as Confirmed, or adds facts not stated by the client.
   - Use ONLY existing item_ids from FIRST_PASS_ITEMS.
2. MISSED (possible gaps NOT already covered by FIRST_PASS_ITEMS):
   - Report genuine ambiguities, contradictions, promises to provide something later ("Pending Dependency"), hidden scope multipliers, or high-impact missing decisions omitted by the first pass.
   - "tag_or_missing" MUST be one of: "Subjective Adjective", "Missing Metric", "Hidden Scope Multiplier", "Contradiction", "Pending Dependency", "Missing Decision".
   - For all tags EXCEPT "Missing Decision", "evidence" MUST be an exact verbatim substring copied from ORIGINAL_REQUEST. For "Missing Decision", set "evidence" to "".
   - NEVER suggest adding anything to Confirmed.
   - Keep missed concise (at most 5 high-value gaps; return [] if nothing important was missed).
3. OVERLAPS:
   - List groups of 2+ existing item_ids that duplicate or substantially overlap the same decision or ambiguity (return [] if none).
4. Return ONLY the JSON object. No markdown fences or commentary.
"""


def _normalize_gap_tag(raw_tag: str) -> Optional[VerificationGapTag]:
    cleaned = (raw_tag or "").strip().lower()
    if cleaned in _VALID_GAP_TAGS:
        return _VALID_GAP_TAGS[cleaned]
    if "contradict" in cleaned or "conflict" in cleaned:
        return "Contradiction"
    if "pending" in cleaned or "dependency" in cleaned:
        return "Pending Dependency"
    if "hidden" in cleaned or "scope" in cleaned:
        return "Hidden Scope Multiplier"
    if "metric" in cleaned or "deadline" in cleaned:
        return "Missing Metric"
    if "subjective" in cleaned or "adjective" in cleaned:
        return "Subjective Adjective"
    if "missing" in cleaned:
        return "Missing Decision"
    return None


def _span_overlap_ratio(a: tuple[int, int], b: tuple[int, int]) -> float:
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]))
    if inter <= 0:
        return 0.0
    union = max(a[1], b[1]) - min(a[0], b[0])
    return inter / union if union > 0 else 0.0


def _format_auditor_prompt(
    original_text: str,
    analysis: AnalyzeResponse,
    extra_reminder: Optional[str] = None,
) -> str:
    first_pass_payload = {
        "confirmed": [
            {
                "id": c.id,
                "requirement": c.requirement,
                "evidence_phrase": c.evidence_phrase,
            }
            for c in analysis.confirmed
        ],
        "unclear": [
            {
                "id": u.id,
                "requirement": u.requirement,
                "evidence_phrase": u.evidence_phrase,
                "ambiguity_tag": u.ambiguity_tag,
                "explanation": u.explanation,
            }
            for u in analysis.unclear
        ],
        "missing": [
            {
                "id": m.id,
                "decision": m.decision,
                "why_it_matters": m.why_it_matters,
            }
            for m in analysis.missing
        ],
    }
    reminder_block = (
        f"\n\nIMPORTANT CORRECTION REQUIRED:\n{extra_reminder}\n"
        if extra_reminder
        else ""
    )
    return (
        "Audit the FIRST_PASS_ITEMS against the untouched ORIGINAL_REQUEST. "
        "Return ONLY the strict JSON object with keys verdicts, missed, and overlaps."
        f"{reminder_block}\n\n"
        "--- ORIGINAL_REQUEST START ---\n"
        f"{original_text}\n"
        "--- ORIGINAL_REQUEST END ---\n\n"
        "FIRST_PASS_ITEMS:\n"
        f"{json.dumps(first_pass_payload, ensure_ascii=False, indent=2)}"
    )


def _build_auditor_config() -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        system_instruction=AUDITOR_SYSTEM_INSTRUCTION,
        temperature=0.1,
        max_output_tokens=MAX_VERIFICATION_OUTPUT_TOKENS,
        response_mime_type="application/json",
        response_schema=RawVerificationOutput,
    )


def _call_auditor_once(
    client: Any,
    model: str,
    original_text: str,
    analysis: AnalyzeResponse,
    extra_reminder: Optional[str] = None,
) -> RawVerificationOutput:
    prompt = _format_auditor_prompt(original_text, analysis, extra_reminder)
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=_build_auditor_config(),
    )

    parsed_obj = getattr(response, "parsed", None)
    if isinstance(parsed_obj, RawVerificationOutput):
        return parsed_obj
    if isinstance(parsed_obj, dict):
        if not any(k in parsed_obj for k in ("verdicts", "missed", "overlaps")):
            raise GeminiAnalysisError("Auditor response missing required keys.")
        try:
            return RawVerificationOutput.model_validate(parsed_obj)
        except ValidationError as exc:
            raise GeminiAnalysisError("Auditor parsed output failed schema validation.") from exc

    output_text = getattr(response, "text", None)
    if not output_text or not isinstance(output_text, str):
        raise GeminiAnalysisError("Auditor returned an empty response.")

    cleaned = _strip_json_fences(output_text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        logger.warning("Auditor returned malformed JSON: %s", exc.msg)
        raise GeminiAnalysisError("Auditor returned malformed JSON.") from exc

    if not isinstance(parsed, dict):
        raise GeminiAnalysisError("Auditor JSON root must be an object.")

    if not any(k in parsed for k in ("verdicts", "missed", "overlaps")):
        raise GeminiAnalysisError("Auditor JSON missing required verdicts/missed/overlaps keys.")

    try:
        return RawVerificationOutput.model_validate(parsed)
    except ValidationError as exc:
        logger.warning("Auditor JSON failed Pydantic validation (%d errors)", len(exc.errors()))
        raise GeminiAnalysisError("Auditor JSON failed schema validation.") from exc


def verify_auditor_output(
    original_text: str,
    analysis: AnalyzeResponse,
    raw_output: RawVerificationOutput,
    *,
    latency_ms: int = 0,
    model: Optional[str] = None,
) -> VerificationResult:
    """Deterministically verify every item_id and evidence phrase returned by the auditor.

    - Any verdict with a nonexistent item_id is dropped and counted.
    - Any missed item whose evidence phrase cannot be verified verbatim in original_text
      (or any non-Missing missed item without evidence) is dropped and counted.
    - Any overlap referencing a nonexistent item_id or fewer than 2 distinct valid items
      is dropped and counted.
    - Never alters first-pass items and never promotes anything to Confirmed.
    """
    norm_source = normalize_with_index_map(original_text)
    valid_ids: set[str] = (
        {c.id for c in analysis.confirmed}
        | {u.id for u in analysis.unclear}
        | {m.id for m in analysis.missing}
    )
    existing_unclear_spans = [(u.start, u.end, u.ambiguity_tag) for u in analysis.unclear]
    existing_missing_lower = {m.decision.strip().lower() for m in analysis.missing}

    dropped_count = 0

    # 1. Verify verdicts
    verified_verdicts: list[VerificationVerdict] = []
    seen_verdict_ids: set[str] = set()
    for raw_v in raw_output.verdicts:
        iid = raw_v.item_id.strip()
        if iid not in valid_ids:
            dropped_count += 1
            continue
        if iid in seen_verdict_ids:
            continue
        seen_verdict_ids.add(iid)
        verified_verdicts.append(
            VerificationVerdict(
                item_id=iid,
                verdict=raw_v.verdict,
                reason=raw_v.reason.strip(),
            )
        )

    # 2. Verify missed candidates
    verified_missed: list[VerificationMissedItem] = []
    used_gap_spans: list[tuple[int, int]] = []
    seen_missing_titles: set[str] = set()

    for raw_m in raw_output.missed:
        tag = _normalize_gap_tag(raw_m.tag_or_missing)
        if tag is None:
            dropped_count += 1
            continue

        raw_ev = (raw_m.evidence or "").strip()
        start: Optional[int] = None
        end: Optional[int] = None
        exact_ev: Optional[str] = None

        if raw_ev:
            span = match_evidence_span(
                original_text,
                raw_ev,
                normalized_source=norm_source,
                context_text=f"{raw_m.title} {raw_m.reason}",
                used_spans=used_gap_spans,
            )
            if span is None:
                dropped_count += 1
                continue
            start, end = span
            exact_ev = original_text[start:end]
        elif tag != "Missing Decision":
            # Non-Missing gaps MUST have verbatim evidence in original_text
            dropped_count += 1
            continue

        # Skip if already captured in first-pass unclear/missing
        if start is not None and end is not None:
            already_present = any(
                _span_overlap_ratio((start, end), (u_s, u_e)) >= 0.5 and u_tag == tag
                for u_s, u_e, u_tag in existing_unclear_spans
            )
            if already_present:
                continue
            if any(_span_overlap_ratio((start, end), prev) >= 0.5 for prev in used_gap_spans):
                continue
            used_gap_spans.append((start, end))
        else:
            norm_title = raw_m.title.strip().lower()
            if norm_title in existing_missing_lower or norm_title in seen_missing_titles:
                continue
            seen_missing_titles.add(norm_title)

        verified_missed.append(
            VerificationMissedItem(
                id=f"G{len(verified_missed) + 1}",
                title=raw_m.title.strip()[:140],
                evidence=exact_ev,
                start=start,
                end=end,
                tag_or_missing=tag,
                reason=raw_m.reason.strip(),
                status="pending",
            )
        )

    # 3. Verify overlaps
    verified_overlaps: list[VerificationOverlap] = []
    seen_overlap_keys: set[tuple[str, ...]] = set()
    for raw_o in raw_output.overlaps:
        cleaned_ids: list[str] = []
        had_invalid = False
        for rid in raw_o.item_ids:
            cid = str(rid or "").strip()
            if cid not in valid_ids:
                had_invalid = True
                break
            if cid not in cleaned_ids:
                cleaned_ids.append(cid)
        if had_invalid or len(cleaned_ids) < 2:
            dropped_count += 1
            continue
        key = tuple(sorted(cleaned_ids))
        if key in seen_overlap_keys:
            continue
        seen_overlap_keys.add(key)
        verified_overlaps.append(
            VerificationOverlap(
                item_ids=cleaned_ids,
                reason=raw_o.reason.strip(),
            )
        )

    supported_count = sum(1 for v in verified_verdicts if v.verdict == "supported")
    weak_count = sum(1 for v in verified_verdicts if v.verdict == "weak")
    unsupported_count = sum(1 for v in verified_verdicts if v.verdict == "unsupported")

    return VerificationResult(
        status="completed",
        reason=None,
        verdicts=verified_verdicts,
        missed=verified_missed,
        overlaps=verified_overlaps,
        dropped_count=dropped_count,
        supported_count=supported_count,
        weak_count=weak_count,
        unsupported_count=unsupported_count,
        gaps_count=len(verified_missed),
        latency_ms=max(0, int(latency_ms)),
        model=model,
    )


def run_second_pass_verification(
    original_text: str,
    analysis: AnalyzeResponse,
    settings: Settings,
) -> VerificationResult:
    """Run the second-pass Gemini auditor with 10s timeout and max 1 retry on invalid JSON.

    Never raises and never fails the parent analysis; returns status="unavailable" on error.
    """
    started = time.perf_counter()

    if not settings.has_gemini_key:
        return VerificationResult(
            status="unavailable",
            reason="Verification unavailable (GEMINI_API_KEY is not configured).",
            latency_ms=int((time.perf_counter() - started) * 1000),
            model=None,
        )

    timeout_cap = min(VERIFICATION_TIMEOUT_SECONDS, float(settings.gemini_timeout_seconds))
    try:
        client = _get_or_create_client(settings.gemini_api_key, timeout_cap)
    except Exception as exc:
        logger.warning("Verification auditor client init failed: %s", type(exc).__name__)
        return VerificationResult(
            status="unavailable",
            reason="Verification unavailable",
            latency_ms=int((time.perf_counter() - started) * 1000),
            model=settings.gemini_model,
        )

    total_attempts = 1 + MAX_VERIFICATION_RETRIES
    extra_reminder: Optional[str] = None

    for attempt in range(1, total_attempts + 1):
        elapsed = time.perf_counter() - started
        if attempt > 1 and elapsed >= (timeout_cap - 1.5):
            break
        try:
            raw_output = _call_auditor_once(
                client,
                settings.gemini_model,
                original_text,
                analysis,
                extra_reminder=extra_reminder,
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            return verify_auditor_output(
                original_text,
                analysis,
                raw_output,
                latency_ms=latency_ms,
                model=settings.gemini_model,
            )
        except GeminiAnalysisError as exc:
            logger.info(
                "Verification auditor attempt %d/%d invalid output: %s",
                attempt,
                total_attempts,
                exc,
            )
            if attempt < total_attempts:
                extra_reminder = (
                    "Your previous output was malformed JSON or missed required fields. "
                    "Return ONLY valid JSON with keys 'verdicts', 'missed', and 'overlaps'."
                )
                continue
        except Exception as exc:
            status_code = _extract_http_status(exc)
            if status_code is not None:
                logger.warning(
                    "Verification auditor API failed: %s (HTTP %d)",
                    type(exc).__name__,
                    status_code,
                )
            else:
                logger.warning("Verification auditor API failed: %s", type(exc).__name__)
            if _is_permanent_api_error(exc):
                break
            if attempt < total_attempts and (time.perf_counter() - started) < (timeout_cap - 2.0):
                time.sleep(0.25)
                continue
            break

    return VerificationResult(
        status="unavailable",
        reason="Verification unavailable",
        latency_ms=int((time.perf_counter() - started) * 1000),
        model=settings.gemini_model,
    )
