import React from 'react';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import App from '../App';

const SAMPLE_TEXT =
  'I need a modern website for my bakery. Add a simple login system. Launch next week. Actually, launch date is June 15.';

const MOCK_ANALYSIS_RESPONSE = {
  original_text: SAMPLE_TEXT,
  confirmed: [
    {
      id: 'C1',
      requirement: 'Build a website for my bakery',
      evidence_phrase: 'website for my bakery',
      start: 16,
      end: 37,
      approved: false,
    },
  ],
  unclear: [
    {
      id: 'U1',
      requirement: 'Conflicting launch timeline: Launch next week',
      evidence_phrase: 'Launch next week',
      ambiguity_tag: 'Contradiction',
      explanation: 'Conflicts with June 15 launch date.',
      start: 66,
      end: 82,
    },
    {
      id: 'U2',
      requirement: 'User authentication capability',
      evidence_phrase: 'simple login system',
      ambiguity_tag: 'Hidden Scope Multiplier',
      explanation: 'Login implies sign-up, password recovery, and roles.',
      start: 45,
      end: 64,
    },
    {
      id: 'U3',
      requirement: 'Modern design aesthetic',
      evidence_phrase: 'modern',
      ambiguity_tag: 'Subjective Adjective',
      explanation: 'Visual style needs references.',
      start: 9,
      end: 15,
    },
  ],
  missing: [
    {
      id: 'M1',
      decision: 'Required website pages',
      why_it_matters: 'Determines design and development scope.',
    },
  ],
  questions: [
    {
      id: 'Q1',
      question: 'Should we target next week or June 15 for launch?',
      related_item_id: 'U1',
      priority: 1,
      reason: 'Conflicting launch dates.',
      category: 'Contradiction',
    },
    {
      id: 'Q2',
      question: 'What login capabilities are needed?',
      related_item_id: 'U2',
      priority: 2,
      reason: 'Hidden scope multiplier.',
      category: 'Hidden Scope Multiplier',
    },
    {
      id: 'Q3',
      question: 'Which pages should be included at launch?',
      related_item_id: 'M1',
      priority: 4,
      reason: 'Missing decision.',
      category: 'Missing Decision',
    },
  ],
  dropped_count: 1,
  analysis_mode: 'fallback',
  fallback_reason: 'GEMINI_API_KEY is not configured; deterministic rule-based analysis was used.',
};

describe('BriefReady Frontend Workflow (Tabbed Analysis Workspace)', () => {
  let createObjectURLMock;
  let revokeObjectURLMock;

  beforeEach(() => {
    window.sessionStorage.clear();
    document.documentElement.removeAttribute('data-theme');

    createObjectURLMock = vi.fn().mockReturnValue('blob:briefready-test-pdf');
    revokeObjectURLMock = vi.fn();
    window.URL.createObjectURL = createObjectURLMock;
    window.URL.revokeObjectURL = revokeObjectURLMock;

    global.fetch = vi.fn(async (url, opts = {}) => {
      const u = String(url);
      const method = (opts.method || 'GET').toUpperCase();
      if (u.includes('/api/auth/me')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            id: 'user-test-1',
            email: 'tester@example.com',
            created_at: '2026-12-20T00:00:00Z',
          }),
        };
      }
      if (u.includes('/api/history')) {
        if (method === 'POST') {
          return {
            ok: true,
            status: 201,
            json: async () => ({
              id: 'hist-mock-1',
              title: 'Mock',
              created_at: '2026-12-20T00:00:00Z',
              updated_at: '2026-12-20T00:00:00Z',
              status: 'in_review',
            }),
          };
        }
        return { ok: true, status: 200, json: async () => [] };
      }
      if (u.includes('/api/analyze')) {
        return {
          ok: true,
          status: 200,
          json: async () => MOCK_ANALYSIS_RESPONSE,
        };
      }
      if (u.includes('/api/export-pdf')) {
        return {
          ok: true,
          status: 200,
          headers: new Headers({
            'Content-Disposition': 'attachment; filename="BriefReady-Bakery.pdf"',
          }),
          blob: async () => new Blob(['%PDF-1.4 mock'], { type: 'application/pdf' }),
        };
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('validates empty input, defaults to Confirmed tab with counts, and switches cleanly between all three tabs', async () => {
    const user = userEvent.setup();
    render(<App />);

    // Empty submission shows validation error
    const analyzeBtn = await screen.findByTestId('analyze-btn');
    await user.click(analyzeBtn);
    expect(screen.getByTestId('validation-error')).toBeInTheDocument();

    // Paste text & analyze
    const textarea = await screen.findByTestId('request-textarea');
    await user.type(textarea, SAMPLE_TEXT);
    await user.click(screen.getByTestId('analyze-btn'));

    // Defaults to Confirmed tab with exact counts on all 3 tabs
    await waitFor(() => {
      expect(screen.getByTestId('analysis-tabbed-panel')).toBeInTheDocument();
    });
    expect(screen.getByTestId('tab-confirmed')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('tab-count-confirmed')).toHaveTextContent('(1)');
    expect(screen.getByTestId('tab-count-unclear')).toHaveTextContent('(3)');
    expect(screen.getByTestId('tab-count-missing')).toHaveTextContent('(1)');

    // Only Confirmed cards are rendered initially
    expect(screen.getByTestId('card-C1')).toBeInTheDocument();
    expect(screen.queryByTestId('card-U1')).not.toBeInTheDocument();
    expect(screen.queryByTestId('card-M1')).not.toBeInTheDocument();

    // Switch to Unclear tab
    await user.click(screen.getByTestId('tab-unclear'));
    expect(screen.getByTestId('tab-unclear')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('card-U1')).toBeInTheDocument();
    expect(screen.queryByTestId('card-C1')).not.toBeInTheDocument();

    // Switch to Missing tab
    await user.click(screen.getByTestId('tab-missing'));
    expect(screen.getByTestId('tab-missing')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('card-M1')).toBeInTheDocument();
    expect(screen.queryByTestId('card-U1')).not.toBeInTheDocument();

    // Fallback banner, dropped count, and exact unchanged original text
    expect(screen.getByTestId('fallback-banner')).toBeInTheDocument();
    expect(screen.getByTestId('summary-dropped')).toHaveTextContent('1');
    expect(screen.getByTestId('original-request-text').textContent).toBe(SAMPLE_TEXT);
  });

  it('auto-switches category tabs on source highlight click and traces cards back to source highlights', async () => {
    const user = userEvent.setup();
    render(<App />);

    const textarea = await screen.findByTestId('request-textarea');
    await user.type(textarea, SAMPLE_TEXT);
    await user.click(screen.getByTestId('analyze-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('tab-confirmed')).toHaveAttribute('aria-selected', 'true');
    });

    // Clicking red Contradiction highlight U1 on the left auto-switches to Unclear tab & selects U1
    const highlightU1 = document.querySelector('[data-highlight-id="U1"]');
    expect(highlightU1).toHaveAttribute('data-highlight-kind', 'contradiction');
    await user.click(highlightU1);
    expect(screen.getByTestId('tab-unclear')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('card-U1')).toHaveClass('is-selected');

    // Clicking card U2 focuses highlight U2 on the left
    await user.click(screen.getByTestId('card-U2'));
    const highlightU2 = document.querySelector('[data-highlight-id="U2"]');
    expect(highlightU2).toHaveClass('is-selected');

    // Clicking green Confirmed highlight C1 auto-switches back to Confirmed tab & selects C1
    const highlightC1 = document.querySelector('[data-highlight-id="C1"]');
    await user.click(highlightC1);
    expect(screen.getByTestId('tab-confirmed')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('card-C1')).toHaveClass('is-selected');
  });

  it('preserves client answers & approval state across tab switches and updates tab counts dynamically', async () => {
    const user = userEvent.setup();
    render(<App />);

    const textarea = await screen.findByTestId('request-textarea');
    await user.type(textarea, SAMPLE_TEXT);
    await user.click(screen.getByTestId('analyze-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('card-C1')).toBeInTheDocument();
    });

    // Before approval, Confirmed C1 is NOT in final brief
    const briefApproved = screen.getByTestId('brief-approved-section');
    expect(briefApproved).toHaveTextContent('No requirements approved yet');

    // Approve C1 explicitly
    await user.click(screen.getByTestId('approve-btn-C1'));
    expect(screen.getByTestId('status-C1')).toHaveTextContent('Approved');
    expect(briefApproved).toHaveTextContent('Approved Confirmed Requirements (1)');

    // Switch to Unclear, paste answer on U1 (must NOT auto-approve)
    await user.click(screen.getByTestId('tab-unclear'));
    await user.type(
      screen.getByTestId('clarification-input-U1'),
      'Confirmed launch date is June 15.'
    );
    expect(screen.getByTestId('clarification-preview-U1')).toHaveTextContent('not yet approved');

    // Switch away to Missing and back to Unclear -> pasted draft must be preserved!
    await user.click(screen.getByTestId('tab-missing'));
    await user.click(screen.getByTestId('tab-unclear'));
    expect(screen.getByTestId('clarification-input-U1')).toHaveValue(
      'Confirmed launch date is June 15.'
    );

    // Explicitly approve U1 -> tab counts update: Confirmed (2), Unclear (2)
    await user.click(screen.getByTestId('promote-btn-U1'));
    expect(screen.queryByTestId('card-U1')).not.toBeInTheDocument();
    expect(screen.getByTestId('tab-count-confirmed')).toHaveTextContent('(2)');
    expect(screen.getByTestId('tab-count-unclear')).toHaveTextContent('(2)');
    expect(briefApproved).toHaveTextContent('Approved Confirmed Requirements (2)');

    // Switch to Missing, paste answer on M1 & explicitly approve -> Missing shows clean empty state
    await user.click(screen.getByTestId('tab-missing'));
    await user.type(screen.getByTestId('clarification-input-M1'), 'Home, Menu, Contact');
    expect(screen.getByTestId('card-M1')).toBeInTheDocument();
    await user.click(screen.getByTestId('promote-btn-M1'));
    expect(screen.getByTestId('tab-count-missing')).toHaveTextContent('(0)');
    expect(screen.getByTestId('tab-count-confirmed')).toHaveTextContent('(3)');
    expect(screen.getByTestId('empty-missing')).toBeInTheDocument();
    expect(briefApproved).toHaveTextContent('not present in original request');

    // Switch back to Confirmed -> C1 is still Approved alongside promoted C2 & C3
    await user.click(screen.getByTestId('tab-confirmed'));
    expect(screen.getByTestId('status-C1')).toHaveTextContent('Approved');
    expect(screen.getByTestId('card-C2')).toBeInTheDocument();
    expect(screen.getByTestId('card-C3')).toBeInTheDocument();
  });

  it('copies questions, edits brief, copies brief, exports PDF, and toggles theme', async () => {
    const user = userEvent.setup();
    const writeTextSpy = vi
      .spyOn(navigator.clipboard, 'writeText')
      .mockResolvedValue(undefined);
    render(<App />);

    // Theme toggle works
    expect(document.documentElement.getAttribute('data-theme')).toBe('light');
    await user.click(screen.getByTestId('theme-toggle-btn'));
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');

    // Run analysis
    const textarea = await screen.findByTestId('request-textarea');
    await user.type(textarea, SAMPLE_TEXT);
    await user.click(screen.getByTestId('analyze-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('questions-panel')).toBeInTheDocument();
    });

    // Contradiction question first & Copy Questions works
    const questionsPanel = screen.getByTestId('questions-panel');
    const firstQuestion = within(questionsPanel).getAllByTestId(/^question-/)[0];
    expect(firstQuestion).toHaveAttribute('data-question-category', 'Contradiction');

    await user.click(screen.getByTestId('copy-questions-btn'));
    expect(writeTextSpy).toHaveBeenCalledTimes(1);
    expect(writeTextSpy.mock.calls[0][0]).toContain('[Contradiction]');

    // Edit brief title, approve item, add deliverable, copy brief
    const titleInput = screen.getByTestId('brief-title-input');
    await user.clear(titleInput);
    await user.type(titleInput, 'Bakery Phase 1 Brief');

    await user.click(screen.getByTestId('approve-btn-C1'));
    await user.type(screen.getByTestId('new-deliverable-input'), 'Bakery Product Showcase');
    await user.click(screen.getByTestId('add-deliverable-btn'));

    const briefTextarea = screen.getByTestId('editable-brief-textarea');
    expect(briefTextarea.value).toContain('Bakery Phase 1 Brief');
    expect(briefTextarea.value).toContain('Bakery Product Showcase');
    expect(briefTextarea.value).toContain('To be confirmed');

    await user.click(screen.getByTestId('copy-brief-btn'));
    expect(writeTextSpy).toHaveBeenCalledTimes(2);
    expect(writeTextSpy.mock.calls[1][0]).toContain('Bakery Phase 1 Brief');

    // Export PDF calls /api/export-pdf and triggers blob download
    await user.click(screen.getByTestId('export-pdf-btn'));
    await waitFor(() => {
      expect(createObjectURLMock).toHaveBeenCalledTimes(1);
    });
    expect(global.fetch).toHaveBeenCalledWith(
      expect.stringContaining('/api/export-pdf'),
      expect.objectContaining({ method: 'POST' })
    );

    // New Analysis / Reset returns cleanly to input stage
    await user.click(screen.getByTestId('new-analysis-btn'));
    expect(screen.getByTestId('request-textarea')).toBeInTheDocument();
  });

  it('shows error state and working retry button when analysis fails', async () => {
    let analyzeAttempts = 0;
    global.fetch = vi.fn(async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/me')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ id: 'u1', email: 'tester@example.com', created_at: '2026-12-20T00:00:00Z' }),
        };
      }
      if (u.includes('/api/history')) {
        return { ok: true, status: 200, json: async () => [] };
      }
      if (u.includes('/api/analyze')) {
        analyzeAttempts += 1;
        if (analyzeAttempts === 1) {
          throw new Error('Network down');
        }
        return { ok: true, status: 200, json: async () => MOCK_ANALYSIS_RESPONSE };
      }
      throw new Error(`Unexpected fetch: ${u}`);
    });

    const user = userEvent.setup();
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId('request-textarea')).toBeInTheDocument();
    });
    const textarea = await screen.findByTestId('request-textarea');
    await user.type(textarea, SAMPLE_TEXT);
    await user.click(screen.getByTestId('analyze-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('api-error')).toBeInTheDocument();
    });

    await user.click(screen.getByTestId('retry-analyze-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('analysis-tabbed-panel')).toBeInTheDocument();
    });
  });
});
