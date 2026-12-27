import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  FileCheck2,
  Info,
  Loader2,
  Moon,
  Send,
  Sun,
} from 'lucide-react';
import {
  getPublicClarificationForm,
  submitPublicClarificationAnswers,
} from '../services/api';

const MAX_ANSWER_LENGTH = 2000;

export function ClientClarifyPage({ token, theme, onToggleTheme }) {
  const [phase, setPhase] = useState('loading'); // 'loading' | 'ready' | 'success' | 'unavailable' | 'error'
  const [formData, setFormData] = useState(null);
  const [answers, setAnswers] = useState({});
  const [respondentName, setRespondentName] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');
  const [validationError, setValidationError] = useState('');

  // Ensure <meta name="robots" content="noindex"> and <meta name="referrer" content="no-referrer"> are present
  useEffect(() => {
    const managed = [
      { name: 'robots', content: 'noindex' },
      { name: 'referrer', content: 'no-referrer' },
    ];
    const cleanups = managed.map(({ name, content }) => {
      let meta = document.querySelector(`meta[name="${name}"]`);
      let created = false;
      const prevContent = meta ? meta.getAttribute('content') : null;
      if (!meta) {
        meta = document.createElement('meta');
        meta.setAttribute('name', name);
        document.head.appendChild(meta);
        created = true;
      }
      meta.setAttribute('content', content);
      return () => {
        if (created && meta.parentNode) {
          meta.parentNode.removeChild(meta);
        } else if (meta && prevContent !== null) {
          meta.setAttribute('content', prevContent);
        }
      };
    });
    return () => {
      cleanups.forEach((fn) => fn());
    };
  }, []);

  const loadForm = useCallback(async () => {
    setPhase('loading');
    setErrorMessage('');
    try {
      const data = await getPublicClarificationForm(token);
      setFormData(data);
      setPhase('ready');
    } catch (err) {
      setErrorMessage(
        err?.message || 'This clarification link is no longer available.'
      );
      if (err?.kind === 'unavailable') {
        setPhase('unavailable');
      } else {
        setPhase('error');
      }
    }
  }, [token]);

  useEffect(() => {
    loadForm();
  }, [loadForm]);

  const handleAnswerChange = (questionId, value) => {
    if (validationError) setValidationError('');
    setAnswers((prev) => ({ ...prev, [questionId]: value }));
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    setValidationError('');
    setErrorMessage('');

    const filled = (formData?.questions || [])
      .map((q) => ({
        question_id: q.id,
        answer_text: String(answers[q.id] || '').trim(),
      }))
      .filter((entry) => entry.answer_text.length > 0);

    if (filled.length === 0) {
      setValidationError('Please answer at least one question before submitting.');
      return;
    }

    const tooLong = filled.find((entry) => entry.answer_text.length > MAX_ANSWER_LENGTH);
    if (tooLong) {
      setValidationError(`Each answer must be ${MAX_ANSWER_LENGTH} characters or fewer.`);
      return;
    }

    setIsSubmitting(true);
    try {
      await submitPublicClarificationAnswers(token, {
        answers: filled,
        respondent_name: respondentName.trim() || null,
      });
      setFormData((prev) => (prev ? { ...prev, already_submitted: true } : prev));
      setAnswers({});
      setPhase('success');
    } catch (err) {
      setErrorMessage(err?.message || 'Unable to submit your answers. Please try again.');
      if (err?.kind === 'unavailable') {
        setPhase('unavailable');
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="client-clarify-shell" data-testid="client-clarify-page">
      <header className="client-clarify-header">
        <div className="client-clarify-header-inner">
          <div className="brand-group">
            <span className="brand-mark" aria-hidden="true">
              <FileCheck2 size={18} />
            </span>
            <span className="brand-name">BriefReady</span>
          </div>

          <button
            type="button"
            className="nav-btn"
            onClick={onToggleTheme}
            aria-label={`Switch to ${theme === 'light' ? 'dark' : 'light'} theme`}
            data-testid="client-theme-toggle"
          >
            {theme === 'light' ? <Moon size={15} /> : <Sun size={15} />}
            <span>{theme === 'light' ? 'Dark' : 'Light'}</span>
          </button>
        </div>
      </header>

      <main className="client-clarify-main">
        {phase === 'loading' && (
          <section className="client-clarify-card client-clarify-center" data-testid="clarify-loading">
            <Loader2 size={24} className="spin" aria-hidden="true" />
            <p>Loading clarification questions...</p>
          </section>
        )}

        {phase === 'unavailable' && (
          <section className="client-clarify-card client-clarify-center" role="alert" data-testid="clarify-unavailable">
            <AlertCircle size={28} aria-hidden="true" />
            <h1>Link Unavailable</h1>
            <p>{errorMessage}</p>
            <p className="client-clarify-muted">
              Please contact the person who shared this link if you need a new one.
            </p>
          </section>
        )}

        {phase === 'error' && (
          <section className="client-clarify-card client-clarify-center" role="alert" data-testid="clarify-error">
            <AlertCircle size={28} aria-hidden="true" />
            <h1>Could Not Load Questions</h1>
            <p>{errorMessage}</p>
            <button type="button" className="btn btn-primary" onClick={loadForm}>
              Try Again
            </button>
          </section>
        )}

        {phase === 'success' && (
          <section className="client-clarify-card client-clarify-center" role="status" data-testid="clarify-success">
            <CheckCircle2 size={32} aria-hidden="true" />
            <h1>Thank you, your answers were sent</h1>
            <p>
              Your replies have been queued for review so they can be confirmed in the project brief.
            </p>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setPhase('ready')}
              data-testid="clarify-submit-more-btn"
            >
              Submit additional answers
            </button>
          </section>
        )}

        {phase === 'ready' && formData && (
          <section className="client-clarify-card">
            <div className="client-clarify-intro">
              <span className="client-clarify-eyebrow">Project Clarification</span>
              <h1 data-testid="clarify-project-title">{formData.project_title}</h1>
              <p data-testid="clarify-intro-text">
                {formData.intro_message ||
                  'Please answer the quick questions below so the project scope and timeline can be confirmed accurately.'}
              </p>
            </div>

            <div className="client-clarify-notice" data-testid="clarify-privacy-notice">
              <Info size={16} aria-hidden="true" />
              <span>Your answers are shared with the person who sent you this link.</span>
            </div>

            {formData.already_submitted && (
              <div className="client-clarify-resubmit-banner" role="status" data-testid="clarify-already-submitted">
                Answers have already been submitted via this link. Submitting again will not
                replace earlier replies — new answers are added as new pending entries for review.
              </div>
            )}

            <form className="client-clarify-form" onSubmit={handleSubmit} noValidate>
              {(formData.questions || []).map((q, idx) => {
                const val = answers[q.id] || '';
                return (
                  <div key={q.id} className="client-question-block" data-testid={`client-question-${q.id}`}>
                    <label htmlFor={`client-q-${q.id}`} className="client-question-label">
                      <span className="client-question-num">Q{idx + 1}.</span>{' '}
                      <span>{q.text}</span>
                    </label>
                    <textarea
                      id={`client-q-${q.id}`}
                      className="text-input client-question-textarea"
                      rows={3}
                      maxLength={MAX_ANSWER_LENGTH}
                      value={val}
                      onChange={(e) => handleAnswerChange(q.id, e.target.value)}
                      placeholder="Write your answer here..."
                      disabled={isSubmitting}
                      data-testid={`client-answer-input-${q.id}`}
                    />
                    <div className="client-char-hint">
                      {val.length} / {MAX_ANSWER_LENGTH}
                    </div>
                  </div>
                );
              })}

              <div className="client-question-block">
                <label htmlFor="client-respondent-name" className="client-question-label">
                  Your name (optional)
                </label>
                <input
                  id="client-respondent-name"
                  type="text"
                  className="text-input"
                  maxLength={120}
                  value={respondentName}
                  onChange={(e) => setRespondentName(e.target.value)}
                  placeholder="e.g. Priya"
                  disabled={isSubmitting}
                  data-testid="client-name-input"
                />
              </div>

              {validationError && (
                <div className="error-box" role="alert" data-testid="clarify-validation-error">
                  <AlertCircle size={16} aria-hidden="true" />
                  <span>{validationError}</span>
                </div>
              )}

              {errorMessage && (
                <div className="error-box" role="alert" data-testid="clarify-submit-error">
                  <AlertCircle size={16} aria-hidden="true" />
                  <span>{errorMessage}</span>
                </div>
              )}

              <button
                type="submit"
                className="btn btn-primary client-submit-btn"
                disabled={isSubmitting}
                data-testid="clarify-submit-btn"
              >
                {isSubmitting ? (
                  <>
                    <Loader2 size={16} className="spin" aria-hidden="true" />
                    Sending...
                  </>
                ) : (
                  <>
                    <Send size={15} aria-hidden="true" />
                    Submit Answers
                  </>
                )}
              </button>
            </form>
          </section>
        )}
      </main>
    </div>
  );
}
