import React from 'react';
import { AlertTriangle, CheckCircle2, HelpCircle, ShieldAlert } from 'lucide-react';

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
        </div>

        <div className="summary-jump-links">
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

