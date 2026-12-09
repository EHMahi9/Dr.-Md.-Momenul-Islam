import {
  AdminAccountSummary,
  DevDiagnostics,
  StudyQuotaStatus,
  StudyTurnResponse,
} from '../types';

const RAW_BASE = (import.meta.env.VITE_API_BASE_URL || '').trim();
const API_BASE = RAW_BASE ? `${RAW_BASE.replace(/\/+$/, '')}/api/v1` : '/api/v1';
const TOKEN_KEY = 'drmomenul_study_token';
let memoryToken: string | null = null;

export class QuotaExceededError extends Error {
  quota?: StudyQuotaStatus;
  constructor(message: string, quota?: StudyQuotaStatus) {
    super(message);
    this.name = 'QuotaExceededError';
    this.quota = quota;
  }
}

export class StudyApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = 'StudyApiError';
    this.status = status;
  }
}

export function getStudyToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_KEY) || memoryToken;
  } catch {
    return memoryToken;
  }
}

export function setStudyToken(token: string | null): void {
  memoryToken = token;
  try {
    if (token) {
      window.sessionStorage.setItem(TOKEN_KEY, token);
    } else {
      window.sessionStorage.removeItem(TOKEN_KEY);
    }
  } catch {
    // ignore storage errors in private frames
  }
}

async function studyFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getStudyToken();
  const headers = new Headers(init.headers || {});
  if (!headers.has('Content-Type') && init.body) {
    headers.set('Content-Type', 'application/json');
  }
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 60000);

  const externalSignal = init.signal;
  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    }
  }

  try {
    const res = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers,
      signal: controller.signal,
    });
    const body = await res.json().catch(() => ({}));

    if (res.status === 402) {
      const detail = (body as { detail?: { message?: string; quota?: StudyQuotaStatus } })?.detail;
      throw new QuotaExceededError(
        detail?.message || 'Free Study Mode trial limit reached. Subscription or voucher required.',
        detail?.quota,
      );
    }

    if (!res.ok) {
      const detail = (body as { detail?: string | { message?: string } })?.detail;
      const msg =
        typeof detail === 'string'
          ? detail
          : detail && typeof detail === 'object' && detail.message
            ? detail.message
            : `Request failed (HTTP ${res.status})`;
      if (res.status === 401) {
        setStudyToken(null);
      }
      throw new StudyApiError(msg, res.status);
    }

    return body as T;
  } finally {
    clearTimeout(timeoutId);
    externalSignal?.removeEventListener('abort', onExternalAbort);
  }
}

export async function registerStudyAccount(
  email: string,
  password: string,
): Promise<{ access_token: string; profile: StudyQuotaStatus }> {
  const data = await studyFetch<{ access_token: string; profile: StudyQuotaStatus }>('/auth/register', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
  });
  setStudyToken(data.access_token);
  return data;
}

export async function loginStudyAccount(
  email: string,
  password: string,
): Promise<{ access_token: string; profile: StudyQuotaStatus }> {
  const data = await studyFetch<{ access_token: string; profile: StudyQuotaStatus }>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
  });
  setStudyToken(data.access_token);
  return data;
}

export async function logoutStudyAccount(): Promise<{ revokedRemotely: boolean }> {
  let revokedRemotely = true;
  try {
    if (getStudyToken()) {
      await studyFetch('/auth/logout', { method: 'POST' });
    }
  } catch {
    revokedRemotely = false;
  } finally {
    setStudyToken(null);
  }
  return { revokedRemotely };
}

export async function changeStudyPassword(
  currentPassword: string,
  newPassword: string,
): Promise<{ access_token: string; profile: StudyQuotaStatus }> {
  const data = await studyFetch<{ access_token: string; profile: StudyQuotaStatus }>(
    '/auth/change-password',
    {
      method: 'POST',
      body: JSON.stringify({
        current_password: currentPassword,
        new_password: newPassword,
      }),
    },
  );
  setStudyToken(data.access_token);
  return data;
}

export async function fetchStudyMe(): Promise<StudyQuotaStatus> {
  return studyFetch<StudyQuotaStatus>('/auth/me');
}

export async function fetchStudyQuota(): Promise<StudyQuotaStatus> {
  return studyFetch<StudyQuotaStatus>('/study/quota');
}

export async function askStudyQuestion(
  prompt: string,
  candidateAnswer?: string,
  idempotencyKey?: string,
  signal?: AbortSignal,
): Promise<StudyTurnResponse> {
  const idem =
    idempotencyKey ||
    (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `study-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`);

  return studyFetch<StudyTurnResponse>('/study/ask', {
    method: 'POST',
    headers: { 'X-Idempotency-Key': idem },
    body: JSON.stringify({
      prompt,
      candidate_answer: candidateAnswer?.trim() || undefined,
    }),
    signal,
  });
}

export async function fetchAdminAccounts(limit = 50, offset = 0): Promise<{ accounts: AdminAccountSummary[] }> {
  return studyFetch<{ accounts: AdminAccountSummary[] }>(`/admin/accounts?limit=${limit}&offset=${offset}`);
}

export async function grantAdminEntitlement(payload: {
  account_id: string;
  plan_code: 'FREE_TRIAL' | 'VOUCHER' | 'SUBSCRIBER' | 'SCHOLARSHIP';
  status?: string;
  free_turns_limit?: number;
}): Promise<AdminAccountSummary> {
  return studyFetch<AdminAccountSummary>('/admin/entitlements/grant', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function fetchDevDiagnostics(): Promise<DevDiagnostics> {
  return studyFetch<DevDiagnostics>('/dev/diagnostics');
}

export async function fetchGoogleStatus(): Promise<boolean> {
  try {
    const response = await fetch(`${API_BASE}/auth/google/status`, {
      credentials: 'omit',
      signal: AbortSignal.timeout(8000),
    });
    return response.ok && (await response.json()).enabled === true;
  } catch {
    return false;
  }
}

const GOOGLE_LOCALE_KEY = 'drmomenul_google_locale';

export function rememberGoogleLocale(locale: 'en' | 'bn'): void {
  try {
    window.sessionStorage.setItem(GOOGLE_LOCALE_KEY, locale);
  } catch {
    // Sign-in still works with storage disabled.
  }
}

export function takeGoogleLocale(): 'en' | 'bn' | null {
  try {
    const locale = window.sessionStorage.getItem(GOOGLE_LOCALE_KEY);
    window.sessionStorage.removeItem(GOOGLE_LOCALE_KEY);
    return locale === 'en' || locale === 'bn' ? locale : null;
  } catch {
    return null;
  }
}

export function googleSignInUrl(next: '/' | '/study'): string {
  const query = new URLSearchParams({ origin: window.location.origin, next });
  return `${API_BASE}/auth/google/start?${query}`;
}

export async function redeemGoogleHandoff(code: string): Promise<StudyQuotaStatus> {
  const response = await fetch(`${API_BASE}/auth/google/session`, {
    method: 'POST',
    credentials: 'omit',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code }),
    signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) throw new StudyApiError('Google sign-in failed', response.status);
  const session = await response.json();
  if (typeof session.access_token !== 'string' || !session.access_token || !session.profile) {
    throw new StudyApiError('Invalid sign-in response', 502);
  }
  setStudyToken(session.access_token);
  return session.profile;
}
