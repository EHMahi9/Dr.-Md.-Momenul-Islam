import { ChatResponse, HealthResponse, ConversationContextState } from '../types';

const RAW_BASE = (import.meta.env.VITE_API_BASE_URL || '').trim();
const API_BASE = RAW_BASE ? `${RAW_BASE.replace(/\/+$/, '')}/api/v1` : '/api/v1';
const HEALTH_TIMEOUT_MS = 10000;
const CHAT_TIMEOUT_MS = 95000;

function createTimeoutSignal(timeoutMs: number): { signal: AbortSignal; cleanup: () => void } {
  const anyTimeout = (AbortSignal as unknown as { timeout?: (ms: number) => AbortSignal }).timeout;
  if (typeof anyTimeout === 'function') {
    return { signal: anyTimeout(timeoutMs), cleanup: () => {} };
  }
  const ctrl = new AbortController();
  const id = window.setTimeout(() => ctrl.abort(new DOMException('TimeoutError', 'TimeoutError')), timeoutMs);
  return { signal: ctrl.signal, cleanup: () => window.clearTimeout(id) };
}

function buildRequestSignal(timeoutMs: number, externalSignal?: AbortSignal): { signal: AbortSignal; cleanup: () => void } {
  const { signal: timeoutSig, cleanup } = createTimeoutSignal(timeoutMs);
  if (!externalSignal) return { signal: timeoutSig, cleanup };
  const anyFn = (AbortSignal as unknown as { any?: (signals: AbortSignal[]) => AbortSignal }).any;
  if (typeof anyFn === 'function') {
    return { signal: anyFn([timeoutSig, externalSignal]), cleanup };
  }
  const controller = new AbortController();
  const onAbort = () => controller.abort(externalSignal.reason);
  if (externalSignal.aborted) {
    controller.abort(externalSignal.reason);
  } else {
    externalSignal.addEventListener('abort', onAbort, { once: true });
    timeoutSig.addEventListener('abort', () => controller.abort(timeoutSig.reason), { once: true });
  }
  return { signal: controller.signal, cleanup };
}

function extractApiErrorDetail(errorData: unknown, statusCode: number): string {
  const data = errorData as {
    detail?: string | { message?: string } | Array<{ msg?: string; loc?: Array<string | number> }>;
    error?: { message?: string };
  };
  if (typeof data?.detail === 'string' && data.detail.trim()) return data.detail;
  if (Array.isArray(data?.detail) && data.detail.length > 0) {
    const first = data.detail[0];
    if (first?.msg) return first.msg;
  }
  if (data?.detail && typeof data.detail === 'object' && 'message' in data.detail && data.detail.message) {
    return data.detail.message;
  }
  if (data?.error?.message) return data.error.message;
  if (statusCode === 503) return 'Retrieval service is busy right now. Please retry in a few seconds.';
  return `Service returned HTTP ${statusCode}.`;
}

export async function fetchHealth(): Promise<HealthResponse> {
  const { signal, cleanup } = createTimeoutSignal(HEALTH_TIMEOUT_MS);
  try {
    const res = await fetch(`${API_BASE}/health`, { signal });
    if (!res.ok) {
      throw new Error(`Health check returned HTTP ${res.status}`);
    }
    return res.json();
  } catch (err: unknown) {
    const e = err as { name?: string; message?: string };
    if (e?.name === 'TimeoutError' || e?.name === 'AbortError') {
      throw new Error(`Health check timed out after ${HEALTH_TIMEOUT_MS / 1000}s.`);
    }
    throw new Error(`Backend unavailable (${e?.message || 'network error'})`);
  } finally {
    cleanup();
  }
}

export async function sendChatMessage(
  message: string,
  preferred_language: string = 'auto',
  context_state?: ConversationContextState | null,
  session_id?: string,
  externalSignal?: AbortSignal
): Promise<ChatResponse> {
  const { signal, cleanup } = buildRequestSignal(CHAT_TIMEOUT_MS, externalSignal);
  try {
    const res = await fetch(`${API_BASE}/chat`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        message,
        preferred_language,
        context_state: context_state || undefined,
        session_id: session_id || undefined,
      }),
      signal,
    });

    if (!res.ok) {
      const errorData = await res.json().catch(() => ({}));
      throw new Error(extractApiErrorDetail(errorData, res.status));
    }

    return res.json();
  } catch (err: unknown) {
    if (externalSignal?.aborted) {
      const cancelErr = new Error('Request cancelled.');
      cancelErr.name = 'AbortError';
      throw cancelErr;
    }
    const e = err as { name?: string; message?: string };
    if (e?.name === 'TimeoutError') {
      throw new Error(
        `Request timed out after ${CHAT_TIMEOUT_MS / 1000}s. The retrieval service may be warming up or busy.`
      );
    }
    if (e?.name === 'AbortError') {
      throw new Error('Request was interrupted before completion.');
    }
    throw new Error(e?.message || 'Failed to connect to clinical retrieval service.');
  } finally {
    cleanup();
  }
}
