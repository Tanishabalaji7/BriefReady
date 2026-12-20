import React, { useEffect, useMemo, useRef } from 'react';
import { FileText } from 'lucide-react';
import { buildHighlightSegments, getSpanKind } from '../utils/highlightSpans';

export function OriginalRequestPane({
  originalText,
  confirmedItems,
  unclearItems,
  selectedItemId,
  selectionSource,
  onSelectHighlight,
}) {
  const containerRef = useRef(null);

  const spans = useMemo(() => {
    const result = [];
    for (const item of confirmedItems) {
      if (typeof item.start === 'number' && typeof item.end === 'number') {
        result.push({
          id: item.id,
          start: item.start,
          end: item.end,
          kind: getSpanKind({ type: 'confirmed' }),
          label: `${item.id}: ${item.requirement}`,
        });
      }
    }
    for (const item of unclearItems) {
      if (typeof item.start === 'number' && typeof item.end === 'number') {
        result.push({
          id: item.id,
          start: item.start,
          end: item.end,
          kind: getSpanKind({ type: 'unclear', ambiguity_tag: item.ambiguity_tag }),
          label: `${item.id} (${item.ambiguity_tag}): ${item.requirement}`,
        });
      }
    }
    return result;
  }, [confirmedItems, unclearItems]);

  const segments = useMemo(
    () => buildHighlightSegments(originalText, spans, selectedItemId),
    [originalText, spans, selectedItemId]
  );

  // Card -> Source scroll tracing
  useEffect(() => {
    if (!selectedItemId || selectionSource !== 'card' || !containerRef.current) {
      return;
    }
    const target =
      containerRef.current.querySelector(`[data-highlight-id="${selectedItemId}"]`) ||
      Array.from(containerRef.current.querySelectorAll('[data-covered-ids]')).find((el) =>
        (el.getAttribute('data-covered-ids') || '').split(',').includes(selectedItemId)
      );
    if (target && typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, [selectedItemId, selectionSource]);

  return (
    <aside className="panel-card original-pane" aria-label="Original client request">
      <div className="panel-header">
        <div>
          <h2 className="panel-title">
            <FileText size={16} aria-hidden="true" />
            Original Client Request
          </h2>
          <p className="panel-subtitle">
            Preserved verbatim. Click any highlighted phrase to inspect its card.
          </p>
        </div>
      </div>

      <div className="legend-row" aria-label="Highlight legend">
        <span className="legend-item">
          <span className="legend-swatch confirmed" aria-hidden="true" />
          Confirmed
        </span>
        <span className="legend-item">
          <span className="legend-swatch unclear" aria-hidden="true" />
          Unclear
        </span>
        <span className="legend-item">
          <span className="legend-swatch contradiction" aria-hidden="true" />
          Contradiction
        </span>
      </div>

      <div
        className="original-text-body"
        ref={containerRef}
        data-testid="original-request-text"
      >
        {segments.map((segment) => {
          if (!segment.itemId) {
            return (
              <React.Fragment key={`plain-${segment.start}-${segment.end}`}>
                {segment.text}
              </React.Fragment>
            );
          }

          const isSelected =
            selectedItemId !== null &&
            (segment.itemId === selectedItemId ||
              segment.coveredItemIds.includes(selectedItemId));

          return (
            <mark
              key={`hl-${segment.start}-${segment.end}-${segment.itemId}`}
              role="button"
              tabIndex={0}
              data-highlight-id={segment.itemId}
              data-covered-ids={segment.coveredItemIds.join(',')}
              data-highlight-kind={segment.kind}
              className={`evidence-highlight kind-${segment.kind} ${isSelected ? 'is-selected' : ''}`}
              onClick={() => onSelectHighlight(segment.itemId)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelectHighlight(segment.itemId);
                }
              }}
              aria-label={`Evidence highlight for item ${segment.itemId}`}
              aria-pressed={isSelected}
            >
              {segment.text}
            </mark>
          );
        })}
      </div>
    </aside>
  );
}

