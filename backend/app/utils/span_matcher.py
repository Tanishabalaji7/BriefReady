"""Normalized evidence span matcher with original-text character offset mapping.

This utility matches candidate evidence phrases against the untouched original
client request while normalizing:
  - Case differences (case-insensitive)
  - Whitespace runs (repeated spaces, tabs, newlines collapsed to a single space)
  - Smart quotes / curly apostrophes vs straight quotes

Crucially, it never computes indices from a mutated copy of the original text.
Instead, it builds a parallel normalized-character-to-original-character index
map so every returned (start, end) pair indexes directly into the original,
unmodified source string.

Deterministic multi-occurrence resolution strategy:
  1. Find all occurrences of the normalized evidence phrase in the normalized
     source text.
  2. Prefer matches aligned on alphanumeric word boundaries when at least one
     word-boundary match exists.
  3. Score remaining candidates by token overlap between the surrounding
     original-text window (+/- 90 chars) and optional contextual text
     (context_hint / requirement / explanation).
  4. Prefer spans not yet claimed by an earlier item when scores tie.
  5. Tie-break deterministically by earliest start offset in document order.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

_QUOTE_TRANSLATION: dict[str, str] = {
    "\u2018": "'",  # left single quotation mark
    "\u2019": "'",  # right single quotation mark
    "\u201a": "'",  # single low-9 quotation mark
    "\u201b": "'",  # single high-reversed-9 quotation mark
    "\u2032": "'",  # prime
    "\u02bc": "'",  # modifier letter apostrophe
    "\u201c": '"',  # left double quotation mark
    "\u201d": '"',  # right double quotation mark
    "\u201e": '"',  # double low-9 quotation mark
    "\u201f": '"',  # double high-reversed-9 quotation mark
    "\u2033": '"',  # double prime
}

_STOP_WORDS = {
    "the", "and", "for", "that", "this", "with", "from", "have", "should",
    "must", "need", "needs", "will", "would", "could", "can", "are", "was",
    "were", "not", "but", "into", "about", "there", "their", "they", "them",
    "our", "your", "his", "her", "its", "all", "any", "some", "more", "very",
    "just", "also", "been", "being", "than", "then", "what", "when", "where",
    "which", "who", "how", "why", "website", "project", "client", "request",
    "requirement", "unclear", "ambiguous", "defined", "specified", "statement",
}

_TOKEN_RE = re.compile(r"[a-z0-9]{3,}")


@dataclass(frozen=True)
class NormalizedSource:
    """Holds the untouched source string alongside its normalized projection."""

    original: str
    normalized: str
    index_map: tuple[int, ...]


def normalize_with_index_map(text: str) -> NormalizedSource:
    """Normalize text while mapping every normalized character to its original index."""
    norm_chars: list[str] = []
    index_map: list[int] = []
    prev_was_space = False

    for orig_idx, ch in enumerate(text):
        if ch.isspace():
            if not prev_was_space:
                norm_chars.append(" ")
                index_map.append(orig_idx)
                prev_was_space = True
            continue

        prev_was_space = False
        mapped = _QUOTE_TRANSLATION.get(ch, ch).lower()
        for out_ch in mapped:
            norm_chars.append(out_ch)
            index_map.append(orig_idx)

    return NormalizedSource(
        original=text,
        normalized="".join(norm_chars),
        index_map=tuple(index_map),
    )


def normalize_phrase(phrase: str) -> str:
    """Normalize a candidate evidence phrase using the exact same rules."""
    stripped = phrase.strip()
    if not stripped:
        return ""
    return normalize_with_index_map(stripped).normalized.strip()


def _is_word_boundary_match(original: str, start: int, end: int) -> bool:
    """Return True if the span does not cut through the middle of an alphanumeric word."""
    if start > 0 and original[start - 1].isalnum() and original[start].isalnum():
        return False
    if end < len(original) and original[end - 1].isalnum() and original[end].isalnum():
        return False
    return True


def _extract_context_tokens(text: str, exclude_tokens: set[str]) -> set[str]:
    tokens = set(_TOKEN_RE.findall(text.lower()))
    return {tok for tok in tokens if tok not in _STOP_WORDS and tok not in exclude_tokens}


def find_all_evidence_spans(
    source: NormalizedSource,
    evidence_phrase: str,
) -> list[tuple[int, int]]:
    """Find all (start, end) spans in source.original matching evidence_phrase."""
    norm_phrase = normalize_phrase(evidence_phrase)
    if not norm_phrase or not source.normalized:
        return []

    spans: list[tuple[int, int]] = []
    phrase_len = len(norm_phrase)
    search_pos = 0

    while True:
        match_start = source.normalized.find(norm_phrase, search_pos)
        if match_start == -1:
            break
        match_end = match_start + phrase_len
        orig_start = source.index_map[match_start]
        orig_end = source.index_map[match_end - 1] + 1

        if 0 <= orig_start < orig_end <= len(source.original):
            span = (orig_start, orig_end)
            if not spans or spans[-1] != span:
                spans.append(span)

        search_pos = match_start + 1

    return spans


def match_evidence_span(
    original_text: str,
    evidence_phrase: str,
    *,
    normalized_source: Optional[NormalizedSource] = None,
    context_text: Optional[str] = None,
    used_spans: Optional[Iterable[tuple[int, int]]] = None,
) -> Optional[tuple[int, int]]:
    """Locate evidence_phrase in original_text and return exact (start, end) offsets.

    Returns None if evidence_phrase is empty or cannot be verified against original_text.
    """
    if not original_text or not evidence_phrase or not evidence_phrase.strip():
        return None

    source = normalized_source or normalize_with_index_map(original_text)
    candidates = find_all_evidence_spans(source, evidence_phrase)
    if not candidates:
        return None

    # 1. Prefer word-boundary aligned matches when available
    boundary_candidates = [
        span for span in candidates if _is_word_boundary_match(source.original, span[0], span[1])
    ]
    if boundary_candidates:
        candidates = boundary_candidates

    if len(candidates) == 1:
        return candidates[0]

    # 2. Contextual disambiguation + unused-span preference + document-order tie-break
    used_set = set(used_spans) if used_spans else set()
    phrase_tokens = set(_TOKEN_RE.findall(normalize_phrase(evidence_phrase)))
    context_tokens = (
        _extract_context_tokens(context_text, phrase_tokens) if context_text else set()
    )

    def _sentence_bounds(pos_start: int, pos_end: int) -> tuple[int, int]:
        left = pos_start
        while left > 0 and source.original[left - 1] not in ".!?\n":
            left -= 1
        right = pos_end
        text_len = len(source.original)
        while right < text_len and source.original[right] not in ".!?\n":
            right += 1
        return (left, right)

    def candidate_sort_key(span: tuple[int, int]) -> tuple[int, int, int]:
        start, end = span
        score = 0
        if context_tokens:
            sent_start, sent_end = _sentence_bounds(start, end)
            sent_tokens = set(_TOKEN_RE.findall(source.original[sent_start:sent_end].lower()))
            near_start = max(0, start - 35)
            near_end = min(len(source.original), end + 35)
            near_tokens = set(_TOKEN_RE.findall(source.original[near_start:near_end].lower()))
            wide_start = max(0, start - 90)
            wide_end = min(len(source.original), end + 90)
            wide_tokens = set(_TOKEN_RE.findall(source.original[wide_start:wide_end].lower()))

            score = (
                3 * len(context_tokens & sent_tokens)
                + 2 * len(context_tokens & near_tokens)
                + len(context_tokens & wide_tokens)
            )
        is_used = 1 if span in used_set else 0
        # Sort ascending: higher score (-score), unused first (0 < 1), earliest start
        return (-score, is_used, start)

    candidates.sort(key=candidate_sort_key)
    return candidates[0]
