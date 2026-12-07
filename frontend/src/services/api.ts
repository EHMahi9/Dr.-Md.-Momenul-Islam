import { ChatResponse, HealthResponse, ConversationContextState } from '../types';

const RAW_BASE = (import.meta.env.VITE_API_BASE_URL || '').trim();
const API_BASE = RAW_BASE ? `${RAW_BASE.replace(/\/+$/, '')}/api/v1` : '/api/v1';
const HEALTH_TIMEOUT_MS = 10000;
const CHAT_TIMEOUT_MS = 80000;

function buildRequestSignal(timeoutMs: number, externalSignal?: AbortSignal): AbortSignal {
  const timeoutSig = AbortSignal.timeout(timeoutMs);
  if (!externalSignal) return timeoutSig;
  if (typeof (AbortSignal as any).any === 'function') {
    return (AbortSignal as any).any([timeoutSig, externalSignal]);
  }
  const controller = new AbortController();
  const onAbort = () => controller.abort(externalSignal.reason);
  if (externalSignal.aborted) {
    controller.abort(externalSignal.reason);
  } else {
    externalSignal.addEventListener('abort', onAbort, { once: true });
    timeoutSig.addEventListener('abort', () => controller.abort(timeoutSig.reason), { once: true });
  }
  return controller.signal;
}

export async function fetchHealth(): Promise<HealthResponse> {
  try {
    const res = await fetch(`${API_BASE}/health`, {
      signal: AbortSignal.timeout(HEALTH_TIMEOUT_MS),
    });
    if (!res.ok) {
      throw new Error(`Health check returned HTTP ${res.status}`);
    }
    return res.json();
  } catch (err: any) {
    if (err.name === 'TimeoutError' || err.name === 'AbortError') {
      throw new Error(`Health check timed out after ${HEALTH_TIMEOUT_MS / 1000}s.`);
    }
    throw new Error(`Backend unavailable at ${API_BASE}/health (${err.message})`);
  }
}

export async function sendChatMessage(
  message: string,
  preferred_language: string = 'auto',
  context_state?: ConversationContextState | null,
  session_id?: string,
  externalSignal?: AbortSignal
): Promise<ChatResponse> {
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
      signal: buildRequestSignal(CHAT_TIMEOUT_MS, externalSignal),
    });

    if (!res.ok) {
      const errorData = await res.json().catch(() => ({}));
      const detail =
        typeof errorData.detail === 'string'
          ? errorData.detail
          : errorData.detail?.message || errorData.error?.message;
      throw new Error(detail || `Backend returned HTTP ${res.status}`);
    }

    return res.json();
  } catch (err: any) {
    if (externalSignal?.aborted) {
      const cancelErr = new Error('Request cancelled.');
      cancelErr.name = 'AbortError';
      throw cancelErr;
    }
    if (err.name === 'TimeoutError') {
      throw new Error(
        `Request timed out after ${CHAT_TIMEOUT_MS / 1000}s. The retrieval service may be warming up or busy.`
      );
    }
    if (err.name === 'AbortError') {
      throw new Error('Request was interrupted before completion.');
    }
    throw new Error(err.message || 'Failed to connect to backend retrieval service.');
  }
}
