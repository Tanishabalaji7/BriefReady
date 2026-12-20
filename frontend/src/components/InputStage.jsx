import React from 'react';
import { AlertCircle, FileText, Loader2, RefreshCw, Sparkles } from 'lucide-react';
import { SAMPLE_BAKERY_REQUEST } from '../utils/sampleRequests';

export function InputStage({
  rawText,
  onChangeText,
  onAnalyze,
  isLoading,
  validationError,
  apiError,
  onRetry,
  duplicatePrompt,
  onDismissDuplicatePrompt,
}) {
  const handleSubmit = (e) => {
    e.preventDefault();
    onAnalyze();
  };

  return (
    <section className="input-stage" aria-label="Client request input">
      <div className="hero-card">
        {duplicatePrompt && (
          <div
            className="duplicate-prompt-banner"
            role="status"
            data-testid="duplicate-prompt-banner"
          >
            <div>
              <strong>Run analysis on this copy?</strong>
              <span className="duplicate-prompt-sub">
                Loaded original text from &ldquo;{duplicatePrompt.title}&rdquo; without reusing old
                results.
              </span>
            </div>
            <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={onAnalyze}
                disabled={isLoading}
                data-testid="run-duplicate-analysis-btn"
              >
                <Sparkles size={14} aria-hidden="true" />
                Run analysis
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={onDismissDuplicatePrompt}
                disabled={isLoading}
              >
                Dismiss
              </button>
            </div>
          </div>
        )}
        <div className="hero-eyebrow">
          <Sparkles size={13} aria-hidden="true" />
          No assumption becomes scope without evidence &amp; approval
        </div>
        <h2 className="hero-title">
          Turn scattered client messages into an evidence-backed project brief
        </h2>
        <p className="hero-subtitle">
          Paste a single email, Slack thread, or multi-speaker conversation below. BriefReady
          preserves the original client wording, highlights verified evidence, surfaces vague terms
          and contradictions, and helps you build an approved brief ready to export as PDF.
        </p>

        <div className="principle-strip" aria-label="Classification overview">
          <div className="principle-pill confirmed">
            <strong>1. Confirmed</strong>
            <span>Explicitly supported by verbatim client text; enters scope only after your approval.</span>
          </div>
          <div className="principle-pill unclear">
            <strong>2. Unclear &amp; Contradictions</strong>
            <span>Subjective adjectives, missing metrics, hidden scope multipliers, and conflicting dates.</span>
          </div>
          <div className="principle-pill missing">
            <strong>3. Missing Decisions</strong>
            <span>Key project decisions absent from the request — flagged to clarify, never invented.</span>
          </div>
        </div>

        <form onSubmit={handleSubmit} noValidate>
          <div className="input-label-row">
            <label htmlFor="client-request-input" className="input-label">
              Raw client request or pasted conversation
            </label>
            <span className="char-counter">{rawText.length.toLocaleString()} chars</span>
          </div>

          <textarea
            id="client-request-input"
            className="request-textarea"
            value={rawText}
            onChange={(e) => onChangeText(e.target.value)}
            placeholder={
              'Paste a single client message, multiple emails, or a complete multi-speaker conversation...\n\nExample:\nClient: I need a modern website for my bakery. Add a simple login system. We want to launch next week.\nClient (later): Actually, our launch date is June 15. Customers should be able to see our bakery products.'
            }
            disabled={isLoading}
            aria-invalid={Boolean(validationError)}
            data-testid="request-textarea"
          />

          {validationError && (
            <div className="alert-banner" role="alert" data-testid="validation-error">
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem' }}>
                <AlertCircle size={16} aria-hidden="true" />
                {validationError}
              </span>
            </div>
          )}

          {apiError && (
            <div className="alert-banner" role="alert" data-testid="api-error">
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem' }}>
                <AlertCircle size={16} aria-hidden="true" />
                {apiError}
              </span>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={onRetry}
                disabled={isLoading}
                data-testid="retry-analyze-btn"
              >
                <RefreshCw size={14} aria-hidden="true" />
                Retry
              </button>
            </div>
          )}

          <div className="input-actions-row">
            <div className="input-actions-left">
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => onChangeText(SAMPLE_BAKERY_REQUEST)}
                disabled={isLoading}
                data-testid="load-sample-btn"
              >
                <FileText size={15} aria-hidden="true" />
                Load Sample Request
              </button>

              {rawText && (
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => onChangeText('')}
                  disabled={isLoading}
                >
                  Clear
                </button>
              )}
            </div>

            <button
              type="submit"
              className="btn btn-primary"
              disabled={isLoading}
              data-testid="analyze-btn"
            >
              {isLoading ? (
                <>
                  <Loader2 size={16} className="spin" aria-hidden="true" />
                  Analyzing Request...
                </>
              ) : (
                <>
                  <Sparkles size={16} aria-hidden="true" />
                  Analyze Request
                </>
              )}
            </button>
          </div>
        </form>
      </div>
    </section>
  );
}

