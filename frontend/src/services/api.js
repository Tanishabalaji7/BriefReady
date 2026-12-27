/**
 * Frontend API client communicating with the FastAPI backend.
 * All fetch requests use credentials: 'include' for signed HttpOnly session cookies.
 */

const rawBaseUrl = (import.meta.env.VITE_API_BASE_URL || '').trim();
export const API_BASE_URL = rawBaseUrl.replace(/\/+$/, '');

function buildUrl(path) {
  return `${API_BASE_URL}${path}`;
}

async function parseErrorMessage(response, fallbackMessage) {
  try {
    const data = await response.json();
    if (typeof data?.detail === 'string' && data.detail.trim()) {
      return data.detail;
    }
    if (Array.isArray(data?.errors) && data.errors[0]?.msg) {
      return data.errors[0].msg;
    }
  } catch {
    // Response was not JSON
  }
  return fallbackMessage;
}

// --- Authentication API ---

export async function getCurrentUser() {
  const response = await fetch(buildUrl('/api/auth/me'), {
    method: 'GET',
    credentials: 'include',
    headers: { Accept: 'application/json' },
  });
  if (response.status === 401) {
    return null;
  }
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to check session status.');
    throw new Error(msg);
  }
  return response.json();
}

export async function getDemoAccountInfo() {
  try {
    const response = await fetch(buildUrl('/api/auth/demo-info'), {
      method: 'GET',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    });
    if (!response.ok) return { enabled: false };
    return response.json();
  } catch {
    return { enabled: false };
  }
}

export async function restoreDemoData() {
  const response = await fetch(buildUrl('/api/auth/demo/restore'), {
    method: 'POST',
    credentials: 'include',
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Unable to restore demo data.');
    throw new Error(msg);
  }
  return response.json();
}

export async function registerAccount(email, password) {
  let response;
  try {
    response = await fetch(buildUrl('/api/auth/register'), {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ email, password }),
    });
  } catch {
    throw new Error('Unable to reach the server. Please check your connection and try again.');
  }

  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Unable to create account.');
    throw new Error(msg);
  }
  return response.json();
}

export async function loginWithPassword(email, password) {
  let response;
  try {
    response = await fetch(buildUrl('/api/auth/login'), {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ email, password }),
    });
  } catch {
    throw new Error('Unable to reach the server. Please check your connection and try again.');
  }

  if (!response.ok) {
    const msg = await parseErrorMessage(
      response,
      response.status === 429
        ? 'Too many failed login attempts. Please wait 10 minutes and try again.'
        : 'Wrong email or password.'
    );
    throw new Error(msg);
  }
  return response.json();
}

export async function logoutUser() {
  const response = await fetch(buildUrl('/api/auth/logout'), {
    method: 'POST',
    credentials: 'include',
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to log out.');
    throw new Error(msg);
  }
  return response.json();
}

export async function requestPasswordReset(email) {
  let response;
  try {
    response = await fetch(buildUrl('/api/auth/forgot-password'), {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ email }),
    });
  } catch {
    throw new Error('Unable to reach the server. Please check your connection and try again.');
  }
  if (!response.ok) {
    const msg = await parseErrorMessage(
      response,
      response.status === 429
        ? 'Too many password reset requests. Please wait 15 minutes and try again.'
        : 'Unable to send password reset link.'
    );
    throw new Error(msg);
  }
  return response.json();
}

export async function checkPasswordResetToken(token) {
  let response;
  try {
    response = await fetch(
      buildUrl(`/api/auth/reset-password/${encodeURIComponent(token)}`),
      {
        method: 'GET',
        headers: { Accept: 'application/json' },
      }
    );
  } catch {
    throw new Error('Unable to reach the server. Please check your connection and try again.');
  }
  if (!response.ok) {
    const msg = await parseErrorMessage(
      response,
      'This password reset link is invalid or has expired. Please request a new one.'
    );
    throw new Error(msg);
  }
  return response.json();
}

export async function submitPasswordReset(token, newPassword) {
  let response;
  try {
    response = await fetch(buildUrl('/api/auth/reset-password'), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ token, new_password: newPassword }),
    });
  } catch {
    throw new Error('Unable to reach the server. Please check your connection and try again.');
  }
  if (!response.ok) {
    const msg = await parseErrorMessage(
      response,
      'Unable to reset your password. The link may have expired.'
    );
    throw new Error(msg);
  }
  return response.json();
}

// --- Analysis & PDF API ---

export async function analyzeClientRequest(text) {
  let response;
  try {
    response = await fetch(buildUrl('/api/analyze'), {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ text }),
    });
  } catch {
    throw new Error(
      'Unable to reach the BriefReady API server. Please ensure the backend is running and try again.'
    );
  }

  if (!response.ok) {
    const msg = await parseErrorMessage(
      response,
      `Analysis request failed with status ${response.status}.`
    );
    throw new Error(msg);
  }

  return response.json();
}

export async function exportBriefPdf(payload) {
  let response;
  try {
    response = await fetch(buildUrl('/api/export-pdf'), {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/pdf',
      },
      body: JSON.stringify(payload),
    });
  } catch {
    throw new Error(
      'Unable to reach the BriefReady API server to generate the PDF. Please try again.'
    );
  }

  if (!response.ok) {
    const msg = await parseErrorMessage(
      response,
      `PDF export failed with status ${response.status}.`
    );
    throw new Error(msg);
  }

  const blob = await response.blob();
  const contentDisposition = response.headers.get('Content-Disposition') || '';
  const match = contentDisposition.match(/filename="?([^"]+)"?/i);
  const filename = match?.[1] || 'BriefReady-Project-Brief.pdf';

  return { blob, filename };
}

// --- Per-User Analysis History API ---

export async function saveHistoryAnalysis(payload) {
  const response = await fetch(buildUrl('/api/history'), {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to save analysis to history.');
    throw new Error(msg);
  }
  return response.json();
}

export async function listHistory(query = '') {
  const trimmed = String(query || '').trim();
  const suffix = trimmed ? `?q=${encodeURIComponent(trimmed)}` : '';
  const response = await fetch(buildUrl(`/api/history${suffix}`), {
    method: 'GET',
    credentials: 'include',
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to load analysis history.');
    throw new Error(msg);
  }
  return response.json();
}

export async function getHistoryItem(id) {
  const response = await fetch(buildUrl(`/api/history/${encodeURIComponent(id)}`), {
    method: 'GET',
    credentials: 'include',
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to load saved analysis.');
    throw new Error(msg);
  }
  return response.json();
}

export async function updateHistoryItem(id, payload) {
  const response = await fetch(buildUrl(`/api/history/${encodeURIComponent(id)}`), {
    method: 'PUT',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to update saved analysis.');
    throw new Error(msg);
  }
  return response.json();
}

export async function duplicateHistoryItem(id) {
  const response = await fetch(buildUrl(`/api/history/${encodeURIComponent(id)}/duplicate`), {
    method: 'POST',
    credentials: 'include',
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to duplicate saved analysis.');
    throw new Error(msg);
  }
  return response.json();
}

export async function exportHistoryPdf(id) {
  const response = await fetch(buildUrl(`/api/history/${encodeURIComponent(id)}/pdf`), {
    method: 'GET',
    credentials: 'include',
    headers: { Accept: 'application/pdf' },
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to export PDF from history.');
    throw new Error(msg);
  }
  const blob = await response.blob();
  const contentDisposition = response.headers.get('Content-Disposition') || '';
  const match = contentDisposition.match(/filename="?([^"]+)"?/i);
  const filename = match?.[1] || 'BriefReady-Project-Brief.pdf';
  return { blob, filename };
}

export async function deleteHistoryItem(id) {
  const response = await fetch(buildUrl(`/api/history/${encodeURIComponent(id)}`), {
    method: 'DELETE',
    credentials: 'include',
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to delete saved analysis.');
    throw new Error(msg);
  }
  return response.json();
}

export async function clearAllHistory() {
  const response = await fetch(buildUrl('/api/history'), {
    method: 'DELETE',
    credentials: 'include',
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to clear analysis history.');
    throw new Error(msg);
  }
  return response.json();
}

// --- Client Clarification Links & Pending Approval API ---

export async function createClarificationLink(historyId, options = 7) {
  const opts =
    typeof options === 'number'
      ? { expiresInDays: options }
      : options || {};
  const payload = {
    expires_in_days: Number(opts.expiresInDays || 7),
  };
  if (typeof opts.clientTitle === 'string' && opts.clientTitle.trim()) {
    payload.client_title = opts.clientTitle.trim();
  }
  if (typeof opts.introMessage === 'string' && opts.introMessage.trim()) {
    payload.intro_message = opts.introMessage.trim();
  }
  const response = await fetch(
    buildUrl(`/api/history/${encodeURIComponent(historyId)}/clarification-link`),
    {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify(payload),
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to create clarification link.');
    throw new Error(msg);
  }
  return response.json();
}

export async function getClarificationLinkStatus(historyId) {
  const response = await fetch(
    buildUrl(`/api/history/${encodeURIComponent(historyId)}/clarification-link`),
    {
      method: 'GET',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to load clarification link status.');
    throw new Error(msg);
  }
  return response.json();
}

export async function revokeClarificationLink(historyId) {
  const response = await fetch(
    buildUrl(`/api/history/${encodeURIComponent(historyId)}/clarification-link`),
    {
      method: 'DELETE',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to revoke clarification link.');
    throw new Error(msg);
  }
  return response.json();
}

export async function listClarificationAnswers(historyId) {
  const response = await fetch(
    buildUrl(`/api/history/${encodeURIComponent(historyId)}/answers`),
    {
      method: 'GET',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to load client replies.');
    throw new Error(msg);
  }
  return response.json();
}

export async function approveClarificationAnswer(historyId, answerId) {
  const response = await fetch(
    buildUrl(
      `/api/history/${encodeURIComponent(historyId)}/answers/${encodeURIComponent(answerId)}/approve`
    ),
    {
      method: 'POST',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to approve client reply.');
    throw new Error(msg);
  }
  return response.json();
}

export async function rejectClarificationAnswer(historyId, answerId) {
  const response = await fetch(
    buildUrl(
      `/api/history/${encodeURIComponent(historyId)}/answers/${encodeURIComponent(answerId)}/reject`
    ),
    {
      method: 'POST',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to reject client reply.');
    throw new Error(msg);
  }
  return response.json();
}

// --- Public (No-Login) Clarification Form API ---

export async function getPublicClarificationForm(token) {
  let response;
  try {
    response = await fetch(buildUrl(`/api/public/clarify/${encodeURIComponent(token)}`), {
      method: 'GET',
      headers: { Accept: 'application/json' },
    });
  } catch {
    const err = new Error('Unable to reach the server. Please check your connection and try again.');
    err.kind = 'network';
    throw err;
  }

  if (response.status === 404 || response.status === 410) {
    const msg = await parseErrorMessage(
      response,
      'This clarification link is no longer available.'
    );
    const err = new Error(msg);
    err.kind = 'unavailable';
    err.status = response.status;
    throw err;
  }

  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Unable to load clarification questions.');
    const err = new Error(msg);
    err.kind = 'error';
    err.status = response.status;
    throw err;
  }
  return response.json();
}

export async function submitPublicClarificationAnswers(token, payload) {
  let response;
  try {
    response = await fetch(
      buildUrl(`/api/public/clarify/${encodeURIComponent(token)}/answers`),
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        body: JSON.stringify(payload),
      }
    );
  } catch {
    const err = new Error('Unable to reach the server. Please check your connection and try again.');
    err.kind = 'network';
    throw err;
  }

  if (response.status === 404 || response.status === 410) {
    const msg = await parseErrorMessage(
      response,
      'This clarification link has expired or been revoked.'
    );
    const err = new Error(msg);
    err.kind = 'unavailable';
    err.status = response.status;
    throw err;
  }

  if (!response.ok) {
    const msg = await parseErrorMessage(
      response,
      response.status === 429
        ? 'Too many submissions. Please wait a few minutes and try again.'
        : 'Unable to submit your answers.'
    );
    const err = new Error(msg);
    err.kind = response.status === 429 ? 'rate_limit' : 'error';
    err.status = response.status;
    throw err;
  }
  return response.json();
}

// --- Scope-Change Detection & Immutable Version History API ---

export async function compareClientMessage(historyId, messageText) {
  let response;
  try {
    response = await fetch(
      buildUrl(`/api/history/${encodeURIComponent(historyId)}/compare`),
      {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        body: JSON.stringify({ message_text: messageText }),
      }
    );
  } catch {
    throw new Error('Unable to reach the BriefReady server to compare this message.');
  }
  if (!response.ok) {
    const msg = await parseErrorMessage(
      response,
      response.status === 429
        ? 'Too many scope comparisons. Please wait a few minutes and try again.'
        : 'Failed to compare client message.'
    );
    throw new Error(msg);
  }
  return response.json();
}

export async function listScopeComparisons(historyId) {
  const response = await fetch(
    buildUrl(`/api/history/${encodeURIComponent(historyId)}/comparisons`),
    {
      method: 'GET',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to load scope comparisons.');
    throw new Error(msg);
  }
  return response.json();
}

export async function applyScopeDecisions(historyId, comparisonId, decisions) {
  const response = await fetch(
    buildUrl(
      `/api/history/${encodeURIComponent(historyId)}/comparisons/${encodeURIComponent(
        comparisonId
      )}/apply`
    ),
    {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ decisions }),
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to apply scope decisions.');
    throw new Error(msg);
  }
  return response.json();
}

export async function listAnalysisVersions(historyId) {
  const response = await fetch(
    buildUrl(`/api/history/${encodeURIComponent(historyId)}/versions`),
    {
      method: 'GET',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to load version history.');
    throw new Error(msg);
  }
  return response.json();
}

export async function getAnalysisVersion(historyId, versionNo) {
  const response = await fetch(
    buildUrl(
      `/api/history/${encodeURIComponent(historyId)}/versions/${encodeURIComponent(versionNo)}`
    ),
    {
      method: 'GET',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to load version snapshot.');
    throw new Error(msg);
  }
  return response.json();
}

export async function diffAnalysisVersions(historyId, fromVersion, toVersion) {
  const response = await fetch(
    buildUrl(
      `/api/history/${encodeURIComponent(
        historyId
      )}/versions/diff?from=${encodeURIComponent(
        fromVersion
      )}&to=${encodeURIComponent(toVersion)}`
    ),
    {
      method: 'GET',
      credentials: 'include',
      headers: { Accept: 'application/json' },
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to diff analysis versions.');
    throw new Error(msg);
  }
  return response.json();
}

// --- Second-Pass Verification Gaps & Public Quality Report API ---

export async function applyVerificationGapAction(historyId, gapId, action) {
  const response = await fetch(
    buildUrl(
      `/api/history/${encodeURIComponent(historyId)}/verification/gaps/${encodeURIComponent(
        gapId
      )}`
    ),
    {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ action }),
    }
  );
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to update verification gap.');
    throw new Error(msg);
  }
  return response.json();
}

export async function getPublicQualityReport() {
  let response;
  try {
    response = await fetch(buildUrl('/api/public/quality'), {
      method: 'GET',
      headers: { Accept: 'application/json' },
    });
  } catch {
    throw new Error('Unable to reach the BriefReady server to load the quality report.');
  }
  if (!response.ok) {
    const msg = await parseErrorMessage(
      response,
      'Quality report is not available yet.'
    );
    throw new Error(msg);
  }
  return response.json();
}
