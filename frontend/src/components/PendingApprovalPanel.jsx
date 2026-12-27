import React, { useMemo } from 'react';
import {
  Check,
  Clock,
  Inbox,
  RefreshCw,
  User,
  X,
} from 'lucide-react';

function formatReplyTimestamp(iso) {
  if (!iso) return '';
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

export function PendingApprovalPanel({
  answers,
  unclearItems,
  missingItems,
  confirmedItems,
  isRefreshing,
  reviewingId,
  reviewError,
  onRefresh,
  onApproveReply,
  onRejectReply,
  onSelectRelatedItem,
}) {
  const itemLookup = useMemo(() => {
    const map = {};
    for (const u of unclearItems || []) {
      map[u.id] = {
        id: u.id,
        label: u.requirement,
        evidence: u.evidence_phrase || null,
        kind: u.ambiguity_tag === 'Contradiction' ? 'Contradiction' : 'Unclear',
      };
    }
    for (const m of missingItems || []) {
      map[m.id] = {
        id: m.id,
        label: m.decision,
        evidence: null,
        kind: 'Missing',
      };
    }
    for (const c of confirmedItems || []) {
      map[c.id] = {
        id: c.id,
        label: c.requirement,
        evidence: c.evidence_phrase || null,
        kind: 'Confirmed',
      };
    }
    return map;
  }, [unclearItems, missingItems, confirmedItems]);

  const pendingReplies = useMemo(
    () => (answers || []).filter((a) => a.status === 'pending'),
    [answers]
  );

  const reviewedReplies = useMemo(
    () => (answers || []).filter((a) => a.status !== 'pending'),
    [answers]
  );

  return (
    <section
      id="pending-approval"
      className="panel-card section-spacer"
      aria-label="Pending approval queue"
      data-testid="pending-approval-panel"
    >
      <div className="panel-header">
        <div>
          <h2 className="panel-title">
            <Inbox size={17} aria-hidden="true" />
            Pending Approval ({pendingReplies.length})
          </h2>
          <p className="panel-subtitle">
            Client replies submitted through your clarification link wait here until you approve or
            reject them.
          </p>
        </div>

        <button
          type="button"
          className="btn btn-secondary btn-sm"
          onClick={onRefresh}
          disabled={isRefreshing}
          data-testid="refresh-replies-btn"
        >
          <RefreshCw size={14} className={isRefreshing ? 'spin' : ''} aria-hidden="true" />
          <span>{isRefreshing ? 'Refreshing...' : 'Refresh'}</span>
        </button>
      </div>

      <div className="pending-approval-body">
        {reviewError && (
          <div className="error-box" role="alert" style={{ marginBottom: '0.75rem' }}>
            <span>{reviewError}</span>
          </div>
        )}

        {pendingReplies.length === 0 ? (
          <p className="column-empty" data-testid="pending-approval-empty">
            No pending client replies yet. Share a Clarification Link from the Questions section and
            click Refresh when your client responds.
          </p>
        ) : (
          <div className="pending-approval-list">
            {pendingReplies.map((reply) => {
              const related = reply.item_id ? itemLookup[reply.item_id] : null;
              const isBusy = reviewingId === reply.id;

              return (
                <article
                  key={reply.id}
                  className="pending-reply-card"
                  data-testid={`pending-reply-${reply.id}`}
                >
                  <div className="pending-reply-meta">
                    <span className="item-id-badge">{reply.question_id}</span>
                    <span className="pending-reply-author">
                      <User size={12} aria-hidden="true" />
                      <span>{reply.respondent_name || 'Client'}</span>
                    </span>
                    <span className="pending-reply-time">
                      <Clock size={12} aria-hidden="true" />
                      <span>{formatReplyTimestamp(reply.submitted_at)}</span>
                    </span>
                  </div>

                  <p className="pending-reply-question">
                    <strong>Question:</strong> {reply.question_text}
                  </p>

                  <div className="pending-reply-answer">
                    <span className="pending-reply-label">Client Answer</span>
                    <p>{reply.answer_text}</p>
                  </div>

                  {related && (
                    <div className="pending-reply-related">
                      <div className="pending-reply-related-top">
                        <span>
                          <strong>Related item ({related.id}):</strong> {related.label}
                        </span>
                        <button
                          type="button"
                          className="btn btn-secondary btn-xs"
                          onClick={() => onSelectRelatedItem(related.id)}
                        >
                          View item
                        </button>
                      </div>
                      {related.evidence && (
                        <div className="pending-reply-evidence">
                          Original wording: &ldquo;{related.evidence}&rdquo;
                        </div>
                      )}
                    </div>
                  )}

                  <div className="pending-reply-actions">
                    <button
                      type="button"
                      className="btn btn-approve btn-sm"
                      disabled={isBusy}
                      onClick={() => onApproveReply(reply.id)}
                      data-testid={`approve-reply-${reply.id}`}
                    >
                      <Check size={14} aria-hidden="true" />
                      <span>{isBusy ? 'Saving...' : 'Approve & Promote to Confirmed'}</span>
                    </button>

                    <button
                      type="button"
                      className="btn btn-danger-tinted btn-sm"
                      disabled={isBusy}
                      onClick={() => onRejectReply(reply.id)}
                      data-testid={`reject-reply-${reply.id}`}
                    >
                      <X size={14} aria-hidden="true" />
                      <span>Reject</span>
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        )}

        {reviewedReplies.length > 0 && (
          <div className="reviewed-replies-summary" data-testid="reviewed-replies-list">
            <h3 className="reviewed-replies-heading">
              Reviewed Replies ({reviewedReplies.length})
            </h3>
            <ul className="reviewed-replies-items">
              {reviewedReplies.map((reply) => (
                <li key={reply.id} className="reviewed-reply-row">
                  <span
                    className={`status-pill ${
                      reply.status === 'approved' ? 'approved' : 'pending'
                    }`}
                  >
                    {reply.status === 'approved' ? 'Approved' : 'Rejected'}
                  </span>
                  <span className="reviewed-reply-text">
                    <strong>{reply.respondent_name || 'Client'}:</strong> {reply.answer_text}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </section>
  );
}
