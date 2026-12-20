import { describe, expect, it } from 'vitest';
import { buildHighlightSegments, getSpanKind } from '../utils/highlightSpans';

describe('buildHighlightSegments (index-based highlighting)', () => {
  it('reconstructs the exact original text with zero missing or duplicated characters', () => {
    const original =
      'I need a modern   website for my bakery.\nWe want to launch next week. Actually, launch date is June 15.';
    const spans = [
      { id: 'U7', start: 9, end: 15, kind: 'unclear' }, // "modern"
      { id: 'C1', start: 18, end: 39, kind: 'confirmed' }, // "website for my bakery"
      { id: 'U1', start: 52, end: 68, kind: 'contradiction' }, // "launch next week"
      { id: 'U2', start: 80, end: 102, kind: 'contradiction' }, // "launch date is June 15"
    ];

    const segments = buildHighlightSegments(original, spans);
    const reconstructed = segments.map((s) => s.text).join('');
    expect(reconstructed).toBe(original);

    const hlModern = segments.find((s) => s.itemId === 'U7');
    expect(hlModern?.text).toBe('modern');
    expect(hlModern?.kind).toBe('unclear');

    const hlBakery = segments.find((s) => s.itemId === 'C1');
    expect(hlBakery?.text).toBe('website for my bakery');
    expect(hlBakery?.kind).toBe('confirmed');
  });

  it('enforces exact overlap priority: Contradiction > Unclear > Confirmed', () => {
    const original = 'We need a modern bakery website launching next week.';
    // Overlapping spans:
    // Confirmed covers "modern bakery website launching next week" (10..51)
    // Unclear covers "modern" (10..16)
    // Contradiction covers "launching next week" (32..51)
    const spans = [
      { id: 'C1', start: 10, end: 51, kind: 'confirmed' },
      { id: 'U1', start: 10, end: 16, kind: 'unclear' },
      { id: 'U2', start: 32, end: 51, kind: 'contradiction' },
    ];

    const segments = buildHighlightSegments(original, spans);
    expect(segments.map((s) => s.text).join('')).toBe(original);

    const modernSeg = segments.find((s) => s.text === 'modern');
    expect(modernSeg?.kind).toBe('unclear');
    expect(modernSeg?.itemId).toBe('U1');

    const middleConfirmed = segments.find((s) => s.text === ' bakery website ');
    expect(middleConfirmed?.kind).toBe('confirmed');
    expect(middleConfirmed?.itemId).toBe('C1');

    const contraSeg = segments.find((s) => s.text === 'launching next week');
    expect(contraSeg?.kind).toBe('contradiction');
    expect(contraSeg?.itemId).toBe('U2');
  });

  it('gives Contradiction priority over Unclear when they overlap', () => {
    const original = 'Launch next week ASAP.';
    const spans = [
      { id: 'U_unclear', start: 0, end: 21, kind: 'unclear' },
      { id: 'U_contra', start: 0, end: 16, kind: 'contradiction' },
    ];
    const segments = buildHighlightSegments(original, spans);
    expect(segments.map((s) => s.text).join('')).toBe(original);
    expect(segments[0].kind).toBe('contradiction');
    expect(segments[0].text).toBe('Launch next week');
    expect(segments[1].kind).toBe('unclear');
    expect(segments[1].text).toBe(' ASAP');
  });

  it('maps ambiguity tags to span kinds accurately', () => {
    expect(getSpanKind({ type: 'confirmed' })).toBe('confirmed');
    expect(getSpanKind({ type: 'unclear', ambiguity_tag: 'Subjective Adjective' })).toBe('unclear');
    expect(getSpanKind({ type: 'unclear', ambiguity_tag: 'Contradiction' })).toBe('contradiction');
  });
});

