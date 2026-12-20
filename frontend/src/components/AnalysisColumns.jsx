import React, { useEffect, useRef, useState } from 'react';
import { Check, CheckCircle2, ShieldAlert } from 'lucide-react';

export function AnalysisColumns({
  confirmedItems,
  unclearItems,
  missingItems,
  questions,
  selectedItemId,
  selectionSource,
  onSelectCard,
  onToggleApproveConfirmed,
  onApproveUnclearWithAnswer,
  onApproveMissingWithAnswer,
}) {
  const columnsContainerRef = useRef(null);
  const [draftAnswers, setDraftAnswers] = useState({});

  // Source -> Card scroll tracing
  useEffect(() => {
    if (!selectedItemId || selectionSource !== 'highlight' || !columnsContainerRef.current) {
      return;
    }
    const target = columnsContainerRef.current.querySelector(
      `[data-card-id="${selectedItemId}"]`
    );
    if (target && typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, [selectedItemId, selectionSource]);

  const findRelatedQuestion = (itemId) =>
    questions.find((q) => q.related_item_id === itemId);

  const handleDraftChange = (itemId, value) => {
    setDraftAnswers((prev) => ({ ...prev, [itemId]: value }));
  };

  const handleApproveUnclear = (item) => {
    const answer = (draftAnswers[item.id] || '').trim();
    if (!answer) return;
    onApproveUnclearWithAnswer(item, answer);
    setDraftAnswers((prev) => {
      const next = { ...prev };
      delete next[item.id];
      return next;
    });
  };

  const handleApproveMissing = (item) => {
    const answer = (draftAnswers[item.id] || '').trim();
    if (!answer) return;
    onApproveMissingWithAnswer(item, answer);
    setDraftAnswers((prev) => {
      const next = { ...prev };
      delete next[item.id];
      return next;
    });
  };

  const approvedCount = confirmedItems.filter((c) => c.approved).length;

  return (
    <section
      className="three-columns-grid"
      ref={columnsContainerRef}
      aria-label="Requirement analysis columns"
    >
      {/* COLUMN 1: CONFIRMED */}
      <div className="analysis-column" data-testid="column-confirmed">
        <div className="column-header col-confirmed">
          <h3 className="column-title">Confirmed</h3>
          <span className="column-count">
            {approvedCount}/{confirmedItems.length} approved
          </span>
        </div>

        <div className="column-body">
          {confirmedItems.length === 0 ? (
            <p className="column-empty">
              No explicitly confirmed requirements found yet. Clarify and approve unclear or
              missing items to promote them here.
            </p>
          ) : (
            confirmedItems.map((item) => {
              const hasSpan = typeof item.start === 'number' && typeof item.end === 'number';
              const isSelected = selectedItemId === item.id;

              return (
                <article
                  key={item.id}
                  data-card-id={item.id}
                  data-testid={`card-${item.id}`}
                  className={`item-card card-confirmed ${hasSpan ? 'is-clickable' : ''} ${
                    isSelected ? 'is-selected' : ''
                  }`}
                  onClick={() => {
                    if (hasSpan) onSelectCard(item.id);
                  }}
                >
                  <div className="card-top-row">
                    <span className="item-id-badge">{item.id}</span>
                    <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap' }}>
                      {item.source_type && item.source_type !== 'original' && (
                        <span className="tag-badge tag-clarified">Clarified</span>
                      )}
                      <span
                        className={`tag-badge ${item.approved ? 'tag-approved' : 'tag-pending'}`}
                        data-testid={`status-${item.id}`}
                      >
                        {item.approved ? 'Approved' : 'Pending Approval'}
                      </span>
                    </div>
                  </div>

                  <p className="card-requirement">{item.requirement}</p>

                  {(!item.source_type || item.source_type === 'original') &&
                    item.evidence_phrase && (
                      <div className="evidence-quote">
                        <span className="evidence-quote-label">Original request evidence</span>
                        &ldquo;{item.evidence_phrase}&rdquo;
                      </div>
                    )}

                  {item.source_type === 'clarification_unclear' && (
                    <>
                      {item.evidence_phrase && (
                        <div className="evidence-quote">
                          <span className="evidence-quote-label">Original ambiguous wording</span>
                          &ldquo;{item.evidence_phrase}&rdquo;
                        </div>
                      )}
                      {item.client_answer && (
                        <div className="evidence-quote">
                          <span className="evidence-quote-label">
                            Client clarification (approved separately)
                          </span>
                          {item.client_answer}
                        </div>
                      )}
                    </>
                  )}

                  {item.source_type === 'clarification_missing' && (
                    <div className="evidence-quote">
                      <span className="evidence-quote-label">
                        Client clarification (absent from original request)
                      </span>
                      {item.client_answer}
                    </div>
                  )}

                  <div className="card-footer-actions">
                    <span className="approval-hint">
                      {item.approved
                        ? 'Included in final brief'
                        : 'Must be approved to enter brief'}
                    </span>
                    <button
                      type="button"
                      className={`btn btn-approve ${item.approved ? 'is-approved' : ''}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        onToggleApproveConfirmed(item.id);
                      }}
                      data-testid={`approve-btn-${item.id}`}
                    >
                      {item.approved ? (
                        <>
                          <CheckCircle2 size={14} aria-hidden="true" />
                          Approved
                        </>
                      ) : (
                        <>
                          <Check size={14} aria-hidden="true" />
                          Approve
                        </>
                      )}
                    </button>
                  </div>
                </article>
              );
            })
          )}
        </div>
      </div>

      {/* COLUMN 2: UNCLEAR */}
      <div className="analysis-column" data-testid="column-unclear">
        <div className="column-header col-unclear">
          <h3 className="column-title">Unclear</h3>
          <span className="column-count">{unclearItems.length}</span>
        </div>

        <div className="column-body">
          {unclearItems.length === 0 ? (
            <p className="column-empty">
              All ambiguities and contradictions have been resolved.
            </p>
          ) : (
            unclearItems.map((item) => {
              const isContradiction = item.ambiguity_tag === 'Contradiction';
              const isSelected = selectedItemId === item.id;
              const relatedQuestion = findRelatedQuestion(item.id);
              const draft = draftAnswers[item.id] || '';
              const hasDraft = draft.trim().length > 0;

              return (
                <article
                  key={item.id}
                  data-card-id={item.id}
                  data-testid={`card-${item.id}`}
                  className={`item-card is-clickable ${
                    isContradiction ? 'card-contradiction' : 'card-unclear'
                  } ${isSelected ? 'is-selected' : ''}`}
                  onClick={() => onSelectCard(item.id)}
                >
                  <div className="card-top-row">
                    <span className="item-id-badge">{item.id}</span>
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
                      {item.ambiguity_tag}
                    </span>
                  </div>

                  <p className="card-requirement">{item.requirement}</p>

                  <div className="evidence-quote">
                    <span className="evidence-quote-label">Original evidence phrase</span>
                    &ldquo;{item.evidence_phrase}&rdquo;
                  </div>

                  <p className="card-explanation">{item.explanation}</p>

                  {relatedQuestion && (
                    <div className="card-question-box">
                      <strong>Related Clarification Question</strong>
                      {relatedQuestion.question}
                    </div>
                  )}

                  <div
                    className="clarification-box"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <label
                      htmlFor={`answer-${item.id}`}
                      className="clarification-label"
                    >
                      Paste client clarification (requires explicit approval):
                    </label>
                    <textarea
                      id={`answer-${item.id}`}
                      className="clarification-input"
                      value={draft}
                      onChange={(e) => handleDraftChange(item.id, e.target.value)}
                      placeholder="Paste the client's reply here..."
                      data-testid={`clarification-input-${item.id}`}
                    />

                    {hasDraft && (
                      <div
                        className="clarification-preview"
                        data-testid={`clarification-preview-${item.id}`}
                      >
                        <strong>Pasted clarification (not yet approved):</strong>{' '}
                        {draft.trim()}
                      </div>
                    )}

                    <div className="clarification-actions">
                      <span className="approval-hint">
                        Pasting does not auto-approve
                      </span>
                      <button
                        type="button"
                        className="btn btn-approve"
                        disabled={!hasDraft}
                        onClick={() => handleApproveUnclear(item)}
                        data-testid={`promote-btn-${item.id}`}
                      >
                        <Check size={14} aria-hidden="true" />
                        Approve
                      </button>
                    </div>
                  </div>
                </article>
              );
            })
          )}
        </div>
      </div>

      {/* COLUMN 3: MISSING */}
      <div className="analysis-column" data-testid="column-missing">
        <div className="column-header col-missing">
          <h3 className="column-title">Missing</h3>
          <span className="column-count">{missingItems.length}</span>
        </div>

        <div className="column-body">
          {missingItems.length === 0 ? (
            <p className="column-empty">
              No open missing project decisions remain.
            </p>
          ) : (
            missingItems.map((item) => {
              const relatedQuestion = findRelatedQuestion(item.id);
              const draft = draftAnswers[item.id] || '';
              const hasDraft = draft.trim().length > 0;

              return (
                <article
                  key={item.id}
                  data-card-id={item.id}
                  data-testid={`card-${item.id}`}
                  className="item-card card-missing"
                >
                  <div className="card-top-row">
                    <span className="item-id-badge">{item.id}</span>
                    <span className="tag-badge tag-pending">Not in Request</span>
                  </div>

                  <p className="card-requirement">{item.decision}</p>
                  <p className="card-explanation">
                    <strong>Why it matters:</strong> {item.why_it_matters}
                  </p>

                  {relatedQuestion && (
                    <div className="card-question-box">
                      <strong>Related Clarification Question</strong>
                      {relatedQuestion.question}
                    </div>
                  )}

                  <div className="clarification-box">
                    <label
                      htmlFor={`answer-${item.id}`}
                      className="clarification-label"
                    >
                      Paste client decision (requires explicit approval):
                    </label>
                    <textarea
                      id={`answer-${item.id}`}
                      className="clarification-input"
                      value={draft}
                      onChange={(e) => handleDraftChange(item.id, e.target.value)}
                      placeholder="Paste the client's decision here..."
                      data-testid={`clarification-input-${item.id}`}
                    />

                    {hasDraft && (
                      <div
                        className="clarification-preview"
                        data-testid={`clarification-preview-${item.id}`}
                      >
                        <strong>Pasted client decision (not yet approved):</strong>{' '}
                        {draft.trim()}
                      </div>
                    )}

                    <div className="clarification-actions">
                      <span className="approval-hint">
                        Pasting does not auto-approve
                      </span>
                      <button
                        type="button"
                        className="btn btn-approve"
                        disabled={!hasDraft}
                        onClick={() => handleApproveMissing(item)}
                        data-testid={`promote-btn-${item.id}`}
                      >
                        <Check size={14} aria-hidden="true" />
                        Approve
                      </button>
                    </div>
                  </div>
                </article>
              );
            })
          )}
        </div>
      </div>
    </section>
  );
}

