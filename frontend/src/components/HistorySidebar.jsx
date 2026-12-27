import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  CopyPlus,
  Download,
  ExternalLink,
  Loader2,
  LogOut,
  Plus,
  RotateCcw,
  Search,
  Trash2,
  X,
} from 'lucide-react';
import {
  clearAllHistory,
  deleteHistoryItem,
  duplicateHistoryItem,
  exportHistoryPdf,
  listHistory,
  restoreDemoData,
} from '../services/api';

function escapeRegExp(str) {
  return str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function renderHighlightedMatch(text, query) {
  const trimmed = String(query || '').trim();
  if (!trimmed || !text) return text;
  const regex = new RegExp(`(${escapeRegExp(trimmed)})`, 'gi');
  const parts = String(text).split(regex);
  return parts.map((part, idx) =>
    part.toLowerCase() === trimmed.toLowerCase() ? (
      <mark key={idx} className="history-search-mark">
        {part}
      </mark>
    ) : (
      <React.Fragment key={idx}>{part}</React.Fragment>
    )
  );
}

function formatSavedDate(isoString) {
  if (!isoString) return '';
  try {
    const date = new Date(isoString);
    return date.toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return isoString;
  }
}

function getDateGroupLabel(isoString) {
  try {
    const itemDate = new Date(isoString);
    const now = new Date();
    const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const yesterdayStart = new Date(todayStart);
    yesterdayStart.setDate(todayStart.getDate() - 1);

    const itemDay = new Date(itemDate.getFullYear(), itemDate.getMonth(), itemDate.getDate());
    if (itemDay.getTime() === todayStart.getTime()) return 'Today';
    if (itemDay.getTime() === yesterdayStart.getTime()) return 'Yesterday';
    return 'Earlier';
  } catch {
    return 'Earlier';
  }
}

export function HistorySidebar({
  user,
  isDesktopCollapsed,
  isMobileOpen,
  onCloseMobile,
  onNewAnalysis,
  onLogout,
  activeHistoryId,
  saveHistoryEnabled,
  onToggleSaveHistory,
  refreshKey,
  onSelectHistoryItem,
  onDuplicatedItem,
  onDeletedHistoryId,
  onClearedAllHistory,
  onRestoredDemoData,
}) {
  const [searchInput, setSearchInput] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [items, setItems] = useState([]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState('');
  const [confirmDeleteId, setConfirmDeleteId] = useState(null);
  const [confirmClearAll, setConfirmClearAll] = useState(false);
  const [busyActionId, setBusyActionId] = useState(null);

  // Debounce search input by 300ms
  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(searchInput);
    }, 300);
    return () => clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (!user) return;
    let cancelled = false;

    const load = async () => {
      setIsLoading(true);
      setError('');
      try {
        const data = await listHistory(debouncedQuery);
        if (!cancelled) {
          setItems(Array.isArray(data) ? data : []);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err?.message || 'Unable to load saved analyses.');
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    };

    load();
    return () => {
      cancelled = true;
    };
  }, [user, debouncedQuery, refreshKey]);

  const groupedItems = useMemo(() => {
    const groups = { Today: [], Yesterday: [], Earlier: [] };
    for (const item of items) {
      const label = getDateGroupLabel(item.created_at);
      groups[label].push(item);
    }
    return ['Today', 'Yesterday', 'Earlier']
      .map((label) => ({ label, items: groups[label] }))
      .filter((g) => g.items.length > 0);
  }, [items]);

  const handleDuplicate = async (item) => {
    setBusyActionId(item.id);
    setError('');
    try {
      const created = await duplicateHistoryItem(item.id);
      const updatedList = await listHistory(debouncedQuery);
      setItems(Array.isArray(updatedList) ? updatedList : []);
      onDuplicatedItem(created);
    } catch (err) {
      setError(err?.message || 'Failed to duplicate analysis.');
    } finally {
      setBusyActionId(null);
    }
  };

  const handleExportPdf = async (item) => {
    setBusyActionId(item.id);
    setError('');
    try {
      const { blob, filename } = await exportHistoryPdf(item.id);
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
    } catch (err) {
      setError(err?.message || 'Failed to export PDF from history.');
    } finally {
      setBusyActionId(null);
    }
  };

  const handleConfirmDelete = async (id) => {
    setBusyActionId(id);
    setError('');
    try {
      await deleteHistoryItem(id);
      setItems((prev) => prev.filter((item) => item.id !== id));
      setConfirmDeleteId(null);
      onDeletedHistoryId(id);
    } catch (err) {
      setError(err?.message || 'Failed to delete analysis.');
    } finally {
      setBusyActionId(null);
    }
  };

  const handleConfirmClearAll = async () => {
    setBusyActionId('clear-all');
    setError('');
    try {
      await clearAllHistory();
      setItems([]);
      setConfirmClearAll(false);
      setConfirmDeleteId(null);
      onClearedAllHistory();
    } catch (err) {
      setError(err?.message || 'Failed to clear history.');
    } finally {
      setBusyActionId(null);
    }
  };

  const handleRestoreDemoData = async () => {
    setBusyActionId('restore-demo');
    setError('');
    try {
      await restoreDemoData();
      const updatedList = await listHistory(debouncedQuery);
      setItems(Array.isArray(updatedList) ? updatedList : []);
      if (onRestoredDemoData) {
        onRestoredDemoData();
      }
    } catch (err) {
      setError(err?.message || 'Failed to restore demo data.');
    } finally {
      setBusyActionId(null);
    }
  };

  const hasSearchTerm = debouncedQuery.trim().length > 0;

  return (
    <>
      {isMobileOpen && (
        <div
          className="sidebar-mobile-backdrop"
          onClick={onCloseMobile}
          aria-hidden="true"
        />
      )}

      <aside
        className={`history-sidebar ${isDesktopCollapsed ? 'is-collapsed' : ''} ${
          isMobileOpen ? 'is-mobile-open' : ''
        }`}
        aria-label="Analysis History Sidebar"
        data-testid="history-sidebar"
      >
        {/* User header & logout */}
        <div className="sidebar-user-header">
          <div className="sidebar-user-info">
            <span className="sidebar-user-label">Signed in as</span>
            <span className="sidebar-user-email" title={user.email} data-testid="sidebar-user-email">
              {user.email}
            </span>
          </div>
          <div className="sidebar-header-btns">
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={onLogout}
              data-testid="logout-btn"
            >
              <LogOut size={13} aria-hidden="true" />
              Log out
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm sidebar-mobile-close"
              onClick={onCloseMobile}
              aria-label="Close sidebar"
            >
              <X size={14} aria-hidden="true" />
            </button>
          </div>
        </div>

        {/* New analysis + Search + Save history */}
        <div className="sidebar-controls">
          <button
            type="button"
            className="btn btn-primary sidebar-new-btn"
            onClick={() => {
              onNewAnalysis();
              onCloseMobile();
            }}
            data-testid="sidebar-new-analysis-btn"
          >
            <Plus size={15} aria-hidden="true" />
            New analysis
          </button>

          <div className="history-search-box">
            <Search size={14} className="history-search-icon" aria-hidden="true" />
            <input
              type="search"
              className="text-input history-search-input"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search history..."
              aria-label="Search saved analyses"
              data-testid="history-search-input"
            />
          </div>

          <label className="save-history-toggle">
            <input
              type="checkbox"
              checked={saveHistoryEnabled}
              onChange={(e) => onToggleSaveHistory(e.target.checked)}
              data-testid="save-history-toggle"
            />
            <span>Save history</span>
          </label>

          <p className="history-notice" data-testid="history-notice">
            Analyses are saved to your account. You can delete any item at any time.
          </p>
        </div>

        {error && (
          <div className="alert-banner" role="alert" style={{ margin: '0.6rem 0.75rem 0' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
              <AlertCircle size={14} aria-hidden="true" />
              {error}
            </span>
          </div>
        )}

        {/* Grouped History List (Today / Yesterday / Earlier) */}
        <div className="sidebar-list-body">
          {isLoading ? (
            <div className="history-empty-state">
              <Loader2 size={18} className="spin" aria-hidden="true" />
              <p>Loading history...</p>
            </div>
          ) : groupedItems.length === 0 ? (
            <div className="history-empty-state" data-testid="history-empty-state">
              <p>{hasSearchTerm ? 'No matches' : 'No saved analyses yet.'}</p>
            </div>
          ) : (
            groupedItems.map((group) => (
              <div
                key={group.label}
                className="sidebar-date-group"
                data-testid={`history-group-${group.label.toLowerCase()}`}
              >
                <div className="sidebar-group-heading">{group.label}</div>

                {group.items.map((item) => {
                  const isActive = activeHistoryId === item.id;
                  const isConfirmingDelete = confirmDeleteId === item.id;
                  const isBusy = busyActionId === item.id;
                  const countsTooltip = `${item.confirmed_count} confirmed (${item.approved_count} approved), ${item.unclear_count} unclear, ${item.missing_count} missing`;

                  return (
                    <article
                      key={item.id}
                      className={`history-item-card ${isActive ? 'is-active' : ''}`}
                      data-testid={`history-item-${item.id}`}
                    >
                      <button
                        type="button"
                        className="history-item-select-btn"
                        onClick={() => onSelectHistoryItem(item.id)}
                        data-testid={`history-open-${item.id}`}
                      >
                        <div className="history-item-top">
                          <span className="history-item-title" title={item.title}>
                            {renderHighlightedMatch(item.title, debouncedQuery)}
                          </span>
                          <span
                            className={`tag-badge history-status-badge ${
                              item.status === 'approved' ? 'tag-approved' : 'tag-pending'
                            }`}
                          >
                            {item.status === 'approved' ? 'Approved' : 'In Review'}
                          </span>
                        </div>

                        <div className="history-item-date">
                          {formatSavedDate(item.created_at)}
                        </div>

                        {item.matched_snippet && hasSearchTerm && (
                          <div className="history-matched-snippet">
                            {renderHighlightedMatch(item.matched_snippet, debouncedQuery)}
                          </div>
                        )}

                        <div
                          className="history-item-counts"
                          title={item.has_results ? countsTooltip : 'Not yet analyzed'}
                        >
                          {!item.has_results ? (
                            <span
                              className="tag-badge tag-pending"
                              title="Not yet analyzed"
                            >
                              Not yet analyzed
                            </span>
                          ) : (
                            <>
                              <span
                                className="tag-badge tag-approved"
                                title={countsTooltip}
                              >
                                C:{item.confirmed_count} ({item.approved_count}✓)
                              </span>
                              <span
                                className="tag-badge tag-unclear"
                                title={countsTooltip}
                              >
                                U:{item.unclear_count}
                              </span>
                              <span
                                className="tag-badge tag-missing"
                                title={countsTooltip}
                              >
                                M:{item.missing_count}
                              </span>
                              {item.pending_scope_changes > 0 && (
                                <span
                                  className="tag-badge tag-contradiction"
                                  data-testid={`history-scope-badge-${item.id}`}
                                  title={`${item.pending_scope_changes} pending scope comparison(s)`}
                                >
                                  Scope changes
                                </span>
                              )}
                            </>
                          )}
                        </div>
                      </button>

                      <div className="history-item-actions">
                        <button
                          type="button"
                          className="btn btn-secondary btn-xs"
                          onClick={() => onSelectHistoryItem(item.id)}
                          disabled={isBusy}
                          aria-label={`Open analysis: ${item.title}`}
                          data-testid={`history-open-btn-${item.id}`}
                        >
                          <ExternalLink size={12} aria-hidden="true" />
                          Open
                        </button>

                        <button
                          type="button"
                          className="btn btn-secondary btn-xs"
                          onClick={() => handleDuplicate(item)}
                          disabled={isBusy}
                          aria-label={`Duplicate analysis: ${item.title}`}
                          data-testid={`history-duplicate-${item.id}`}
                        >
                          <CopyPlus size={12} aria-hidden="true" />
                          Duplicate
                        </button>

                        <button
                          type="button"
                          className="btn btn-secondary btn-xs"
                          onClick={() => handleExportPdf(item)}
                          disabled={isBusy || !item.has_results}
                          aria-label={`Export PDF for analysis: ${item.title}`}
                          data-testid={`history-pdf-${item.id}`}
                        >
                          <Download size={12} aria-hidden="true" />
                          PDF
                        </button>

                        {!isConfirmingDelete ? (
                          <button
                            type="button"
                            className="btn btn-danger-tinted btn-xs"
                            onClick={() => setConfirmDeleteId(item.id)}
                            disabled={isBusy}
                            aria-label={`Delete analysis: ${item.title}`}
                            data-testid={`history-delete-${item.id}`}
                          >
                            <Trash2 size={12} aria-hidden="true" />
                            Delete
                          </button>
                        ) : (
                          <div className="history-confirm-inline">
                            <button
                              type="button"
                              className="btn btn-danger-tinted btn-xs"
                              onClick={() => handleConfirmDelete(item.id)}
                              disabled={isBusy}
                              aria-label={`Confirm delete analysis: ${item.title}`}
                              data-testid={`history-confirm-delete-${item.id}`}
                            >
                              Confirm
                            </button>
                            <button
                              type="button"
                              className="btn btn-secondary btn-xs"
                              onClick={() => setConfirmDeleteId(null)}
                              disabled={isBusy}
                              aria-label={`Cancel delete analysis: ${item.title}`}
                            >
                              Cancel
                            </button>
                          </div>
                        )}
                      </div>
                    </article>
                  );
                })}
              </div>
            ))
          )}
        </div>

        {/* Footer: Restore demo data (demo account only) + Clear all history */}
        <div className="history-drawer-footer" style={{ flexDirection: 'column', gap: '0.45rem' }}>
          {user?.is_demo && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              style={{ width: '100%' }}
              onClick={handleRestoreDemoData}
              disabled={busyActionId === 'restore-demo'}
              data-testid="restore-demo-data-btn"
            >
              {busyActionId === 'restore-demo' ? (
                <>
                  <Loader2 size={14} className="spin" aria-hidden="true" />
                  Restoring demo data...
                </>
              ) : (
                <>
                  <RotateCcw size={14} aria-hidden="true" />
                  Restore demo data
                </>
              )}
            </button>
          )}

          {!confirmClearAll ? (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              style={{ width: '100%' }}
              onClick={() => setConfirmClearAll(true)}
              disabled={items.length === 0 && !hasSearchTerm}
              data-testid="history-clear-all-btn"
            >
              <Trash2 size={14} aria-hidden="true" />
              Clear all history
            </button>
          ) : (
            <div className="sidebar-clear-confirm">
              <span className="approval-hint">Clear all your saved analyses?</span>
              <div className="history-confirm-inline">
                <button
                  type="button"
                  className="btn btn-primary btn-xs"
                  onClick={handleConfirmClearAll}
                  disabled={busyActionId === 'clear-all'}
                  data-testid="history-confirm-clear-all-btn"
                >
                  Confirm Clear All
                </button>
                <button
                  type="button"
                  className="btn btn-secondary btn-xs"
                  onClick={() => setConfirmClearAll(false)}
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
        </div>
      </aside>
    </>
  );
}
