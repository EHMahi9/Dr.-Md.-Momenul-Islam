/**
 * Voice Sidecar API Client
 * Dr. Md. Momenul Islam — Clinical Health Intelligence
 *
 * Talks to the decoupled voice microservice via `${VITE_VOICE_API_BASE_URL}`
 * or `${VITE_API_BASE_URL}/voice-api` (local dev `/voice-api` proxy -> :8010).
 *
 * Ethical governance: every synthetic audio response must carry
 * `X-AI-Synthetic-Attribution: AI-Synthetic-Tribute-Dr-Momenul-Islam-Verified`.
 * Playback is blocked if the attestation header is missing.
 */

export type VoiceCadence = 'calm_advisory' | 'clinical_instruction' | 'warm_dialogue';
export type VoiceTier = 'openvoice' | 'indicf5' | 'tier3' | 'auto';

export interface VoiceHealth {
  status: string;
  service: string;
  target_speaker: string;
  signature_f0_hz: number;
  port: number;
  tier1_gpu_configured?: boolean;
  tier1_local_indicf5_configured?: boolean;
  tier1_local_openvoice_configured?: boolean;
  active_tier_mode?: string;
  golden_prompts_available: string[];
  server_time_utc: string;
}

export interface VoiceSynthesisResult {
  url: string;
  engineName: string;
  tierUsed: string;
  durationSec?: number;
}

let activeAudioEl: HTMLAudioElement | null = null;
let activeAudioStopCb: (() => void) | null = null;

export function registerActiveAudio(audio: HTMLAudioElement, onForcedStop: () => void): void {
  if (activeAudioEl && activeAudioEl !== audio) {
    try {
      activeAudioEl.pause();
      activeAudioEl.currentTime = 0;
    } catch {
      // ignore media state errors
    }
    try {
      activeAudioStopCb?.();
    } catch {
      // ignore callback errors
    }
  }
  activeAudioEl = audio;
  activeAudioStopCb = onForcedStop;
}

export function clearActiveAudio(audio?: HTMLAudioElement | null): void {
  if (!audio || activeAudioEl === audio) {
    activeAudioEl = null;
    activeAudioStopCb = null;
  }
}

export function stopAllVoiceAudio(): void {
  if (activeAudioEl) {
    try {
      activeAudioEl.pause();
      activeAudioEl.currentTime = 0;
    } catch {
      // ignore media state errors
    }
  }
  try {
    activeAudioStopCb?.();
  } catch {
    // ignore callback errors
  }
  activeAudioEl = null;
  activeAudioStopCb = null;
}

export function clipSpeakableText(
  raw: string,
  maxChars: number = 450
): { text: string; truncated: boolean } {
  const clean = raw
    .replace(/\(DOC-NHS-[A-Z0-9-]+\)/gi, '')
    .replace(/\[\d+\]\s*/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  if (!clean) return { text: '', truncated: false };
  if (clean.length <= maxChars) return { text: clean, truncated: false };

  const slice = clean.slice(0, maxChars);
  const minBoundary = Math.floor(maxChars * 0.5);
  let cutIdx = -1;
  for (let i = slice.length - 1; i >= minBoundary; i -= 1) {
    const ch = slice[i];
    if ((ch === '.' || ch === '!' || ch === '?' || ch === '।') && (i === slice.length - 1 || slice[i + 1] === ' ')) {
      cutIdx = i + 1;
      break;
    }
  }
  if (cutIdx < 0) {
    const lastSpace = slice.lastIndexOf(' ');
    cutIdx = lastSpace >= minBoundary ? lastSpace : maxChars;
  }
  return {
    text: slice.slice(0, cutIdx).trim(),
    truncated: true,
  };
}

const RAW_VOICE_ENV = (import.meta.env.VITE_VOICE_API_BASE_URL || '').trim();
const RAW_API_ENV = (import.meta.env.VITE_API_BASE_URL || '').trim();

export const VOICE_BASE = RAW_VOICE_ENV
  ? RAW_VOICE_ENV.replace(/\/+$/, '')
  : RAW_API_ENV
    ? `${RAW_API_ENV.replace(/\/+$/, '')}/voice-api`
    : '/voice-api';

export const VOICE_API = `${VOICE_BASE}/api/v1`;

/** Human-readable badge text shown next to every synthetic playback control. */
export const SYNTHETIC_TRIBUTE_LABEL = 'AI Synthetic Voice Tribute — Dr. Md. Momenul Islam';

/** Required attestation value from `X-AI-Synthetic-Attribution`. */
export const REQUIRED_ATTRIBUTION_HEADER = 'AI-Synthetic-Tribute-Dr-Momenul-Islam-Verified';

/** Authentic original Father recording provenance value. */
export const AUTHENTIC_ORIGINAL_HEADER = 'Authentic-Original-Recording';

const HEALTH_TIMEOUT_MS = 6000;
const SYNTH_TIMEOUT_MS = 120000;
const MAX_STREAM_TEXT_CHARS = 900;

const urlCache = new Map<string, VoiceSynthesisResult>();
const MAX_CACHE_ENTRIES = 24;

function cacheKey(text: string, cadence: VoiceCadence, tier: VoiceTier): string {
  return `${tier}::${cadence}::${text}`;
}

function rememberResult(key: string, value: VoiceSynthesisResult): void {
  if (urlCache.size >= MAX_CACHE_ENTRIES) {
    const oldest = urlCache.keys().next().value;
    if (oldest !== undefined) {
      const stale = urlCache.get(oldest);
      if (stale?.url) URL.revokeObjectURL(stale.url);
      urlCache.delete(oldest);
    }
  }
  urlCache.set(key, value);
}

export function clearVoiceCache(): void {
  stopAllVoiceAudio();
  urlCache.forEach((v) => URL.revokeObjectURL(v.url));
  urlCache.clear();
}

function createTimeoutSignal(timeoutMs: number): { signal: AbortSignal; cleanup: () => void } {
  const anyTimeout = (AbortSignal as unknown as { timeout?: (ms: number) => AbortSignal }).timeout;
  if (typeof anyTimeout === 'function') {
    return { signal: anyTimeout(timeoutMs), cleanup: () => {} };
  }
  const ctrl = new AbortController();
  const id = window.setTimeout(() => ctrl.abort(new DOMException('TimeoutError', 'TimeoutError')), timeoutMs);
  return { signal: ctrl.signal, cleanup: () => window.clearTimeout(id) };
}

function buildSignal(timeoutMs: number, externalSignal?: AbortSignal): { signal: AbortSignal; cleanup: () => void } {
  const { signal: timeoutSignal, cleanup } = createTimeoutSignal(timeoutMs);
  if (!externalSignal) return { signal: timeoutSignal, cleanup };
  const anyFn = (AbortSignal as unknown as { any?: (signals: AbortSignal[]) => AbortSignal }).any;
  if (typeof anyFn === 'function') {
    return { signal: anyFn([timeoutSignal, externalSignal]), cleanup };
  }
  const ctrl = new AbortController();
  const abort = () => ctrl.abort(externalSignal.aborted ? externalSignal.reason : timeoutSignal.reason);
  if (externalSignal.aborted) {
    ctrl.abort(externalSignal.reason);
    return { signal: ctrl.signal, cleanup };
  }
  externalSignal.addEventListener('abort', abort, { once: true });
  timeoutSignal.addEventListener('abort', abort, { once: true });
  return { signal: ctrl.signal, cleanup };
}

function assertSyntheticAttribution(res: Response): void {
  const attested = res.headers.get('x-ai-synthetic-attribution');
  if (attested !== REQUIRED_ATTRIBUTION_HEADER) {
    throw new Error(
      'Voice service returned audio without the required synthetic-tribute attestation header. Playback blocked.'
    );
  }
}

export async function fetchVoiceHealth(): Promise<VoiceHealth> {
  const { signal, cleanup } = createTimeoutSignal(HEALTH_TIMEOUT_MS);
  try {
    const res = await fetch(`${VOICE_BASE}/health`, { signal });
    if (!res.ok) throw new Error(`Voice service health returned HTTP ${res.status}`);
    return (await res.json()) as VoiceHealth;
  } catch (err: unknown) {
    const e = err as { name?: string; message?: string };
    if (e?.name === 'TimeoutError' || e?.name === 'AbortError') {
      throw new Error(`Voice service timed out after ${HEALTH_TIMEOUT_MS / 1000}s.`);
    }
    throw new Error(`Voice service unavailable (${e?.message ?? String(err)})`);
  } finally {
    cleanup();
  }
}

export function isVoiceCached(
  text: string,
  cadence: VoiceCadence = 'calm_advisory',
  tier: VoiceTier = 'openvoice'
): boolean {
  return urlCache.has(cacheKey(text.trim(), cadence, tier));
}

export async function fetchPrototypeAudioUrl(
  filename: 'bench_01.mp3' | 'bench_02.mp3' | 'bench_03.mp3' | 'ref_father_golden_a.mp3',
  kind: 'synthetic' | 'original' = 'synthetic',
  externalSignal?: AbortSignal
): Promise<string> {
  const key = `proto::${filename}`;
  const hit = urlCache.get(key);
  if (hit) return hit.url;

  const { signal, cleanup } = buildSignal(20000, externalSignal);
  try {
    const res = await fetch(`${VOICE_BASE}/prototype/audio/${encodeURIComponent(filename)}`, {
      signal,
    });
    if (!res.ok) throw new Error(`Audio clip unavailable (HTTP ${res.status}).`);

    if (kind === 'synthetic') {
      assertSyntheticAttribution(res);
    } else if (res.headers.get('x-voice-provenance') !== AUTHENTIC_ORIGINAL_HEADER) {
      throw new Error('Authentic interview provenance header missing.');
    }

    const blob = await res.blob();
    if (blob.size < 1024) throw new Error('Audio clip payload was empty.');
    const objectUrl = URL.createObjectURL(blob);
    rememberResult(key, {
      url: objectUrl,
      engineName: kind === 'original' ? 'Original Interview Recording' : 'IndicF5-Local',
      tierUsed: kind === 'original' ? 'Authentic Reference' : 'Pre-rendered Tribute',
    });
    return objectUrl;
  } finally {
    cleanup();
  }
}

export async function synthesizeVoiceUrl(
  text: string,
  cadence: VoiceCadence = 'calm_advisory',
  tier: VoiceTier = 'openvoice',
  options: { force?: boolean; signal?: AbortSignal } = {}
): Promise<VoiceSynthesisResult> {
  const clean = text.trim();
  if (!clean) throw new Error('Cannot synthesize empty text.');

  const key = cacheKey(clean, cadence, tier);
  if (!options.force) {
    const hit = urlCache.get(key);
    if (hit) return hit;
  }

  // Prefer POST /synthesize so we always surface exact engineName & duration metadata;
  // split cleanly on sentence boundaries if longer than MAX_STREAM_TEXT_CHARS.
  const { text: payloadText } = clipSpeakableText(clean, MAX_STREAM_TEXT_CHARS);
  const { signal, cleanup } = buildSignal(SYNTH_TIMEOUT_MS, options.signal);
  let res: Response;
  try {
    res = await fetch(`${VOICE_API}/synthesize`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text: payloadText,
        cadence,
        tier,
        sample_rate: 24000,
      }),
      signal,
    });
  } finally {
    cleanup();
  }

  if (!res.ok) {
    let detail = `Voice synthesis failed (HTTP ${res.status}).`;
    try {
      const errBody = (await res.json()) as { detail?: string };
      if (errBody?.detail) detail = errBody.detail;
    } catch {
      // ignore json parse failure
    }
    throw new Error(detail);
  }

  assertSyntheticAttribution(res);

  const data = (await res.json()) as {
    audio_base64: string;
    engine_name?: string;
    tier_used?: string;
    duration_sec?: number;
  };
  const binary = atob(data.audio_base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  const blob = new Blob([bytes], { type: 'audio/wav' });
  if (blob.size < 1024) throw new Error('Voice service returned an empty audio payload.');

  const result: VoiceSynthesisResult = {
    url: URL.createObjectURL(blob),
    engineName: data.engine_name || 'Voice Sidecar',
    tierUsed: data.tier_used || tier,
    durationSec: data.duration_sec,
  };
  rememberResult(key, result);
  return result;
}

export function cadenceForTurn(nextAction?: string): VoiceCadence {
  if (nextAction === 'EMERGENCY') return 'clinical_instruction';
  if (nextAction === 'CLARIFY') return 'warm_dialogue';
  return 'calm_advisory';
}

export function hasBengaliScript(text: string): boolean {
  return /[\u0980-\u09FF]/.test(text);
}
