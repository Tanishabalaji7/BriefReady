import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  Eye,
  EyeOff,
  Loader2,
  Lock,
  Mail,
  ShieldCheck,
} from 'lucide-react';
import {
  getDemoAccountInfo,
  loginWithPassword,
  registerAccount,
} from '../services/api';

function utf8ByteLength(str) {
  if (typeof TextEncoder !== 'undefined') {
    return new TextEncoder().encode(str).length;
  }
  return str.length;
}

export function LoginScreen({ onAuthenticated, onContinueWithoutSaving }) {
  const [mode, setMode] = useState('login'); // 'login' | 'register'
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState('');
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
    setConfirmPassword('');
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    const cleanedEmail = email.trim().toLowerCase();
    if (!cleanedEmail || !cleanedEmail.includes('@')) {
      setError('Please enter a valid email address.');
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
    setIsSubmitting(true);
    try {
      const user =
        mode === 'register'
          ? await registerAccount(cleanedEmail, password)
          : await loginWithPassword(cleanedEmail, password);
      onAuthenticated(user);
    } catch (err) {
      setError(
        err?.message ||
          (mode === 'register' ? 'Unable to create account.' : 'Wrong email or password.')
      );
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
            {mode === 'login' ? 'Log in to BriefReady' : 'Create your account'}
          </h2>
          <p className="login-subtitle">
            Save your client requirement analyses, approvals, and briefs privately to your
            account.
          </p>
        </div>

        {/* Two Tabs: Log in | Create account */}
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

        {demoInfo?.enabled && (
          <div className="demo-info-banner" role="note" data-testid="demo-info-banner">
            Examiner access: <strong>{demoInfo.email}</strong> /{' '}
            <strong>{demoInfo.password}</strong>. Shared demo account: do not enter
            confidential information.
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
                disabled={isSubmitting}
                data-testid="login-email-input"
              />
            </div>
          </div>

          <div className="field-group">
            <label htmlFor="login-password-input">Password</label>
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
                disabled={isSubmitting}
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

          <button
            type="submit"
            className="btn btn-primary login-submit-btn"
            disabled={isSubmitting}
            data-testid="auth-submit-btn"
          >
            {isSubmitting ? (
              <>
                <Loader2 size={15} className="spin" aria-hidden="true" />
                {mode === 'login' ? 'Logging in...' : 'Creating account...'}
              </>
            ) : mode === 'login' ? (
              'Log in'
            ) : (
              'Create account'
            )}
          </button>

          <p className="login-demo-note" data-testid="no-password-reset-note">
            There is no password reset in this demo. If you forget it, create a new account
            with another email.
          </p>
        </form>

        <div className="login-divider">
          <span>or</span>
        </div>

        <button
          type="button"
          className="btn btn-secondary login-submit-btn"
          onClick={onContinueWithoutSaving}
          disabled={isSubmitting}
          data-testid="continue-without-saving-btn"
        >
          Continue without saving
        </button>
      </div>
    </section>
  );
}
