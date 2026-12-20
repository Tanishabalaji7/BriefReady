import React from 'react';
import { LogIn, Moon, PanelLeft, RotateCcw, Sun } from 'lucide-react';

export function TopNav({
  theme,
  onToggleTheme,
  hasAnalysis,
  analysisMode,
  onReset,
  user,
  isGuest,
  onToggleSidebar,
  onShowLogin,
}) {
  return (
    <header className="top-nav">
      <div className="top-nav-inner">
        <div className="brand-group">
          {user && (
            <button
              type="button"
              className="nav-btn sidebar-toggle-btn"
              onClick={onToggleSidebar}
              aria-label="Toggle history sidebar"
              data-testid="sidebar-toggle-btn"
            >
              <PanelLeft size={16} aria-hidden="true" />
            </button>
          )}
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

          {isGuest && (
            <button
              type="button"
              className="nav-btn"
              onClick={onShowLogin}
              data-testid="nav-signin-btn"
            >
              <LogIn size={15} aria-hidden="true" />
              Sign in
            </button>
          )}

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
