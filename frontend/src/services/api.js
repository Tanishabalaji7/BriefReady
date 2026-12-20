/**
 * Frontend API client communicating with the FastAPI backend.
 * API base URL is configurable via VITE_API_BASE_URL for production deployment.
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

export async function analyzeClientRequest(text) {
  let response;
  try {
    response = await fetch(buildUrl('/api/analyze'), {
      method: 'POST',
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

// --- Analysis History API ---

export async function saveHistoryAnalysis(payload) {
  const response = await fetch(buildUrl('/api/history'), {
    method: 'POST',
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
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) {
    const msg = await parseErrorMessage(response, 'Failed to clear analysis history.');
    throw new Error(msg);
  }
  return response.json();
}
