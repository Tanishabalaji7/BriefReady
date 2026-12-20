"""Unit tests for the normalized evidence span matcher."""

from __future__ import annotations

from app.utils.span_matcher import match_evidence_span, normalize_with_index_map


def test_exact_match_returns_original_offsets():
    original = "I need a bakery website for my shop."
    span = match_evidence_span(original, "bakery website")
    assert span is not None
    start, end = span
    assert original[start:end] == "bakery website"
    assert (start, end) == (9, 23)


def test_case_insensitive_matching_preserves_original_indices():
    original = "The site must be ready ASAP for launch."
    span = match_evidence_span(original, "asap")
    assert span is not None
    assert original[span[0] : span[1]] == "ASAP"


def test_multiple_whitespace_and_newlines_compute_exact_original_offsets():
    original = "We want a   modern\n\t  bakery   website  soon."
    span = match_evidence_span(original, "modern bakery website")
    assert span is not None
    start, end = span
    assert original[start:end] == "modern\n\t  bakery   website"
    assert start == original.index("modern")
    assert end == original.index("website") + len("website")


def test_smart_quote_normalization_matches_straight_quotes():
    original = "Client said: “it’s a ‘simple’ login” for customers."
    span_double = match_evidence_span(original, '"it\'s a \'simple\' login"')
    assert span_double is not None
    assert original[span_double[0] : span_double[1]] == "“it’s a ‘simple’ login”"

    span_single = match_evidence_span(original, "it's a 'simple' login")
    assert span_single is not None
    assert original[span_single[0] : span_single[1]] == "it’s a ‘simple’ login"


def test_missing_evidence_phrase_returns_none():
    original = "I need a portfolio website for my architecture studio."
    assert match_evidence_span(original, "online checkout with Stripe") is None
    assert match_evidence_span(original, "   ") is None
    assert match_evidence_span("", "website") is None


def test_word_boundary_preference_over_substring():
    original = "Not postmodern, we want a modern bakery website."
    span = match_evidence_span(original, "modern")
    assert span is not None
    assert original[span[0] : span[1]] == "modern"
    assert span[0] == original.index("modern bakery")


def test_repeated_phrase_disambiguation_with_context_and_used_spans():
    original = (
        "Message 1: Keep the checkout simple for buyers.\n"
        "Message 2: Also add a simple login for returning bakers."
    )
    source = normalize_with_index_map(original)

    span_login = match_evidence_span(
        original,
        "simple",
        normalized_source=source,
        context_text="simple login for returning bakers",
    )
    assert span_login is not None
    assert span_login[0] > original.index("Message 2")

    # Without context, used_spans deterministically selects the next unused occurrence
    first = match_evidence_span(original, "simple", normalized_source=source)
    second = match_evidence_span(
        original, "simple", normalized_source=source, used_spans=[first]
    )
    assert first is not None and second is not None
    assert first != second
    assert original[first[0] : first[1]] == "simple"
    assert original[second[0] : second[1]] == "simple"


def test_unicode_dashes_zero_width_outer_quotes_and_trailing_punctuation():
    # En dash & em dash normalized to ASCII hyphen with exact original offsets
    original_dash = "Budget is ₹30,000–₹50,000 — delivery in 2 weeks."
    span_en = match_evidence_span(original_dash, "₹30,000-₹50,000")
    assert span_en is not None
    assert original_dash[span_en[0] : span_en[1]] == "₹30,000–₹50,000"

    span_em = match_evidence_span(original_dash, "₹50,000 - delivery")
    assert span_em is not None
    assert original_dash[span_em[0] : span_em[1]] == "₹50,000 — delivery"

    # Zero-width characters ignored while keeping exact original offsets
    original_zw = "Need a mo\u200bdern web\ufeffsite ASAP."
    span_zw = match_evidence_span(original_zw, "modern website")
    assert span_zw is not None
    assert original_zw[span_zw[0] : span_zw[1]] == "mo\u200bdern web\ufeffsite"

    # Outer wrapping quotes and minor trailing punctuation fallback
    original_plain = "Please get it done ASAP for our launch."
    span_quoted = match_evidence_span(original_plain, '"ASAP."')
    assert span_quoted is not None
    assert original_plain[span_quoted[0] : span_quoted[1]] == "ASAP"

    # Oxford comma drift without inventing words
    original_ox = "It should look modern, clean and professional."
    span_ox = match_evidence_span(original_ox, "modern, clean, and professional")
    assert span_ox is not None
    assert original_ox[span_ox[0] : span_ox[1]] == "modern, clean and professional"

    # Still strictly rejects non-existent/invented words
    assert match_evidence_span(original_ox, "modern, sleek and minimal") is None


def test_ellipsis_bidirectional_normalization_and_single_period_rejection():
    # Unicode ellipsis <-> ASCII triple dot preserve exact original offsets
    orig_uni = "Wait… really?"
    span_from_dots = match_evidence_span(orig_uni, "Wait...")
    assert span_from_dots == (0, 5)
    assert orig_uni[span_from_dots[0] : span_from_dots[1]] == "Wait…"

    orig_dots = "Wait... really?"
    span_from_uni = match_evidence_span(orig_dots, "Wait…")
    assert span_from_uni == (0, 7)
    assert orig_dots[span_from_uni[0] : span_from_uni[1]] == "Wait..."

    # Single period MUST NOT match Unicode ellipsis
    assert match_evidence_span(orig_uni, "Wait.") is None
    assert match_evidence_span("…", ".") is None

