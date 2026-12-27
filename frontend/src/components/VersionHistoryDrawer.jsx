import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  Eye,
  GitCompare,
  History,
  Loader2,
  X,
} from 'lucide-react';
import { diffAnalysisVersions, getAnalysisVersion } from '../services/api';

const SOURCE_LABELS = {
  initial: 'Initial',
  approval: 'Approval',
  reply_approved: 'Client Reply',
  change_applied: 'Scope Change',
  restore: 'Restore',
};

function formatTimestamp(isoString) {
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

export function VersionHistoryDrawer({
  isOpen,
  onClose,
  analysisId,
  versions = [],
  isLoading = false,
}) {
  const [viewedVersion, setViewedVersion] = useState(null);
  const [diffResult, setDiffResult] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');

  useEffect(() => {
    if (!isOpen) {
      setViewedVersion(null);
      setDiffResult(null);
      setDetailError('');
    }
  }, [isOpen, analysisId]);

  if (!isOpen) return null;

  const handleViewVersion = async (versionNo) => {
    if (!analysisId) return;
    setDetailLoading(true);
    setDetailError('');
    setDiffResult(null);
    try {
      const data = await getAnalysisVersion(analysisId, versionNo);
      setViewedVersion(data);
    } catch (err) {
      setDetailError(err?.message || 'Unable to load version snapshot.');
    } finally {
      setDetailLoading(false);
    }
  };

  const handleCompareWithPrevious = async (versionNo) => {
    if (!analysisId || versionNo <= 1) return;
    setDetailLoading(true);
    setDetailError('');
    setViewedVersion(null);
    try {
      const data = await diffAnalysisVersions(analysisId, versionNo - 1, versionNo);
      setDiffResult(data);
    } catch (err) {
      setDetailError(err?.message || 'Unable to compare versions.');
    } finally {
      setDetailLoading(false);
    }
  };

  const snap = viewedVersion?.snapshot_json || null;

  return (
    <div
      className="history-drawer-backdrop"
      onClick={onClose}
      role="presentation"
      data-testid="version-history-backdrop"
    >
      <aside
        className="history-drawer version-history-drawer"
        onClick={(e) => e.stopPropagation()}
        aria-label="Version history drawer"
        data-testid="version-history-drawer"
      >
        <div className="history-drawer-header">
          <div className="history-drawer-title-group">
            <History size={18} aria-hidden="true" />
            <h2>Version history</h2>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={onClose}
            aria-label="Close version history"
            data-testid="close-version-drawer-btn"
          >
            <X size={15} aria-hidden="true" />
          </button>
        </div>

        <div className="version-drawer-body">
          <p className="history-notice">
            Immutable snapshots captured automatically on initial analysis, approvals, client
            replies, and applied scope changes.
          </p>

          {detailError && (
            <div className="alert-banner" role="alert">
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
                <AlertCircle size={14} aria-hidden="true" />
                {detailError}
              </span>
            </div>
          )}

          {isLoading ? (
            <div className="history-empty-state">
              <Loader2 size={18} className="spin" aria-hidden="true" />
              <p>Loading version snapshots...</p>
            </div>
          ) : versions.length === 0 ? (
            <div className="history-empty-state" data-testid="versions-empty-state">
              <p>No version snapshots recorded yet.</p>
            </div>
          ) : (
            <div className="version-timeline" data-testid="version-timeline">
              {versions.map((ver) => (
                <article
                  key={ver.id}
                  className="version-card"
                  data-testid={`version-item-${ver.version_no}`}
                >
                  <div className="version-card-top">
                    <div className="card-id-group">
                      <span className="item-id-badge">v{ver.version_no}</span>
                      <span className="tag-badge tag-missing">
                        {SOURCE_LABELS[ver.source] || ver.source}
                      </span>
                    </div>
                    <span className="history-item-date">
                      {formatTimestamp(ver.created_at)}
                    </span>
                  </div>

                  <div className="version-card-label">{ver.label}</div>

                  <div className="history-item-counts">
                    <span className="tag-badge tag-approved">
                      C:{ver.confirmed_count} ({ver.approved_count}✓)
                    </span>
                    <span className="tag-badge tag-unclear">U:{ver.unclear_count}</span>
                    <span className="tag-badge tag-missing">M:{ver.missing_count}</span>
                  </div>

                  <div className="version-card-actions">
                    <button
                      type="button"
                      className="btn btn-secondary btn-xs"
                      onClick={() => handleViewVersion(ver.version_no)}
                      disabled={detailLoading}
                      data-testid={`version-view-${ver.version_no}`}
                    >
                      <Eye size={12} aria-hidden="true" />
                      View
                    </button>
                    {ver.version_no > 1 && (
                      <button
                        type="button"
                        className="btn btn-secondary btn-xs"
                        onClick={() => handleCompareWithPrevious(ver.version_no)}
                        disabled={detailLoading}
                        data-testid={`version-diff-${ver.version_no}`}
                      >
                        <GitCompare size={12} aria-hidden="true" />
                        Compare with previous
                      </button>
                    )}
                  </div>
                </article>
              ))}
            </div>
          )}

          {detailLoading && (
            <div className="history-empty-state">
              <Loader2 size={18} className="spin" aria-hidden="true" />
              <p>Loading snapshot details...</p>
            </div>
          )}

          {/* Read-only Version Snapshot View */}
          {viewedVersion && snap && !detailLoading && (
            <section
              className="version-detail-box"
              aria-label={`Version ${viewedVersion.version_no} snapshot`}
              data-testid="version-snapshot-view"
            >
              <div className="version-detail-header">
                <h4>
                  Snapshot v{viewedVersion.version_no} (Read-only)
                </h4>
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  onClick={() => setViewedVersion(null)}
                >
                  Close view
                </button>
              </div>
              <p className="scope-summary-meta">
                {viewedVersion.label} · {formatTimestamp(viewedVersion.created_at)}
              </p>

              <div className="version-snapshot-section">
                <strong>Confirmed ({(snap.confirmed_items || []).length})</strong>
                {(snap.confirmed_items || []).length === 0 ? (
                  <p className="scope-group-empty">None</p>
                ) : (
                  <ul className="version-item-list">
                    {(snap.confirmed_items || []).map((it) => (
                      <li key={it.id}>
                        <span className="item-id-badge">{it.id}</span>{' '}
                        <span>{it.requirement}</span>{' '}
                        <span
                          className={`tag-badge ${
                            it.approved ? 'tag-approved' : 'tag-pending'
                          }`}
                        >
                          {it.approved ? 'Approved' : 'Pending'}
                        </span>
                        {it.in_conflict && (
                          <span className="tag-badge tag-contradiction">In conflict</span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="version-snapshot-section">
                <strong>Unclear ({(snap.unclear_items || []).length})</strong>
                {(snap.unclear_items || []).length === 0 ? (
                  <p className="scope-group-empty">None</p>
                ) : (
                  <ul className="version-item-list">
                    {(snap.unclear_items || []).map((it) => (
                      <li key={it.id}>
                        <span className="item-id-badge">{it.id}</span>{' '}
                        <span>{it.requirement}</span>{' '}
                        <span className="tag-badge tag-unclear">{it.ambiguity_tag}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="version-snapshot-section">
                <strong>Missing ({(snap.missing_items || []).length})</strong>
                {(snap.missing_items || []).length === 0 ? (
                  <p className="scope-group-empty">None</p>
                ) : (
                  <ul className="version-item-list">
                    {(snap.missing_items || []).map((it) => (
                      <li key={it.id}>
                        <span className="item-id-badge">{it.id}</span>{' '}
                        <span>{it.decision}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </section>
          )}

          {/* Version Diff View */}
          {diffResult && !detailLoading && (
            <section
              className="version-detail-box"
              aria-label="Version comparison diff"
              data-testid="version-diff-view"
            >
              <div className="version-detail-header">
                <h4>
                  Diff: v{diffResult.from_version} → v{diffResult.to_version}
                </h4>
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  onClick={() => setDiffResult(null)}
                >
                  Close diff
                </button>
              </div>

              {diffResult.added.length === 0 &&
              diffResult.removed.length === 0 &&
              diffResult.changed.length === 0 ? (
                <p className="scope-group-empty">No item changes between these versions.</p>
              ) : (
                <>
                  {diffResult.added.length > 0 && (
                    <div className="version-diff-group" data-testid="diff-added">
                      <strong className="diff-heading-added">
                        Added ({diffResult.added.length})
                      </strong>
                      <ul className="version-item-list">
                        {diffResult.added.map((entry) => (
                          <li key={`add-${entry.category}-${entry.id}`}>
                            <span className="item-id-badge">{entry.id}</span>{' '}
                            <span>{entry.label}</span>
                            <span className="diff-detail-text"> — {entry.details}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {diffResult.removed.length > 0 && (
                    <div className="version-diff-group" data-testid="diff-removed">
                      <strong className="diff-heading-removed">
                        Removed ({diffResult.removed.length})
                      </strong>
                      <ul className="version-item-list">
                        {diffResult.removed.map((entry) => (
                          <li key={`rem-${entry.category}-${entry.id}`}>
                            <span className="item-id-badge">{entry.id}</span>{' '}
                            <span>{entry.label}</span>
                            <span className="diff-detail-text"> — {entry.details}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {diffResult.changed.length > 0 && (
                    <div className="version-diff-group" data-testid="diff-changed">
                      <strong className="diff-heading-changed">
                        Changed ({diffResult.changed.length})
                      </strong>
                      <ul className="version-item-list">
                        {diffResult.changed.map((entry) => (
                          <li key={`chg-${entry.category}-${entry.id}`}>
                            <span className="item-id-badge">{entry.id}</span>{' '}
                            <span>{entry.label}</span>
                            <div className="diff-detail-text">{entry.details}</div>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </>
              )}
            </section>
          )}
        </div>
      </aside>
    </div>
  );
}
