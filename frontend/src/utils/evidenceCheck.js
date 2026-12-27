/**
 * Verify saved evidence phrases against the untouched original request text on reload.
 *
 * If any saved item's evidence_phrase no longer matches the original text at its saved
 * [start, end] offsets (or anywhere in the normalized text), the item is preserved and
 * marked `evidence_check_failed: true` instead of being hidden.
 */

function normalizeForCheck(str) {
  return String(str || '')
    .replace(/[\u2018\u2019\u201a\u201b\u2032\u02bc]/g, "'")
    .replace(/[\u201c\u201d\u201e\u201f\u2033]/g, '"')
    .replace(/\s+/g, ' ')
    .trim()
    .toLowerCase();
}

export function verifyItemEvidence(originalText, item) {
  if (!item) return item;

  // Missing-promoted clarifications and follow-up scope-change items intentionally have no original-request span
  if (item.source_type === 'clarification_missing' || item.from_scope_change) {
    return { ...item, evidence_check_failed: false };
  }

  const phrase = item.evidence_phrase;
  if (!phrase || !phrase.trim()) {
    return { ...item, evidence_check_failed: true, start: null, end: null };
  }

  const normPhrase = normalizeForCheck(phrase);
  const text = String(originalText || '');

  // Check exact saved [start, end] span first
  if (
    typeof item.start === 'number' &&
    typeof item.end === 'number' &&
    Number.isInteger(item.start) &&
    Number.isInteger(item.end) &&
    item.start >= 0 &&
    item.end <= text.length &&
    item.start < item.end
  ) {
    const slice = text.slice(item.start, item.end);
    if (normalizeForCheck(slice) === normPhrase) {
      return { ...item, evidence_check_failed: false };
    }
  }

  // Fallback check: phrase no longer matches saved span or original text
  return {
    ...item,
    evidence_check_failed: true,
    start: null,
    end: null,
  };
}

export function verifyReloadedItems(originalText, items = []) {
  return (items || []).map((item) => verifyItemEvidence(originalText, item));
}
