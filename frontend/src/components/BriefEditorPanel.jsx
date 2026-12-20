import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  Check,
  Copy,
  Download,
  FileCheck2,
  Loader2,
  Plus,
  Trash2,
} from 'lucide-react';
import { exportBriefPdf } from '../services/api';
import { formatBriefAsText } from '../utils/briefFormatter';

export function BriefEditorPanel({
  originalText,
  analysisMode,
  confirmedItems,
  unclearItems,
  missingItems,
  questions,
  projectTitle,
  onChangeProjectTitle,
  summaryNotes,
  onChangeSummaryNotes,
  deliverables,
  onChangeDeliverables,
  onEditApprovedRequirement,
}) {
  const [newDeliverable, setNewDeliverable] = useState('');
  const [copiedBrief, setCopiedBrief] = useState(false);
  const [isExporting, setIsExporting] = useState(false);
  const [exportError, setExportError] = useState('');
  const [customBriefText, setCustomBriefText] = useState('');
  const [isCustomTextDirty, setIsCustomTextDirty] = useState(false);

  const approvedRequirements = useMemo(
    () => confirmedItems.filter((item) => item.approved),
    [confirmedItems]
  );

  const unapprovedCount = confirmedItems.length - approvedRequirements.length;

  const generatedBriefText = useMemo(
    () =>
      formatBriefAsText({
        projectTitle,
        summaryNotes,
        originalRequest: originalText,
        approvedRequirements,
        deliverables,
        unresolvedItems: unclearItems,
        missingDecisions: missingItems,
        questions,
      }),
    [
      projectTitle,
      summaryNotes,
      originalText,
      approvedRequirements,
      deliverables,
      unclearItems,
      missingItems,
      questions,
    ]
  );

  // Keep editable full-text brief synced unless the user manually customized the text preview
  useEffect(() => {
    if (!isCustomTextDirty) {
      setCustomBriefText(generatedBriefText);
    }
  }, [generatedBriefText, isCustomTextDirty]);

  const handleAddDeliverable = (e) => {
    e.preventDefault();
    const trimmed = newDeliverable.trim();
    if (!trimmed) return;
    onChangeDeliverables([
      ...deliverables,
      { id: `D-${Date.now()}`, text: trimmed, completed: false },
    ]);
    setNewDeliverable('');
  };

  const handleToggleDeliverable = (id) => {
    onChangeDeliverables(
      deliverables.map((d) => (d.id === id ? { ...d, completed: !d.completed } : d))
    );
  };

  const handleEditDeliverableText = (id, text) => {
    onChangeDeliverables(
      deliverables.map((d) => (d.id === id ? { ...d, text } : d))
    );
  };

  const handleRemoveDeliverable = (id) => {
    onChangeDeliverables(deliverables.filter((d) => d.id !== id));
  };

  const handleSyncDeliverables = () => {
    const existingTexts = new Set(deliverables.map((d) => d.text.trim().toLowerCase()));
    const additions = approvedRequirements
      .filter((req) => !existingTexts.has(req.requirement.trim().toLowerCase()))
      .map((req, idx) => ({
        id: `D-sync-${Date.now()}-${idx}`,
        text: req.requirement,
        completed: false,
      }));
    if (additions.length > 0) {
      onChangeDeliverables([...deliverables, ...additions]);
    }
  };

  const handleCopyBrief = async () => {
    const textToCopy = isCustomTextDirty ? customBriefText : generatedBriefText;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(textToCopy);
      } else {
        const temp = document.createElement('textarea');
        temp.value = textToCopy;
        document.body.appendChild(temp);
        temp.select();
        document.execCommand('copy');
        document.body.removeChild(temp);
      }
      setCopiedBrief(true);
      setTimeout(() => setCopiedBrief(false), 2200);
    } catch {
      setCopiedBrief(false);
    }
  };

  const handleExportPdf = async () => {
    setExportError('');
    setIsExporting(true);
    try {
      const payload = {
        project_title: projectTitle.trim() || 'Project Brief',
        summary_notes: summaryNotes.trim() || null,
        original_request: originalText,
        analysis_mode: analysisMode,
        approved_requirements: approvedRequirements.map((item) => ({
          id: item.id,
          requirement: item.requirement,
          evidence_phrase: item.evidence_phrase || null,
          source_type: item.source_type || 'original',
          original_question: item.original_question || null,
          client_answer: item.client_answer || null,
        })),
        deliverables: deliverables
          .filter((d) => d.text.trim())
          .map((d) => ({ text: d.text.trim(), completed: Boolean(d.completed) })),
        unresolved_items: unclearItems.map((u) => ({
          id: u.id,
          requirement: u.requirement,
          evidence_phrase: u.evidence_phrase,
          ambiguity_tag: u.ambiguity_tag,
          explanation: u.explanation,
        })),
        missing_decisions: missingItems.map((m) => ({
          id: m.id,
          decision: m.decision,
          why_it_matters: m.why_it_matters,
        })),
        questions: questions.map((q) => ({
          id: q.id,
          question: q.question,
          related_item_id: q.related_item_id || null,
          related_item_ids: Array.isArray(q.related_item_ids)
            ? q.related_item_ids
            : q.related_item_id
              ? [q.related_item_id]
              : [],
          priority: q.priority,
          category: q.category,
          reason: q.reason,
        })),
      };

      const { blob, filename } = await exportBriefPdf(payload);
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
    } catch (err) {
      setExportError(err?.message || 'PDF export failed. Please try again.');
    } finally {
      setIsExporting(false);
    }
  };

  return (
    <section
      id="final-project-brief"
      className="panel-card section-spacer"
      aria-label="Final editable project brief"
      data-testid="brief-editor-panel"
    >
      <div className="panel-header">
        <div>
          <h2 className="panel-title">
            <FileCheck2 size={17} aria-hidden="true" />
            Editable Project Brief
          </h2>
          <p className="panel-subtitle">
            Only explicitly approved Confirmed requirements enter agreed scope. Refine any field
            before copying or exporting to PDF.
          </p>
        </div>

        <div className="brief-actions-row">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={handleCopyBrief}
            data-testid="copy-brief-btn"
          >
            {copiedBrief ? (
              <>
                <Check size={14} aria-hidden="true" />
                Copied Brief
              </>
            ) : (
              <>
                <Copy size={14} aria-hidden="true" />
                Copy Brief
              </>
            )}
          </button>

          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={handleExportPdf}
            disabled={isExporting}
            data-testid="export-pdf-btn"
          >
            {isExporting ? (
              <>
                <Loader2 size={14} className="spin" aria-hidden="true" />
                Generating PDF...
              </>
            ) : (
              <>
                <Download size={14} aria-hidden="true" />
                Export PDF
              </>
            )}
          </button>
        </div>
      </div>

      <div className="brief-body">
        {exportError && (
          <div className="alert-banner" role="alert" style={{ marginTop: 0 }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem' }}>
              <AlertCircle size={16} aria-hidden="true" />
              {exportError}
            </span>
          </div>
        )}

        <div className="brief-disclaimer">
          <strong>Scope discipline:</strong> Unapproved items are excluded from Agreed Scope.
          Unresolved ambiguities and missing decisions appear strictly as{' '}
          <strong>To be confirmed</strong>. This brief is a working alignment draft, not a legal
          contract.
        </div>

        <div className="brief-meta-grid">
          <div className="field-group">
            <label htmlFor="brief-title-input">Project Brief Title</label>
            <input
              id="brief-title-input"
              type="text"
              className="text-input"
              value={projectTitle}
              onChange={(e) => onChangeProjectTitle(e.target.value)}
              placeholder="e.g., Bakery Website — Phase 1 Brief"
              data-testid="brief-title-input"
            />
          </div>

          <div className="field-group">
            <label htmlFor="brief-notes-input">Project Overview &amp; Scope Notes (Optional)</label>
            <textarea
              id="brief-notes-input"
              className="brief-textarea"
              value={summaryNotes}
              onChange={(e) => onChangeSummaryNotes(e.target.value)}
              placeholder="Add any high-level context, assumptions to verify, or milestone notes..."
              data-testid="brief-notes-input"
            />
          </div>
        </div>

        {/* Approved Confirmed Requirements */}
        <div className="brief-section-block" data-testid="brief-approved-section">
          <h3 className="brief-section-title">
            <span>Approved Confirmed Requirements ({approvedRequirements.length})</span>
            {unapprovedCount > 0 && (
              <span className="approval-hint">
                {unapprovedCount} unapproved draft item{unapprovedCount > 1 ? 's' : ''} excluded
              </span>
            )}
          </h3>

          {approvedRequirements.length === 0 ? (
            <p className="approval-hint" style={{ margin: 0 }}>
              No requirements approved yet. Click <strong>Approve</strong> on verified Confirmed
              cards above (or paste a client answer and approve an Unclear/Missing item) to include
              them here.
            </p>
          ) : (
            <div className="brief-item-list">
              {approvedRequirements.map((item) => (
                <div key={item.id} className="brief-approved-row">
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                    <span className="item-id-badge">{item.id}</span>
                    <input
                      type="text"
                      className="text-input"
                      value={item.requirement}
                      aria-label={`Edit approved requirement ${item.id}`}
                      onChange={(e) => onEditApprovedRequirement(item.id, e.target.value)}
                      data-testid={`edit-approved-${item.id}`}
                    />
                  </div>
                  <div className="brief-approved-meta">
                    {(!item.source_type || item.source_type === 'original') && (
                      <>
                        <strong>Source:</strong> Original request &mdash; &ldquo;
                        {item.evidence_phrase}&rdquo;
                      </>
                    )}
                    {item.source_type === 'clarification_unclear' && (
                      <>
                        <strong>Source:</strong> Approved client clarification (Original wording:
                        &ldquo;{item.evidence_phrase}&rdquo; &rarr; Client answer:{' '}
                        {item.client_answer})
                      </>
                    )}
                    {item.source_type === 'clarification_missing' && (
                      <>
                        <strong>Source:</strong> Approved client clarification (not present in
                        original request &rarr; Client answer: {item.client_answer})
                      </>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Deliverables Checklist */}
        <div className="brief-section-block" data-testid="brief-deliverables-section">
          <div className="brief-section-title">
            <span>Deliverables Checklist ({deliverables.length})</span>
            {approvedRequirements.length > 0 && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={handleSyncDeliverables}
                data-testid="sync-deliverables-btn"
              >
                Populate from Approved Scope
              </button>
            )}
          </div>

          <div className="brief-item-list">
            {deliverables.map((deliv) => (
              <div key={deliv.id} className="deliverable-row">
                <input
                  type="checkbox"
                  checked={deliv.completed}
                  onChange={() => handleToggleDeliverable(deliv.id)}
                  aria-label={`Toggle deliverable ${deliv.text}`}
                />
                <input
                  type="text"
                  className="text-input"
                  value={deliv.text}
                  onChange={(e) => handleEditDeliverableText(deliv.id, e.target.value)}
                  aria-label="Edit deliverable text"
                />
                <button
                  type="button"
                  className="btn btn-ghost-danger"
                  onClick={() => handleRemoveDeliverable(deliv.id)}
                  aria-label={`Remove deliverable ${deliv.text}`}
                >
                  <Trash2 size={14} aria-hidden="true" />
                </button>
              </div>
            ))}
          </div>

          <form className="add-deliverable-row" onSubmit={handleAddDeliverable}>
            <input
              type="text"
              className="text-input"
              value={newDeliverable}
              onChange={(e) => setNewDeliverable(e.target.value)}
              placeholder="Add a concrete deliverable (e.g., Responsive Bakery Product Showcase Page)..."
              data-testid="new-deliverable-input"
            />
            <button
              type="submit"
              className="btn btn-secondary btn-sm"
              disabled={!newDeliverable.trim()}
              data-testid="add-deliverable-btn"
            >
              <Plus size={14} aria-hidden="true" />
              Add
            </button>
          </form>
        </div>

        {/* Unresolved Requirements (To be confirmed) */}
        <div className="brief-section-block" data-testid="brief-unresolved-section">
          <h3 className="brief-section-title">
            <span>Unresolved Requirements — To Be Confirmed ({unclearItems.length})</span>
          </h3>
          {unclearItems.length === 0 ? (
            <p className="approval-hint" style={{ margin: 0 }}>
              No unresolved ambiguities remain.
            </p>
          ) : (
            <ul className="tbc-list">
              {unclearItems.map((u) => (
                <li key={u.id}>
                  <span
                    className={`tbc-tag ${
                      u.ambiguity_tag === 'Contradiction' ? 'is-contradiction' : ''
                    }`}
                  >
                    To be confirmed • {u.ambiguity_tag}
                  </span>
                  <strong>{u.requirement}</strong> (&ldquo;{u.evidence_phrase}&rdquo;) &mdash;{' '}
                  {u.explanation}
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* Missing Decisions (To be confirmed) */}
        <div className="brief-section-block" data-testid="brief-missing-section">
          <h3 className="brief-section-title">
            <span>Missing Decisions — To Be Confirmed ({missingItems.length})</span>
          </h3>
          {missingItems.length === 0 ? (
            <p className="approval-hint" style={{ margin: 0 }}>
              No open missing decisions remain.
            </p>
          ) : (
            <ul className="tbc-list">
              {missingItems.map((m) => (
                <li key={m.id}>
                  <span className="tbc-tag">To be confirmed</span>
                  <strong>{m.decision}</strong> &mdash; {m.why_it_matters}
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* Editable Copyable Brief Text */}
        <div className="brief-section-block">
          <div className="brief-section-title">
            <span>Editable Brief Text (used by Copy Brief)</span>
            {isCustomTextDirty && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => {
                  setIsCustomTextDirty(false);
                  setCustomBriefText(generatedBriefText);
                }}
              >
                Reset to Synced Brief
              </button>
            )}
          </div>
          <textarea
            className="brief-raw-preview"
            value={customBriefText}
            onChange={(e) => {
              setIsCustomTextDirty(true);
              setCustomBriefText(e.target.value);
            }}
            aria-label="Editable full brief text"
            data-testid="editable-brief-textarea"
          />
        </div>
      </div>
    </section>
  );
}

