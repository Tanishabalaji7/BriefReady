import React, { useMemo, useState } from 'react';
import {
  Check,
  Copy,
  ExternalLink,
  HelpCircle,
  Link2,
  Loader2,
  ShieldAlert,
  Trash2,
} from 'lucide-react';
import { formatQuestionsForClient } from '../utils/briefFormatter';

const INITIAL_VISIBLE_QUESTIONS = 8;

function formatExpiryDate(iso) {
  if (!iso) return '';
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

export function QuestionsPanel({
  questions,
  unclearItems,
  missingItems,
  onSelectRelatedItem,
  canShareClarificationLink = false,
  isGuest = false,
  onShowLogin,
  sampleClarifyUrl = '',
  clarificationLinkStatus = null,
  generatedLinkUrl = '',
  isLinkBusy = false,
  linkError = '',
  onCreateClarificationLink,
  onRevokeClarificationLink,
}) {
  const [copied, setCopied] = useState(false);
  const [copiedLink, setCopiedLink] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const [isLinkDrawerOpen, setIsLinkDrawerOpen] = useState(false);
  const [expiresInDays, setExpiresInDays] = useState(7);
  const [clientTitle, setClientTitle] = useState('');
  const [introMessage, setIntroMessage] = useState('');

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

  const handleCopyLink = async () => {
    if (!generatedLinkUrl) return;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(generatedLinkUrl);
      } else {
        const temp = document.createElement('textarea');
        temp.value = generatedLinkUrl;
        document.body.appendChild(temp);
        temp.select();
        document.execCommand('copy');
        document.body.removeChild(temp);
      }
      setCopiedLink(true);
      setTimeout(() => setCopiedLink(false), 2200);
    } catch {
      setCopiedLink(false);
    }
  };

  const hasActiveLink = clarificationLinkStatus?.status === 'active';
  const showLinkPanel =
    isLinkDrawerOpen ||
    Boolean(generatedLinkUrl) ||
    Boolean(clarificationLinkStatus?.has_link) ||
    Boolean(sampleClarifyUrl);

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

        <div className="questions-header-actions">
          {onCreateClarificationLink && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setIsLinkDrawerOpen((prev) => !prev)}
              disabled={sortedQuestions.length === 0}
              data-testid="send-clarification-link-btn"
            >
              <Link2 size={14} aria-hidden="true" />
              <span>Send Clarification Link</span>
            </button>
          )}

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
      </div>

      {isGuest && (
        <div className="guest-feature-notice" data-testid="guest-clarify-notice">
          <span>
            Log in or use the reviewer demo to use history, the Clarification Link and scope
            comparison.
          </span>
          {onShowLogin && (
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              onClick={onShowLogin}
            >
              Log in / Reviewer demo
            </button>
          )}
        </div>
      )}

      {onCreateClarificationLink && showLinkPanel && (
        <div className="clarify-link-box" data-testid="clarification-link-panel">
          {!canShareClarificationLink ? (
            <p className="clarify-link-hint">
              Log in or use the reviewer demo to use history, the Clarification Link and scope
              comparison.
            </p>
          ) : (
            <>
              <div className="clarify-link-fields">
                <div className="clarify-link-field">
                  <label htmlFor="clarify-client-title" className="clarify-link-label">
                    Client-facing title (optional)
                  </label>
                  <input
                    id="clarify-client-title"
                    type="text"
                    className="text-input"
                    maxLength={200}
                    value={clientTitle}
                    onChange={(e) => setClientTitle(e.target.value)}
                    placeholder="Project clarification questions"
                    disabled={isLinkBusy}
                    data-testid="clarification-title-input"
                  />
                </div>
                <div className="clarify-link-field">
                  <label htmlFor="clarify-intro-msg" className="clarify-link-label">
                    Intro message for client (optional)
                  </label>
                  <textarea
                    id="clarify-intro-msg"
                    className="text-input clarify-intro-textarea"
                    rows={2}
                    maxLength={500}
                    value={introMessage}
                    onChange={(e) => setIntroMessage(e.target.value)}
                    placeholder="Short note shown above the questions (never includes your original analysis)."
                    disabled={isLinkBusy}
                    data-testid="clarification-intro-input"
                  />
                </div>
              </div>

              <div className="clarify-link-controls">
                <label htmlFor="clarify-expiry-select" className="clarify-link-label">
                  Expires in
                </label>
                <select
                  id="clarify-expiry-select"
                  className="text-input clarify-expiry-select"
                  value={expiresInDays}
                  onChange={(e) => setExpiresInDays(Number(e.target.value))}
                  disabled={isLinkBusy}
                  data-testid="clarification-expiry-select"
                >
                  <option value={1}>1 day</option>
                  <option value={3}>3 days</option>
                  <option value={7}>7 days</option>
                </select>

                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={isLinkBusy || sortedQuestions.length === 0}
                  onClick={() =>
                    onCreateClarificationLink({
                      expiresInDays,
                      clientTitle,
                      introMessage,
                    })
                  }
                  data-testid="generate-clarification-link-btn"
                >
                  {isLinkBusy ? (
                    <>
                      <Loader2 size={14} className="spin" aria-hidden="true" />
                      Working...
                    </>
                  ) : hasActiveLink ? (
                    'Regenerate Link'
                  ) : (
                    'Generate Link'
                  )}
                </button>

                {hasActiveLink && sampleClarifyUrl && (
                  <a
                    href={sampleClarifyUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="btn btn-secondary btn-sm"
                    style={{ textDecoration: 'none' }}
                    data-testid="open-sample-client-page-btn"
                  >
                    <ExternalLink size={13} aria-hidden="true" />
                    <span>Open sample client page</span>
                  </a>
                )}

                {hasActiveLink && onRevokeClarificationLink && (
                  <button
                    type="button"
                    className="btn btn-danger-tinted btn-sm"
                    disabled={isLinkBusy}
                    onClick={onRevokeClarificationLink}
                    data-testid="revoke-clarification-link-btn"
                  >
                    <Trash2 size={13} aria-hidden="true" />
                    <span>Revoke</span>
                  </button>
                )}
              </div>

              {generatedLinkUrl && (
                <div className="clarify-generated-url-row" data-testid="generated-clarification-url-row">
                  <input
                    type="text"
                    readOnly
                    className="text-input clarify-url-input"
                    value={generatedLinkUrl}
                    aria-label="Client clarification link"
                    data-testid="generated-clarification-url-input"
                  />
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={handleCopyLink}
                    data-testid="copy-clarification-link-btn"
                  >
                    {copiedLink ? (
                      <>
                        <Check size={14} aria-hidden="true" />
                        Copied
                      </>
                    ) : (
                      <>
                        <Copy size={14} aria-hidden="true" />
                        Copy Link
                      </>
                    )}
                  </button>
                </div>
              )}

              {generatedLinkUrl && (
                <p className="clarify-link-once-note">
                  Shown once for security. Generating a new link revokes the previous one.
                </p>
              )}

              {clarificationLinkStatus?.has_link && (
                <div className="clarify-link-status-row" data-testid="clarification-link-status">
                  <span
                    className={`status-pill ${
                      clarificationLinkStatus.status === 'active' ? 'approved' : 'pending'
                    }`}
                  >
                    {clarificationLinkStatus.status === 'active'
                      ? 'Active'
                      : clarificationLinkStatus.status === 'expired'
                        ? 'Expired'
                        : 'Revoked'}
                  </span>
                  {clarificationLinkStatus.expires_at && (
                    <span className="clarify-link-meta">
                      Expires on {formatExpiryDate(clarificationLinkStatus.expires_at)}
                    </span>
                  )}
                  <span className="clarify-link-meta">
                    Answers received: {clarificationLinkStatus.total_answers} (
                    {clarificationLinkStatus.pending_answers} pending)
                  </span>
                </div>
              )}

              {Array.isArray(clarificationLinkStatus?.question_statuses) &&
                clarificationLinkStatus.question_statuses.length > 0 && (
                  <div
                    className="clarify-question-markers"
                    data-testid="clarification-question-markers"
                  >
                    <span className="clarify-markers-heading">Shared Questions Status</span>
                    <ul className="clarify-markers-list">
                      {clarificationLinkStatus.question_statuses.map((qs) => (
                        <li
                          key={qs.id}
                          className="clarify-marker-row"
                          data-testid={`link-q-status-${qs.id}`}
                        >
                          <span className="item-id-badge">{qs.id}</span>
                          <span className="clarify-marker-text">{qs.text}</span>
                          <span
                            className={`status-pill ${qs.answered ? 'approved' : 'pending'}`}
                          >
                            {qs.answered ? 'Answered' : 'Awaiting reply'}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

              {linkError && (
                <div className="error-box" role="alert" style={{ marginTop: '0.5rem' }}>
                  <span>{linkError}</span>
                </div>
              )}
            </>
          )}
        </div>
      )}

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

