import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  HelpCircle,
  ShieldAlert,
} from 'lucide-react';

export function AnalysisColumns({
  activeTab,
  onChangeTab,
  confirmedItems,
  unclearItems,
  conflictCount,
  missingItems,
  questions,
  verification = null,
  selectedItemId,
  selectionSource,
  onSelectCard,
  onToggleApproveConfirmed,
  onApproveUnclearWithAnswer,
  onApproveMissingWithAnswer,
}) {
  const panelBodyRef = useRef(null);
  const [draftAnswers, setDraftAnswers] = useState({});

  const verdictById = {};
  const overlapById = {};
  if (verification?.status === 'completed') {
    for (const v of verification.verdicts || []) {
      if (v && v.item_id) verdictById[v.item_id] = v;
    }
    for (const ov of verification.overlaps || []) {
      if (!ov || !Array.isArray(ov.item_ids)) continue;
      for (const iid of ov.item_ids) {
        if (!overlapById[iid]) overlapById[iid] = ov;
      }
    }
  }

  // Source -> Card scroll tracing (re-runs after activeTab switches to reveal target card)
  useEffect(() => {
    if (!selectedItemId || selectionSource !== 'highlight' || !panelBodyRef.current) {
      return;
    }
    const target = panelBodyRef.current.querySelector(
      `[data-card-id="${selectedItemId}"]`
    );
    if (target && typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, [selectedItemId, selectionSource, activeTab]);

  const findRelatedQuestion = (itemId) =>
    questions.find(
      (q) =>
        q.related_item_id === itemId ||
        (Array.isArray(q.related_item_ids) && q.related_item_ids.includes(itemId))
    );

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
  const contradictionCount = unclearItems.filter(
    (u) => u.ambiguity_tag === 'Contradiction'
  ).length;
  const nonContradictionUnclearCount = unclearItems.length - contradictionCount;
  const distinctConflicts =
    typeof conflictCount === 'number' && conflictCount > 0
      ? conflictCount
      : contradictionCount;

  const tabs = [
    {
      id: 'confirmed',
      label: 'Confirmed',
      count: confirmedItems.length,
      icon: CheckCircle2,
      sublabel: `${approvedCount} approved`,
    },
    {
      id: 'unclear',
      label: 'Unclear',
      count: nonContradictionUnclearCount,
      icon: AlertTriangle,
      sublabel:
        contradictionCount > 0
          ? `+ ${distinctConflicts} conflict${distinctConflicts === 1 ? '' : 's'} (${contradictionCount} ${contradictionCount === 1 ? 'statement' : 'statements'})`
          : null,
    },
    {
      id: 'missing',
      label: 'Missing',
      count: missingItems.length,
      icon: HelpCircle,
      sublabel: null,
    },
  ];

  return (
    <section
      className="panel-card analysis-tabbed-panel"
      aria-label="Requirement analysis panel"
      data-testid="analysis-tabbed-panel"
    >
      {/* Category Tab Navigation */}
      <div
        className="category-tablist"
        role="tablist"
        aria-label="Analysis categories"
      >
        {tabs.map((tab) => {
          const Icon = tab.icon;
          const isActive = activeTab === tab.id;

          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              id={`tab-${tab.id}`}
              aria-selected={isActive}
              aria-controls={`tabpanel-${tab.id}`}
              data-testid={`tab-${tab.id}`}
              className={`category-tab tab-${tab.id} ${isActive ? 'is-active' : ''}`}
              onClick={() => onChangeTab(tab.id)}
            >
              <span className="category-tab-main">
                <Icon size={15} aria-hidden="true" />
                <span>{tab.label}</span>
                <span className="category-tab-count" data-testid={`tab-count-${tab.id}`}>
                  ({tab.count})
                </span>
              </span>
              {tab.sublabel && (
                <span
                  className={`category-tab-meta ${
                    tab.id === 'unclear' && contradictionCount > 0 ? 'has-contradiction' : ''
                  }`}
                >
                  {tab.sublabel}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {/* Active Category Tab Panel */}
      <div
        ref={panelBodyRef}
        id={`tabpanel-${activeTab}`}
        role="tabpanel"
        aria-labelledby={`tab-${activeTab}`}
        className="analysis-tabpanel-body"
        data-testid={`tabpanel-${activeTab}`}
      >
        {/* CONFIRMED TAB */}
        {activeTab === 'confirmed' && (
          <div className="cards-list" data-testid="column-confirmed">
            {confirmedItems.length === 0 ? (
              <div className="tab-empty-state" data-testid="empty-confirmed">
                <CheckCircle2 size={24} aria-hidden="true" />
                <h4>No confirmed requirements yet</h4>
                <p>
                  No explicit requirements were extracted directly from the request. Switch to{' '}
                  <strong>Unclear</strong> or <strong>Missing</strong>, paste client
                  clarifications, and explicitly approve items to promote them here.
                </p>
              </div>
            ) : (
              confirmedItems.map((item) => {
                const hasSpan =
                  typeof item.start === 'number' && typeof item.end === 'number';
                const isSelected = selectedItemId === item.id;
                const verdict = verdictById[item.id];
                const isWeakVerdict =
                  verdict && (verdict.verdict === 'weak' || verdict.verdict === 'unsupported');
                const overlap = overlapById[item.id];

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
                      <div className="card-id-group">
                        <span className="item-id-badge">{item.id}</span>
                        {item.source_type && item.source_type !== 'original' && (
                          <span className="tag-badge tag-clarified">
                            Approved from Clarification
                          </span>
                        )}
                        {item.evidence_check_failed && (
                          <span
                            className="tag-badge tag-contradiction"
                            data-testid={`evidence-failed-${item.id}`}
                          >
                            Evidence check failed
                          </span>
                        )}
                        {item.in_conflict && (
                          <span
                            className="tag-badge tag-contradiction"
                            data-testid={`in-conflict-${item.id}`}
                          >
                            In conflict
                          </span>
                        )}
                        {isWeakVerdict && (
                          <span
                            className="tag-badge tag-unclear"
                            title={verdict.reason}
                            data-testid={`verification-weak-${item.id}`}
                          >
                            Verification: weak support
                          </span>
                        )}
                        {overlap && (
                          <span
                            className="tag-badge tag-pending"
                            title={overlap.reason}
                            data-testid={`verification-overlap-${item.id}`}
                          >
                            Possible duplicate
                          </span>
                        )}
                      </div>
                      <span
                        className={`tag-badge ${
                          item.approved ? 'tag-approved' : 'tag-pending'
                        }`}
                        data-testid={`status-${item.id}`}
                      >
                        {item.approved
                          ? 'Approved'
                          : item.needs_reapproval
                            ? 'Needs re-approval'
                            : 'Pending Approval'}
                      </span>
                    </div>

                    <h4 className="card-requirement">{item.requirement}</h4>

                    {isWeakVerdict && (
                      <div
                        className="verification-note-box"
                        data-testid={`verification-reason-${item.id}`}
                      >
                        <strong>Verification: weak support</strong> — {verdict.reason}
                      </div>
                    )}

                    {overlap && (
                      <div className="verification-note-box">
                        <strong>Possible duplicate ({overlap.item_ids.join(', ')})</strong> —{' '}
                        {overlap.reason}
                      </div>
                    )}

                    {item.previous_requirement && (
                      <div className="evidence-quote">
                        <span className="evidence-quote-label">Previous wording</span>
                        {item.previous_requirement}
                      </div>
                    )}

                    {item.in_conflict && item.conflict_evidence && (
                      <div className="evidence-quote">
                        <span className="evidence-quote-label">Conflicting follow-up statement</span>
                        &ldquo;{item.conflict_evidence}&rdquo;
                      </div>
                    )}

                    {(!item.source_type || item.source_type === 'original') &&
                      item.evidence_phrase && (
                        <div className="evidence-quote">
                          <span className="evidence-quote-label">
                            Original request evidence
                          </span>
                          &ldquo;{item.evidence_phrase}&rdquo;
                        </div>
                      )}

                    {item.source_type === 'clarification_unclear' && (
                      <div className="evidence-pair">
                        {item.evidence_phrase && (
                          <div className="evidence-quote">
                            <span className="evidence-quote-label">
                              Original ambiguous wording
                            </span>
                            &ldquo;{item.evidence_phrase}&rdquo;
                          </div>
                        )}
                        {item.client_answer && (
                          <div className="evidence-quote is-clarification">
                            <span className="evidence-quote-label">
                              Client clarification (approved separately)
                            </span>
                            {item.client_answer}
                          </div>
                        )}
                      </div>
                    )}

                    {item.source_type === 'clarification_missing' && (
                      <div className="evidence-quote is-clarification">
                        <span className="evidence-quote-label">
                          Client clarification (absent from original request)
                        </span>
                        {item.client_answer}
                      </div>
                    )}

                    <div className="card-footer-actions">
                      <span className="approval-hint">
                        {item.approved
                          ? 'Included in final editable brief & PDF export'
                          : 'Click Approve to include this requirement in agreed scope'}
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
        )}

        {/* UNCLEAR TAB */}
        {activeTab === 'unclear' && (
          <div className="cards-list" data-testid="column-unclear">
            {unclearItems.length === 0 ? (
              <div className="tab-empty-state" data-testid="empty-unclear">
                <CheckCircle2 size={24} aria-hidden="true" />
                <h4>No unclear items remaining</h4>
                <p>
                  All identified ambiguities, hidden scope multipliers, and contradictions
                  have been resolved.
                </p>
              </div>
            ) : (
              unclearItems.map((item) => {
                const isContradiction = item.ambiguity_tag === 'Contradiction';
                const isSelected = selectedItemId === item.id;
                const relatedQuestion = findRelatedQuestion(item.id);
                const draft = draftAnswers[item.id] || '';
                const hasDraft = draft.trim().length > 0;
                const verdict = verdictById[item.id];
                const isWeakVerdict =
                  verdict && (verdict.verdict === 'weak' || verdict.verdict === 'unsupported');
                const overlap = overlapById[item.id];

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
                      <div className="card-id-group">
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
                        {item.evidence_check_failed && (
                          <span
                            className="tag-badge tag-contradiction"
                            data-testid={`evidence-failed-${item.id}`}
                          >
                            Evidence check failed
                          </span>
                        )}
                        {isWeakVerdict && (
                          <span
                            className="tag-badge tag-unclear"
                            title={verdict.reason}
                            data-testid={`verification-weak-${item.id}`}
                          >
                            Verification: weak support
                          </span>
                        )}
                        {overlap && (
                          <span
                            className="tag-badge tag-pending"
                            title={overlap.reason}
                            data-testid={`verification-overlap-${item.id}`}
                          >
                            Possible duplicate
                          </span>
                        )}
                      </div>
                      <span className="tag-badge tag-pending">To be confirmed</span>
                    </div>

                    <h4 className="card-requirement">{item.requirement}</h4>

                    {isWeakVerdict && (
                      <div
                        className="verification-note-box"
                        data-testid={`verification-reason-${item.id}`}
                      >
                        <strong>Verification: weak support</strong> — {verdict.reason}
                      </div>
                    )}

                    {overlap && (
                      <div className="verification-note-box">
                        <strong>Possible duplicate ({overlap.item_ids.join(', ')})</strong> —{' '}
                        {overlap.reason}
                      </div>
                    )}

                    <div className="evidence-quote">
                      <span className="evidence-quote-label">
                        {item.from_scope_change
                          ? 'Follow-up client message evidence'
                          : 'Original evidence phrase'}
                      </span>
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
                          Pasting an answer does not automatically approve it
                        </span>
                        <button
                          type="button"
                          className="btn btn-approve"
                          disabled={!hasDraft}
                          onClick={() => handleApproveUnclear(item)}
                          data-testid={`promote-btn-${item.id}`}
                        >
                          <Check size={14} aria-hidden="true" />
                          Approve &amp; Move to Confirmed
                        </button>
                      </div>
                    </div>
                  </article>
                );
              })
            )}
          </div>
        )}

        {/* MISSING TAB */}
        {activeTab === 'missing' && (
          <div className="cards-list" data-testid="column-missing">
            {missingItems.length === 0 ? (
              <div className="tab-empty-state" data-testid="empty-missing">
                <CheckCircle2 size={24} aria-hidden="true" />
                <h4>No missing decisions remaining</h4>
                <p>
                  All open project decisions have been clarified and promoted or resolved.
                </p>
              </div>
            ) : (
              missingItems.map((item) => {
                const isSelected = selectedItemId === item.id;
                const relatedQuestion = findRelatedQuestion(item.id);
                const draft = draftAnswers[item.id] || '';
                const hasDraft = draft.trim().length > 0;
                const verdict = verdictById[item.id];
                const isWeakVerdict =
                  verdict && (verdict.verdict === 'weak' || verdict.verdict === 'unsupported');
                const overlap = overlapById[item.id];

                return (
                  <article
                    key={item.id}
                    data-card-id={item.id}
                    data-testid={`card-${item.id}`}
                    className={`item-card card-missing ${isSelected ? 'is-selected' : ''}`}
                  >
                    <div className="card-top-row">
                      <div className="card-id-group">
                        <span className="item-id-badge">{item.id}</span>
                        <span className="tag-badge tag-missing">Missing Decision</span>
                        {isWeakVerdict && (
                          <span
                            className="tag-badge tag-unclear"
                            title={verdict.reason}
                            data-testid={`verification-weak-${item.id}`}
                          >
                            Verification: weak support
                          </span>
                        )}
                        {overlap && (
                          <span
                            className="tag-badge tag-pending"
                            title={overlap.reason}
                            data-testid={`verification-overlap-${item.id}`}
                          >
                            Possible duplicate
                          </span>
                        )}
                      </div>
                      <span className="tag-badge tag-pending">Not in Original Request</span>
                    </div>

                    <h4 className="card-requirement">{item.decision}</h4>
                    {isWeakVerdict && (
                      <div
                        className="verification-note-box"
                        data-testid={`verification-reason-${item.id}`}
                      >
                        <strong>Verification: weak support</strong> — {verdict.reason}
                      </div>
                    )}
                    {overlap && (
                      <div className="verification-note-box">
                        <strong>Possible duplicate ({overlap.item_ids.join(', ')})</strong> —{' '}
                        {overlap.reason}
                      </div>
                    )}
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
                          Pasting an answer does not automatically approve it
                        </span>
                        <button
                          type="button"
                          className="btn btn-approve"
                          disabled={!hasDraft}
                          onClick={() => handleApproveMissing(item)}
                          data-testid={`promote-btn-${item.id}`}
                        >
                          <Check size={14} aria-hidden="true" />
                          Approve &amp; Move to Confirmed
                        </button>
                      </div>
                    </div>
                  </article>
                );
              })
            )}
          </div>
        )}
      </div>
    </section>
  );
}
