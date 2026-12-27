"""BriefReady Measured Evaluation Runner (Development + Held-Out Datasets).

Usage:
    python -m app.eval.run [--mode first_pass|verified|both]
                           [--testset ../eval/testset.jsonl]
                           [--heldout-testset ../eval/heldout_testset.jsonl]
                           [--dataset-type development|validation|held_out]
                           [--dataset-version dev-v1.0]
                           [--output ../eval/results/<timestamp>.json]
                           [--baseline <previous_result.json>]
                           [--improvement-note "Description of prompt/rule fix"]

Span Matching Rule (50% Overlap):
    An output item matches an expected item when their character spans in the
    untouched original text overlap by at least 50% of the expected span within
    the same clause/sentence (no sentence boundary crossed in extra output chars).

Evaluation Integrity Guarantees:
    - Development and held-out datasets are strictly separated and verified for
      zero ID or normalized-text overlap via check_dataset_leakage().
    - Zero denominators in precision/recall/F1 return None with an explicit
      undefined_reason rather than misleading 0% or 100% values.
    - Reports with fewer than MIN_INDEPENDENT_SAMPLES independent requests are
      flagged with insufficient_evaluation_data=True.
    - First-pass analysis, second-pass auditor findings, and final output after
      verification are measured separately so verification impact is transparent.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
import time
from typing import Any, Literal, Optional

from app.config import get_settings
from app.schemas.analysis import AnalyzeResponse
from app.services.analysis_pipeline import (
    RULES_VERSION,
    _is_near_duplicate_question,
    _is_weak_reason,
    run_analysis_pipeline,
)
from app.services.gemini_analyzer import PROMPT_VERSION
from app.utils.span_matcher import match_evidence_span, normalize_with_index_map

logger = logging.getLogger(__name__)

MIN_INDEPENDENT_SAMPLES = 15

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


def compute_file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_testset(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not path.is_file():
        return records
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


def _norm_text_fingerprint(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def check_dataset_leakage(
    dev_records: list[dict[str, Any]],
    heldout_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify zero ID or normalized-text overlap between development and held-out datasets."""
    dev_ids = {str(r["id"]) for r in dev_records}
    held_ids = {str(r["id"]) for r in heldout_records}
    shared_ids = sorted(dev_ids & held_ids)

    dev_texts = {_norm_text_fingerprint(str(r["text"])): str(r["id"]) for r in dev_records}
    shared_texts: list[tuple[str, str]] = []
    for r in heldout_records:
        fp = _norm_text_fingerprint(str(r["text"]))
        if fp in dev_texts:
            shared_texts.append((dev_texts[fp], str(r["id"])))

    if shared_ids or shared_texts:
        raise ValueError(
            f"Evaluation leakage detected between development and held-out datasets! "
            f"shared_ids={shared_ids}, shared_texts={shared_texts}"
        )
    return {
        "leakage_detected": False,
        "dev_count": len(dev_records),
        "heldout_count": len(heldout_records),
        "shared_ids": [],
        "shared_texts": [],
    }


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
    """Return True when out_span overlaps exp_span by at least 50% of exp_span within one clause."""
    inter = max(0, min(out_span[1], exp_span[1]) - max(out_span[0], exp_span[0]))
    if inter <= 0:
        return False
    exp_len = max(1, exp_span[1] - exp_span[0])
    out_len = max(1, out_span[1] - out_span[0])
    if (inter / exp_len) < threshold:
        return False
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
        "hosting": ("hosting", "host", "server", "deploy", "environment"),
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


def compute_prf1(tp: int, fp: int, fn: int) -> dict[str, Any]:
    """Compute precision, recall, and F1 with safe zero-denominator handling and explanations."""
    pred_total = tp + fp
    gold_total = tp + fn

    reasons: list[str] = []
    if pred_total == 0:
        precision: Optional[float] = None
        reasons.append("Precision undefined: 0 predicted items (TP + FP = 0).")
    else:
        precision = round(tp / pred_total, 4)

    if gold_total == 0:
        recall: Optional[float] = None
        reasons.append("Recall undefined: 0 ground-truth items (TP + FN = 0).")
    else:
        recall = round(tp / gold_total, 4)

    if precision is None or recall is None:
        f1: Optional[float] = None
        reasons.append("F1 undefined because precision or recall is undefined.")
    elif (precision + recall) == 0:
        f1 = 0.0
    else:
        f1 = round((2 * precision * recall) / (precision + recall), 4)

    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "undefined_reason": " ".join(reasons) if reasons else None,
    }


def _safe_rate(num: int, den: int, label: str = "metric") -> tuple[Optional[float], Optional[str]]:
    if den == 0:
        return None, f"{label} undefined: denominator is 0."
    return round(num / den, 4), None


def _legacy_rate(num: int, den: int) -> float:
    return round(num / den, 4) if den > 0 else 1.0


def _zero_safe_rate(num: int, den: int) -> float:
    return round(num / den, 4) if den > 0 else 0.0


def _infer_dataset_provenance(
    records: list[dict[str, Any]],
    dataset_type: str,
) -> tuple[str, str]:
    """Return honest (dataset_origin, review_status) from record metadata."""
    if not records:
        return ("empty_dataset", "empty")
    origins = {str(r.get("dataset_origin") or "") for r in records if r.get("dataset_origin")}
    statuses = {str(r.get("review_status") or "") for r in records if r.get("review_status")}
    if "synthetic_awaiting_human_review" in origins or "awaiting_human_review" in statuses:
        return ("synthetic_awaiting_human_review", "awaiting_human_review")
    reviewed_by_set = {str(r.get("reviewed_by") or "").strip() for r in records if r.get("reviewed_by")}
    if len(reviewed_by_set) >= 2:
        return ("hand_labelled_multi_reviewer", "reviewed")
    if len(reviewed_by_set) == 1:
        return ("hand_labelled_single_reviewer", "reviewed")
    if dataset_type == "held_out":
        return ("synthetic_awaiting_human_review", "awaiting_human_review")
    return ("unreviewed", "awaiting_human_review")


def evaluate_single_record(
    record: dict[str, Any],
    response: AnalyzeResponse,
    *,
    mode: Literal["first_pass", "verified"],
) -> dict[str, Any]:
    """Score a single AnalyzeResponse against ground-truth labels."""
    text = str(record["text"])
    expected = record.get("expected") or {}
    norm_source = normalize_with_index_map(text)

    exp_confirmed_raw = expected.get("confirmed") or []
    exp_unclear_raw = expected.get("unclear") or []
    exp_conflicts_raw = expected.get("conflicts") or []
    exp_pending_raw = expected.get("pending") or []
    exp_missing_topics = [str(t) for t in (expected.get("missing_topics") or [])]
    must_not_confirm = expected.get("must_not_confirm") or []

    # Resolve expected spans against untouched source text
    exp_confirmed_spans: list[tuple[tuple[int, int], str]] = []
    for phrase in exp_confirmed_raw:
        sp = _locate_expected_span(text, norm_source, str(phrase))
        if sp:
            exp_confirmed_spans.append((sp, str(phrase)))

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

    # Unified expected issue spans (unclear + conflict + pending, deduplicated by span)
    all_expected_issue_spans: list[tuple[int, int]] = []
    for sp, _, _ in exp_unclear_spans:
        all_expected_issue_spans.append(sp)
    for sp_a, sp_b, _ in exp_conflict_pairs:
        if sp_a and not any(spans_match(sp_a, ex, source_text=text) for ex in all_expected_issue_spans):
            all_expected_issue_spans.append(sp_a)
        if sp_b and not any(spans_match(sp_b, ex, source_text=text) for ex in all_expected_issue_spans):
            all_expected_issue_spans.append(sp_b)
    for sp, _ in exp_pending_spans:
        if not any(spans_match(sp, ex, source_text=text) for ex in all_expected_issue_spans):
            all_expected_issue_spans.append(sp)

    # First-pass returned items
    returned_confirmed_spans = [((c.start, c.end), c.id, c.requirement, c.evidence_phrase) for c in response.confirmed]
    returned_unclear_spans = [((u.start, u.end), u.ambiguity_tag, u.id, u.evidence_phrase) for u in response.unclear]
    returned_missing_items = [(m.id, m.decision) for m in response.missing]

    verification = response.verification if mode == "verified" else None
    auditor_gap_spans: list[tuple[Optional[tuple[int, int]], str, str, str]] = []
    if verification and verification.status == "completed":
        for gap in verification.missed:
            sp = (gap.start, gap.end) if (gap.start is not None and gap.end is not None) else None
            auditor_gap_spans.append((sp, gap.tag_or_missing, gap.id, gap.title))

    effective_unclear_spans: list[tuple[tuple[int, int], str, str, str]] = list(returned_unclear_spans)
    effective_missing_items: list[tuple[str, str]] = list(returned_missing_items)
    if mode == "verified":
        for sp, tag, gid, title in auditor_gap_spans:
            if tag == "Missing Decision":
                effective_missing_items.append((gid, title))
            elif sp is not None:
                effective_unclear_spans.append((sp, tag, gid, title))

    failures: list[str] = []
    false_positives: list[dict[str, str]] = []
    false_negatives: list[dict[str, str]] = []

    # 1. Evidence validity (before drop step)
    valid_items_count = len(response.confirmed) + len(response.unclear)
    dropped_items_count = response.dropped_count
    if verification and verification.status == "completed":
        auditor_valid = len(verification.verdicts) + len(verification.missed) + len(verification.overlaps)
        auditor_dropped = verification.dropped_count
    else:
        auditor_valid = 0
        auditor_dropped = 0
    total_before_drop = valid_items_count + dropped_items_count + auditor_valid + auditor_dropped
    valid_before_drop = valid_items_count + auditor_valid
    if dropped_items_count > 0:
        failures.append(f"Dropped {dropped_items_count} unverified first-pass evidence item(s)")

    # 2. Confirmed Precision / Recall (1-to-1 greedy matching against expected.confirmed)
    matched_exp_conf_idx: set[int] = set()
    true_pos_conf_ids: set[str] = set()
    conf_tp = 0
    conf_fp = 0
    for out_sp, cid, req, ev in returned_confirmed_spans:
        hit_idx = next(
            (
                i
                for i, (exp_sp, _) in enumerate(exp_confirmed_spans)
                if i not in matched_exp_conf_idx and spans_match(out_sp, exp_sp, source_text=text)
            ),
            None,
        )
        if hit_idx is not None:
            matched_exp_conf_idx.add(hit_idx)
            true_pos_conf_ids.add(cid)
            conf_tp += 1
        elif any(spans_match(out_sp, exp_sp, source_text=text) for exp_sp, _ in exp_confirmed_spans):
            # Duplicate span already matched — count as FP
            conf_fp += 1
            false_positives.append({"category": "confirmed", "item_id": cid, "detail": f"Extra confirmed item: \"{ev}\""})
        else:
            conf_fp += 1
            false_positives.append({"category": "confirmed", "item_id": cid, "detail": f"Unexpected confirmed item: \"{ev}\""})
    conf_fn = len(exp_confirmed_spans) - len(matched_exp_conf_idx)
    for i, (_, exp_phrase) in enumerate(exp_confirmed_spans):
        if i not in matched_exp_conf_idx:
            false_negatives.append({"category": "confirmed", "detail": f"Missed confirmed: \"{exp_phrase}\""})

    # 3. Unclear Precision / Recall (all expected issue spans vs effective_unclear_spans)
    matched_exp_issue_idx: set[int] = set()
    true_pos_unclear_ids: set[str] = set()
    unclear_tp = 0
    unclear_fp = 0
    for out_sp, out_tag, out_id, out_ev in effective_unclear_spans:
        hit_idx = next(
            (
                i
                for i, exp_sp in enumerate(all_expected_issue_spans)
                if i not in matched_exp_issue_idx and spans_match(out_sp, exp_sp, source_text=text)
            ),
            None,
        )
        if hit_idx is not None:
            matched_exp_issue_idx.add(hit_idx)
            true_pos_unclear_ids.add(out_id)
            unclear_tp += 1
        elif any(spans_match(out_sp, exp_sp, source_text=text) for exp_sp in all_expected_issue_spans):
            # Another item matching an already-matched expected span -> avoid inflating recall, mark FP if distinct ID
            unclear_fp += 1
            false_positives.append({"category": "unclear", "item_id": out_id, "detail": f"Duplicate/extra unclear ({out_tag}): \"{out_ev}\""})
        else:
            unclear_fp += 1
            false_positives.append({"category": "unclear", "item_id": out_id, "detail": f"False-flagged unclear ({out_tag}): \"{out_ev}\""})
    unclear_fn = len(all_expected_issue_spans) - len(matched_exp_issue_idx)

    # Legacy false-flag count on first-pass returned unclear items (preserves exact legacy semantics)
    false_flagged_ids: set[str] = set()
    for out_sp, out_tag, out_id, _ in returned_unclear_spans:
        if not any(spans_match(out_sp, exp_sp, source_text=text) for exp_sp in all_expected_issue_spans):
            false_flagged_ids.add(out_id)
            failures.append(f"False-flagged unclear item {out_id} ({out_tag})")

    # 4. Ambiguity Detection Precision / Recall (span + exact tag match against expected.unclear)
    matched_exp_amb_idx: set[int] = set()
    amb_tp = 0
    amb_fp = 0
    for out_sp, out_tag, out_id, _ in effective_unclear_spans:
        hit_idx = next(
            (
                i
                for i, (exp_sp, exp_tag, _) in enumerate(exp_unclear_spans)
                if i not in matched_exp_amb_idx
                and spans_match(out_sp, exp_sp, source_text=text)
                and (not exp_tag or exp_tag.lower() == out_tag.lower())
            ),
            None,
        )
        if hit_idx is not None:
            matched_exp_amb_idx.add(hit_idx)
            amb_tp += 1
        else:
            amb_fp += 1
    amb_fn = len(exp_unclear_spans) - len(matched_exp_amb_idx)

    # Legacy ambiguity recall (span overlap against expected.unclear)
    matched_expected_unclear = 0
    for exp_sp, exp_tag, exp_phrase in exp_unclear_spans:
        if any(spans_match(out_sp, exp_sp, source_text=text) for out_sp, _, _, _ in effective_unclear_spans):
            matched_expected_unclear += 1
        else:
            failures.append(f"Missed expected {exp_tag}: \"{exp_phrase}\"")
            false_negatives.append({"category": exp_tag or "unclear", "detail": f"Missed {exp_tag}: \"{exp_phrase}\""})

    # 5. Missing Decision Precision / Recall
    matched_missing_topics: set[int] = set()
    missing_tp = 0
    missing_fp = 0
    for mid, decision in effective_missing_items:
        hit_idx = next(
            (
                i
                for i, topic in enumerate(exp_missing_topics)
                if i not in matched_missing_topics and _missing_topic_matches(topic, decision)
            ),
            None,
        )
        if hit_idx is not None:
            matched_missing_topics.add(hit_idx)
            missing_tp += 1
        else:
            missing_fp += 1
            false_positives.append({"category": "missing", "item_id": mid, "detail": f"Unlisted missing decision: \"{decision}\""})
    missing_fn = len(exp_missing_topics) - len(matched_missing_topics)
    for i, topic in enumerate(exp_missing_topics):
        if i not in matched_missing_topics:
            false_negatives.append({"category": "missing", "detail": f"Missed expected missing topic: \"{topic}\""})

    # 6. Conflict Detection Precision / Recall
    contra_spans = [
        (out_sp, out_id) for out_sp, out_tag, out_id, _ in effective_unclear_spans if out_tag == "Contradiction"
    ]
    matched_conflicts = 0
    matched_contra_ids: set[str] = set()
    for sp_a, sp_b, raw_pair in exp_conflict_pairs:
        ids_a = [cid for cs, cid in contra_spans if sp_a and spans_match(cs, sp_a, source_text=text)]
        ids_b = [cid for cs, cid in contra_spans if sp_b and spans_match(cs, sp_b, source_text=text)]
        if ids_a and ids_b:
            matched_conflicts += 1
            matched_contra_ids.update(ids_a)
            matched_contra_ids.update(ids_b)
        else:
            failures.append(f"Missed conflict pair: \"{raw_pair[0]}\" vs \"{raw_pair[1]}\"")
            false_negatives.append({"category": "contradiction", "detail": f"Missed conflict: \"{raw_pair[0]}\" vs \"{raw_pair[1]}\""})
    # Conflict FP: unmatched contradiction statements divided into pair-equivalents (each 1+ unmatched contra statement = 1 FP unit)
    unmatched_contra_items = [cid for _, cid in contra_spans if cid not in matched_contra_ids]
    conflict_tp = matched_conflicts
    conflict_fp = len(unmatched_contra_items)
    conflict_fn = len(exp_conflict_pairs) - matched_conflicts

    # 7. Pending Dependency Detection Precision / Recall
    pending_spans = [
        (out_sp, out_id) for out_sp, out_tag, out_id, _ in effective_unclear_spans if out_tag == "Pending Dependency"
    ]
    matched_pending_idx: set[int] = set()
    pending_tp = 0
    pending_fp = 0
    for ps, pid in pending_spans:
        hit_idx = next(
            (
                i
                for i, (exp_sp, _) in enumerate(exp_pending_spans)
                if i not in matched_pending_idx and spans_match(ps, exp_sp, source_text=text)
            ),
            None,
        )
        if hit_idx is not None:
            matched_pending_idx.add(hit_idx)
            pending_tp += 1
        else:
            pending_fp += 1
    matched_pending = len(matched_pending_idx)
    pending_fn = len(exp_pending_spans) - matched_pending
    for i, (_, exp_phrase) in enumerate(exp_pending_spans):
        if i not in matched_pending_idx:
            failures.append(f"Missed Pending Dependency: \"{exp_phrase}\"")
            false_negatives.append({"category": "pending_dependency", "detail": f"Missed Pending Dependency: \"{exp_phrase}\""})

    # 8. Confirmed Leakage (must_not_confirm found in Confirmed — target 0)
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

    # 9. Clarification Question Relevance & Duplicate Question Rate
    open_ids = {u.id for u in response.unclear} | {m.id for m in response.missing}
    unclear_by_id = {u.id: u for u in response.unclear}
    missing_by_id = {m.id: m for m in response.missing}

    linked_open_ids: set[str] = set()
    relevant_qs = 0
    duplicate_qs = 0
    seen_q_texts: list[str] = []

    for q in response.questions:
        q_links = set(q.related_item_ids)
        if q.related_item_id:
            q_links.add(q.related_item_id)
        valid_q_links = q_links & open_ids
        linked_open_ids.update(valid_q_links)

        is_dup = any(_is_near_duplicate_question(q.question, prev) for prev in seen_q_texts)
        if is_dup:
            duplicate_qs += 1
            failures.append(f"Duplicate clarification question ({q.id})")
        seen_q_texts.append(q.question)

        # Relevance requires: linked to a valid open item, non-template, single decision,
        # non-weak consequence reason, non-duplicate, and targets a true-positive issue or expected missing topic
        passes_quality = (
            bool(valid_q_links)
            and not is_dup
            and not _TEMPLATE_QUESTION_RE.search(q.question)
            and _is_single_decision_question(q.question)
            and not _is_weak_reason(q.reason)
        )
        targets_expected = False
        for lid in valid_q_links:
            if lid in unclear_by_id:
                u_obj = unclear_by_id[lid]
                if any(spans_match((u_obj.start, u_obj.end), esp, source_text=text) for esp in all_expected_issue_spans):
                    targets_expected = True
                    break
            elif lid in missing_by_id:
                m_obj = missing_by_id[lid]
                if any(_missing_topic_matches(t, m_obj.decision) for t in exp_missing_topics):
                    targets_expected = True
                    break
        if passes_quality and targets_expected:
            relevant_qs += 1

    open_items_linked_count = len(linked_open_ids)
    open_items_total = len(open_ids)
    if open_items_linked_count < open_items_total:
        unlinked = sorted(open_ids - linked_open_ids)
        failures.append(f"Unlinked open item(s): {', '.join(unlinked)}")

    total_qs = len(response.questions)
    single_decision_qs = sum(1 for q in response.questions if _is_single_decision_question(q.question))
    no_template_qs = sum(1 for q in response.questions if not _TEMPLATE_QUESTION_RE.search(q.question))
    dense_priorities_ok = (
        [q.priority for q in response.questions] == list(range(1, total_qs + 1)) if total_qs > 0 else True
    )
    contra_q_indices = [idx for idx, q in enumerate(response.questions) if q.category.lower() == "contradiction"]
    non_contra_q_indices = [idx for idx, q in enumerate(response.questions) if q.category.lower() != "contradiction"]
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

    # 10. Second-pass auditor standalone measurement (never assumes auditor helps!)
    gaps_total = 0
    gaps_matched_expected = 0
    auditor_newly_detected = 0
    auditor_incorrectly_flagged = 0
    weak_verdicts_total = 0
    weak_verdicts_truly_unsupported = 0
    weak_verdicts_incorrect_on_valid = 0

    first_pass_unclear_spans = [sp for sp, _, _, _ in returned_unclear_spans]
    first_pass_missing_decisions = [dec for _, dec in returned_missing_items]

    if verification and verification.status == "completed":
        gaps_total = len(verification.missed)
        for sp, tag, _, title in auditor_gap_spans:
            if tag == "Missing Decision":
                matched_topic = next((t for t in exp_missing_topics if _missing_topic_matches(t, title)), None)
                if matched_topic is not None:
                    gaps_matched_expected += 1
                    already_in_fp = any(_missing_topic_matches(matched_topic, d) for d in first_pass_missing_decisions)
                    if not already_in_fp:
                        auditor_newly_detected += 1
                else:
                    auditor_incorrectly_flagged += 1
            elif sp is not None:
                matched_exp_sp = next(
                    (exp_sp for exp_sp in all_expected_issue_spans if spans_match(sp, exp_sp, source_text=text)),
                    None,
                )
                if matched_exp_sp is not None:
                    gaps_matched_expected += 1
                    already_in_fp = any(spans_match(fp_sp, matched_exp_sp, source_text=text) for fp_sp in first_pass_unclear_spans)
                    if not already_in_fp:
                        auditor_newly_detected += 1
                else:
                    auditor_incorrectly_flagged += 1
            else:
                auditor_incorrectly_flagged += 1

        problematic_ids = leaked_confirmed_ids | false_flagged_ids
        valid_tp_ids = true_pos_conf_ids | (true_pos_unclear_ids & {u.id for u in response.unclear})
        for v in verification.verdicts:
            if v.verdict in ("weak", "unsupported"):
                weak_verdicts_total += 1
                if v.item_id in problematic_ids:
                    weak_verdicts_truly_unsupported += 1
                elif v.item_id in valid_tp_ids:
                    weak_verdicts_incorrect_on_valid += 1

    issues_missed_by_both = sum(
        1
        for exp_sp in all_expected_issue_spans
        if not any(spans_match(out_sp, exp_sp, source_text=text) for out_sp, _, _, _ in effective_unclear_spans)
    )
    verification_introduced_errors = auditor_incorrectly_flagged + weak_verdicts_incorrect_on_valid

    return {
        "id": record["id"],
        "domain": record.get("domain", record.get("project_type", "general")),
        "category": record.get("category", "uncategorized"),
        "project_type": record.get("project_type", "unknown"),
        "analysis_mode": response.analysis_mode,
        "verification_status": verification.status if verification else "skipped",
        "counts": {
            "valid_before_drop": valid_before_drop,
            "total_before_drop": total_before_drop,
            "dropped": dropped_items_count + auditor_dropped,
            "conf_tp": conf_tp,
            "conf_fp": conf_fp,
            "conf_fn": conf_fn,
            "unclear_tp": unclear_tp,
            "unclear_fp": unclear_fp,
            "unclear_fn": unclear_fn,
            "missing_tp": missing_tp,
            "missing_fp": missing_fp,
            "missing_fn": missing_fn,
            "amb_tp": amb_tp,
            "amb_fp": amb_fp,
            "amb_fn": amb_fn,
            "conflict_tp": conflict_tp,
            "conflict_fp": conflict_fp,
            "conflict_fn": conflict_fn,
            "pending_tp": pending_tp,
            "pending_fp": pending_fp,
            "pending_fn": pending_fn,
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
            "relevant_questions": relevant_qs,
            "duplicate_questions": duplicate_qs,
            "total_questions": total_qs,
            "dense_priorities_ok": 1 if dense_priorities_ok else 0,
            "contradictions_first_applicable": 1 if has_contra_qs else 0,
            "contradictions_first_ok": 1 if (has_contra_qs and contradictions_first_ok) else 0,
            "gaps_total": gaps_total,
            "gaps_matched_expected": gaps_matched_expected,
            "auditor_newly_detected": auditor_newly_detected,
            "auditor_incorrectly_flagged": auditor_incorrectly_flagged,
            "weak_verdicts_total": weak_verdicts_total,
            "weak_verdicts_truly_unsupported": weak_verdicts_truly_unsupported,
            "weak_verdicts_incorrect_on_valid": weak_verdicts_incorrect_on_valid,
            "issues_missed_by_both": issues_missed_by_both,
            "verification_introduced_errors": verification_introduced_errors,
        },
        "false_positives": false_positives,
        "false_negatives": false_negatives,
        "failures": failures,
        "raw_output": response.model_dump(),
    }


def aggregate_metrics(item_results: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-request counts into comprehensive P/R/F1, rates, and legacy metrics."""
    totals: Counter[str] = Counter()
    for r in item_results:
        for k, v in r["counts"].items():
            totals[k] += int(v)

    n_requests = len(item_results)

    ev_rate, ev_undef = _safe_rate(totals["valid_before_drop"], totals["total_before_drop"], "Evidence validity")
    q_rel_rate, q_rel_undef = _safe_rate(totals["relevant_questions"], totals["total_questions"], "Question relevance")
    dup_q_rate, dup_q_undef = _safe_rate(totals["duplicate_questions"], totals["total_questions"], "Duplicate question rate")
    unsupported_total = totals["dropped"] + totals["confirmed_leakage"]
    unsup_rate, unsup_undef = _safe_rate(unsupported_total, totals["total_before_drop"], "Unsupported finding rate")

    confirmed_prf1 = compute_prf1(totals["conf_tp"], totals["conf_fp"], totals["conf_fn"])
    unclear_prf1 = compute_prf1(totals["unclear_tp"], totals["unclear_fp"], totals["unclear_fn"])
    missing_prf1 = compute_prf1(totals["missing_tp"], totals["missing_fp"], totals["missing_fn"])
    ambiguity_prf1 = compute_prf1(totals["amb_tp"], totals["amb_fp"], totals["amb_fn"])
    conflict_prf1 = compute_prf1(totals["conflict_tp"], totals["conflict_fp"], totals["conflict_fn"])
    pending_prf1 = compute_prf1(totals["pending_tp"], totals["pending_fp"], totals["pending_fn"])

    return {
        "evidence_validity": {
            "valid": totals["valid_before_drop"],
            "total": totals["total_before_drop"],
            "dropped": totals["dropped"],
            "rate": ev_rate if ev_rate is not None else None,
            "undefined_reason": ev_undef,
        },
        "confirmed_prf1": confirmed_prf1,
        "unclear_prf1": unclear_prf1,
        "missing_prf1": missing_prf1,
        "ambiguity_prf1": ambiguity_prf1,
        "conflict_prf1": conflict_prf1,
        "pending_dependency_prf1": pending_prf1,
        "question_relevance": {
            "relevant": totals["relevant_questions"],
            "total": totals["total_questions"],
            "rate": q_rel_rate,
            "undefined_reason": q_rel_undef,
        },
        "duplicate_question_rate": {
            "duplicates": totals["duplicate_questions"],
            "total": totals["total_questions"],
            "rate": dup_q_rate,
            "undefined_reason": dup_q_undef,
        },
        "unsupported_finding_rate": {
            "unsupported": unsupported_total,
            "dropped_evidence": totals["dropped"],
            "confirmed_leakage": totals["confirmed_leakage"],
            "total": totals["total_before_drop"],
            "rate": unsup_rate,
            "undefined_reason": unsup_undef,
        },
        # Legacy summary fields preserved for full backward compatibility
        "ambiguity_recall": {
            "matched": totals["matched_expected_unclear"],
            "total": totals["total_expected_unclear"],
            "rate": _legacy_rate(totals["matched_expected_unclear"], totals["total_expected_unclear"])
            if totals["total_expected_unclear"] > 0
            else None,
            "undefined_reason": "No expected unclear items (denominator = 0)."
            if totals["total_expected_unclear"] == 0
            else None,
        },
        "false_flag_rate": {
            "false_flags": totals["false_flagged_unclear"],
            "total_returned_unclear": totals["total_returned_unclear"],
            "rate": _zero_safe_rate(totals["false_flagged_unclear"], totals["total_returned_unclear"])
            if totals["total_returned_unclear"] > 0
            else None,
            "undefined_reason": "No returned unclear items (denominator = 0)."
            if totals["total_returned_unclear"] == 0
            else None,
        },
        "conflict_recall": {
            "matched": totals["matched_conflicts"],
            "total": totals["total_expected_conflicts"],
            "rate": _legacy_rate(totals["matched_conflicts"], totals["total_expected_conflicts"])
            if totals["total_expected_conflicts"] > 0
            else None,
            **(
                {"undefined_reason": "No expected conflicts (denominator = 0)."}
                if totals["total_expected_conflicts"] == 0
                else {}
            ),
        },
        "pending_dependency_recall": {
            "matched": totals["matched_pending"],
            "total": totals["total_expected_pending"],
            "rate": _legacy_rate(totals["matched_pending"], totals["total_expected_pending"])
            if totals["total_expected_pending"] > 0
            else None,
            **(
                {"undefined_reason": "No expected pending dependencies (denominator = 0)."}
                if totals["total_expected_pending"] == 0
                else {}
            ),
        },
        "confirmed_leakage": {
            "leaked": totals["confirmed_leakage"],
            "total_must_not_confirm": totals["total_must_not_confirm"],
            "rate": _zero_safe_rate(totals["confirmed_leakage"], totals["total_must_not_confirm"])
            if totals["total_must_not_confirm"] > 0
            else None,
            "undefined_reason": "No must_not_confirm traps (denominator = 0)."
            if totals["total_must_not_confirm"] == 0
            else None,
        },
        "question_checks": {
            "open_items_linked": {
                "linked": totals["open_items_linked"],
                "total": totals["open_items_total"],
                "rate": _legacy_rate(totals["open_items_linked"], totals["open_items_total"])
                if totals["open_items_total"] > 0
                else None,
            },
            "single_decision_per_question": {
                "passed": totals["single_decision_questions"],
                "total": totals["total_questions"],
                "rate": _legacy_rate(totals["single_decision_questions"], totals["total_questions"])
                if totals["total_questions"] > 0
                else None,
            },
            "no_template_wording": {
                "passed": totals["no_template_questions"],
                "total": totals["total_questions"],
                "rate": _legacy_rate(totals["no_template_questions"], totals["total_questions"])
                if totals["total_questions"] > 0
                else None,
            },
            "dense_priorities": {
                "passed": totals["dense_priorities_ok"],
                "total": n_requests,
                "rate": _legacy_rate(totals["dense_priorities_ok"], n_requests) if n_requests > 0 else None,
            },
            "contradictions_first": {
                "passed": totals["contradictions_first_ok"],
                "total": totals["contradictions_first_applicable"],
                "rate": _legacy_rate(
                    totals["contradictions_first_ok"], totals["contradictions_first_applicable"]
                )
                if totals["contradictions_first_applicable"] > 0
                else None,
            },
        },
        "verification_effect": {
            "gaps_matched_expected": totals["gaps_matched_expected"],
            "gaps_total": totals["gaps_total"],
            "gap_match_rate": _zero_safe_rate(totals["gaps_matched_expected"], totals["gaps_total"])
            if totals["gaps_total"] > 0
            else None,
            "weak_verdicts_truly_unsupported": totals["weak_verdicts_truly_unsupported"],
            "weak_verdicts_total": totals["weak_verdicts_total"],
            "weak_precision_rate": _zero_safe_rate(
                totals["weak_verdicts_truly_unsupported"], totals["weak_verdicts_total"]
            )
            if totals["weak_verdicts_total"] > 0
            else None,
            "correctly_detected_issues": totals["gaps_matched_expected"],
            "newly_detected_issues": totals["auditor_newly_detected"],
            "incorrectly_flagged_issues": totals["auditor_incorrectly_flagged"],
            "correctly_rejected_unsupported_findings": totals["weak_verdicts_truly_unsupported"],
            "incorrect_weak_verdicts_on_valid_items": totals["weak_verdicts_incorrect_on_valid"],
            "issues_missed_by_both_passes": totals["issues_missed_by_both"],
            "verification_introduced_errors": totals["verification_introduced_errors"],
        },
    }


def _build_per_category_summary(item_results: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in item_results:
        grouped[str(r.get("category", "uncategorized"))].append(r)

    out: dict[str, Any] = {}
    for cat, items in sorted(grouped.items()):
        agg = aggregate_metrics(items)
        out[cat] = {
            "count": len(items),
            "confirmed_prf1": agg["confirmed_prf1"],
            "unclear_prf1": agg["unclear_prf1"],
            "missing_prf1": agg["missing_prf1"],
            "confirmed_leakage": agg["confirmed_leakage"]["leaked"],
            "failure_count": sum(len(it["failures"]) for it in items),
        }
    return out


def _build_fp_fn_breakdown(item_results: list[dict[str, Any]]) -> dict[str, Any]:
    fp_by_cat: Counter[str] = Counter()
    fn_by_cat: Counter[str] = Counter()
    fp_examples: list[dict[str, str]] = []
    fn_examples: list[dict[str, str]] = []

    for r in item_results:
        req_id = str(r["id"])
        for fp in r.get("false_positives", []):
            fp_by_cat[fp["category"]] += 1
            if len(fp_examples) < 25:
                fp_examples.append({"request_id": req_id, **fp})
        for fn in r.get("false_negatives", []):
            fn_by_cat[fn["category"]] += 1
            if len(fn_examples) < 25:
                fn_examples.append({"request_id": req_id, **fn})

    return {
        "total_false_positives": sum(fp_by_cat.values()),
        "total_false_negatives": sum(fn_by_cat.values()),
        "false_positives_by_category": dict(fp_by_cat),
        "false_negatives_by_category": dict(fn_by_cat),
        "sample_false_positives": fp_examples,
        "sample_false_negatives": fn_examples,
    }


def _build_pass_comparison(summary_by_mode: dict[str, Any]) -> dict[str, Any]:
    fp_summary = summary_by_mode.get("first_pass")
    vf_summary = summary_by_mode.get("verified")

    ve = (vf_summary or {}).get("verification_effect") or {}
    fp_f1 = ((fp_summary or {}).get("unclear_prf1") or {}).get("f1")
    vf_f1 = ((vf_summary or {}).get("unclear_prf1") or {}).get("f1")
    net_delta = round(vf_f1 - fp_f1, 4) if (isinstance(fp_f1, float) and isinstance(vf_f1, float)) else None

    newly = int(ve.get("newly_detected_issues", 0))
    rejected = int(ve.get("correctly_rejected_unsupported_findings", 0))
    errors = int(ve.get("verification_introduced_errors", 0))
    if vf_summary is None:
        improved: Optional[bool] = None
        verdict_note = "Second-pass verification was not run in this evaluation."
    elif net_delta is not None and net_delta > 0 and errors <= newly:
        improved = True
        verdict_note = f"Verification improved unclear F1 by +{net_delta:.4f} ({newly} newly detected, {rejected} unsupported flagged, {errors} introduced error(s))."
    elif net_delta is not None and net_delta < 0:
        improved = False
        verdict_note = f"Verification reduced unclear F1 by {net_delta:.4f} ({errors} introduced error(s) outweighed {newly} new detection(s))."
    elif newly == 0 and rejected == 0 and errors == 0:
        improved = False
        verdict_note = "Verification produced no net metric change on this dataset (0 new detections, 0 errors introduced)."
    else:
        improved = (newly + rejected) > errors
        verdict_note = (
            f"Verification added {newly} new detection(s) and flagged {rejected} unsupported item(s) "
            f"with {errors} introduced error(s)."
        )

    return {
        "first_pass": fp_summary,
        "second_pass_auditor": {
            "correctly_detected_issues": int(ve.get("correctly_detected_issues", 0)),
            "newly_detected_issues": newly,
            "incorrectly_flagged_issues": int(ve.get("incorrectly_flagged_issues", 0)),
            "correctly_rejected_unsupported_findings": rejected,
            "incorrect_weak_verdicts_on_valid_items": int(ve.get("incorrect_weak_verdicts_on_valid_items", 0)),
            "issues_missed_by_both_passes": int(ve.get("issues_missed_by_both_passes", 0)),
            "verification_introduced_errors": errors,
            "net_unclear_f1_delta": net_delta,
            "improved_results": improved,
            "verdict_note": verdict_note,
        },
        "final_after_verification": vf_summary,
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


def _evaluate_dataset_block(
    *,
    testset_path: Path,
    dataset_type: Literal["development", "validation", "held_out"],
    dataset_version: str,
    mode: Literal["first_pass", "verified", "both"],
    delay_seconds: float = 0.0,
) -> dict[str, Any]:
    records = load_testset(testset_path)
    settings = get_settings()
    run_timestamp = datetime.now(timezone.utc)
    iso_date = run_timestamp.isoformat()

    dataset_origin, review_status = _infer_dataset_provenance(records, dataset_type)
    dataset_sha = compute_file_sha256(testset_path) if testset_path.is_file() else ""
    category_counts = dict(Counter(str(r.get("category", "uncategorized")) for r in records))
    domain_counts = dict(Counter(str(r.get("domain", r.get("project_type", "general"))) for r in records))

    modes_to_run: list[Literal["first_pass", "verified"]] = (
        ["first_pass", "verified"] if mode == "both" else [mode]
    )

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
    primary_items = results_by_mode[primary_mode]
    failures = _collect_failures(primary_items)
    per_category = _build_per_category_summary(primary_items)
    fp_fn_breakdown = _build_fp_fn_breakdown(primary_items)
    pass_comparison = _build_pass_comparison(summary_by_mode)

    used_gemini = any(r.analysis_mode == "gemini" for r in raw_responses)
    if not records:
        model_label = settings.gemini_model
    else:
        model_label = (
            settings.gemini_model
            if used_gemini
            else f"fallback ({settings.gemini_model} unavailable)"
        )

    insufficient = len(records) == 0 or (
        dataset_type == "held_out" and len(records) < MIN_INDEPENDENT_SAMPLES
    )

    if dataset_type == "held_out":
        if review_status == "awaiting_human_review":
            limitations_text = (
                f"Held-out evaluation set ({len(records)} requests across {len(domain_counts)} domains) "
                "was kept strictly separate from prompt/rule tuning, but its ground-truth labels are "
                "synthetic and awaiting independent human review. Results apply only to this dataset "
                "and must not be presented as general accuracy."
            )
        else:
            limitations_text = (
                f"Held-out evaluation set of {len(records)} requests kept strictly separate from prompt "
                "and rule tuning. Small sample size; results apply only to this set and not general accuracy."
            )
    else:
        limitations_text = (
            f"Development dataset of {len(records)} hand-labelled requests reviewed by a single reviewer. "
            "Because this development set was used while refining rules and prompts, its scores are "
            "optimistic and must not be interpreted as general accuracy on unseen client requests."
        )

    return {
        "dataset_type": dataset_type,
        "dataset_version": dataset_version,
        "dataset_sha256": dataset_sha,
        "dataset_origin": dataset_origin,
        "review_status": review_status,
        "insufficient_evaluation_data": insufficient,
        "min_independent_samples": MIN_INDEPENDENT_SAMPLES,
        "prompt_version": PROMPT_VERSION,
        "rules_version": RULES_VERSION,
        "run_date": iso_date,
        "model": model_label,
        "mode": mode,
        "testset_size": len(records),
        "testset_path": str(testset_path.name),
        "matching_rule": MATCHING_RULE_DOC,
        "category_counts": category_counts,
        "domain_counts": domain_counts,
        "summary": summary_by_mode,
        "pass_comparison": pass_comparison,
        "per_category": per_category,
        "fp_fn_breakdown": fp_fn_breakdown,
        "failures": failures,
        "limitations": limitations_text,
        "raw_results": results_by_mode,
    }


def run_evaluation(
    *,
    testset_path: Path,
    output_path: Optional[Path] = None,
    mode: Literal["first_pass", "verified", "both"] = "both",
    baseline_path: Optional[Path] = None,
    improvement_note: Optional[str] = None,
    delay_seconds: float = 0.0,
    dataset_type: Literal["development", "validation", "held_out"] = "development",
    dataset_version: Optional[str] = None,
    heldout_testset_path: Optional[Path] = None,
    heldout_version: str = "heldout-v1.0",
) -> dict[str, Any]:
    """Run evaluation over testset_path (and optionally a strictly separated held-out set)."""
    dev_version = dataset_version or ("dev-v1.0" if dataset_type == "development" else f"{dataset_type}-v1.0")
    dev_records = load_testset(testset_path)

    leakage_check: Optional[dict[str, Any]] = None
    if heldout_testset_path is not None:
        heldout_records = load_testset(heldout_testset_path)
        leakage_check = check_dataset_leakage(dev_records, heldout_records)

    primary_block = _evaluate_dataset_block(
        testset_path=testset_path,
        dataset_type=dataset_type,
        dataset_version=dev_version,
        mode=mode,
        delay_seconds=delay_seconds,
    )

    datasets: dict[str, Any] = {
        dataset_type: {k: v for k, v in primary_block.items() if k != "raw_results"}
    }

    heldout_block: Optional[dict[str, Any]] = None
    if heldout_testset_path is not None:
        heldout_block = _evaluate_dataset_block(
            testset_path=heldout_testset_path,
            dataset_type="held_out",
            dataset_version=heldout_version,
            mode=mode,
            delay_seconds=delay_seconds,
        )
        datasets["held_out"] = {k: v for k, v in heldout_block.items() if k != "raw_results"}

    primary_mode = "verified" if "verified" in primary_block["summary"] else "first_pass"
    before_after: Optional[dict[str, Any]] = None
    if baseline_path and baseline_path.is_file():
        baseline_data = json.loads(baseline_path.read_text(encoding="utf-8"))
        before_summary = baseline_data.get("summary", {}).get(primary_mode) or baseline_data.get(
            "summary", {}
        ).get("first_pass")
        after_summary = primary_block["summary"][primary_mode]
        before_after = {
            "improvement_description": improvement_note
            or "Targeted prompt and rule refinements based on measured baseline failures.",
            "baseline_run_date": baseline_data.get("run_date"),
            "after_run_date": primary_block["run_date"],
            "mode_compared": primary_mode,
            "before": before_summary,
            "after": after_summary,
        }

    file_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, Any] = {
        **primary_block,
        "before_after": before_after,
        "datasets": datasets,
        "leakage_check": leakage_check,
        "insufficient_evaluation_data": (
            heldout_block["insufficient_evaluation_data"]
            if heldout_block is not None
            else primary_block["insufficient_evaluation_data"]
        ),
    }
    if heldout_block is not None:
        report["heldout_raw_results"] = heldout_block["raw_results"]

    if output_path is None:
        results_dir = default_repo_root() / "eval" / "results"
        results_dir.mkdir(parents=True, exist_ok=True)
        output_path = results_dir / f"{file_stamp}.json"
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)

    output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"output_path": str(output_path), "report": report}


def _fmt_metric(val: Optional[float]) -> str:
    return "N/A" if val is None else f"{val * 100:.1f}%"


def _print_dataset_summary(label: str, block: dict[str, Any]) -> None:
    print(f"\n================ {label.upper()} ({block['dataset_type']} / {block['dataset_version']}) ================")
    print(
        f"Model: {block['model']} | Prompt: {block['prompt_version']} | Rules: {block['rules_version']} | "
        f"Requests: {block['testset_size']} | Review: {block['review_status']}"
    )
    for m_name, metrics in block["summary"].items():
        print(f"\n--- {m_name.upper()} ---")
        print(
            f"  Evidence validity:         {metrics['evidence_validity']['valid']}/{metrics['evidence_validity']['total']} "
            f"({_fmt_metric(metrics['evidence_validity']['rate'])})"
        )
        for key, title in (
            ("confirmed_prf1", "Confirmed P/R/F1"),
            ("unclear_prf1", "Unclear P/R/F1"),
            ("missing_prf1", "Missing P/R/F1"),
            ("ambiguity_prf1", "Ambiguity P/R/F1"),
            ("conflict_prf1", "Conflict P/R/F1"),
            ("pending_dependency_prf1", "Pending Dep P/R/F1"),
        ):
            p = metrics[key]
            print(
                f"  {title:<26} P={_fmt_metric(p['precision'])} R={_fmt_metric(p['recall'])} F1={_fmt_metric(p['f1'])} "
                f"(TP={p['tp']} FP={p['fp']} FN={p['fn']})"
            )
        print(
            f"  Question relevance:        {metrics['question_relevance']['relevant']}/{metrics['question_relevance']['total']} "
            f"({_fmt_metric(metrics['question_relevance']['rate'])})"
        )
        print(
            f"  Duplicate question rate:   {metrics['duplicate_question_rate']['duplicates']}/{metrics['duplicate_question_rate']['total']} "
            f"({_fmt_metric(metrics['duplicate_question_rate']['rate'])})"
        )
        print(
            f"  Unsupported finding rate:  {metrics['unsupported_finding_rate']['unsupported']}/{metrics['unsupported_finding_rate']['total']} "
            f"({_fmt_metric(metrics['unsupported_finding_rate']['rate'])})"
        )
    pc = block.get("pass_comparison", {}).get("second_pass_auditor", {})
    if pc:
        print(f"  Second-pass verdict:       {pc.get('verdict_note')}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run BriefReady measured quality evaluation.")
    parser.add_argument("--mode", choices=["first_pass", "verified", "both"], default="both")
    parser.add_argument("--testset", type=Path, default=default_repo_root() / "eval" / "testset.jsonl")
    parser.add_argument("--heldout-testset", type=Path, default=None)
    parser.add_argument("--dataset-type", choices=["development", "validation", "held_out"], default="development")
    parser.add_argument("--dataset-version", type=str, default=None)
    parser.add_argument("--heldout-version", type=str, default="heldout-v1.0")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--baseline", type=Path, default=None)
    parser.add_argument("--improvement-note", type=str, default=None)
    parser.add_argument("--delay-seconds", type=float, default=0.0)
    args = parser.parse_args(argv)

    result = run_evaluation(
        testset_path=args.testset,
        heldout_testset_path=args.heldout_testset,
        dataset_type=args.dataset_type,
        dataset_version=args.dataset_version,
        heldout_version=args.heldout_version,
        output_path=args.output,
        mode=args.mode,
        baseline_path=args.baseline,
        improvement_note=args.improvement_note,
        delay_seconds=args.delay_seconds,
    )
    report = result["report"]
    print(f"Saved evaluation report to: {result['output_path']}")
    for ds_key, ds_block in report.get("datasets", {}).items():
        _print_dataset_summary(ds_key, ds_block)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
