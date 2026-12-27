import React from 'react';
import { AlertCircle, Plus, ShieldCheck, X } from 'lucide-react';

export function VerificationGapsPanel({
  verification,
  busyGapId = null,
  gapError = '',
  onGapAction,
}) {
  if (!verification || verification.status !== 'completed') {
    return null;
  }

  const gaps = Array.isArray(verification.missed) ? verification.missed : [];
  if (gaps.length === 0) {
    return null;
  }

  const pendingCount = gaps.filter((g) => g.status === 'pending').length;

  return (
    <section
      id="verification-gaps"
      className="panel-card verification-gaps-panel"
      aria-label="Possible gaps found by verification"
      data-testid="verification-gaps-panel"
    >
      <div className="panel-header">
        <div className="panel-title-group">
          <ShieldCheck size={17} aria-hidden="true" />
          <h3>Possible gaps found by verification</h3>
          <span className="tag-badge tag-unclear" data-testid="verification-gaps-count">
            {pendingCount} pending / {gaps.length} total
          </span>
        </div>
      </div>

      <div className="verification-gaps-body">
        <p className="clarification-label" style={{ margin: 0 }}>
          Second-pass verification flagged these possible omissions. Adding a gap creates an
          open Unclear or Missing item plus a clarification question — never a Confirmed
          requirement.
        </p>

        {gapError && (
          <div className="alert-banner" role="alert" data-testid="verification-gap-error">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
              <AlertCircle size={15} aria-hidden="true" />
              {gapError}
            </span>
          </div>
        )}

        <div className="verification-gaps-list">
          {gaps.map((gap) => {
            const isPending = gap.status === 'pending';
            const isBusy = busyGapId === gap.id;
            const isMissing = gap.tag_or_missing === 'Missing Decision';

            return (
              <article
                key={gap.id}
                className={`verification-gap-card ${!isPending ? 'is-resolved' : ''}`}
                data-testid={`verification-gap-${gap.id}`}
              >
                <div className="card-top-row">
                  <div className="card-id-group">
                    <span className="item-id-badge">{gap.id}</span>
                    <span
                      className={`tag-badge ${
                        gap.tag_or_missing === 'Contradiction'
                          ? 'tag-contradiction'
                          : isMissing
                            ? 'tag-missing'
                            : 'tag-unclear'
                      }`}
                    >
                      {gap.tag_or_missing}
                    </span>
                  </div>

                  {!isPending && (
                    <span
                      className={`tag-badge ${
                        gap.status === 'added' ? 'tag-approved' : 'tag-missing'
                      }`}
                      data-testid={`verification-gap-status-${gap.id}`}
                    >
                      {gap.status === 'added' ? 'Added to open items' : 'Dismissed'}
                    </span>
                  )}
                </div>

                <h4 className="scope-result-title">{gap.title}</h4>

                {gap.evidence && (
                  <div className="evidence-quote">
                    <span className="evidence-quote-label">Verbatim source evidence</span>
                    &ldquo;{gap.evidence}&rdquo;
                  </div>
                )}

                <p className="card-explanation">{gap.reason}</p>

                {isPending && (
                  <div className="scope-decision-row">
                    <button
                      type="button"
                      className="btn btn-primary btn-xs"
                      disabled={isBusy}
                      onClick={() => onGapAction(gap.id, 'add')}
                      data-testid={`verification-gap-add-${gap.id}`}
                    >
                      <Plus size={12} aria-hidden="true" />
                      Add as {isMissing ? 'Missing' : 'Unclear'}
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-xs"
                      disabled={isBusy}
                      onClick={() => onGapAction(gap.id, 'dismiss')}
                      data-testid={`verification-gap-dismiss-${gap.id}`}
                    >
                      <X size={12} aria-hidden="true" />
                      Dismiss
                    </button>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      </div>
    </section>
  );
}
