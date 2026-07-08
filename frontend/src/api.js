// Minimal fetch wrapper: Bearer token from localStorage, 401 -> login.

export function getSession() {
  try {
    return JSON.parse(localStorage.getItem('runpilot_session')) || null;
  } catch {
    return null;
  }
}

export function setSession(session) {
  if (session) localStorage.setItem('runpilot_session', JSON.stringify(session));
  else localStorage.removeItem('runpilot_session');
}

export class ApiError extends Error {
  constructor(status, detail) {
    super(typeof detail === 'string' ? detail : JSON.stringify(detail));
    this.status = status;
    this.detail = detail;
  }
}

export async function api(path, options = {}) {
  const session = getSession();
  const resp = await fetch(path, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(session ? { Authorization: `Bearer ${session.token}` } : {}),
      ...(options.headers || {}),
    },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (resp.status === 401) {
    setSession(null);
    window.location.reload();
    throw new ApiError(401, 'Session expired');
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new ApiError(resp.status, data.detail ?? resp.statusText);
  return data;
}

export async function login(username, password) {
  const resp = await fetch('/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new ApiError(resp.status, data.detail || 'Login failed');
  setSession(data);
  return data;
}

export async function logout() {
  try {
    await api('/logout', { method: 'POST' });
  } finally {
    setSession(null);
  }
}
