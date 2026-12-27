import React from 'react';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import App from '../App';

describe('Client Clarification Link (/c/:token) & Freelancer Pending Approval Queue', () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    window.localStorage.clear();
    window.history.replaceState(null, '', '/');
    document.documentElement.removeAttribute('data-theme');
  });

  afterEach(() => {
    window.history.replaceState(null, '', '/');
    vi.restoreAllMocks();
  });

  it('renders /c/:token without login, injects noindex meta, escapes HTML as plain text, submits and supports resubmission', async () => {
    window.history.replaceState(null, '', '/c/test-public-token-12345');

    let submitCount = 0;
    const authMeCalled = vi.fn();

    global.fetch = vi.fn(async (url, opts = {}) => {
      const u = String(url);
      const method = (opts.method || 'GET').toUpperCase();
      if (u.includes('/api/auth/me')) {
        authMeCalled();
        return { ok: false, status: 401, json: async () => ({ detail: 'Not authenticated' }) };
      }
      if (u.includes('/api/public/clarify/test-public-token-12345/answers') && method === 'POST') {
        submitCount += 1;
        return {
          ok: true,
          status: 201,
          json: async () => ({
            submitted_count: 2,
            submitted_at: '2026-12-26T12:00:00Z',
            message: 'Thank you, your answers were sent',
          }),
        };
      }
      if (u.includes('/api/public/clarify/test-public-token-12345') && method === 'GET') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            project_title: '<img src=x onerror=alert(1)> Dance Academy',
            intro_message: 'Please answer these two questions by Friday.',
            questions: [
              { id: 'Q1', text: 'Which email address should contact-form messages go to?' },
              { id: 'Q2', text: 'Do you already have a hosting provider, or should we recommend one?' },
            ],
            already_submitted: false,
          }),
        };
      }
      throw new Error(`Unexpected fetch URL: ${u}`);
    });

    const user = userEvent.setup();
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId('clarify-project-title')).toBeInTheDocument();
    });

    // Public route must never call /api/auth/me
    expect(authMeCalled).not.toHaveBeenCalled();

    // <meta name="robots" content="noindex"> and <meta name="referrer" content="no-referrer"> injected
    const robotsMeta = document.querySelector('meta[name="robots"]');
    expect(robotsMeta).not.toBeNull();
    expect(robotsMeta.getAttribute('content')).toBe('noindex');
    const referrerMeta = document.querySelector('meta[name="referrer"]');
    expect(referrerMeta).not.toBeNull();
    expect(referrerMeta.getAttribute('content')).toBe('no-referrer');

    // Custom intro message rendered as plain text
    expect(screen.getByTestId('clarify-intro-text')).toHaveTextContent(
      'Please answer these two questions by Friday.'
    );

    // Plain-text rendering (no HTML injection)
    expect(screen.getByTestId('clarify-project-title').textContent).toBe(
      '<img src=x onerror=alert(1)> Dance Academy'
    );
    expect(document.querySelector('img[src="x"]')).toBeNull();

    // Privacy notice displayed
    expect(screen.getByTestId('clarify-privacy-notice')).toHaveTextContent(
      'Your answers are shared with the person who sent you this link.'
    );

    // Fill both questions & optional name and submit
    await user.type(screen.getByTestId('client-answer-input-Q1'), 'hello@dance.in');
    await user.type(screen.getByTestId('client-answer-input-Q2'), 'We use Vercel.');
    await user.type(screen.getByTestId('client-name-input'), 'Priya');
    await user.click(screen.getByTestId('clarify-submit-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('clarify-success')).toHaveTextContent(
        'Thank you, your answers were sent'
      );
    });
    expect(submitCount).toBe(1);

    // Resubmission flow shows already-submitted banner clarifying nothing is replaced
    await user.click(screen.getByTestId('clarify-submit-more-btn'));
    expect(screen.getByTestId('clarify-already-submitted')).toHaveTextContent(
      'new answers are added as new pending entries'
    );
  });

  it('shows friendly unavailable state for expired, revoked, or invalid public tokens', async () => {
    window.history.replaceState(null, '', '/c/expired-or-invalid-token');

    global.fetch = vi.fn(async () => ({
      ok: false,
      status: 410,
      json: async () => ({
        detail:
          'This clarification link is no longer available. It may have expired, been revoked, or the URL may be incorrect.',
      }),
    }));

    render(<App />);
    await waitFor(() => {
      expect(screen.getByTestId('clarify-unavailable')).toBeInTheDocument();
    });
    expect(screen.getByTestId('clarify-unavailable')).toHaveTextContent(
      'This clarification link is no longer available'
    );
  });

  it('supports Send Clarification Link, Revoke, Pending replies summary chip, and Approve/Reject in freelancer workspace', async () => {
    const sampleText =
      'Please build a portfolio website. Contact form should email me at the address I give you.';

    let linkActive = false;
    let answers = [
      {
        id: 'ans-1',
        link_id: 'link-1',
        analysis_id: 'hist-1',
        item_id: 'U1',
        question_id: 'Q1',
        question_text: 'Which email address should contact-form messages go to?',
        answer_text: 'hello@priya.studio',
        respondent_name: 'Priya',
        submitted_at: '2026-12-26T10:30:00Z',
        status: 'pending',
        reviewed_at: null,
      },
      {
        id: 'ans-2',
        link_id: 'link-1',
        analysis_id: 'hist-1',
        item_id: 'M1',
        question_id: 'Q2',
        question_text: 'Do you already have a hosting provider, or should we recommend one?',
        answer_text: 'Not sure yet',
        respondent_name: 'Priya',
        submitted_at: '2026-12-26T10:31:00Z',
        status: 'pending',
        reviewed_at: null,
      },
    ];

    global.fetch = vi.fn(async (url, opts = {}) => {
      const u = String(url);
      const method = (opts.method || 'GET').toUpperCase();

      if (u.includes('/api/auth/me')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ id: 'u1', email: 'freelancer@test.com', created_at: '2026-12-26T00:00:00Z' }),
        };
      }
      if (u.includes('/api/analyze')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            original_text: sampleText,
            confirmed: [
              {
                id: 'C1',
                requirement: 'Build a portfolio website',
                evidence_phrase: 'portfolio website',
                start: 15,
                end: 32,
                approved: false,
              },
            ],
            unclear: [
              {
                id: 'U1',
                requirement: 'Destination email address pending',
                evidence_phrase: 'at the address I give you',
                ambiguity_tag: 'Pending Dependency',
                explanation: 'Recipient email address not provided yet.',
                start: 63,
                end: 88,
              },
            ],
            missing: [
              {
                id: 'M1',
                decision: 'Website hosting',
                why_it_matters: 'Determines deployment setup.',
              },
            ],
            questions: [
              {
                id: 'Q1',
                question: 'Which email address should contact-form messages go to?',
                related_item_id: 'U1',
                related_item_ids: ['U1'],
                priority: 1,
                reason: 'Contact form cannot deliver without destination email.',
                category: 'Pending Dependency',
              },
              {
                id: 'Q2',
                question: 'Do you already have a hosting provider, or should we recommend one?',
                related_item_id: 'M1',
                related_item_ids: ['M1'],
                priority: 2,
                reason: 'Hosting determines deployment setup.',
                category: 'Missing Decision',
              },
            ],
            dropped_count: 0,
            analysis_mode: 'gemini',
          }),
        };
      }
      if (u.includes('/api/history/hist-1/clarification-link') && method === 'POST') {
        linkActive = true;
        return {
          ok: true,
          status: 201,
          json: async () => ({
            id: 'link-1',
            analysis_id: 'hist-1',
            url: 'http://localhost:8000/c/secret-once-token-xyz',
            created_at: '2026-12-26T10:00:00Z',
            expires_at: '2026-12-29T10:00:00Z',
            status: 'active',
          }),
        };
      }
      if (u.includes('/api/history/hist-1/clarification-link') && method === 'DELETE') {
        linkActive = false;
        return { ok: true, status: 200, json: async () => ({ revoked: true, analysis_id: 'hist-1' }) };
      }
      if (u.includes('/api/history/hist-1/clarification-link') && method === 'GET') {
        const pendingCnt = answers.filter((a) => a.status === 'pending').length;
        return {
          ok: true,
          status: 200,
          json: async () => ({
            has_link: linkActive,
            id: linkActive ? 'link-1' : null,
            status: linkActive ? 'active' : 'none',
            created_at: linkActive ? '2026-12-26T10:00:00Z' : null,
            expires_at: linkActive ? '2026-12-29T10:00:00Z' : null,
            revoked_at: null,
            total_answers: answers.length,
            pending_answers: pendingCnt,
            approved_answers: answers.filter((a) => a.status === 'approved').length,
            rejected_answers: answers.filter((a) => a.status === 'rejected').length,
            question_statuses: linkActive
              ? [
                  {
                    id: 'Q1',
                    text: 'Which email address should contact-form messages go to?',
                    answered: true,
                    pending_count: answers.filter((a) => a.question_id === 'Q1' && a.status === 'pending').length,
                    approved_count: answers.filter((a) => a.question_id === 'Q1' && a.status === 'approved').length,
                    rejected_count: 0,
                  },
                  {
                    id: 'Q2',
                    text: 'Do you already have a hosting provider, or should we recommend one?',
                    answered: false,
                    pending_count: 0,
                    approved_count: 0,
                    rejected_count: 0,
                  },
                ]
              : [],
          }),
        };
      }
      if (u.includes('/api/history/hist-1/answers/ans-1/approve') && method === 'POST') {
        answers = answers.map((a) => (a.id === 'ans-1' ? { ...a, status: 'approved' } : a));
        return {
          ok: true,
          status: 200,
          json: async () => ({
            answer: answers[0],
            analysis: {
              id: 'hist-1',
              original_text: sampleText,
              approvals_json: {
                confirmed_items: [
                  {
                    id: 'C1',
                    requirement: 'Build a portfolio website',
                    evidence_phrase: 'portfolio website',
                    start: 15,
                    end: 32,
                    approved: false,
                    source_type: 'original',
                  },
                  {
                    id: 'C2',
                    requirement: 'Destination email address pending — Clarified: hello@priya.studio',
                    evidence_phrase: 'at the address I give you',
                    start: 63,
                    end: 88,
                    approved: true,
                    source_type: 'clarification_unclear',
                    client_answer: 'hello@priya.studio',
                  },
                ],
                unclear_items: [],
                missing_items: [
                  {
                    id: 'M1',
                    decision: 'Website hosting',
                    why_it_matters: 'Determines deployment setup.',
                  },
                ],
                questions: [
                  {
                    id: 'Q2',
                    question: 'Do you already have a hosting provider, or should we recommend one?',
                    related_item_id: 'M1',
                    related_item_ids: ['M1'],
                    priority: 2,
                    reason: 'Hosting determines deployment setup.',
                    category: 'Missing Decision',
                  },
                ],
              },
            },
          }),
        };
      }
      if (u.includes('/api/history/hist-1/answers/ans-2/reject') && method === 'POST') {
        answers = answers.map((a) => (a.id === 'ans-2' ? { ...a, status: 'rejected' } : a));
        return {
          ok: true,
          status: 200,
          json: async () => ({ answer: answers[1], analysis: { id: 'hist-1' } }),
        };
      }
      if (u.includes('/api/history/hist-1/answers') && method === 'GET') {
        return { ok: true, status: 200, json: async () => answers };
      }
      if (u.includes('/api/history') && method === 'POST') {
        return {
          ok: true,
          status: 201,
          json: async () => ({
            id: 'hist-1',
            title: 'Portfolio',
            created_at: '2026-12-26T10:00:00Z',
            updated_at: '2026-12-26T10:00:00Z',
            status: 'in_review',
          }),
        };
      }
      if (u.includes('/api/history')) {
        return { ok: true, status: 200, json: async () => [] };
      }
      throw new Error(`Unexpected fetch URL: ${u}`);
    });

    const user = userEvent.setup();
    render(<App />);

    const textarea = await screen.findByTestId('request-textarea');
    await user.type(textarea, sampleText);
    await user.click(screen.getByTestId('analyze-btn'));

    // Summary bar displays Pending replies: 2
    await waitFor(() => {
      expect(screen.getByTestId('summary-pending-replies')).toHaveTextContent('Pending replies: 2');
    });

    // Generate & copy Clarification Link with custom client title & intro
    await user.click(screen.getByTestId('send-clarification-link-btn'));
    await user.type(screen.getByTestId('clarification-title-input'), 'Portfolio Questions');
    await user.type(screen.getByTestId('clarification-intro-input'), 'Thanks for replying!');
    await user.click(screen.getByTestId('generate-clarification-link-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('generated-clarification-url-input')).toHaveValue(
        'http://localhost:8000/c/secret-once-token-xyz'
      );
    });
    expect(screen.getByTestId('clarification-link-status')).toHaveTextContent('Active');
    expect(screen.getByTestId('link-q-status-Q1')).toHaveTextContent('Answered');
    expect(screen.getByTestId('link-q-status-Q2')).toHaveTextContent('Awaiting reply');

    // Approve first reply -> promotes to Confirmed and appears in Editable Brief
    await user.click(screen.getByTestId('approve-reply-ans-1'));
    await waitFor(() => {
      expect(screen.getByTestId('summary-pending-replies')).toHaveTextContent('Pending replies: 1');
    });
    expect(screen.getByTestId('brief-approved-section')).toHaveTextContent('hello@priya.studio');

    // Reject second reply -> leaves M1 in Missing unchanged
    await user.click(screen.getByTestId('reject-reply-ans-2'));
    await waitFor(() => {
      expect(screen.getByTestId('summary-pending-replies')).toHaveTextContent('Pending replies: 0');
    });
    expect(screen.getByTestId('tab-count-missing')).toHaveTextContent('(1)');

    // Revoke active link
    await user.click(screen.getByTestId('revoke-clarification-link-btn'));
    await waitFor(() => {
      expect(screen.queryByTestId('generated-clarification-url-input')).not.toBeInTheDocument();
    });
  });

  it('renders cleanly at 375px mobile width without overflowing layout containers', async () => {
    window.history.replaceState(null, '', '/c/mobile-375-token');
    Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: 375 });
    window.dispatchEvent(new Event('resize'));

    global.fetch = vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        project_title: 'Mobile 375px Dance Academy Website',
        questions: [
          { id: 'Q1', text: 'Which email address should contact-form messages go to?' },
        ],
        already_submitted: false,
      }),
    }));

    render(<App />);
    await waitFor(() => {
      expect(screen.getByTestId('client-clarify-page')).toBeInTheDocument();
    });

    const shell = screen.getByTestId('client-clarify-page');
    expect(shell).toHaveClass('client-clarify-shell');
    expect(screen.getByTestId('client-answer-input-Q1')).toHaveClass('client-question-textarea');
    expect(screen.getByTestId('clarify-submit-btn')).toHaveClass('client-submit-btn');
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(window.innerWidth);
  });
});
