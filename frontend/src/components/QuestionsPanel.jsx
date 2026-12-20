import React, { useMemo, useState } from 'react';
import { Check, Copy, HelpCircle, ShieldAlert } from 'lucide-react';
import { formatQuestionsForClient } from '../utils/briefFormatter';

const INITIAL_VISIBLE_QUESTIONS = 8;

export function QuestionsPanel({
  questions,
  unclearItems,
  missingItems,
  onSelectRelatedItem,
}) {
  const [copied, setCopied] = useState(false);
  const [showAll, setShowAll] = useState(false);

  const sortedQuestions = useMemo(() => {
    return [...questions].sort((a, b) => {
      const aContra = a.category?.toLowerCase() === 'contradiction' ? 0 : 1;
      const bContra = b.category?.toLowerCase() === 'contradiction' ? 0 : 1;
      if (aContra !== bContra) return aContra - bContra;
      return (a.priority ?? 3) - (b.priority ?? 3);
    });
  }, [questions]);

  const hasMoreQuestions = sortedQuestions.length > INITIAL_VISIBLE_QUESTIONS;
  const visibleQuestions =
    showAll || !hasMoreQuestions
      ? sortedQuestions
      : sortedQuestions.slice(0, INITIAL_VISIBLE_QUESTIONS);

  const itemSummaryMap = useMemo(() => {
    const map = {};
    for (const u of unclearItems) {
      map[u.id] = { label: u.requirement, clickable: true };
    }
    for (const m of missingItems) {
      map[m.id] = { label: m.decision, clickable: false };
    }
    return map;
  }, [unclearItems, missingItems]);

  const handleCopyQuestions = async () => {
    const text = formatQuestionsForClient(sortedQuestions);
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text);
      } else {
        const temp = document.createElement('textarea');
        temp.value = text;
        document.body.appendChild(temp);
        temp.select();
        document.execCommand('copy');
        document.body.removeChild(temp);
      }
      setCopied(true);
      setTimeout(() => setCopied(false), 2200);
    } catch {
      setCopied(false);
    }
  };

  return (
    <section
      id="clarification-questions"
      className="panel-card section-spacer"
      aria-label="Prioritized clarification questions"
      data-testid="questions-panel"
    >
      <div className="panel-header">
        <div>
          <h2 className="panel-title">
            <HelpCircle size={17} aria-hidden="true" />
            Prioritized Clarification Questions
          </h2>
          <p className="panel-subtitle">
            Contradictions are sorted first so high-risk scope conflicts are resolved immediately.
          </p>
        </div>

        <button
          type="button"
          className="btn btn-primary btn-sm"
          onClick={handleCopyQuestions}
          disabled={sortedQuestions.length === 0}
          data-testid="copy-questions-btn"
        >
          {copied ? (
            <>
              <Check size={14} aria-hidden="true" />
              Copied Questions
            </>
          ) : (
            <>
              <Copy size={14} aria-hidden="true" />
              Copy Questions
            </>
          )}
        </button>
      </div>

      <div className="questions-list">
        {sortedQuestions.length === 0 ? (
          <p className="column-empty">
            No open clarification questions remain. All flagged items have been resolved.
          </p>
        ) : (
          <>
            {visibleQuestions.map((q) => {
              const isContradiction = q.category?.toLowerCase() === 'contradiction';
              const related = q.related_item_id ? itemSummaryMap[q.related_item_id] : null;

              return (
                <div
                  key={q.id}
                  className={`question-row ${isContradiction ? 'is-contradiction' : ''}`}
                  data-testid={`question-${q.id}`}
                  data-question-category={q.category}
                >
                  <div className="question-meta">
                    <span className="priority-pill">Priority {q.priority}</span>
                    <span className="item-id-badge">{q.id}</span>
                    <span
                      className={`tag-badge ${
                        isContradiction ? 'tag-contradiction' : 'tag-unclear'
                      }`}
                    >
                      {isContradiction && (
                        <ShieldAlert
                          size={11}
                          style={{ verticalAlign: '-1px', marginRight: '3px' }}
                          aria-hidden="true"
                        />
                      )}
                      {q.category}
                    </span>

                    {q.related_item_id && related && (
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        style={{ padding: '0.12rem 0.5rem', fontSize: '0.73rem' }}
                        onClick={() => onSelectRelatedItem(q.related_item_id)}
                      >
                        Related: {q.related_item_id} — {related.label}
                      </button>
                    )}
                  </div>

                  <p className="question-text">{q.question}</p>
                  <p className="question-reason">
                    <strong>Reason:</strong> {q.reason}
                  </p>
                </div>
              );
            })}

            {hasMoreQuestions && (
              <div style={{ marginTop: '0.5rem', display: 'flex', justifyContent: 'center' }}>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => setShowAll((prev) => !prev)}
                  data-testid="toggle-all-questions-btn"
                >
                  {showAll
                    ? `Show top ${INITIAL_VISIBLE_QUESTIONS} questions`
                    : `Show all ${sortedQuestions.length} questions`}
                </button>
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
}

