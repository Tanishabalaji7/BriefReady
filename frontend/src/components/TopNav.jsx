import React from 'react';
import { History, Moon, RotateCcw, Sun } from 'lucide-react';

export function TopNav({
  theme,
  onToggleTheme,
  hasAnalysis,
  analysisMode,
  onReset,
  onOpenHistory,
}) {
  return (
    <header className="top-nav">
      <div className="top-nav-inner">
        <div className="brand-group">
          <div className="brand-mark" aria-hidden="true">
            BR
          </div>
          <div>
            <h1 className="brand-title">BriefReady</h1>
            <span className="brand-tagline">
              Evidence-backed client requirement analysis
            </span>
          </div>
        </div>

        <div className="nav-actions">
          {hasAnalysis && (
            <span
              className={`nav-mode-pill ${analysisMode === 'fallback' ? 'is-fallback' : ''}`}
              data-testid="nav-analysis-mode"
            >
              {analysisMode === 'gemini' ? 'Gemini AI Mode' : 'Fallback Mode'}
            </span>
          )}

          <button
            type="button"
            className="nav-btn"
            onClick={onOpenHistory}
            data-testid="history-toggle-btn"
          >
            <History size={15} aria-hidden="true" />
            History
          </button>

          {hasAnalysis && (
            <button
              type="button"
              className="nav-btn"
              onClick={onReset}
              data-testid="new-analysis-btn"
            >
              <RotateCcw size={15} aria-hidden="true" />
              New Analysis
            </button>
          )}

          <button
            type="button"
            className="nav-btn"
            onClick={onToggleTheme}
            aria-label={`Switch to ${theme === 'light' ? 'dark' : 'light'} theme`}
            data-testid="theme-toggle-btn"
          >
            {theme === 'light' ? (
              <>
                <Moon size={15} aria-hidden="true" />
                Dark
              </>
            ) : (
              <>
                <Sun size={15} aria-hidden="true" />
                Light
              </>
            )}
          </button>
        </div>
      </div>
    </header>
  );
}

