import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  Check,
  CheckCircle2,
  GitCompare,
  Loader2,
  PlusCircle,
  ShieldAlert,
  Sparkles,
  X,
} from 'lucide-react';
import { buildHighlightSegments } from '../utils/highlightSpans';

const DEFAULT_SAMPLE_CHANGE_MESSAGE =
  "Hi! Can we also add a blog section with categories? Let's move the launch date to 30 January so we have extra time to review. Actually, we need to keep the total budget under ₹35,000.";

const HIGHLIGHT_CLASS_MAP = {
  confirmed: 'hl-confirmed',
  unclear: 'hl-unclear',
  contradiction: 'hl-contradiction',
};

function formatDate(isoString) {
  if (!isoString) return '';
  try {
    return new Date(isoString).toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return isoString;
  }
}

export function ScopeChangePanel({
  comparisons = [],
  sampleChangeMessage = '',
  isComparing = false,
  compareError = '',
  isApplying = false,
  applyError = '',
  onCompare,
  onApplyDecisions,
}) {
  const [messageText, setMessageText] = useState('');
  const [activeComparisonId, setActiveComparisonId] = useState(null);
  const [selectedDecisions, setSelectedDecisions] = useState({});
  const [selectedResultId, setSelectedResultId] = useState(null);
  const [showApplyConfirm, setShowApplyConfirm] = useState(false);

  // Automatically select newest comparison when comparisons list updates
  useEffect(() => {
    if (comparisons.length === 0) {
      setActiveComparisonId(null);
      setSelectedDecisions({});
      setSelectedResultId(null);
      setShowApplyConfirm(false);
      return;
    }
    setActiveComparisonId((prev) => {
      if (prev && comparisons.some((c) => c.id === prev)) return prev;
      return comparisons[0].id;
    });
  }, [comparisons]);

  const activeComparison = useMemo(
    () => comparisons.find((c) => c.id === activeComparisonId) || comparisons[0] || null,
    [comparisons, activeComparisonId]
  );

  // Clear local unsaved decisions whenever switching comparison
  useEffect(() => {
    setSelectedDecisions({});
    setSelectedResultId(null);
    setShowApplyConfirm(false);
  }, [activeComparison?.id]);

  const highlightSegments = useMemo(() => {
    if (!activeComparison) return [];
    const res = activeComparison.result || {};
    const spans = [
      ...(res.new || []).map((item) => ({
        id: item.id,
        start: item.start,
        end: item.end,
        kind: 'confirmed',
        label: `New: ${item.title}`,
      })),
      ...(res.changed || []).map((item) => ({
        id: item.id,
        start: item.start,
        end: item.end,
        kind: 'unclear',
        label: `Changed (${item.item_id})`,
      })),
      ...(res.conflicts || []).map((item) => ({
        id: item.id,
        start: item.start,
        end: item.end,
        kind: 'contradiction',
        label: `Conflict (${item.item_id})`,
      })),
    ];
    return buildHighlightSegments(
      activeComparison.message_text || '',
      spans,
      selectedResultId
    );
  }, [activeComparison, selectedResultId]);

  const handleLoadSample = () => {
    setMessageText(sampleChangeMessage || DEFAULT_SAMPLE_CHANGE_MESSAGE);
  };

  const handleSubmitCompare = async (e) => {
    e.preventDefault();
    const trimmed = messageText.trim();
    if (!trimmed || isComparing) return;
    const created = await onCompare(trimmed);
    if (created?.id) {
      setActiveComparisonId(created.id);
      setMessageText('');
    }
  };

  const handlePickDecision = (resultId, decision) => {
    setShowApplyConfirm(false);
    setSelectedDecisions((prev) => {
      if (prev[resultId] === decision) {
        const next = { ...prev };
        delete next[resultId];
        return next;
      }
      return { ...prev, [resultId]: decision };
    });
  };

  const handleApplySelected = async () => {
    if (!activeComparison || isApplying) return;
    const payload = Object.entries(selectedDecisions).map(([result_id, decision]) => ({
      result_id,
      decision,
    }));
    if (payload.length === 0) return;
    const ok = await onApplyDecisions(activeComparison.id, payload);
    if (ok) {
      setSelectedDecisions({});
      setShowApplyConfirm(false);
    }
  };

  const pendingChangeSummaryLines = useMemo(() => {
    if (!activeComparison?.result) return [];
    const res = activeComparison.result;
    const byId = {};
    for (const it of res.new || []) byId[it.id] = { kind: 'new', item: it };
    for (const it of res.changed || []) byId[it.id] = { kind: 'changed', item: it };
    for (const it of res.conflicts || []) byId[it.id] = { kind: 'conflict', item: it };

    return Object.entries(selectedDecisions).map(([rid, dec]) => {
      const entry = byId[rid];
      if (!entry) return `${rid}: ${dec}`;
      if (dec === 'dismiss') return `${rid}: Dismiss (no changes made)`;
      if (dec === 'accept_new') {
        const target = entry.item.suggested_tag === 'Missing Decision' ? 'Missing' : 'Unclear';
        return `${rid}: Add "${entry.item.title}" to ${target} (${entry.item.suggested_tag}) + linked question`;
      }
      if (dec === 'accept_change') {
        return `${rid}: Update ${entry.item.item_id} to "${entry.item.proposed_wording}" and set to Needs re-approval`;
      }
      if (dec === 'mark_conflict') {
        return `${rid}: Flag ${entry.item.item_id} in conflict, add Contradiction item, and rank its question P1`;
      }
      return `${rid}: ${dec}`;
    });
  }, [activeComparison, selectedDecisions]);

  const pendingComparisonsCount = comparisons.filter((c) => c.status === 'pending').length;
  const activeResult = activeComparison?.result || null;
  const appliedMap = activeComparison?.decisions_applied || {};
  const totalFindings = activeResult
    ? (activeResult.new?.length || 0) +
      (activeResult.changed?.length || 0) +
      (activeResult.conflicts?.length || 0)
    : 0;
  const selectedCount = Object.keys(selectedDecisions).length;

  return (
    <section
      id="scope-changes"
      className="panel-card scope-change-panel"
      aria-label="New client message scope change detection"
      data-testid="scope-change-panel"
    >
      <div className="panel-header">
        <div className="panel-title-group">
          <GitCompare size={17} aria-hidden="true" />
          <h3>New client message</h3>
          {pendingComparisonsCount > 0 && (
            <span className="tag-badge tag-contradiction" data-testid="scope-pending-badge">
              {pendingComparisonsCount} pending
            </span>
          )}
        </div>

        <div className="questions-header-actions">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={handleLoadSample}
            data-testid="load-sample-change-btn"
          >
            <Sparkles size={14} aria-hidden="true" />
            Load sample change message
          </button>
        </div>
      </div>

      <div className="scope-change-body">
        <form className="scope-compare-form" onSubmit={handleSubmitCompare}>
          <label htmlFor="scope-message-input" className="clarification-label">
            Paste a follow-up client email or chat message to check for new scope, changed
            requirements, or conflicts against your approved items:
          </label>
          <textarea
            id="scope-message-input"
            className="clarification-input scope-message-textarea"
            value={messageText}
            onChange={(e) => setMessageText(e.target.value)}
            maxLength={8000}
            rows={4}
            placeholder="Paste a new client message here (max 8,000 characters)..."
            data-testid="scope-message-textarea"
          />

          <div className="scope-compare-actions">
            <span className="char-counter">{messageText.length} / 8,000 chars</span>
            <button
              type="submit"
              className="btn btn-primary btn-sm"
              disabled={!messageText.trim() || isComparing}
              data-testid="scope-compare-btn"
            >
              {isComparing ? (
                <>
                  <Loader2 size={14} className="spin" aria-hidden="true" />
                  Comparing...
                </>
              ) : (
                <>
                  <GitCompare size={14} aria-hidden="true" />
                  Compare
                </>
              )}
            </button>
          </div>
        </form>

        {compareError && (
          <div className="alert-banner" role="alert" data-testid="scope-compare-error">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
              <AlertCircle size={15} aria-hidden="true" />
              {compareError}
            </span>
          </div>
        )}

        {comparisons.length > 1 && (
          <div className="scope-comparison-switcher" role="tablist" aria-label="Past comparisons">
            {comparisons.map((comp, idx) => (
              <button
                key={comp.id}
                type="button"
                role="tab"
                aria-selected={activeComparison?.id === comp.id}
                className={`btn btn-secondary btn-xs ${
                  activeComparison?.id === comp.id ? 'is-active-switcher' : ''
                }`}
                onClick={() => setActiveComparisonId(comp.id)}
              >
                Comparison #{comparisons.length - idx} ({comp.status})
              </button>
            ))}
          </div>
        )}

        {activeComparison && activeResult && (
          <div className="scope-comparison-results" data-testid="scope-comparison-results">
            {activeResult.analysis_mode === 'fallback' && (
              <div className="fallback-banner" role="status" data-testid="scope-fallback-banner">
                <AlertTriangle size={16} style={{ flexShrink: 0 }} aria-hidden="true" />
                <div>
                  <strong>Rule-based Scope Checker:</strong>{' '}
                  {activeResult.fallback_reason ||
                    'AI comparison was unavailable; deterministic rule-based scope checking was used.'}
                </div>
              </div>
            )}

            <div className="scope-summary-bar">
              <div className="scope-summary-left">
                <strong data-testid="scope-summary-line">{activeResult.summary}</strong>
                <span className="scope-summary-meta">
                  Checked {formatDate(activeComparison.created_at)}
                  {activeResult.dropped_count > 0
                    ? ` · ${activeResult.dropped_count} unverified evidence item(s) dropped`
                    : ''}
                </span>
              </div>
              <span
                className={`tag-badge ${
                  activeComparison.status === 'pending'
                    ? 'tag-pending'
                    : activeComparison.status === 'applied'
                      ? 'tag-approved'
                      : 'tag-missing'
                }`}
                data-testid="scope-comparison-status"
              >
                {activeComparison.status === 'pending'
                  ? 'Pending review'
                  : activeComparison.status === 'applied'
                    ? 'Decisions applied'
                    : 'Dismissed'}
              </span>
            </div>

            {totalFindings === 0 ? (
              <div className="tab-empty-state" data-testid="scope-no-changes">
                <CheckCircle2 size={22} aria-hidden="true" />
                <h4>No scope changes found.</h4>
                <p>
                  This message does not add new features, change existing wording, or contradict
                  your approved requirements.
                </p>
              </div>
            ) : (
              <>
                <div className="scope-split-grid">
                  {/* Left: Highlighted New Client Message */}
                  <div className="scope-message-pane">
                    <div className="scope-pane-heading">
                      <span>New Message (Highlighted Evidence)</span>
                      <div className="highlight-legend">
                        <span className="legend-item">
                          <span className="legend-swatch confirmed" /> New
                        </span>
                        <span className="legend-item">
                          <span className="legend-swatch unclear" /> Changed
                        </span>
                        <span className="legend-item">
                          <span className="legend-swatch contradiction" /> Conflict
                        </span>
                      </div>
                    </div>

                    <div
                      className="scope-highlighted-text"
                      data-testid="scope-highlighted-message"
                    >
                      {highlightSegments.map((seg, idx) => {
                        if (!seg.kind || !seg.itemId) {
                          return <React.Fragment key={idx}>{seg.text}</React.Fragment>;
                        }
                        const isSelected = seg.coveredItemIds.includes(selectedResultId);
                        return (
                          <button
                            key={`${seg.start}-${seg.end}-${idx}`}
                            type="button"
                            className={`highlight-span ${HIGHLIGHT_CLASS_MAP[seg.kind] || ''} ${
                              isSelected ? 'is-selected' : ''
                            }`}
                            onClick={() => setSelectedResultId(seg.itemId)}
                            title={`Select ${seg.itemId}`}
                            data-testid={`scope-highlight-${seg.itemId}`}
                          >
                            {seg.text}
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {/* Right: Three Result Groups (New, Changed, Conflicts) */}
                  <div className="scope-groups-pane">
                    {/* NEW GROUP */}
                    <div className="scope-group" data-testid="scope-group-new">
                      <h4 className="scope-group-heading is-new">
                        <PlusCircle size={15} aria-hidden="true" />
                        New ({activeResult.new.length})
                      </h4>
                      {activeResult.new.length === 0 ? (
                        <p className="scope-group-empty">No new scope additions found.</p>
                      ) : (
                        activeResult.new.map((item) => {
                          const applied = appliedMap[item.id];
                          const picked = selectedDecisions[item.id];
                          return (
                            <article
                              key={item.id}
                              className={`scope-result-card is-new ${
                                selectedResultId === item.id ? 'is-selected' : ''
                              }`}
                              onClick={() => setSelectedResultId(item.id)}
                              data-testid={`scope-card-${item.id}`}
                            >
                              <div className="card-top-row">
                                <div className="card-id-group">
                                  <span className="item-id-badge">{item.id}</span>
                                  <span className="tag-badge tag-approved">
                                    {item.suggested_tag}
                                  </span>
                                </div>
                                {applied ? (
                                  <span
                                    className="tag-badge tag-missing"
                                    data-testid={`scope-decided-${item.id}`}
                                  >
                                    Decided:{' '}
                                    {applied === 'accept_new' ? 'Added as open item' : 'Dismissed'}
                                  </span>
                                ) : picked ? (
                                  <span
                                    className="tag-badge tag-pending"
                                    data-testid={`scope-decided-${item.id}`}
                                  >
                                    Decided:{' '}
                                    {picked === 'accept_new' ? 'Accept as open item' : 'Dismiss'}
                                  </span>
                                ) : null}
                              </div>
                              <h5 className="scope-result-title">{item.title}</h5>
                              <div className="evidence-quote">
                                <span className="evidence-quote-label">Verbatim evidence</span>
                                &ldquo;{item.evidence}&rdquo;
                              </div>
                              <p className="card-explanation">{item.explanation}</p>
                              {!applied && (
                                <div
                                  className="scope-decision-row"
                                  onClick={(e) => e.stopPropagation()}
                                >
                                  <button
                                    type="button"
                                    className={`btn btn-xs ${
                                      picked === 'accept_new' ? 'btn-primary' : 'btn-secondary'
                                    }`}
                                    onClick={() => handlePickDecision(item.id, 'accept_new')}
                                    data-testid={`decision-accept_new-${item.id}`}
                                  >
                                    <Check size={12} aria-hidden="true" />
                                    Accept as open item
                                  </button>
                                  <button
                                    type="button"
                                    className={`btn btn-xs ${
                                      picked === 'dismiss' ? 'btn-primary' : 'btn-secondary'
                                    }`}
                                    onClick={() => handlePickDecision(item.id, 'dismiss')}
                                    data-testid={`decision-dismiss-${item.id}`}
                                  >
                                    <X size={12} aria-hidden="true" />
                                    Dismiss
                                  </button>
                                </div>
                              )}
                            </article>
                          );
                        })
                      )}
                    </div>

                    {/* CHANGED GROUP */}
                    <div className="scope-group" data-testid="scope-group-changed">
                      <h4 className="scope-group-heading is-changed">
                        <AlertTriangle size={15} aria-hidden="true" />
                        Changed ({activeResult.changed.length})
                      </h4>
                      {activeResult.changed.length === 0 ? (
                        <p className="scope-group-empty">No modified requirements found.</p>
                      ) : (
                        activeResult.changed.map((item) => {
                          const applied = appliedMap[item.id];
                          const picked = selectedDecisions[item.id];
                          return (
                            <article
                              key={item.id}
                              className={`scope-result-card is-changed ${
                                selectedResultId === item.id ? 'is-selected' : ''
                              }`}
                              onClick={() => setSelectedResultId(item.id)}
                              data-testid={`scope-card-${item.id}`}
                            >
                              <div className="card-top-row">
                                <div className="card-id-group">
                                  <span className="item-id-badge">{item.id}</span>
                                  <span className="tag-badge tag-unclear">
                                    Affects {item.item_id}
                                  </span>
                                </div>
                                {applied ? (
                                  <span
                                    className="tag-badge tag-missing"
                                    data-testid={`scope-decided-${item.id}`}
                                  >
                                    Decided:{' '}
                                    {applied === 'accept_change'
                                      ? 'Updated (needs re-approval)'
                                      : 'Dismissed'}
                                  </span>
                                ) : picked ? (
                                  <span
                                    className="tag-badge tag-pending"
                                    data-testid={`scope-decided-${item.id}`}
                                  >
                                    Decided:{' '}
                                    {picked === 'accept_change' ? 'Accept change' : 'Dismiss'}
                                  </span>
                                ) : null}
                              </div>
                              <div className="scope-related-box">
                                <strong>Current item ({item.item_id}):</strong>{' '}
                                {item.related_requirement}
                              </div>
                              <div className="scope-proposed-box">
                                <strong>Proposed wording:</strong> {item.proposed_wording}
                              </div>
                              <div className="evidence-quote">
                                <span className="evidence-quote-label">Verbatim evidence</span>
                                &ldquo;{item.evidence}&rdquo;
                              </div>
                              <p className="card-explanation">{item.explanation}</p>
                              {!applied && (
                                <div
                                  className="scope-decision-row"
                                  onClick={(e) => e.stopPropagation()}
                                >
                                  <button
                                    type="button"
                                    className={`btn btn-xs ${
                                      picked === 'accept_change' ? 'btn-primary' : 'btn-secondary'
                                    }`}
                                    onClick={() => handlePickDecision(item.id, 'accept_change')}
                                    data-testid={`decision-accept_change-${item.id}`}
                                  >
                                    <Check size={12} aria-hidden="true" />
                                    Accept change (re-approve)
                                  </button>
                                  <button
                                    type="button"
                                    className={`btn btn-xs ${
                                      picked === 'dismiss' ? 'btn-primary' : 'btn-secondary'
                                    }`}
                                    onClick={() => handlePickDecision(item.id, 'dismiss')}
                                    data-testid={`decision-dismiss-${item.id}`}
                                  >
                                    <X size={12} aria-hidden="true" />
                                    Dismiss
                                  </button>
                                </div>
                              )}
                            </article>
                          );
                        })
                      )}
                    </div>

                    {/* CONFLICTS GROUP */}
                    <div className="scope-group" data-testid="scope-group-conflicts">
                      <h4 className="scope-group-heading is-conflict">
                        <ShieldAlert size={15} aria-hidden="true" />
                        Conflicts ({activeResult.conflicts.length})
                      </h4>
                      {activeResult.conflicts.length === 0 ? (
                        <p className="scope-group-empty">No direct conflicts found.</p>
                      ) : (
                        activeResult.conflicts.map((item) => {
                          const applied = appliedMap[item.id];
                          const picked = selectedDecisions[item.id];
                          return (
                            <article
                              key={item.id}
                              className={`scope-result-card is-conflict ${
                                selectedResultId === item.id ? 'is-selected' : ''
                              }`}
                              onClick={() => setSelectedResultId(item.id)}
                              data-testid={`scope-card-${item.id}`}
                            >
                              <div className="card-top-row">
                                <div className="card-id-group">
                                  <span className="item-id-badge">{item.id}</span>
                                  <span className="tag-badge tag-contradiction">
                                    Conflicts with {item.item_id}
                                  </span>
                                </div>
                                {applied ? (
                                  <span
                                    className="tag-badge tag-missing"
                                    data-testid={`scope-decided-${item.id}`}
                                  >
                                    Decided:{' '}
                                    {applied === 'mark_conflict'
                                      ? 'Flagged conflict (P1)'
                                      : 'Dismissed'}
                                  </span>
                                ) : picked ? (
                                  <span
                                    className="tag-badge tag-pending"
                                    data-testid={`scope-decided-${item.id}`}
                                  >
                                    Decided:{' '}
                                    {picked === 'mark_conflict' ? 'Flag conflict' : 'Dismiss'}
                                  </span>
                                ) : null}
                              </div>
                              <div className="scope-related-box">
                                <strong>Approved item ({item.item_id}):</strong>{' '}
                                {item.related_requirement}
                              </div>
                              <div className="evidence-quote">
                                <span className="evidence-quote-label">Verbatim evidence</span>
                                &ldquo;{item.evidence}&rdquo;
                              </div>
                              <p className="card-explanation">{item.explanation}</p>
                              {!applied && (
                                <div
                                  className="scope-decision-row"
                                  onClick={(e) => e.stopPropagation()}
                                >
                                  <button
                                    type="button"
                                    className={`btn btn-xs ${
                                      picked === 'mark_conflict'
                                        ? 'btn-primary'
                                        : 'btn-danger-tinted'
                                    }`}
                                    onClick={() => handlePickDecision(item.id, 'mark_conflict')}
                                    data-testid={`decision-mark_conflict-${item.id}`}
                                  >
                                    <ShieldAlert size={12} aria-hidden="true" />
                                    Flag conflict (P1)
                                  </button>
                                  <button
                                    type="button"
                                    className={`btn btn-xs ${
                                      picked === 'dismiss' ? 'btn-primary' : 'btn-secondary'
                                    }`}
                                    onClick={() => handlePickDecision(item.id, 'dismiss')}
                                    data-testid={`decision-dismiss-${item.id}`}
                                  >
                                    <X size={12} aria-hidden="true" />
                                    Dismiss
                                  </button>
                                </div>
                              )}
                            </article>
                          );
                        })
                      )}
                    </div>
                  </div>
                </div>

                {applyError && (
                  <div className="alert-banner" role="alert" data-testid="scope-apply-error">
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
                      <AlertCircle size={15} aria-hidden="true" />
                      {applyError}
                    </span>
                  </div>
                )}

                {activeComparison.status === 'pending' && (
                  <div className="scope-apply-footer-wrap">
                    {showApplyConfirm && selectedCount > 0 ? (
                      <div
                        className="scope-confirm-box"
                        role="region"
                        aria-label="Confirm scope decisions"
                        data-testid="scope-apply-confirm-box"
                      >
                        <strong>Confirm changes to apply ({selectedCount}):</strong>
                        <ul className="scope-confirm-list">
                          {pendingChangeSummaryLines.map((line, i) => (
                            <li key={i}>{line}</li>
                          ))}
                        </ul>
                        <div className="scope-decision-row">
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            disabled={isApplying}
                            onClick={handleApplySelected}
                            data-testid="scope-confirm-apply-btn"
                          >
                            {isApplying ? (
                              <>
                                <Loader2 size={14} className="spin" aria-hidden="true" />
                                Applying...
                              </>
                            ) : (
                              <>
                                <Check size={14} aria-hidden="true" />
                                Confirm &amp; Apply
                              </>
                            )}
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            disabled={isApplying}
                            onClick={() => setShowApplyConfirm(false)}
                            data-testid="scope-cancel-apply-btn"
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div className="scope-apply-footer">
                        <span className="approval-hint">
                          Approved scope is never modified until you choose a decision and confirm
                          Apply.
                        </span>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          disabled={selectedCount === 0 || isApplying}
                          onClick={() => setShowApplyConfirm(true)}
                          data-testid="scope-apply-decisions-btn"
                        >
                          <Check size={14} aria-hidden="true" />
                          Apply {selectedCount > 0 ? `${selectedCount} ` : ''}Decision
                          {selectedCount === 1 ? '' : 's'}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
