/**
 * Index-based highlight segment builder with strict overlap resolution.
 *
 * NEVER uses String.replace(). Always slices the original unmodified string
 * using backend-computed [start, end] offsets so no characters are ever lost,
 * duplicated, or reformatted.
 *
 * Exact overlap priority:
 *   Contradiction (3) > Unclear (2) > Confirmed (1)
 */

export const HIGHLIGHT_PRIORITY = {
  confirmed: 1,
  unclear: 2,
  contradiction: 3,
};

/**
 * Determine highlight kind for an item.
 * @param {{ type: 'confirmed' | 'unclear', ambiguity_tag?: string }} item
 * @returns {'confirmed' | 'unclear' | 'contradiction'}
 */
export function getSpanKind(item) {
  if (item.type === 'unclear' && item.ambiguity_tag === 'Contradiction') {
    return 'contradiction';
  }
  return item.type === 'unclear' ? 'unclear' : 'confirmed';
}

/**
 * Build non-overlapping ordered segments covering the entire original text.
 *
 * @param {string} originalText
 * @param {Array<{ id: string, start: number, end: number, kind: 'confirmed'|'unclear'|'contradiction', label?: string }>} spans
 * @param {string | null} selectedItemId
 * @returns {Array<{ text: string, start: number, end: number, kind: string | null, itemId: string | null, coveredItemIds: string[] }>}
 */
export function buildHighlightSegments(originalText, spans = [], selectedItemId = null) {
  if (!originalText) {
    return [];
  }

  const textLen = originalText.length;

  // Filter strictly valid in-bounds spans
  const validSpans = spans
    .filter(
      (s) =>
        s &&
        typeof s.start === 'number' &&
        typeof s.end === 'number' &&
        Number.isInteger(s.start) &&
        Number.isInteger(s.end) &&
        s.start >= 0 &&
        s.end <= textLen &&
        s.start < s.end
    )
    .map((s, order) => ({
      ...s,
      priority: HIGHLIGHT_PRIORITY[s.kind] ?? 1,
      length: s.end - s.start,
      order,
    }));

  if (validSpans.length === 0) {
    return [
      {
        text: originalText,
        start: 0,
        end: textLen,
        kind: null,
        itemId: null,
        coveredItemIds: [],
      },
    ];
  }

  // Collect sorted unique boundary indices
  const boundarySet = new Set([0, textLen]);
  for (const span of validSpans) {
    boundarySet.add(span.start);
    boundarySet.add(span.end);
  }
  const boundaries = Array.from(boundarySet).sort((a, b) => a - b);

  const rawSegments = [];

  for (let i = 0; i < boundaries.length - 1; i += 1) {
    const segStart = boundaries[i];
    const segEnd = boundaries[i + 1];
    if (segStart >= segEnd) continue;

    const covering = validSpans.filter((s) => s.start <= segStart && s.end >= segEnd);

    if (covering.length === 0) {
      rawSegments.push({
        text: originalText.slice(segStart, segEnd),
        start: segStart,
        end: segEnd,
        kind: null,
        itemId: null,
        coveredItemIds: [],
      });
      continue;
    }

    // Sort covering spans by:
    // 1. Strict priority descending (Contradiction > Unclear > Confirmed)
    // 2. If equal priority, currently selected item wins
    // 3. Narrower span preferred for precise clicking
    // 4. Deterministic original order
    covering.sort((a, b) => {
      if (b.priority !== a.priority) return b.priority - a.priority;
      const aSelected = a.id === selectedItemId ? 1 : 0;
      const bSelected = b.id === selectedItemId ? 1 : 0;
      if (bSelected !== aSelected) return bSelected - aSelected;
      if (a.length !== b.length) return a.length - b.length;
      return a.order - b.order;
    });

    const winner = covering[0];
    rawSegments.push({
      text: originalText.slice(segStart, segEnd),
      start: segStart,
      end: segEnd,
      kind: winner.kind,
      itemId: winner.id,
      coveredItemIds: covering.map((c) => c.id),
    });
  }

  // Merge adjacent segments only when they share the exact same winning itemId and kind
  const merged = [];
  for (const seg of rawSegments) {
    const prev = merged[merged.length - 1];
    if (
      prev &&
      prev.itemId === seg.itemId &&
      prev.kind === seg.kind &&
      prev.end === seg.start
    ) {
      prev.text += seg.text;
      prev.end = seg.end;
      const idSet = new Set([...prev.coveredItemIds, ...seg.coveredItemIds]);
      prev.coveredItemIds = Array.from(idSet);
    } else {
      merged.push({ ...seg });
    }
  }

  return merged;
}

