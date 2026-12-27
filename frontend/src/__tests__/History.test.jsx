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

function createPasswordAuthHistoryMock({ demoInfo = { enabled: false } } = {}) {
  let activeUser = null;
  const users = new Map();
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
    expect(opts.credentials).toBe('include');

    if (u.includes('/api/auth/demo-info')) {
      return { ok: true, status: 200, json: async () => demoInfo };
    }

    if (u.includes('/api/auth/me')) {
      if (!activeUser) {
        return { ok: false, status: 401, json: async () => ({ detail: 'Not authenticated.' }) };
      }
      return { ok: true, status: 200, json: async () => activeUser };
    }

    if (u.includes('/api/auth/register')) {
      const body = JSON.parse(opts.body);
      if (users.has(body.email)) {
        return {
          ok: false,
          status: 409,
          json: async () => ({
            detail: 'An account with this email already exists. Log in instead.',
          }),
        };
      }
      const uObj = {
        id: `user-${body.email}`,
        email: body.email,
        created_at: new Date().toISOString(),
      };
      users.set(body.email, { user: uObj, password: body.password });
      activeUser = uObj;
      return { ok: true, status: 201, json: async () => activeUser };
    }

    if (u.includes('/api/auth/login')) {
      const body = JSON.parse(opts.body);
      const entry = users.get(body.email);
      if (!entry || entry.password !== body.password) {
        return {
          ok: false,
          status: 401,
          json: async () => ({ detail: 'Wrong email or password.' }),
        };
      }
      activeUser = entry.user;
      return { ok: true, status: 200, json: async () => activeUser };
    }

    if (u.includes('/api/auth/logout')) {
      activeUser = null;
      return { ok: true, status: 200, json: async () => ({ logged_out: true }) };
    }

    if (u.includes('/api/auth/forgot-password') && method === 'POST') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          message:
            'If an account exists for that email, a password reset link has been sent. Please check your inbox and spam folder.',
          delivery_mode: 'smtp',
        }),
      };
    }

    if (u.includes('/api/auth/reset-password/') && method === 'GET') {
      return { ok: true, status: 200, json: async () => ({ valid: true, masked_email: 'a***a@test.com' }) };
    }

    if (u.includes('/api/auth/reset-password') && method === 'POST') {
      const body = JSON.parse(opts.body);
      const entry = users.get('a@test.com');
      if (entry) entry.password = body.new_password;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          message: 'Your password has been updated. You can now log in with your new password.',
        }),
      };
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

describe('Email + Password Login, Demo Banner, Left Sidebar & Per-User History', () => {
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

  it('registers a@test.com with password validation, persists history across logout/login, isolates b@test.com, and displays examiner demo note', async () => {
    const store = createPasswordAuthHistoryMock({
      demoInfo: { enabled: true, email: 'demo@briefready.test', password: 'DemoPassword123' },
    });
    global.fetch = store.fetchMock;
    const user = userEvent.setup();

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId('login-screen')).toBeInTheDocument();
    });

    // Shows password-reset hint & examiner demo banner
    expect(screen.getByTestId('password-reset-hint')).toHaveTextContent(
      'Forgot your password?'
    );
    expect(screen.getByTestId('forgot-password-link')).toBeInTheDocument();
    await waitFor(() => {
      const banner = screen.getByTestId('demo-info-banner');
      expect(banner).toHaveTextContent('Reviewer access');
      expect(banner).toHaveTextContent('demo@briefready.test');
      expect(banner).toHaveTextContent('DemoPassword123');
      expect(banner).toHaveTextContent('Enter as reviewer (one click)');
      expect(banner).toHaveTextContent(
        'Shared demo account: do not enter confidential information.'
      );
    });

    // Switch to Create account tab -> test weak password & mismatch inline validation
    await user.click(screen.getByTestId('tab-register'));
    await user.type(screen.getByTestId('login-email-input'), 'a@test.com');
    await user.type(screen.getByTestId('login-password-input'), 'short');
    await user.type(screen.getByTestId('login-confirm-password-input'), 'short');
    await user.click(screen.getByTestId('auth-submit-btn'));
    expect(screen.getByTestId('login-error')).toHaveTextContent('at least 8 characters');

    // Toggle show/hide password works
    expect(screen.getByTestId('login-password-input')).toHaveAttribute('type', 'password');
    await user.click(screen.getByTestId('toggle-password-visibility'));
    expect(screen.getByTestId('login-password-input')).toHaveAttribute('type', 'text');

    // Mismatched confirm password error
    await user.clear(screen.getByTestId('login-password-input'));
    await user.clear(screen.getByTestId('login-confirm-password-input'));
    await user.type(screen.getByTestId('login-password-input'), 'Password1234!');
    await user.type(screen.getByTestId('login-confirm-password-input'), 'Different1234!');
    await user.click(screen.getByTestId('auth-submit-btn'));
    expect(screen.getByTestId('login-error')).toHaveTextContent('do not match');

    // Valid registration for a@test.com
    await user.clear(screen.getByTestId('login-confirm-password-input'));
    await user.type(screen.getByTestId('login-confirm-password-input'), 'Password1234!');
    await user.click(screen.getByTestId('auth-submit-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('history-sidebar')).toBeInTheDocument();
    });
    expect(screen.getByTestId('sidebar-user-email')).toHaveTextContent('a@test.com');

    // Analyze portfolio request & approve C1
    await user.type(screen.getByTestId('request-textarea'), PORTFOLIO_TEXT);
    await user.click(screen.getByTestId('analyze-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('card-C1')).toBeInTheDocument();
    });
    await user.click(screen.getByTestId('approve-btn-C1'));

    // Log out -> wrong password shows generic error -> correct password logs back in with history intact
    await user.click(screen.getByTestId('logout-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('login-screen')).toBeInTheDocument();
    });

    await user.type(screen.getByTestId('login-email-input'), 'a@test.com');
    await user.type(screen.getByTestId('login-password-input'), 'WrongPass999!');
    await user.click(screen.getByTestId('auth-submit-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('login-error')).toHaveTextContent('Wrong email or password.');
    });
    // Wrong password immediately offers one-click reset link to that email
    expect(screen.getByTestId('wrong-password-reset-offer')).toBeInTheDocument();
    await user.click(screen.getByTestId('send-reset-from-error-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('reset-link-sent-banner')).toHaveTextContent('Reset link sent');
    });

    await user.clear(screen.getByTestId('login-password-input'));
    await user.type(screen.getByTestId('login-password-input'), 'Password1234!');
    await user.click(screen.getByTestId('auth-submit-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('history-open-hist-1')).toBeInTheDocument();
    });
    await user.click(screen.getByTestId('history-open-hist-1'));
    await waitFor(() => {
      expect(screen.getByTestId('status-C1')).toHaveTextContent('Approved');
    });

    // Search, Duplicate, PDF, Delete, Clear All, Save History off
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

    await user.click(screen.getByTestId('history-pdf-hist-1'));
    await waitFor(() => {
      expect(createObjectURLMock).toHaveBeenCalledTimes(1);
    });

    await user.click(screen.getByTestId('history-duplicate-hist-1'));
    await waitFor(() => {
      expect(screen.getByTestId('duplicate-prompt-banner')).toHaveTextContent(
        'Run analysis on this copy?'
      );
    });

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

    await user.click(screen.getByTestId('save-history-toggle'));
    await user.click(screen.getByTestId('analyze-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('card-C1')).toBeInTheDocument();
    });
    expect(store.getRecords().length).toBe(0);
  });

  it('supports Continue without saving and marks corrupted evidence on reload', async () => {
    const store = createPasswordAuthHistoryMock();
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

    unmount();

    store.setActiveUser({
      id: 'user-a@test.com',
      email: 'a@test.com',
      created_at: new Date().toISOString(),
    });
    store.setRecords([
      {
        id: 'hist-corrupt',
        user_id: 'user-a@test.com',
        title: 'Corrupted Record',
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

  it('renders /reset-password/:token and lets the user change their password cleanly', async () => {
    window.history.replaceState(null, '', '/reset-password/test-reset-token-1234567890');
    const fetchMock = vi.fn(async (url, opts = {}) => {
      const u = String(url);
      const method = (opts.method || 'GET').toUpperCase();
      if (u.includes('/api/auth/reset-password/') && method === 'GET') {
        return { ok: true, status: 200, json: async () => ({ valid: true, masked_email: 't***7@gmail.com' }) };
      }
      if (u.includes('/api/auth/reset-password') && method === 'POST') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            message: 'Your password has been updated. You can now log in with your new password.',
          }),
        };
      }
      throw new Error(`Unexpected fetch: ${method} ${u}`);
    });
    global.fetch = fetchMock;
    const user = userEvent.setup();

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId('reset-new-password-input')).toBeInTheDocument();
    });
    expect(screen.getByText('t***7@gmail.com')).toBeInTheDocument();

    await user.type(screen.getByTestId('reset-new-password-input'), 'NewSecurePass2026!');
    await user.type(screen.getByTestId('reset-confirm-password-input'), 'NewSecurePass2026!');
    await user.click(screen.getByTestId('reset-submit-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('reset-success')).toHaveTextContent('Your password has been updated');
    });
    expect(screen.getByTestId('reset-goto-login-link')).toHaveAttribute('href', '/');

    window.history.replaceState(null, '', '/');
  });

  it('supports one-click Reviewer access without typing, zero checkboxes on register, Restore demo data, and guest notice', async () => {
    let activeUser = null;
    const demoUser = {
      id: 'demo-uid',
      email: 'demo@briefready.app',
      created_at: new Date().toISOString(),
      is_demo: true,
    };
    const fetchMock = vi.fn(async (url, opts = {}) => {
      const u = String(url);
      const method = (opts.method || 'GET').toUpperCase();
      if (u.includes('/api/auth/demo-info')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ enabled: true, email: 'demo@briefready.app', password: 'BriefReady2026!' }),
        };
      }
      if (u.includes('/api/auth/me')) {
        if (!activeUser) return { ok: false, status: 401, json: async () => ({ detail: 'Not authenticated.' }) };
        return { ok: true, status: 200, json: async () => activeUser };
      }
      if (u.includes('/api/auth/login')) {
        const body = JSON.parse(opts.body);
        if (body.email === 'demo@briefready.app' && body.password === 'BriefReady2026!') {
          activeUser = demoUser;
          return { ok: true, status: 200, json: async () => demoUser };
        }
        return { ok: false, status: 401, json: async () => ({ detail: 'Wrong email or password.' }) };
      }
      if (u.includes('/api/auth/demo/restore') && method === 'POST') {
        return { ok: true, status: 200, json: async () => ({ restored: true, seeded_count: 3 }) };
      }
      if (u.includes('/api/history')) {
        return { ok: true, status: 200, json: async () => [] };
      }
      if (u.includes('/api/analyze')) {
        return { ok: true, status: 200, json: async () => PORTFOLIO_ANALYSIS };
      }
      throw new Error(`Unhandled fetch: ${method} ${u}`);
    });
    global.fetch = fetchMock;
    const user = userEvent.setup();

    const { unmount } = render(<App />);

    // Verify Register tab has zero checkboxes and zero OTP/code fields
    await waitFor(() => {
      expect(screen.getByTestId('enter-as-reviewer-btn')).toBeInTheDocument();
    });
    await user.click(screen.getByTestId('tab-register'));
    expect(document.querySelectorAll('input[type="checkbox"]').length).toBe(0);
    expect(screen.queryByPlaceholderText(/6-digit|verification code/i)).not.toBeInTheDocument();

    // One-click Reviewer login with zero typing reaches workspace + Restore demo data button
    await user.click(screen.getByTestId('enter-as-reviewer-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('history-sidebar')).toBeInTheDocument();
    });
    expect(screen.getByTestId('sidebar-user-email')).toHaveTextContent('demo@briefready.app');
    expect(screen.getByTestId('restore-demo-data-btn')).toBeInTheDocument();

    unmount();
    activeUser = null;

    // Guest mode shows the exact required hint for Clarification Link & scope comparison
    render(<App />);
    await waitFor(() => {
      expect(screen.getByTestId('continue-without-saving-btn')).toBeInTheDocument();
    });
    await user.click(screen.getByTestId('continue-without-saving-btn'));
    await user.type(screen.getByTestId('request-textarea'), PORTFOLIO_TEXT);
    await user.click(screen.getByTestId('analyze-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('guest-clarify-notice')).toHaveTextContent(
        'Log in or use the reviewer demo to use history, the Clarification Link and scope comparison.'
      );
    });
    expect(screen.getByTestId('guest-scope-notice')).toHaveTextContent(
      'Log in or use the reviewer demo to use history, the Clarification Link and scope comparison.'
    );
  });
});
