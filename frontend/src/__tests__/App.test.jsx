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
    // (Unclear tab & summary bar count non-contradiction items only: U2 + U3 = 2; U1 is shown as 1 conflict)
    await waitFor(() => {
      expect(screen.getByTestId('analysis-tabbed-panel')).toBeInTheDocument();
    });
    expect(screen.getByTestId('tab-confirmed')).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByTestId('tab-count-confirmed')).toHaveTextContent('(1)');
    expect(screen.getByTestId('tab-count-unclear')).toHaveTextContent('(2)');
    expect(screen.getByTestId('summary-unclear')).toHaveTextContent('Unclear: 2');
    expect(screen.getByTestId('summary-contradictions')).toHaveTextContent(
      'Conflicts: 1 (1 statement)'
    );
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

    // Explicitly approve U1 (the Contradiction) -> Confirmed (2), non-contradiction Unclear stays (2), Conflicts disappears
    await user.click(screen.getByTestId('promote-btn-U1'));
    expect(screen.queryByTestId('card-U1')).not.toBeInTheDocument();
    expect(screen.getByTestId('tab-count-confirmed')).toHaveTextContent('(2)');
    expect(screen.getByTestId('tab-count-unclear')).toHaveTextContent('(2)');
    expect(screen.getByTestId('summary-unclear')).toHaveTextContent('Unclear: 2');
    expect(screen.queryByTestId('summary-contradictions')).not.toBeInTheDocument();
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

  it('displays Conflicts: N (M statements) in the summary bar for paired contradictions', async () => {
    const user = userEvent.setup();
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
          return { ok: true, status: 201, json: async () => ({ id: 'hist-c1' }) };
        }
        return { ok: true, status: 200, json: async () => [] };
      }
      if (u.includes('/api/analyze')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            original_text: 'Launch by May 10. Actually, launch on May 25.',
            confirmed: [],
            unclear: [
              {
                id: 'U1',
                requirement: 'Launch by May 10',
                evidence_phrase: 'Launch by May 10',
                ambiguity_tag: 'Contradiction',
                explanation: 'Conflicts with May 25.',
                start: 0,
                end: 16,
              },
              {
                id: 'U2',
                requirement: 'Launch on May 25',
                evidence_phrase: 'launch on May 25',
                ambiguity_tag: 'Contradiction',
                explanation: 'Conflicts with May 10.',
                start: 28,
                end: 44,
              },
            ],
            missing: [],
            questions: [
              {
                id: 'Q1',
                question: 'Should we launch on May 10 or May 25?',
                related_item_id: 'U1',
                related_item_ids: ['U1', 'U2'],
                priority: 1,
                reason: 'Conflicting launch dates.',
                category: 'Contradiction',
              },
            ],
            dropped_count: 0,
            analysis_mode: 'gemini',
          }),
        };
      }
      throw new Error(`Unexpected fetch URL: ${u}`);
    });

    render(<App />);
    const textarea = await screen.findByTestId('request-textarea');
    await user.type(textarea, 'Launch by May 10. Actually, launch on May 25.');
    await user.click(screen.getByTestId('analyze-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('summary-unclear')).toHaveTextContent('Unclear: 0');
      expect(screen.getByTestId('tab-count-unclear')).toHaveTextContent('(0)');
      expect(screen.getByTestId('summary-contradictions')).toHaveTextContent(
        'Conflicts: 1 (2 statements)'
      );
      expect(screen.getByTestId('tab-unclear')).toHaveTextContent(
        '+ 1 conflict (2 statements)'
      );
    });
  });

  it('shows top 8 questions with Show all N questions toggle while summary bar and copy include all questions', async () => {
    const user = userEvent.setup();
    const writeTextSpy = vi
      .spyOn(navigator.clipboard, 'writeText')
      .mockResolvedValue(undefined);

    const elevenQuestions = Array.from({ length: 11 }, (_, i) => ({
      id: `Q${i + 1}`,
      question: `Clarification question number ${i + 1}?`,
      related_item_id: null,
      related_item_ids: [],
      priority: i + 1,
      reason: `Impact reason ${i + 1}.`,
      category: i < 2 ? 'Contradiction' : 'Missing Decision',
    }));

    global.fetch = vi.fn(async (url, opts = {}) => {
      const u = String(url);
      const method = (opts.method || 'GET').toUpperCase();
      if (u.includes('/api/auth/me')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ id: 'u-q11', email: 'tester@example.com', created_at: '2026-12-20T00:00:00Z' }),
        };
      }
      if (u.includes('/api/history')) {
        if (method === 'POST') {
          return { ok: true, status: 201, json: async () => ({ id: 'hist-q11' }) };
        }
        return { ok: true, status: 200, json: async () => [] };
      }
      if (u.includes('/api/analyze')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            original_text: 'Need a website with 11 open questions.',
            confirmed: [],
            unclear: [],
            missing: [],
            questions: elevenQuestions,
            dropped_count: 0,
            analysis_mode: 'gemini',
          }),
        };
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });

    render(<App />);
    const textarea = await screen.findByTestId('request-textarea');
    await user.type(textarea, 'Need a website with 11 open questions.');
    await user.click(screen.getByTestId('analyze-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('questions-panel')).toBeInTheDocument();
    });

    // Summary bar shows full count (11)
    expect(screen.getByText('Questions (11)')).toBeInTheDocument();

    // Initially only top 8 questions rendered + Show all 11 questions button
    const panel = screen.getByTestId('questions-panel');
    expect(within(panel).getAllByTestId(/^question-/)).toHaveLength(8);
    const toggleBtn = screen.getByTestId('toggle-all-questions-btn');
    expect(toggleBtn).toHaveTextContent('Show all 11 questions');

    // Copy Questions while collapsed still copies ALL 11 questions
    await user.click(screen.getByTestId('copy-questions-btn'));
    expect(writeTextSpy).toHaveBeenCalledTimes(1);
    expect(writeTextSpy.mock.calls[0][0]).toContain('Clarification question number 11?');

    // Clicking Show all 11 questions reveals all 11 rows
    await user.click(toggleBtn);
    expect(within(panel).getAllByTestId(/^question-/)).toHaveLength(11);
    expect(toggleBtn).toHaveTextContent('Show top 8 questions');
  });
});
