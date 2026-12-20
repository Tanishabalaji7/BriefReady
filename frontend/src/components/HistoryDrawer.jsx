import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  CopyPlus,
  Download,
  History,
  Loader2,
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
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return isoString;
  }
}

export function HistoryDrawer({
  isOpen,
  onClose,
  activeHistoryId,
  saveHistoryEnabled,
  onToggleSaveHistory,
  refreshKey,
  onSelectHistoryItem,
  onDuplicatedItem,
  onDeletedHistoryId,
  onClearedAllHistory,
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

  // Fetch history whenever drawer opens, search changes, or refreshKey increments
  useEffect(() => {
    if (!isOpen) return;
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
          setError(err?.message || 'Unable to load analysis history.');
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
  }, [isOpen, debouncedQuery, refreshKey]);

  if (!isOpen) {
    return null;
  }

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

  const hasSearchTerm = debouncedQuery.trim().length > 0;

  return (
    <div
      className="history-drawer-backdrop"
      onClick={onClose}
      data-testid="history-drawer-backdrop"
    >
      <aside
        className="history-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="Analysis History"
        onClick={(e) => e.stopPropagation()}
        data-testid="history-drawer"
      >
        <div className="history-drawer-header">
          <div className="history-drawer-title-group">
            <History size={18} aria-hidden="true" />
            <h2>Analysis History</h2>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={onClose}
            aria-label="Close history panel"
            data-testid="history-close-btn"
          >
            <X size={15} aria-hidden="true" />
            Close
          </button>
        </div>

        <div className="history-drawer-controls">
          <p className="history-notice" data-testid="history-notice">
            Analyses are saved on this server so you can reopen them. You can delete any
            item at any time.
          </p>

          <label className="save-history-toggle">
            <input
              type="checkbox"
              checked={saveHistoryEnabled}
              onChange={(e) => onToggleSaveHistory(e.target.checked)}
              data-testid="save-history-toggle"
            />
            <span>Save history</span>
          </label>

          <div className="history-search-box">
            <Search size={15} className="history-search-icon" aria-hidden="true" />
            <input
              type="search"
              className="text-input history-search-input"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search title, request text, or items..."
              aria-label="Search saved analyses"
              data-testid="history-search-input"
            />
          </div>
        </div>

        {error && (
          <div className="alert-banner" role="alert" style={{ margin: '0.75rem 1rem 0' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
              <AlertCircle size={15} aria-hidden="true" />
              {error}
            </span>
          </div>
        )}

        <div className="history-list-body">
          {isLoading ? (
            <div className="history-empty-state">
              <Loader2 size={20} className="spin" aria-hidden="true" />
              <p>Loading saved analyses...</p>
            </div>
          ) : items.length === 0 ? (
            <div className="history-empty-state" data-testid="history-empty-state">
              <p>{hasSearchTerm ? 'No matches' : 'No saved analyses yet.'}</p>
            </div>
          ) : (
            items.map((item) => {
              const isActive = activeHistoryId === item.id;
              const isConfirmingDelete = confirmDeleteId === item.id;
              const isBusy = busyActionId === item.id;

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
                      <span className="history-item-title">
                        {renderHighlightedMatch(item.title, debouncedQuery)}
                      </span>
                      <span
                        className={`tag-badge ${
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
                        Match: {renderHighlightedMatch(item.matched_snippet, debouncedQuery)}
                      </div>
                    )}

                    <div className="history-item-counts">
                      {!item.has_results ? (
                        <span className="tag-badge tag-pending">Not yet analyzed</span>
                      ) : (
                        <>
                          <span className="tag-badge tag-approved">
                            Confirmed {item.confirmed_count} ({item.approved_count} approved)
                          </span>
                          <span className="tag-badge tag-unclear">
                            Unclear {item.unclear_count}
                          </span>
                          <span className="tag-badge tag-missing">
                            Missing {item.missing_count}
                          </span>
                        </>
                      )}
                    </div>
                  </button>

                  <div className="history-item-actions">
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => handleDuplicate(item)}
                      disabled={isBusy}
                      data-testid={`history-duplicate-${item.id}`}
                    >
                      <CopyPlus size={13} aria-hidden="true" />
                      Duplicate
                    </button>

                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => handleExportPdf(item)}
                      disabled={isBusy || !item.has_results}
                      data-testid={`history-pdf-${item.id}`}
                    >
                      <Download size={13} aria-hidden="true" />
                      Export PDF
                    </button>

                    {!isConfirmingDelete ? (
                      <button
                        type="button"
                        className="btn btn-ghost-danger btn-sm"
                        onClick={() => setConfirmDeleteId(item.id)}
                        disabled={isBusy}
                        data-testid={`history-delete-${item.id}`}
                      >
                        <Trash2 size={13} aria-hidden="true" />
                        Delete
                      </button>
                    ) : (
                      <div className="history-confirm-inline">
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() => handleConfirmDelete(item.id)}
                          disabled={isBusy}
                          data-testid={`history-confirm-delete-${item.id}`}
                        >
                          Confirm
                        </button>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => setConfirmDeleteId(null)}
                          disabled={isBusy}
                        >
                          Cancel
                        </button>
                      </div>
                    )}
                  </div>
                </article>
              );
            })
          )}
        </div>

        <div className="history-drawer-footer">
          {!confirmClearAll ? (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setConfirmClearAll(true)}
              disabled={items.length === 0 && !hasSearchTerm}
              data-testid="history-clear-all-btn"
            >
              <Trash2 size={14} aria-hidden="true" />
              Clear all history
            </button>
          ) : (
            <div className="history-confirm-inline" style={{ width: '100%', justifyContent: 'space-between' }}>
              <span className="approval-hint">Delete all saved analyses?</span>
              <div style={{ display: 'flex', gap: '0.45rem' }}>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={handleConfirmClearAll}
                  disabled={busyActionId === 'clear-all'}
                  data-testid="history-confirm-clear-all-btn"
                >
                  Confirm Clear All
                </button>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => setConfirmClearAll(false)}
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}
