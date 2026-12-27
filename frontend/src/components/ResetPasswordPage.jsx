import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  Lock,
  Moon,
  Sun,
} from 'lucide-react';
import { checkPasswordResetToken, submitPasswordReset } from '../services/api';

function utf8ByteLength(str) {
  if (typeof TextEncoder !== 'undefined') {
    return new TextEncoder().encode(str).length;
  }
  return str.length;
}

export function ResetPasswordPage({ token, theme, onToggleTheme }) {
  const [status, setStatus] = useState('loading'); // 'loading' | 'ready' | 'invalid' | 'success'
  const [maskedEmail, setMaskedEmail] = useState('');
  const [statusError, setStatusError] = useState('');

  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showNew, setShowNew] = useState(false);
  const [showConfirm, setShowConfirm] = useState(false);
  const [formError, setFormError] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [successMessage, setSuccessMessage] = useState('');

  useEffect(() => {
    let cancelled = false;
    const verify = async () => {
      setStatus('loading');
      setStatusError('');
      try {
        const res = await checkPasswordResetToken(token);
        if (!cancelled) {
          setMaskedEmail(res?.masked_email || '');
          setStatus('ready');
        }
      } catch (err) {
        if (!cancelled) {
          setStatusError(
            err?.message ||
              'This password reset link is invalid or has expired. Please request a new one.'
          );
          setStatus('invalid');
        }
      }
    };
    verify();
    return () => {
      cancelled = true;
    };
  }, [token]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (newPassword.length < 8) {
      setFormError('Password must be at least 8 characters long.');
      return;
    }
    if (utf8ByteLength(newPassword) > 72) {
      setFormError('Password cannot exceed 72 bytes.');
      return;
    }
    if (newPassword !== confirmPassword) {
      setFormError('Passwords do not match.');
      return;
    }

    setFormError('');
    setIsSubmitting(true);
    try {
      const res = await submitPasswordReset(token, newPassword);
      setSuccessMessage(
        res?.message ||
          'Your password has been updated. You can now log in with your new password.'
      );
      setStatus('success');
    } catch (err) {
      setFormError(err?.message || 'Unable to update your password. Please request a new link.');
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="app-shell" data-testid="reset-password-page">
      <header className="top-nav">
        <div className="top-nav-inner">
          <div className="brand-group">
            <div className="brand-mark" aria-hidden="true">
              BR
            </div>
            <div>
              <h1 className="brand-title">BriefReady</h1>
              <span className="brand-tagline">Password Reset</span>
            </div>
          </div>

          <div className="nav-actions">
            <a href="/" className="nav-btn" style={{ textDecoration: 'none' }}>
              <ArrowLeft size={15} aria-hidden="true" />
              Back to Log in
            </a>
            <button
              type="button"
              className="nav-btn"
              onClick={onToggleTheme}
              aria-label={`Switch to ${theme === 'light' ? 'dark' : 'light'} theme`}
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

      <main className="main-content">
        <section className="login-stage" aria-label="Change your password">
          <div className="login-card">
            <div className="login-header">
              <div className="hero-eyebrow">
                <KeyRound size={14} aria-hidden="true" />
                Change Password
              </div>
              <h2 className="login-title">Set a new password</h2>
              {maskedEmail && status === 'ready' && (
                <p className="login-subtitle">
                  Updating password for <strong>{maskedEmail}</strong>
                </p>
              )}
            </div>

            {status === 'loading' && (
              <div className="history-empty-state" data-testid="reset-loading">
                <Loader2 size={20} className="spin" aria-hidden="true" />
                <p>Verifying your reset link...</p>
              </div>
            )}

            {status === 'invalid' && (
              <div className="login-form" data-testid="reset-invalid">
                <div className="alert-banner" role="alert" style={{ marginTop: 0 }}>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem' }}>
                    <AlertCircle size={16} aria-hidden="true" />
                    {statusError}
                  </span>
                </div>
                <a
                  href="/"
                  className="btn btn-primary login-submit-btn"
                  style={{ textDecoration: 'none' }}
                >
                  <ArrowLeft size={15} aria-hidden="true" />
                  Return to Log in
                </a>
              </div>
            )}

            {status === 'ready' && (
              <form onSubmit={handleSubmit} className="login-form" noValidate>
                <div className="field-group">
                  <label htmlFor="reset-new-password">New password</label>
                  <div className="login-input-wrap">
                    <Lock size={16} className="login-input-icon" aria-hidden="true" />
                    <input
                      id="reset-new-password"
                      type={showNew ? 'text' : 'password'}
                      autoComplete="new-password"
                      className="text-input login-input login-password-input"
                      value={newPassword}
                      onChange={(e) => setNewPassword(e.target.value)}
                      placeholder="At least 8 characters"
                      disabled={isSubmitting}
                      data-testid="reset-new-password-input"
                    />
                    <button
                      type="button"
                      className="password-visibility-btn"
                      onClick={() => setShowNew((prev) => !prev)}
                      aria-label={showNew ? 'Hide password' : 'Show password'}
                    >
                      {showNew ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                </div>

                <div className="field-group">
                  <label htmlFor="reset-confirm-password">Confirm new password</label>
                  <div className="login-input-wrap">
                    <Lock size={16} className="login-input-icon" aria-hidden="true" />
                    <input
                      id="reset-confirm-password"
                      type={showConfirm ? 'text' : 'password'}
                      autoComplete="new-password"
                      className="text-input login-input login-password-input"
                      value={confirmPassword}
                      onChange={(e) => setConfirmPassword(e.target.value)}
                      placeholder="Re-enter your new password"
                      disabled={isSubmitting}
                      data-testid="reset-confirm-password-input"
                    />
                    <button
                      type="button"
                      className="password-visibility-btn"
                      onClick={() => setShowConfirm((prev) => !prev)}
                      aria-label={showConfirm ? 'Hide confirm password' : 'Show confirm password'}
                    >
                      {showConfirm ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  </div>
                </div>

                {formError && (
                  <div className="alert-banner" role="alert" data-testid="reset-form-error">
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem' }}>
                      <AlertCircle size={15} aria-hidden="true" />
                      {formError}
                    </span>
                  </div>
                )}

                <button
                  type="submit"
                  className="btn btn-primary login-submit-btn"
                  disabled={isSubmitting}
                  data-testid="reset-submit-btn"
                >
                  {isSubmitting ? (
                    <>
                      <Loader2 size={15} className="spin" aria-hidden="true" />
                      Updating password...
                    </>
                  ) : (
                    'Change password'
                  )}
                </button>
              </form>
            )}

            {status === 'success' && (
              <div className="login-form" data-testid="reset-success">
                <div className="reset-success-banner" role="status">
                  <CheckCircle2 size={18} style={{ flexShrink: 0 }} aria-hidden="true" />
                  <div>
                    <strong>Password updated</strong>
                    <p style={{ margin: '0.2rem 0 0' }}>{successMessage}</p>
                  </div>
                </div>
                <a
                  href="/"
                  className="btn btn-primary login-submit-btn"
                  style={{ textDecoration: 'none' }}
                  data-testid="reset-goto-login-link"
                >
                  Log in with new password
                </a>
              </div>
            )}
          </div>
        </section>
      </main>
    </div>
  );
}

