import React, { useEffect, useState } from 'react';
import { AlertCircle, ArrowLeft, KeyRound, Loader2, Mail, ShieldCheck } from 'lucide-react';
import { requestLoginCode, verifyLoginCode } from '../services/api';

const RESEND_COOLDOWN_SECONDS = 30;

export function LoginScreen({ onAuthenticated, onContinueWithoutSaving }) {
  const [step, setStep] = useState('email'); // 'email' | 'code'
  const [email, setEmail] = useState('');
  const [code, setCode] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [infoMessage, setInfoMessage] = useState('');
  const [resendCooldown, setResendCooldown] = useState(0);

  useEffect(() => {
    if (resendCooldown <= 0) return;
    const timer = setInterval(() => {
      setResendCooldown((prev) => (prev <= 1 ? 0 : prev - 1));
    }, 1000);
    return () => clearInterval(timer);
  }, [resendCooldown]);

  const handleSendCode = async (e) => {
    if (e) e.preventDefault();
    const cleaned = email.trim().toLowerCase();
    if (!cleaned || !cleaned.includes('@')) {
      setError('Please enter a valid email address.');
      return;
    }

    setError('');
    setInfoMessage('');
    setIsSubmitting(true);
    try {
      const res = await requestLoginCode(cleaned);
      setEmail(cleaned);
      setStep('code');
      setCode('');
      setResendCooldown(RESEND_COOLDOWN_SECONDS);
      setInfoMessage(
        res?.message || 'If this email is valid, a 6-digit login code has been sent.'
      );
    } catch (err) {
      setError(err?.message || 'Unable to send login code.');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleVerifyCode = async (e) => {
    e.preventDefault();
    const digits = code.replace(/\D/g, '').slice(0, 6);
    if (digits.length !== 6) {
      setError('Please enter the 6-digit login code.');
      return;
    }

    setError('');
    setIsSubmitting(true);
    try {
      const user = await verifyLoginCode(email, digits);
      onAuthenticated(user);
    } catch (err) {
      setError(err?.message || 'Invalid or expired login code.');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleUseDifferentEmail = () => {
    setStep('email');
    setCode('');
    setError('');
    setInfoMessage('');
    setResendCooldown(0);
  };

  return (
    <section className="login-stage" aria-label="Sign in to BriefReady" data-testid="login-screen">
      <div className="login-card">
        <div className="login-header">
          <div className="hero-eyebrow">
            <ShieldCheck size={14} aria-hidden="true" />
            Passwordless Sign-In
          </div>
          <h2 className="login-title">Sign in to BriefReady</h2>
          <p className="login-subtitle">
            Save your client requirement analyses, approvals, and briefs privately to your account.
          </p>
        </div>

        {step === 'email' ? (
          <form onSubmit={handleSendCode} className="login-form" noValidate>
            <div className="field-group">
              <label htmlFor="login-email-input">Email address</label>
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

            {error && (
              <div className="alert-banner" role="alert" style={{ marginTop: 0 }} data-testid="login-error">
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
              data-testid="send-code-btn"
            >
              {isSubmitting ? (
                <>
                  <Loader2 size={15} className="spin" aria-hidden="true" />
                  Sending code...
                </>
              ) : (
                'Send code'
              )}
            </button>
          </form>
        ) : (
          <form onSubmit={handleVerifyCode} className="login-form" noValidate>
            {infoMessage && (
              <div className="login-info-box" role="status" data-testid="login-info">
                <strong>Code sent to {email}</strong>
                <span>{infoMessage}</span>
              </div>
            )}

            <div className="field-group">
              <label htmlFor="login-code-input">6-digit login code</label>
              <div className="login-input-wrap">
                <KeyRound size={16} className="login-input-icon" aria-hidden="true" />
                <input
                  id="login-code-input"
                  type="text"
                  inputMode="numeric"
                  pattern="[0-9]*"
                  autoComplete="one-time-code"
                  maxLength={6}
                  className="text-input login-input login-code-input"
                  value={code}
                  onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                  placeholder="000000"
                  disabled={isSubmitting}
                  data-testid="login-code-input"
                />
              </div>
            </div>

            {error && (
              <div className="alert-banner" role="alert" style={{ marginTop: 0 }} data-testid="login-error">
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
              data-testid="verify-code-btn"
            >
              {isSubmitting ? (
                <>
                  <Loader2 size={15} className="spin" aria-hidden="true" />
                  Verifying...
                </>
              ) : (
                'Verify'
              )}
            </button>

            <div className="login-secondary-actions">
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={handleSendCode}
                disabled={isSubmitting || resendCooldown > 0}
                data-testid="resend-code-btn"
              >
                {resendCooldown > 0 ? `Resend code (${resendCooldown}s)` : 'Resend code'}
              </button>

              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={handleUseDifferentEmail}
                disabled={isSubmitting}
                data-testid="different-email-btn"
              >
                <ArrowLeft size={14} aria-hidden="true" />
                Use a different email
              </button>
            </div>
          </form>
        )}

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
