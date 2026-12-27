"""BriefReady Measured Evaluation Runner.

Usage:
    python -m app.eval.run [--mode first_pass|verified|both]
                           [--testset ../eval/testset.jsonl]
                           [--output ../eval/results/<timestamp>.json]
                           [--baseline <previous_result.json>]
                           [--improvement-note "Description of prompt/rule fix"]

Span Matching Rule (50% Overlap):
    An output item matches an expected item when their character spans in the
    untouched original text overlap by at least 50 percent, measured by
    Intersection-over-Union (IoU):
        overlap = max(0, min(end_a, end_b) - max(start_a, start_b))
        union   = max(end_a, end_b) - min(start_a, start_b)
        match  <=> (overlap / union) >= 0.50

    Expected evidence phrases are located against the untouched original text
    using app.utils.span_matcher.match_evidence_span so offsets are exact.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import time
from typing import Any, Literal, Optional

from app.config import get_settings
from app.schemas.analysis import AnalyzeResponse
from app.services.analysis_pipeline import run_analysis_pipeline
from app.utils.span_matcher import match_evidence_span, normalize_with_index_map

logger = logging.getLogger(__name__)

MATCHING_RULE_DOC = (
    "An output item matches an expected item when their character spans in the untouched "
    "original text overlap by at least 50% of the expected span (overlap / len(expected) >= 0.50) "
    "within the same clause/sentence (no sentence boundary crossed in extra output characters)."
)

_TEMPLATE_QUESTION_RE = re.compile(
    r"(?:could\s+you\s+clarify\s+(?:your\s+)?(?:decision|requirements?|preferences?)\s+(?:regarding|about|for)"
    r"|please\s+clarify\s+(?:your\s+)?(?:decision|requirements?)\s+(?:regarding|about)"
    r"|(?:can|could)\s+you\s+(?:provide|share|give)\s+more\s+(?:details|info|information)\s+(?:about|on|regarding))",
    re.IGNORECASE,
)

# Multi-decision question heuristic: multiple question marks OR bundling hosting + domain together
_MULTI_DECISION_BUNDLED_RE = re.compile(
    r"(?:\bhosting\b.*\bdomain\b|\bdomain\b.*\bhosting\b|"
    r"\bformat\b.*\bdelivery\s+method\b.*\bdate\b)",
    re.IGNORECASE,
)


def default_repo_root() -> Path:
    # backend/app/eval/run.py -> repo root is parents[3]
    return Path(__file__).resolve().parents[3]


def load_testset(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            stripped = raw.strip()
            if not stripped:
                continue
            item = json.loads(stripped)
            if not isinstance(item, dict) or "id" not in item or "text" not in item:
                raise ValueError(f"Invalid testset record at line {line_no}")
            records.append(item)
    return records


def span_overlap_iou(span_a: tuple[int, int], span_b: tuple[int, int]) -> float:
    """Compute character-span Intersection-over-Union (IoU)."""
    inter = max(0, min(span_a[1], span_b[1]) - max(span_a[0], span_b[0]))
    if inter <= 0:
        return 0.0
    union = max(span_a[1], span_b[1]) - min(span_a[0], span_b[0])
    return inter / union if union > 0 else 0.0


def spans_match(
    out_span: tuple[int, int],
    exp_span: tuple[int, int],
    threshold: float = 0.5,
    source_text: Optional[str] = None,
) -> bool:
    """Return True when out_span overlaps exp_span by at least 50% of exp_span within one clause.

    - Requires overlap / len(exp_span) >= 0.50 (so partial fragments like "modern" do not
      match "modern, clean and professional", while full-clause evidence like "Budget is ₹75,000"
      correctly matches expected "₹75,000").
    - Prevents multi-sentence over-matching by verifying no sentence boundary (.!?\\n) lies
      in the unmatched prefix/suffix of out_span and capping excess length.
    """
    inter = max(0, min(out_span[1], exp_span[1]) - max(out_span[0], exp_span[0]))
    if inter <= 0:
        return False
    exp_len = max(1, exp_span[1] - exp_span[0])
    out_len = max(1, out_span[1] - out_span[0])
    if (inter / exp_len) < threshold:
        return False
    # Reject sprawling multi-sentence spans
    if out_len > max(85, 5 * exp_len):
        return False
    if source_text is not None:
        prefix = source_text[out_span[0] : max(out_span[0], exp_span[0])]
        suffix = source_text[min(out_span[1], exp_span[1]) : out_span[1]]
        if any(ch in ".!?\n" for ch in prefix) or any(ch in ".!?\n" for ch in suffix):
            return False
    return True


def _locate_expected_span(text: str, norm_source: Any, phrase: str) -> Optional[tuple[int, int]]:
    return match_evidence_span(text, phrase, normalized_source=norm_source)


def _missing_topic_matches(topic: str, decision_text: str) -> bool:
    t = topic.strip().lower()
    d = decision_text.strip().lower()
    aliases: dict[str, tuple[str, ...]] = {
        "budget": ("budget", "cost", "spend", "price"),
        "pages": ("page", "section", "screen"),
        "hosting": ("hosting", "host", "server", "deploy"),
        "domain": ("domain", "dns"),
        "content": ("content", "copy", "text", "photo", "asset"),
        "maintenance": ("maintenance", "maintain", "support", "update"),
    }
    keys = aliases.get(t, (t,))
    return any(k in d for k in keys)


def _is_single_decision_question(question_text: str) -> bool:
    cleaned = question_text.strip()
    if cleaned.count("?") > 1:
        return False
    if _MULTI_DECISION_BUNDLED_RE.search(cleaned):
        return False
    return True


def _rate(num: int, den: int) -> float:
    return round(num / den, 4) if den > 0 else 1.0


def _zero_safe_rate(num: int, den: int) -> float:
    return round(num / den, 4) if den > 0 else 0.0


def evaluate_single_record(
    record: dict[str, Any],
    response: AnalyzeResponse,
    *,
    mode: Literal["first_pass", "verified"],
) -> dict[str, Any]:
    """Score a single AnalyzeResponse against a reviewed testset record."""
    text = str(record["text"])
    expected = record.get("expected") or {}
    norm_source = normalize_with_index_map(text)

    exp_unclear_raw = expected.get("unclear") or []
    exp_conflicts_raw = expected.get("conflicts") or []
    exp_pending_raw = expected.get("pending") or []
    exp_missing_topics = expected.get("missing_topics") or []
    must_not_confirm = expected.get("must_not_confirm") or []

    # Resolve expected spans against untouched source text
    exp_unclear_spans: list[tuple[tuple[int, int], str, str]] = []
    for entry in exp_unclear_raw:
        if isinstance(entry, dict) and entry.get("evidence"):
            sp = _locate_expected_span(text, norm_source, str(entry["evidence"]))
            if sp:
                exp_unclear_spans.append((sp, str(entry.get("tag") or ""), str(entry["evidence"])))

    exp_conflict_pairs: list[tuple[Optional[tuple[int, int]], Optional[tuple[int, int]], list[str]]] = []
    for pair in exp_conflicts_raw:
        if isinstance(pair, list) and len(pair) >= 2:
            sp_a = _locate_expected_span(text, norm_source, str(pair[0]))
            sp_b = _locate_expected_span(text, norm_source, str(pair[1]))
            exp_conflict_pairs.append((sp_a, sp_b, [str(pair[0]), str(pair[1])]))

    exp_pending_spans: list[tuple[tuple[int, int], str]] = []
    for phrase in exp_pending_raw:
        sp = _locate_expected_span(text, norm_source, str(phrase))
        if sp:
            exp_pending_spans.append((sp, str(phrase)))

    # Collect all expected issue spans (for false-flag computation)
    all_expected_issue_spans: list[tuple[int, int]] = [sp for sp, _, _ in exp_unclear_spans]
    for sp_a, sp_b, _ in exp_conflict_pairs:
        if sp_a:
            all_expected_issue_spans.append(sp_a)
        if sp_b:
            all_expected_issue_spans.append(sp_b)
    for sp, _ in exp_pending_spans:
        all_expected_issue_spans.append(sp)

    # Candidate unclear spans from first-pass (and auditor gaps when mode == "verified")
    returned_unclear_spans = [
        ((u.start, u.end), u.ambiguity_tag, u.id) for u in response.unclear
    ]
    verification = response.verification if mode == "verified" else None
    auditor_gap_spans: list[tuple[Optional[tuple[int, int]], str, str, str]] = []
    if verification and verification.status == "completed":
        for gap in verification.missed:
            sp = (gap.start, gap.end) if (gap.start is not None and gap.end is not None) else None
            auditor_gap_spans.append((sp, gap.tag_or_missing, gap.id, gap.title))

    effective_unclear_spans = list(returned_unclear_spans)
    if mode == "verified":
        for sp, tag, gid, _ in auditor_gap_spans:
            if sp is not None and tag != "Missing Decision":
                effective_unclear_spans.append((sp, tag, gid))

    failures: list[str] = []

    # 1. Evidence validity (before the drop step)
    valid_items_count = len(response.confirmed) + len(response.unclear)
    dropped_items_count = response.dropped_count
    if verification and verification.status == "completed":
        auditor_valid = (
            len(verification.verdicts)
            + len(verification.missed)
            + len(verification.overlaps)
        )
        auditor_dropped = verification.dropped_count
    else:
        auditor_valid = 0
        auditor_dropped = 0
    total_before_drop = valid_items_count + dropped_items_count + auditor_valid + auditor_dropped
    valid_before_drop = valid_items_count + auditor_valid
    if dropped_items_count > 0:
        failures.append(f"Dropped {dropped_items_count} unverified first-pass evidence item(s)")

    # 2. Ambiguity recall
    matched_expected_unclear = 0
    for exp_sp, exp_tag, exp_phrase in exp_unclear_spans:
        if any(spans_match(out_sp, exp_sp, source_text=text) for out_sp, _, _ in effective_unclear_spans):
            matched_expected_unclear += 1
        else:
            failures.append(f"Missed expected {exp_tag}: \"{exp_phrase}\"")

    # 3. False-flag rate (returned unclear items matching no expected issue)
    false_flagged_ids: set[str] = set()
    for out_sp, out_tag, out_id in returned_unclear_spans:
        if not any(spans_match(out_sp, exp_sp, source_text=text) for exp_sp in all_expected_issue_spans):
            false_flagged_ids.add(out_id)
            failures.append(f"False-flagged unclear item {out_id} ({out_tag})")

    # 4a. Conflict recall
    matched_conflicts = 0
    contra_spans = [
        out_sp for out_sp, out_tag, _ in effective_unclear_spans if out_tag == "Contradiction"
    ]
    for sp_a, sp_b, raw_pair in exp_conflict_pairs:
        has_a = bool(sp_a and any(spans_match(cs, sp_a, source_text=text) for cs in contra_spans))
        has_b = bool(sp_b and any(spans_match(cs, sp_b, source_text=text) for cs in contra_spans))
        if has_a and has_b:
            matched_conflicts += 1
        else:
            failures.append(f"Missed conflict pair: \"{raw_pair[0]}\" vs \"{raw_pair[1]}\"")

    # 4b. Pending Dependency recall
    matched_pending = 0
    pending_spans = [
        out_sp for out_sp, out_tag, _ in effective_unclear_spans if out_tag == "Pending Dependency"
    ]
    for exp_sp, exp_phrase in exp_pending_spans:
        if any(spans_match(ps, exp_sp, source_text=text) for ps in pending_spans):
            matched_pending += 1
        else:
            failures.append(f"Missed Pending Dependency: \"{exp_phrase}\"")

    # 5. Confirmed leakage (must_not_confirm items found in Confirmed — target 0)
    leaked_confirmed_ids: set[str] = set()
    leaked_phrases: list[str] = []
    for forbidden in must_not_confirm:
        forbidden_str = str(forbidden).strip()
        if not forbidden_str:
            continue
        forbidden_span = _locate_expected_span(text, norm_source, forbidden_str)
        low_forbidden = forbidden_str.lower()
        hit_id: Optional[str] = None
        for c in response.confirmed:
            if forbidden_span and spans_match((c.start, c.end), forbidden_span, source_text=text):
                hit_id = c.id
                break
            if low_forbidden in c.requirement.lower() or low_forbidden in c.evidence_phrase.lower():
                hit_id = c.id
                break
        if hit_id is not None:
            leaked_confirmed_ids.add(hit_id)
            leaked_phrases.append(forbidden_str)
            failures.append(f"Confirmed leakage ({hit_id}): \"{forbidden_str}\"")

    # 6. Automatic question checks
    open_ids = {u.id for u in response.unclear} | {m.id for m in response.missing}
    linked_open_ids: set[str] = set()
    for q in response.questions:
        if q.related_item_id and q.related_item_id in open_ids:
            linked_open_ids.add(q.related_item_id)
        for rid in q.related_item_ids:
            if rid in open_ids:
                linked_open_ids.add(rid)
    open_items_linked_count = len(linked_open_ids)
    open_items_total = len(open_ids)
    if open_items_linked_count < open_items_total:
        unlinked = sorted(open_ids - linked_open_ids)
        failures.append(f"Unlinked open item(s): {', '.join(unlinked)}")

    total_qs = len(response.questions)
    single_decision_qs = sum(
        1 for q in response.questions if _is_single_decision_question(q.question)
    )
    no_template_qs = sum(
        1 for q in response.questions if not _TEMPLATE_QUESTION_RE.search(q.question)
    )
    dense_priorities_ok = (
        [q.priority for q in response.questions] == list(range(1, total_qs + 1))
        if total_qs > 0
        else True
    )
    contra_q_indices = [
        idx for idx, q in enumerate(response.questions) if q.category.lower() == "contradiction"
    ]
    non_contra_q_indices = [
        idx for idx, q in enumerate(response.questions) if q.category.lower() != "contradiction"
    ]
    has_contra_qs = len(contra_q_indices) > 0
    contradictions_first_ok = (
        (not has_contra_qs)
        or (not non_contra_q_indices)
        or (max(contra_q_indices) < min(non_contra_q_indices))
    )
    if not dense_priorities_ok:
        failures.append("Question priorities have gaps")
    if not contradictions_first_ok:
        failures.append("Contradiction questions are not ranked first")
    if single_decision_qs < total_qs:
        failures.append("Question bundles multiple decisions")
    if no_template_qs < total_qs:
        failures.append("Question uses generic template wording")

    # 7. Verification effect (only meaningful in verified mode)
    gaps_total = 0
    gaps_matched_expected = 0
    weak_verdicts_total = 0
    weak_verdicts_truly_unsupported = 0

    if verification and verification.status == "completed":
        gaps_total = len(verification.missed)
        for sp, tag, _, title in auditor_gap_spans:
            if tag == "Missing Decision":
                if any(_missing_topic_matches(t, title) for t in exp_missing_topics):
                    gaps_matched_expected += 1
            elif sp is not None:
                if any(spans_match(sp, exp_sp, source_text=text) for exp_sp in all_expected_issue_spans):
                    gaps_matched_expected += 1

        # Truly problematic items: confirmed leakage OR false-flagged unclear items
        problematic_ids = leaked_confirmed_ids | false_flagged_ids
        for v in verification.verdicts:
            if v.verdict in ("weak", "unsupported"):
                weak_verdicts_total += 1
                if v.item_id in problematic_ids:
                    weak_verdicts_truly_unsupported += 1

    return {
        "id": record["id"],
        "category": record.get("category", "uncategorized"),
        "project_type": record.get("project_type", "unknown"),
        "analysis_mode": response.analysis_mode,
        "verification_status": verification.status if verification else "skipped",
        "counts": {
            "valid_before_drop": valid_before_drop,
            "total_before_drop": total_before_drop,
            "dropped": dropped_items_count + auditor_dropped,
            "matched_expected_unclear": matched_expected_unclear,
            "total_expected_unclear": len(exp_unclear_spans),
            "false_flagged_unclear": len(false_flagged_ids),
            "total_returned_unclear": len(returned_unclear_spans),
            "matched_conflicts": matched_conflicts,
            "total_expected_conflicts": len(exp_conflict_pairs),
            "matched_pending": matched_pending,
            "total_expected_pending": len(exp_pending_spans),
            "confirmed_leakage": len(leaked_phrases),
            "total_must_not_confirm": len(must_not_confirm),
            "open_items_linked": open_items_linked_count,
            "open_items_total": open_items_total,
            "single_decision_questions": single_decision_qs,
            "no_template_questions": no_template_qs,
            "total_questions": total_qs,
            "dense_priorities_ok": 1 if dense_priorities_ok else 0,
            "contradictions_first_applicable": 1 if has_contra_qs else 0,
            "contradictions_first_ok": 1 if (has_contra_qs and contradictions_first_ok) else 0,
            "gaps_total": gaps_total,
            "gaps_matched_expected": gaps_matched_expected,
            "weak_verdicts_total": weak_verdicts_total,
            "weak_verdicts_truly_unsupported": weak_verdicts_truly_unsupported,
        },
        "failures": failures,
        "raw_output": response.model_dump(),
    }


def aggregate_metrics(item_results: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-request counts into counts + rates across all 7 metric groups."""
    totals: Counter[str] = Counter()
    for r in item_results:
        for k, v in r["counts"].items():
            totals[k] += int(v)

    n_requests = len(item_results)
    return {
        "evidence_validity": {
            "valid": totals["valid_before_drop"],
            "total": totals["total_before_drop"],
            "dropped": totals["dropped"],
            "rate": _rate(totals["valid_before_drop"], totals["total_before_drop"]),
        },
        "ambiguity_recall": {
            "matched": totals["matched_expected_unclear"],
            "total": totals["total_expected_unclear"],
            "rate": _rate(totals["matched_expected_unclear"], totals["total_expected_unclear"]),
        },
        "false_flag_rate": {
            "false_flags": totals["false_flagged_unclear"],
            "total_returned_unclear": totals["total_returned_unclear"],
            "rate": _zero_safe_rate(
                totals["false_flagged_unclear"], totals["total_returned_unclear"]
            ),
        },
        "conflict_recall": {
            "matched": totals["matched_conflicts"],
            "total": totals["total_expected_conflicts"],
            "rate": _rate(totals["matched_conflicts"], totals["total_expected_conflicts"]),
        },
        "pending_dependency_recall": {
            "matched": totals["matched_pending"],
            "total": totals["total_expected_pending"],
            "rate": _rate(totals["matched_pending"], totals["total_expected_pending"]),
        },
        "confirmed_leakage": {
            "leaked": totals["confirmed_leakage"],
            "total_must_not_confirm": totals["total_must_not_confirm"],
            "rate": _zero_safe_rate(
                totals["confirmed_leakage"], totals["total_must_not_confirm"]
            ),
        },
        "question_checks": {
            "open_items_linked": {
                "linked": totals["open_items_linked"],
                "total": totals["open_items_total"],
                "rate": _rate(totals["open_items_linked"], totals["open_items_total"]),
            },
            "single_decision_per_question": {
                "passed": totals["single_decision_questions"],
                "total": totals["total_questions"],
                "rate": _rate(totals["single_decision_questions"], totals["total_questions"]),
            },
            "no_template_wording": {
                "passed": totals["no_template_questions"],
                "total": totals["total_questions"],
                "rate": _rate(totals["no_template_questions"], totals["total_questions"]),
            },
            "dense_priorities": {
                "passed": totals["dense_priorities_ok"],
                "total": n_requests,
                "rate": _rate(totals["dense_priorities_ok"], n_requests),
            },
            "contradictions_first": {
                "passed": totals["contradictions_first_ok"],
                "total": totals["contradictions_first_applicable"],
                "rate": _rate(
                    totals["contradictions_first_ok"],
                    totals["contradictions_first_applicable"],
                ),
            },
        },
        "verification_effect": {
            "gaps_matched_expected": totals["gaps_matched_expected"],
            "gaps_total": totals["gaps_total"],
            "gap_match_rate": _zero_safe_rate(
                totals["gaps_matched_expected"], totals["gaps_total"]
            ),
            "weak_verdicts_truly_unsupported": totals["weak_verdicts_truly_unsupported"],
            "weak_verdicts_total": totals["weak_verdicts_total"],
            "weak_precision_rate": _zero_safe_rate(
                totals["weak_verdicts_truly_unsupported"], totals["weak_verdicts_total"]
            ),
        },
    }


def _collect_failures(item_results: list[dict[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for r in item_results:
        for msg in r["failures"]:
            out.append(
                {
                    "request_id": str(r["id"]),
                    "category": str(r["category"]),
                    "what_went_wrong": msg,
                }
            )
    return out


def run_evaluation(
    *,
    testset_path: Path,
    output_path: Optional[Path] = None,
    mode: Literal["first_pass", "verified", "both"] = "both",
    baseline_path: Optional[Path] = None,
    improvement_note: Optional[str] = None,
    delay_seconds: float = 0.0,
) -> dict[str, Any]:
    """Run evaluation over testset_path in the requested mode(s) and persist JSON results."""
    records = load_testset(testset_path)
    settings = get_settings()
    run_timestamp = datetime.now(timezone.utc)
    iso_date = run_timestamp.isoformat()
    file_stamp = run_timestamp.strftime("%Y%m%dT%H%M%SZ")

    category_counts = dict(Counter(str(r.get("category", "uncategorized")) for r in records))
    modes_to_run: list[Literal["first_pass", "verified"]] = (
        ["first_pass", "verified"] if mode == "both" else [mode]
    )

    # Execute pipeline once per request (when mode=="both", first_pass uses the same
    # underlying first-pass result before applying verification so comparison is apples-to-apples!)
    raw_responses: list[AnalyzeResponse] = []
    need_verified = "verified" in modes_to_run
    for idx, rec in enumerate(records):
        resp = run_analysis_pipeline(
            str(rec["text"]),
            settings,
            include_verification=need_verified,
        )
        raw_responses.append(resp)
        if delay_seconds > 0 and idx < len(records) - 1:
            time.sleep(delay_seconds)

    summary_by_mode: dict[str, Any] = {}
    results_by_mode: dict[str, list[dict[str, Any]]] = {}

    for m in modes_to_run:
        eval_items = [
            evaluate_single_record(rec, resp, mode=m)
            for rec, resp in zip(records, raw_responses)
        ]
        results_by_mode[m] = eval_items
        summary_by_mode[m] = aggregate_metrics(eval_items)

    primary_mode = "verified" if "verified" in results_by_mode else "first_pass"
    failures = _collect_failures(results_by_mode[primary_mode])

    # Determine effective model label
    used_gemini = any(r.analysis_mode == "gemini" for r in raw_responses)
    model_label = (
        settings.gemini_model
        if used_gemini
        else f"fallback ({settings.gemini_model} unavailable)"
    )

    before_after: Optional[dict[str, Any]] = None
    if baseline_path and baseline_path.is_file():
        baseline_data = json.loads(baseline_path.read_text(encoding="utf-8"))
        before_summary = baseline_data.get("summary", {}).get(primary_mode) or baseline_data.get(
            "summary", {}
        ).get("first_pass")
        after_summary = summary_by_mode[primary_mode]
        before_after = {
            "improvement_description": improvement_note
            or "Targeted prompt and rule refinements based on measured baseline failures.",
            "baseline_run_date": baseline_data.get("run_date"),
            "after_run_date": iso_date,
            "mode_compared": primary_mode,
            "before": before_summary,
            "after": after_summary,
        }

    report: dict[str, Any] = {
        "run_date": iso_date,
        "model": model_label,
        "mode": mode,
        "testset_size": len(records),
        "testset_path": str(testset_path.name),
        "matching_rule": MATCHING_RULE_DOC,
        "category_counts": category_counts,
        "summary": summary_by_mode,
        "before_after": before_after,
        "failures": failures,
        "limitations": (
            "Measured on a small hand-labelled test set of "
            f"{len(records)} requests reviewed by a single reviewer. "
            "These numbers apply only to this test set and should not be interpreted "
            "as general accuracy on arbitrary client requests."
        ),
        "raw_results": results_by_mode,
    }

    if output_path is None:
        results_dir = default_repo_root() / "eval" / "results"
        results_dir.mkdir(parents=True, exist_ok=True)
        output_path = results_dir / f"{file_stamp}.json"
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)

    output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"output_path": str(output_path), "report": report}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run BriefReady measured quality evaluation.")
    parser.add_argument(
        "--mode",
        choices=["first_pass", "verified", "both"],
        default="both",
        help="Evaluation mode to run.",
    )
    parser.add_argument(
        "--testset",
        type=Path,
        default=default_repo_root() / "eval" / "testset.jsonl",
        help="Path to JSONL test set.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional explicit output JSON path.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Optional baseline results JSON path for before/after comparison.",
    )
    parser.add_argument(
        "--improvement-note",
        type=str,
        default=None,
        help="Plain-language summary of the prompt/rule fix applied since baseline.",
    )
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=0.0,
        help="Optional pause between requests to respect API rate limits.",
    )
    args = parser.parse_args(argv)

    result = run_evaluation(
        testset_path=args.testset,
        output_path=args.output,
        mode=args.mode,
        baseline_path=args.baseline,
        improvement_note=args.improvement_note,
        delay_seconds=args.delay_seconds,
    )
    report = result["report"]
    print(f"Saved evaluation report to: {result['output_path']}")
    print(f"Model: {report['model']} | Mode: {report['mode']} | Requests: {report['testset_size']}")
    for m_name, metrics in report["summary"].items():
        print(f"\n--- {m_name.upper()} ---")
        print(f"  Evidence validity:         {metrics['evidence_validity']['valid']}/{metrics['evidence_validity']['total']} ({metrics['evidence_validity']['rate']*100:.1f}%)")
        print(f"  Ambiguity recall:          {metrics['ambiguity_recall']['matched']}/{metrics['ambiguity_recall']['total']} ({metrics['ambiguity_recall']['rate']*100:.1f}%)")
        print(f"  False-flag rate:           {metrics['false_flag_rate']['false_flags']}/{metrics['false_flag_rate']['total_returned_unclear']} ({metrics['false_flag_rate']['rate']*100:.1f}%)")
        print(f"  Conflict recall:           {metrics['conflict_recall']['matched']}/{metrics['conflict_recall']['total']} ({metrics['conflict_recall']['rate']*100:.1f}%)")
        print(f"  Pending dependency recall: {metrics['pending_dependency_recall']['matched']}/{metrics['pending_dependency_recall']['total']} ({metrics['pending_dependency_recall']['rate']*100:.1f}%)")
        print(f"  Confirmed leakage:         {metrics['confirmed_leakage']['leaked']}/{metrics['confirmed_leakage']['total_must_not_confirm']} ({metrics['confirmed_leakage']['rate']*100:.1f}%)")
        qc = metrics["question_checks"]
        print(f"  Questions linked:          {qc['open_items_linked']['linked']}/{qc['open_items_linked']['total']} ({qc['open_items_linked']['rate']*100:.1f}%)")
        print(f"  Dense priorities:          {qc['dense_priorities']['passed']}/{qc['dense_priorities']['total']} ({qc['dense_priorities']['rate']*100:.1f}%)")
        print(f"  Contradictions first:      {qc['contradictions_first']['passed']}/{qc['contradictions_first']['total']} ({qc['contradictions_first']['rate']*100:.1f}%)")
        if m_name == "verified":
            ve = metrics["verification_effect"]
            print(f"  Verification gaps matched: {ve['gaps_matched_expected']}/{ve['gaps_total']} ({ve['gap_match_rate']*100:.1f}%)")
            print(f"  Weak verdicts true issues: {ve['weak_verdicts_truly_unsupported']}/{ve['weak_verdicts_total']} ({ve['weak_precision_rate']*100:.1f}%)")
    print(f"\nTotal failure entries ({report['mode']}): {len(report['failures'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
