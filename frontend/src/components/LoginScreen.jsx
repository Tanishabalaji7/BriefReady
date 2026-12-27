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
  Mail,
  Send,
  ShieldCheck,
} from 'lucide-react';
import {
  getDemoAccountInfo,
  loginWithPassword,
  registerAccount,
  requestPasswordReset,
} from '../services/api';

function utf8ByteLength(str) {
  if (typeof TextEncoder !== 'undefined') {
    return new TextEncoder().encode(str).length;
  }
  return str.length;
}

export function LoginScreen({ onAuthenticated, onContinueWithoutSaving }) {
  const [mode, setMode] = useState('login'); // 'login' | 'register' | 'forgot'
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [wrongPasswordOffered, setWrongPasswordOffered] = useState(false);
  const [resetMessage, setResetMessage] = useState('');
  const [resetDeliveryMode, setResetDeliveryMode] = useState('');
  const [isSendingReset, setIsSendingReset] = useState(false);
  const [isEnteringDemo, setIsEnteringDemo] = useState(false);
  const [demoInfo, setDemoInfo] = useState(null);

  useEffect(() => {
    let cancelled = false;
    getDemoAccountInfo().then((info) => {
      if (!cancelled && info?.enabled && info.email && info.password) {
        setDemoInfo(info);
      }
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleSwitchMode = (nextMode) => {
    setMode(nextMode);
    setError('');
    setWrongPasswordOffered(false);
    setResetMessage('');
    setResetDeliveryMode('');
    setConfirmPassword('');
  };

  const triggerResetEmail = async (targetEmail) => {
    const cleaned = String(targetEmail || '').trim().toLowerCase();
    if (!cleaned || !cleaned.includes('@')) {
      setError('Please enter a valid email address to receive a password reset link.');
      return;
    }
    setError('');
    setResetMessage('');
    setResetDeliveryMode('');
    setIsSendingReset(true);
    try {
      const res = await requestPasswordReset(cleaned);
      setResetMessage(
        res?.message ||
          'If an account exists for that email, a password reset link has been sent.'
      );
      setResetDeliveryMode(res?.delivery_mode || '');
      setWrongPasswordOffered(false);
    } catch (err) {
      setError(err?.message || 'Unable to send password reset link.');
    } finally {
      setIsSendingReset(false);
    }
  };

  const handleEnterAsReviewer = async () => {
    if (!demoInfo?.enabled || !demoInfo.email || !demoInfo.password || isEnteringDemo) {
      return;
    }
    setError('');
    setWrongPasswordOffered(false);
    setResetMessage('');
    setIsEnteringDemo(true);
    try {
      const user = await loginWithPassword(demoInfo.email, demoInfo.password);
      onAuthenticated(user);
    } catch (err) {
      setError(err?.message || 'Unable to sign in to the reviewer demo account.');
    } finally {
      setIsEnteringDemo(false);
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    const cleanedEmail = email.trim().toLowerCase();
    if (!cleanedEmail || !cleanedEmail.includes('@')) {
      setError('Please enter a valid email address.');
      return;
    }

    if (mode === 'forgot') {
      await triggerResetEmail(cleanedEmail);
      return;
    }

    if (mode === 'register') {
      if (password.length < 8) {
        setError('Password must be at least 8 characters long.');
        return;
      }
      if (utf8ByteLength(password) > 72) {
        setError('Password cannot exceed 72 bytes.');
        return;
      }
      if (password !== confirmPassword) {
        setError('Passwords do not match.');
        return;
      }
    } else {
      if (!password) {
        setError('Please enter your password.');
        return;
      }
      if (utf8ByteLength(password) > 72) {
        setError('Password cannot exceed 72 bytes.');
        return;
      }
    }

    setError('');
    setWrongPasswordOffered(false);
    setResetMessage('');
    setResetDeliveryMode('');
    setIsSubmitting(true);
    try {
      const user =
        mode === 'register'
          ? await registerAccount(cleanedEmail, password)
          : await loginWithPassword(cleanedEmail, password);
      onAuthenticated(user);
    } catch (err) {
      const errMsg =
        err?.message ||
        (mode === 'register' ? 'Unable to create account.' : 'Wrong email or password.');
      setError(errMsg);
      if (mode === 'login' && /wrong email or password/i.test(errMsg)) {
        setWrongPasswordOffered(true);
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <section
      className="login-stage"
      aria-label="Sign in to BriefReady"
      data-testid="login-screen"
    >
      <div className="login-card">
        <div className="login-header">
          <div className="hero-eyebrow">
            <ShieldCheck size={14} aria-hidden="true" />
            BriefReady Account
          </div>
          <h2 className="login-title">
            {mode === 'forgot'
              ? 'Reset your password'
              : mode === 'login'
                ? 'Log in to BriefReady'
                : 'Create your account'}
          </h2>
          <p className="login-subtitle">
            {mode === 'forgot'
              ? 'Enter your account email and we will send a single-use link to change your password.'
              : 'Save your client requirement analyses, approvals, and briefs privately to your account.'}
          </p>
        </div>

        {/* Prominent Reviewer Access box at top, above the fold */}
        {demoInfo?.enabled && mode !== 'forgot' && (
          <div
            className="reviewer-access-box demo-info-banner"
            role="region"
            aria-label="Reviewer access"
            data-testid="demo-info-banner"
          >
            <div className="reviewer-access-heading">
              <ShieldCheck size={15} aria-hidden="true" />
              <strong>Reviewer access</strong>
            </div>
            <div className="reviewer-creds-line">
              Examiner access: <strong>{demoInfo.email}</strong> /{' '}
              <strong>{demoInfo.password}</strong>.
            </div>
            <button
              type="button"
              className="btn btn-primary login-submit-btn"
              onClick={handleEnterAsReviewer}
              disabled={isSubmitting || isSendingReset || isEnteringDemo}
              data-testid="enter-as-reviewer-btn"
            >
              {isEnteringDemo ? (
                <>
                  <Loader2 size={15} className="spin" aria-hidden="true" />
                  Entering reviewer demo...
                </>
              ) : (
                'Enter as reviewer (one click)'
              )}
            </button>
            <p className="reviewer-shared-note">
              Shared demo account: do not enter confidential information.
            </p>
          </div>
        )}

        {/* Two Tabs: Log in | Create account */}
        {mode !== 'forgot' && (
          <div className="auth-tablist" role="tablist" aria-label="Authentication mode">
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'login'}
              className={`auth-tab ${mode === 'login' ? 'is-active' : ''}`}
              onClick={() => handleSwitchMode('login')}
              data-testid="tab-login"
            >
              Log in
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'register'}
              className={`auth-tab ${mode === 'register' ? 'is-active' : ''}`}
              onClick={() => handleSwitchMode('register')}
              data-testid="tab-register"
            >
              Create account
            </button>
          </div>
        )}

        <form onSubmit={handleSubmit} className="login-form" noValidate>
          <div className="field-group">
            <label htmlFor="login-email-input">Email</label>
            <div className="login-input-wrap">
              <Mail size={16} className="login-input-icon" aria-hidden="true" />
              <input
                id="login-email-input"
                type="email"
                autoComplete="email"
                className="text-input login-input"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@studio.com"
                disabled={isSubmitting || isSendingReset}
                data-testid="login-email-input"
              />
            </div>
          </div>

          {mode !== 'forgot' && (
            <div className="field-group">
              <div className="password-label-row">
                <label htmlFor="login-password-input">Password</label>
                {mode === 'login' && (
                  <button
                    type="button"
                    className="forgot-link-btn"
                    onClick={() => handleSwitchMode('forgot')}
                    data-testid="forgot-password-link"
                  >
                    Forgot password?
                  </button>
                )}
              </div>
              <div className="login-input-wrap">
                <Lock size={16} className="login-input-icon" aria-hidden="true" />
                <input
                  id="login-password-input"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                  className="text-input login-input login-password-input"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder={
                    mode === 'register' ? 'At least 8 characters' : 'Enter your password'
                  }
                  disabled={isSubmitting || isSendingReset}
                  data-testid="login-password-input"
                />
                <button
                  type="button"
                  className="password-visibility-btn"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  data-testid="toggle-password-visibility"
                >
                  {showPassword ? (
                    <EyeOff size={16} aria-hidden="true" />
                  ) : (
                    <Eye size={16} aria-hidden="true" />
                  )}
                </button>
              </div>
            </div>
          )}

          {mode === 'register' && (
            <div className="field-group">
              <label htmlFor="login-confirm-password-input">Confirm password</label>
              <div className="login-input-wrap">
                <Lock size={16} className="login-input-icon" aria-hidden="true" />
                <input
                  id="login-confirm-password-input"
                  type={showConfirmPassword ? 'text' : 'password'}
                  autoComplete="new-password"
                  className="text-input login-input login-password-input"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  placeholder="Re-enter your password"
                  disabled={isSubmitting}
                  data-testid="login-confirm-password-input"
                />
                <button
                  type="button"
                  className="password-visibility-btn"
                  onClick={() => setShowConfirmPassword((prev) => !prev)}
                  aria-label={
                    showConfirmPassword ? 'Hide confirm password' : 'Show confirm password'
                  }
                >
                  {showConfirmPassword ? (
                    <EyeOff size={16} aria-hidden="true" />
                  ) : (
                    <Eye size={16} aria-hidden="true" />
                  )}
                </button>
              </div>
            </div>
          )}

          {error && (
            <div
              className="alert-banner"
              role="alert"
              style={{ marginTop: 0 }}
              data-testid="login-error"
            >
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem' }}>
                <AlertCircle size={15} aria-hidden="true" />
                {error}
              </span>
            </div>
          )}

          {wrongPasswordOffered && email.trim() && (
            <div className="reset-shortcut-box" data-testid="wrong-password-reset-offer">
              <span>Forgot your password? We can email you a reset link to change it.</span>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={isSendingReset}
                onClick={() => triggerResetEmail(email)}
                data-testid="send-reset-from-error-btn"
              >
                {isSendingReset ? (
                  <>
                    <Loader2 size={14} className="spin" aria-hidden="true" />
                    Sending link...
                  </>
                ) : (
                  <>
                    <Send size={14} aria-hidden="true" />
                    Send reset link to {email.trim().toLowerCase()}
                  </>
                )}
              </button>
            </div>
          )}

          {resetMessage && (
            <div
              className="reset-success-banner"
              role="status"
              data-testid="reset-link-sent-banner"
            >
              <CheckCircle2 size={16} style={{ flexShrink: 0, marginTop: '2px' }} aria-hidden="true" />
              <div>
                <strong>Reset link sent</strong>
                <p style={{ margin: '0.2rem 0 0' }}>{resetMessage}</p>
                {resetDeliveryMode === 'console' && (
                  <p className="reset-dev-hint">
                    Note: Email provider (SMTP / Resend) is not configured on this server yet —
                    the reset link has been printed to the server logs.
                  </p>
                )}
              </div>
            </div>
          )}

          <button
            type="submit"
            className="btn btn-primary login-submit-btn"
            disabled={isSubmitting || isSendingReset}
            data-testid="auth-submit-btn"
          >
            {isSubmitting || isSendingReset ? (
              <>
                <Loader2 size={15} className="spin" aria-hidden="true" />
                {mode === 'forgot'
                  ? 'Sending reset link...'
                  : mode === 'login'
                    ? 'Logging in...'
                    : 'Creating account...'}
              </>
            ) : mode === 'forgot' ? (
              <>
                <KeyRound size={15} aria-hidden="true" />
                Send password reset link
              </>
            ) : mode === 'login' ? (
              'Log in'
            ) : (
              'Create account'
            )}
          </button>

          {mode === 'forgot' ? (
            <button
              type="button"
              className="btn btn-secondary login-submit-btn"
              onClick={() => handleSwitchMode('login')}
              data-testid="back-to-login-btn"
            >
              <ArrowLeft size={15} aria-hidden="true" />
              Back to Log in
            </button>
          ) : (
            <p className="login-demo-note" data-testid="password-reset-hint">
              Forgot your password? Use <strong>Forgot password?</strong> above to receive a
              password change link by email.
            </p>
          )}
        </form>

        <div className="login-divider">
          <span>or</span>
        </div>

        <button
          type="button"
          className="btn btn-secondary login-submit-btn"
          onClick={onContinueWithoutSaving}
          disabled={isSubmitting || isSendingReset}
          data-testid="continue-without-saving-btn"
        >
          Continue without saving
        </button>
      </div>
    </section>
  );
}
