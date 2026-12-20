import React from 'react';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import App from '../App';

const PORTFOLIO_TEXT =
  "Please build a 4-page portfolio website (Home, About, Projects, Contact) in React. I'll send the content and photos by 5 January, and the site must go live by 20 January. Contact form should email me at the address I give you.";

const PORTFOLIO_ANALYSIS = {
  original_text: PORTFOLIO_TEXT,
  confirmed: [
    {
      id: 'C1',
      requirement: '4-page portfolio website in React',
      evidence_phrase: '4-page portfolio website (Home, About, Projects, Contact)',
      start: 15,
      end: 72,
      approved: false,
    },
    {
      id: 'C2',
      requirement: 'Contact form that emails the client',
      evidence_phrase: 'Contact form should email me',
      start: 171,
      end: 199,
      approved: false,
    },
  ],
  unclear: [
    {
      id: 'U1',
      requirement: 'Contact form email address pending',
      evidence_phrase: 'at the address I give you',
      ambiguity_tag: 'Pending Dependency',
      explanation: 'Recipient email is not provided yet.',
      start: 200,
      end: 225,
    },
  ],
  missing: [
    {
      id: 'M1',
      decision: 'Website hosting',
      why_it_matters: 'Determines deployment pipeline.',
    },
  ],
  questions: [
    {
      id: 'Q1',
      question: 'Which email address should the contact form send to?',
      related_item_id: 'U1',
      priority: 1,
      reason: 'Without destination email, contact form cannot be tested.',
      category: 'Pending Dependency',
    },
    {
      id: 'Q2',
      question: 'Where should the site be hosted?',
      related_item_id: 'M1',
      priority: 2,
      reason: 'Hosting affects deployment configuration.',
      category: 'Missing Decision',
    },
  ],
  dropped_count: 0,
  analysis_mode: 'gemini',
  fallback_reason: null,
};

function createMultiUserAuthHistoryMock() {
  let activeUser = null;
  let records = [];
  let seq = 1;

  const summaryOf = (r, q = '') => {
    const confirmed = r.approvals_json?.confirmed_items ?? r.result_json?.confirmed ?? [];
    const unclear = r.approvals_json?.unclear_items ?? r.result_json?.unclear ?? [];
    const missing = r.approvals_json?.missing_items ?? r.result_json?.missing ?? [];
    const approvedCount = confirmed.filter((c) => c.approved).length;
    return {
      id: r.id,
      title: r.title,
      created_at: r.created_at,
      updated_at: r.updated_at,
      status: r.status,
      confirmed_count: r.result_json ? confirmed.length : 0,
      unclear_count: r.result_json ? unclear.length : 0,
      missing_count: r.result_json ? missing.length : 0,
      approved_count: r.result_json ? approvedCount : 0,
      has_results: Boolean(r.result_json),
      matched_snippet: q ? `Matched ${q}` : null,
    };
  };

  const fetchMock = vi.fn(async (url, opts = {}) => {
    const u = String(url);
    const method = (opts.method || 'GET').toUpperCase();
    // Verify every single request sends credentials: 'include'
    expect(opts.credentials).toBe('include');

    if (u.includes('/api/auth/me')) {
      if (!activeUser) {
        return { ok: false, status: 401, json: async () => ({ detail: 'Not authenticated.' }) };
      }
      return { ok: true, status: 200, json: async () => activeUser };
    }

    if (u.includes('/api/auth/request-code')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ message: 'If this email is valid, a 6-digit login code has been sent.' }),
      };
    }

    if (u.includes('/api/auth/verify')) {
      const body = JSON.parse(opts.body);
      if (body.code !== '123456') {
        return { ok: false, status: 401, json: async () => ({ detail: 'Invalid login code.' }) };
      }
      activeUser = {
        id: `user-${body.email}`,
        email: body.email,
        created_at: new Date().toISOString(),
      };
      return { ok: true, status: 200, json: async () => activeUser };
    }

    if (u.includes('/api/auth/logout')) {
      activeUser = null;
      return { ok: true, status: 200, json: async () => ({ logged_out: true }) };
    }

    if (u.includes('/api/analyze') && method === 'POST') {
      return { ok: true, status: 200, json: async () => PORTFOLIO_ANALYSIS };
    }

    if (u.includes('/api/history')) {
      if (!activeUser) {
        return { ok: false, status: 401, json: async () => ({ detail: 'Not authenticated.' }) };
      }

      if (u.match(/\/api\/history\/([^/]+)\/duplicate$/) && method === 'POST') {
        const id = u.match(/\/api\/history\/([^/]+)\/duplicate$/)[1];
        const orig = records.find((r) => r.id === id && r.user_id === activeUser.id);
        if (!orig) return { ok: false, status: 404, json: async () => ({ detail: 'Not found' }) };
        const copy = {
          id: `hist-${seq++}`,
          user_id: activeUser.id,
          title: `Copy of ${orig.title}`,
          original_text: orig.original_text,
          result_json: null,
          approvals_json: {},
          status: 'in_review',
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        };
        records = [copy, ...records];
        return { ok: true, status: 201, json: async () => copy };
      }

      if (u.match(/\/api\/history\/([^/]+)\/pdf$/) && method === 'GET') {
        const id = u.match(/\/api\/history\/([^/]+)\/pdf$/)[1];
        const orig = records.find((r) => r.id === id && r.user_id === activeUser.id);
        if (!orig) return { ok: false, status: 404, json: async () => ({ detail: 'Not found' }) };
        return {
          ok: true,
          status: 200,
          headers: new Headers({ 'Content-Disposition': 'attachment; filename="BriefReady-History.pdf"' }),
          blob: async () => new Blob(['%PDF-1.4 history'], { type: 'application/pdf' }),
        };
      }

      if (u.match(/\/api\/history\/([^/?]+)$/)) {
        const id = u.match(/\/api\/history\/([^/?]+)$/)[1];
        const idx = records.findIndex((r) => r.id === id && r.user_id === activeUser.id);
        if (idx === -1) return { ok: false, status: 404, json: async () => ({ detail: 'Not found' }) };
        if (method === 'GET') {
          return { ok: true, status: 200, json: async () => records[idx] };
        }
        if (method === 'PUT') {
          const body = JSON.parse(opts.body);
          records[idx] = {
            ...records[idx],
            approvals_json: body.approvals_json ?? records[idx].approvals_json,
            result_json: body.result_json !== undefined ? body.result_json : records[idx].result_json,
            status: body.status ?? records[idx].status,
            updated_at: new Date().toISOString(),
          };
          return { ok: true, status: 200, json: async () => records[idx] };
        }
        if (method === 'DELETE') {
          records = records.filter((r) => !(r.id === id && r.user_id === activeUser.id));
          return { ok: true, status: 200, json: async () => ({ deleted: true, id }) };
        }
      }

      if (method === 'POST') {
        const body = JSON.parse(opts.body);
        const created = {
          id: `hist-${seq++}`,
          user_id: activeUser.id,
          title: body.original_text.slice(0, 60),
          original_text: body.original_text,
          result_json: body.result_json,
          approvals_json: body.approvals_json || {},
          status: body.status || 'in_review',
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        };
        records = [created, ...records];
        return { ok: true, status: 201, json: async () => created };
      }

      if (method === 'GET') {
        const qMatch = u.match(/\?q=([^&]+)/);
        const q = qMatch ? decodeURIComponent(qMatch[1]).toLowerCase() : '';
        const userRecs = records.filter((r) => r.user_id === activeUser.id);
        const filtered = userRecs.filter((r) => {
          if (!q) return true;
          return JSON.stringify(r).toLowerCase().includes(q);
        });
        return { ok: true, status: 200, json: async () => filtered.map((r) => summaryOf(r, q)) };
      }

      if (method === 'DELETE') {
        records = records.filter((r) => r.user_id !== activeUser.id);
        return { ok: true, status: 200, json: async () => ({ deleted_count: 1 }) };
      }
    }

    throw new Error(`Unhandled fetch: ${method} ${u}`);
  });

  return {
    fetchMock,
    getRecords: () => records,
    setRecords: (r) => {
      records = r;
    },
    setActiveUser: (u) => {
      activeUser = u;
    },
  };
}

describe('Login Screen, Left Sidebar & Per-User History Workflow', () => {
  let createObjectURLMock;

  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    createObjectURLMock = vi.fn().mockReturnValue('blob:briefready-history-pdf');
    window.URL.createObjectURL = createObjectURLMock;
    window.URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('shows login screen on 401, verifies OTP with 30s resend cooldown, persists approvals across logout/login, isolates users, and supports search/duplicate/PDF/delete/clear/Save History toggle', async () => {
    const store = createMultiUserAuthHistoryMock();
    global.fetch = store.fetchMock;
    const user = userEvent.setup();

    render(<App />);

    // Unauthenticated -> Login screen shown
    await waitFor(() => {
      expect(screen.getByTestId('login-screen')).toBeInTheDocument();
    });

    // Sign in as a@test.com
    await user.type(screen.getByTestId('login-email-input'), 'a@test.com');
    await user.click(screen.getByTestId('send-code-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('login-code-input')).toBeInTheDocument();
    });
    // Resend button disabled for 30s countdown
    expect(screen.getByTestId('resend-code-btn')).toBeDisabled();

    // Wrong code shows clear error
    await user.type(screen.getByTestId('login-code-input'), '999999');
    await user.click(screen.getByTestId('verify-code-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('login-error')).toHaveTextContent('Invalid login code');
    });

    // Valid code logs in -> Left Sidebar visible with user email and account notice
    await user.clear(screen.getByTestId('login-code-input'));
    await user.type(screen.getByTestId('login-code-input'), '123456');
    await user.click(screen.getByTestId('verify-code-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('history-sidebar')).toBeInTheDocument();
    });
    expect(screen.getByTestId('sidebar-user-email')).toHaveTextContent('a@test.com');
    expect(screen.getByTestId('history-notice')).toHaveTextContent(
      'Analyses are saved to your account. You can delete any item at any time.'
    );

    // 1. Analyze portfolio request & approve C1
    await user.type(screen.getByTestId('request-textarea'), PORTFOLIO_TEXT);
    await user.click(screen.getByTestId('analyze-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('card-C1')).toBeInTheDocument();
      expect(screen.getByTestId('history-group-today')).toBeInTheDocument();
    });

    await user.click(screen.getByTestId('approve-btn-C1'));
    await waitFor(() => {
      expect(store.getRecords()[0].approvals_json.confirmed_items[0].approved).toBe(true);
    });

    // Log out -> returns to login screen -> log in as b@test.com -> sees ZERO of a's items
    await user.click(screen.getByTestId('logout-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('login-screen')).toBeInTheDocument();
    });

    await user.type(screen.getByTestId('login-email-input'), 'b@test.com');
    await user.click(screen.getByTestId('send-code-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('login-code-input')).toBeInTheDocument();
    });
    await user.type(screen.getByTestId('login-code-input'), '123456');
    await user.click(screen.getByTestId('verify-code-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('sidebar-user-email')).toHaveTextContent('b@test.com');
      expect(screen.getByTestId('history-empty-state')).toHaveTextContent('No saved analyses yet.');
    });

    // Log out b@test.com -> log back in as a@test.com -> approval is still there!
    await user.click(screen.getByTestId('logout-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('login-screen')).toBeInTheDocument();
    });
    await user.type(screen.getByTestId('login-email-input'), 'a@test.com');
    await user.click(screen.getByTestId('send-code-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('login-code-input')).toBeInTheDocument();
    });
    await user.type(screen.getByTestId('login-code-input'), '123456');
    await user.click(screen.getByTestId('verify-code-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('history-open-hist-1')).toBeInTheDocument();
    });
    await user.click(screen.getByTestId('history-open-hist-1'));
    await waitFor(() => {
      expect(screen.getByTestId('status-C1')).toHaveTextContent('Approved');
    });

    // 3. Search "React" finds it, "xyz" shows "No matches"
    const searchInput = screen.getByTestId('history-search-input');
    await user.type(searchInput, 'React');
    await waitFor(() => {
      expect(screen.getByTestId('history-item-hist-1')).toBeInTheDocument();
    }, { timeout: 1500 });

    await user.clear(searchInput);
    await user.type(searchInput, 'xyz');
    await waitFor(() => {
      expect(screen.getByTestId('history-empty-state')).toHaveTextContent('No matches');
    }, { timeout: 1500 });

    await user.clear(searchInput);
    await waitFor(() => {
      expect(screen.getByTestId('history-item-hist-1')).toBeInTheDocument();
    }, { timeout: 1500 });

    // 5. Export PDF from sidebar
    await user.click(screen.getByTestId('history-pdf-hist-1'));
    await waitFor(() => {
      expect(createObjectURLMock).toHaveBeenCalledTimes(1);
    });

    // 4. Duplicate creates copy with original text and prompt
    await user.click(screen.getByTestId('history-duplicate-hist-1'));
    await waitFor(() => {
      expect(screen.getByTestId('duplicate-prompt-banner')).toHaveTextContent(
        'Run analysis on this copy?'
      );
    });
    expect(screen.getByTestId('request-textarea')).toHaveValue(PORTFOLIO_TEXT);

    // 6. Delete duplicate, then Clear all
    await user.click(screen.getByTestId('history-delete-hist-2'));
    await user.click(screen.getByTestId('history-confirm-delete-hist-2'));
    await waitFor(() => {
      expect(screen.queryByTestId('history-item-hist-2')).not.toBeInTheDocument();
    });

    await user.click(screen.getByTestId('history-clear-all-btn'));
    await user.click(screen.getByTestId('history-confirm-clear-all-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('history-empty-state')).toHaveTextContent('No saved analyses yet.');
    });

    // 7. Turn "Save history" off -> run analysis -> nothing saved
    await user.click(screen.getByTestId('save-history-toggle'));
    await user.click(screen.getByTestId('analyze-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('card-C1')).toBeInTheDocument();
    });
    expect(store.getRecords().length).toBe(0);
  });

  it('supports "Continue without saving" guest mode and marks corrupted evidence on reload', async () => {
    const store = createMultiUserAuthHistoryMock();
    global.fetch = store.fetchMock;
    const user = userEvent.setup();

    const { unmount } = render(<App />);
    await waitFor(() => {
      expect(screen.getByTestId('continue-without-saving-btn')).toBeInTheDocument();
    });
    await user.click(screen.getByTestId('continue-without-saving-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('request-textarea')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('history-sidebar')).not.toBeInTheDocument();
    expect(screen.getByTestId('nav-signin-btn')).toBeInTheDocument();

    unmount();

    // Test reload Evidence check failed badge when signed in
    store.setActiveUser({ id: 'user-a@test.com', email: 'a@test.com', created_at: new Date().toISOString() });
    store.setRecords([
      {
        id: 'hist-corrupt',
        user_id: 'user-a@test.com',
        title: 'Corrupted Evidence Record',
        original_text: 'Build a bakery website.',
        result_json: {
          original_text: 'Build a bakery website.',
          confirmed: [
            {
              id: 'C1',
              requirement: 'Claimed mobile app',
              evidence_phrase: 'native iOS mobile app',
              start: 0,
              end: 10,
              approved: false,
            },
          ],
          unclear: [],
          missing: [],
          questions: [],
          dropped_count: 0,
          analysis_mode: 'gemini',
        },
        approvals_json: {},
        status: 'in_review',
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      },
    ]);

    render(<App />);
    await waitFor(() => {
      expect(screen.getByTestId('history-open-hist-corrupt')).toBeInTheDocument();
    });
    await user.click(screen.getByTestId('history-open-hist-corrupt'));
    await waitFor(() => {
      expect(screen.getByTestId('evidence-failed-C1')).toHaveTextContent('Evidence check failed');
    });
  });
});
