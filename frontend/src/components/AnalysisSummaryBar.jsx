import React from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  HelpCircle,
  History,
  Inbox,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react';

export function AnalysisSummaryBar({
  analysisMode,
  fallbackReason,
  confirmedCount,
  approvedCount,
  unclearCount,
  contradictionCount,
  conflictCount,
  missingCount,
  droppedCount,
  questionsCount,
  verification = null,
  pendingRepliesCount = 0,
  showPendingReplies = false,
  showVersionHistory = false,
  versionsCount = 0,
  pendingScopeChangesCount = 0,
  onOpenVersionHistory,
}) {
  const distinctConflicts =
    typeof conflictCount === 'number' && conflictCount > 0
      ? conflictCount
      : contradictionCount;
  const statementLabel = contradictionCount === 1 ? 'statement' : 'statements';
  return (
    <div aria-label="Analysis summary">
      {analysisMode === 'fallback' && (
        <div className="fallback-banner" role="status" data-testid="fallback-banner">
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: '2px' }} aria-hidden="true" />
          <div>
            <strong>Fallback Analysis Mode Active:</strong>{' '}
            {fallbackReason ||
              'Gemini AI was unavailable or unconfigured. Deterministic rule-based analysis was used with full evidence span verification.'}
          </div>
        </div>
      )}

      <div className="summary-bar">
        <div className="summary-metrics">
          <span className="metric-chip confirmed" data-testid="summary-confirmed">
            <CheckCircle2 size={14} aria-hidden="true" />
            Approved: {approvedCount} / {confirmedCount} Confirmed
          </span>

          <span className="metric-chip unclear" data-testid="summary-unclear">
            <AlertTriangle size={14} aria-hidden="true" />
            Unclear: {unclearCount}
          </span>

          {contradictionCount > 0 && (
            <span className="metric-chip contradiction" data-testid="summary-contradictions">
              <ShieldAlert size={14} aria-hidden="true" />
              Conflicts: {distinctConflicts} ({contradictionCount} {statementLabel})
            </span>
          )}

          <span className="metric-chip missing" data-testid="summary-missing">
            <HelpCircle size={14} aria-hidden="true" />
            Missing Decisions: {missingCount}
          </span>

          <span className="metric-chip" data-testid="summary-dropped">
            Unsupported Evidence Dropped: {droppedCount}
          </span>

          {verification?.status === 'completed' && (
            <span
              className={`metric-chip ${
                (verification.weak_count || 0) + (verification.unsupported_count || 0) > 0
                  ? 'unclear'
                  : 'confirmed'
              }`}
              data-testid="summary-verification"
            >
              <ShieldCheck size={14} aria-hidden="true" />
              Verified: {verification.supported_count || 0} supported,{' '}
              {(verification.weak_count || 0) + (verification.unsupported_count || 0)} weak,{' '}
              {verification.gaps_count || 0} gaps found
            </span>
          )}

          {verification?.status === 'unavailable' && (
            <span className="metric-chip" data-testid="summary-verification-unavailable">
              <AlertTriangle size={14} aria-hidden="true" />
              Verification unavailable
            </span>
          )}

          {(showPendingReplies || pendingRepliesCount > 0) && (
            <a
              href="#pending-approval"
              className={`metric-chip ${pendingRepliesCount > 0 ? 'unclear' : ''}`}
              data-testid="summary-pending-replies"
              style={{ textDecoration: 'none' }}
            >
              <Inbox size={14} aria-hidden="true" />
              Pending replies: {pendingRepliesCount}
            </a>
          )}
        </div>

        <div className="summary-jump-links">
          {showVersionHistory && (
            <>
              <a href="#scope-changes" className="jump-link" data-testid="jump-scope-changes">
                New message{pendingScopeChangesCount > 0 ? ` (${pendingScopeChangesCount})` : ''}
              </a>
              <button
                type="button"
                className="jump-link jump-link-btn"
                onClick={onOpenVersionHistory}
                data-testid="open-version-history-btn"
              >
                <History size={13} aria-hidden="true" />
                Version history ({versionsCount})
              </button>
            </>
          )}
          <a href="#clarification-questions" className="jump-link">
            Questions ({questionsCount})
          </a>
          <a href="#final-project-brief" className="jump-link">
            Editable Brief &amp; PDF
          </a>
        </div>
      </div>
    </div>
  );
}

