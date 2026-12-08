import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Loader2, Pause, Play, RotateCcw, ShieldCheck, Volume2 } from 'lucide-react';
import {
  SYNTHETIC_TRIBUTE_LABEL,
  VoiceCadence,
  VoiceTier,
  clearActiveAudio,
  clipSpeakableText,
  hasBengaliScript,
  isVoiceCached,
  registerActiveAudio,
  synthesizeVoiceUrl,
} from '../services/voiceClient';

export interface AudioPlayButtonProps {
  text: string;
  cadence?: VoiceCadence;
  variant?: 'compact' | 'block';
  voiceOnline?: boolean;
  className?: string;
}

type PlayerState = 'idle' | 'loading' | 'playing' | 'paused' | 'error';

const ICON_BTN =
  'inline-flex items-center justify-center rounded-full border transition-colors ' +
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500 focus-visible:ring-offset-1 ' +
  'disabled:opacity-50 disabled:cursor-not-allowed';

export const AudioPlayButton: React.FC<AudioPlayButtonProps> = ({
  text,
  cadence = 'calm_advisory',
  variant = 'block',
  voiceOnline = true,
  className = '',
}) => {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const loadedKeyRef = useRef<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  const [tier, setTier] = useState<VoiceTier>('openvoice');
  const [state, setState] = useState<PlayerState>('idle');
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState(0);
  const [duration, setDuration] = useState(0);
  const [engineLabel, setEngineLabel] = useState<string | null>(null);
  const [elapsedSec, setElapsedSec] = useState(0);

  const { text: cleanText, truncated } = useMemo(() => clipSpeakableText(text, 750), [text]);
  const hasText = cleanText.length > 0;
  const isBangla = hasBengaliScript(cleanText);
  const activeKey = `${tier}::${cadence}::${cleanText}`;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      const audio = audioRef.current;
      if (audio) {
        audio.pause();
        audio.src = '';
        clearActiveAudio(audio);
      }
    };
  }, []);

  useEffect(() => {
    if (state !== 'loading') {
      setElapsedSec(0);
      return;
    }
    const t0 = Date.now();
    const iv = window.setInterval(() => {
      if (mountedRef.current) {
        setElapsedSec(Math.floor((Date.now() - t0) / 1000));
      }
    }, 500);
    return () => window.clearInterval(iv);
  }, [state]);

  const resetAudioElement = useCallback(() => {
    abortRef.current?.abort();
    const audio = audioRef.current;
    if (audio) {
      audio.pause();
      audio.src = '';
      clearActiveAudio(audio);
    }
    audioRef.current = null;
    loadedKeyRef.current = null;
    setProgress(0);
    setDuration(0);
    setState('idle');
    setError(null);
  }, []);

  const ensureAudio = useCallback(async (): Promise<HTMLAudioElement> => {
    if (audioRef.current && loadedKeyRef.current === activeKey) {
      return audioRef.current;
    }

    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;

    setState('loading');
    setError(null);

    const res = await synthesizeVoiceUrl(cleanText, cadence, tier, { signal: ctrl.signal });
    if (!mountedRef.current || ctrl.signal.aborted) throw new Error('unmounted');

    loadedKeyRef.current = activeKey;
    setEngineLabel(res.engineName);
    if (res.durationSec) setDuration(res.durationSec);

    const audio = new Audio(res.url);
    audio.preload = 'auto';
    audio.addEventListener('timeupdate', () => {
      if (!mountedRef.current) return;
      const d = Number.isFinite(audio.duration) ? audio.duration : 0;
      setDuration(d);
      setProgress(d > 0 ? audio.currentTime / d : 0);
    });
    audio.addEventListener('loadedmetadata', () => {
      if (mountedRef.current && Number.isFinite(audio.duration)) setDuration(audio.duration);
    });
    audio.addEventListener('ended', () => {
      clearActiveAudio(audio);
      if (mountedRef.current) {
        setState('idle');
        setProgress(0);
      }
    });
    audio.addEventListener('error', () => {
      clearActiveAudio(audio);
      if (mountedRef.current) {
        setState('error');
        setError('Playback failed in this browser.');
      }
    });

    audioRef.current = audio;
    return audio;
  }, [activeKey, cleanText, cadence, tier]);

  const handlePlayPause = useCallback(async () => {
    if (!voiceOnline) return;
    try {
      if (state === 'playing') {
        audioRef.current?.pause();
        setState('paused');
        return;
      }
      const audio = await ensureAudio();
      registerActiveAudio(audio, () => {
        if (mountedRef.current) {
          setState('idle');
          setProgress(0);
        }
      });
      if (audio.paused && audio.currentTime > 0 && !audio.ended) {
        await audio.play();
        setState('playing');
        return;
      }
      audio.currentTime = 0;
      await audio.play();
      setState('playing');
    } catch (err: unknown) {
      const e = err as { name?: string; message?: string };
      if (e?.message === 'unmounted' || e?.name === 'AbortError') return;
      setState('error');
      setError(e?.message || 'Unable to synthesize voice tribute right now.');
    }
  }, [state, ensureAudio, voiceOnline]);

  const handleRestart = useCallback(async () => {
    if (!voiceOnline) return;
    try {
      const audio = await ensureAudio();
      registerActiveAudio(audio, () => {
        if (mountedRef.current) {
          setState('idle');
          setProgress(0);
        }
      });
      audio.currentTime = 0;
      await audio.play();
      setState('playing');
    } catch (err: unknown) {
      const e = err as { name?: string; message?: string };
      if (e?.message === 'unmounted' || e?.name === 'AbortError') return;
      setState('error');
      setError(e?.message || 'Unable to synthesize voice tribute right now.');
    }
  }, [ensureAudio, voiceOnline]);

  const handleStop = useCallback(() => {
    abortRef.current?.abort();
    const audio = audioRef.current;
    if (audio) {
      audio.pause();
      audio.currentTime = 0;
      clearActiveAudio(audio);
    }
    setState('idle');
    setProgress(0);
  }, []);

  const isLoading = state === 'loading';
  const isPlaying = state === 'playing';
  const cached = isVoiceCached(cleanText, cadence, tier);

  if (!hasText) return null;

  if (variant === 'compact') {
    return (
      <div className={`inline-flex items-center gap-2 ${className}`}>
        <button
          type="button"
          onClick={handlePlayPause}
          disabled={!voiceOnline || isLoading}
          aria-label={isPlaying ? 'Pause spoken response' : 'Play spoken response'}
          title={SYNTHETIC_TRIBUTE_LABEL}
          className={`${ICON_BTN} w-8 h-8 bg-teal-50 dark:bg-teal-950/50 border-teal-200 dark:border-teal-800 text-teal-800 dark:text-teal-200 hover:bg-teal-100 dark:hover:bg-teal-900/60`}
        >
          {isLoading ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
          ) : isPlaying ? (
            <Pause className="w-3.5 h-3.5" />
          ) : (
            <Volume2 className="w-3.5 h-3.5" />
          )}
        </button>
        <span className="text-[10px] text-stone-400 dark:text-slate-500 italic">AI voice tribute</span>
      </div>
    );
  }

  return (
    <div
      className={`border rounded-xl p-3 space-y-2.5 transition-colors ${
        state === 'error'
          ? 'bg-rose-50/70 dark:bg-rose-950/30 border-rose-200 dark:border-rose-900'
          : 'bg-teal-50/50 dark:bg-slate-800/70 border-teal-200 dark:border-teal-900/70'
      } ${className}`}
    >
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={handlePlayPause}
          disabled={!voiceOnline || isLoading}
          aria-label={isPlaying ? 'Pause spoken response' : 'Play spoken response'}
          className={`${ICON_BTN} w-9 h-9 bg-white dark:bg-slate-900 border-teal-300 dark:border-teal-700 text-teal-800 dark:text-teal-300 hover:bg-teal-100 dark:hover:bg-teal-950 shadow-sm flex-shrink-0`}
        >
          {isLoading ? (
            <Loader2 className="w-4 h-4 animate-spin" />
          ) : isPlaying ? (
            <Pause className="w-4 h-4" />
          ) : (
            <Play className="w-4 h-4 translate-x-[1px]" />
          )}
        </button>

        <div className="flex-1 min-w-0 space-y-1">
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <span className="flex items-center gap-1.5 text-xs font-semibold text-teal-900 dark:text-teal-200">
              <Volume2 className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400 flex-shrink-0" />
              <span>
                {!voiceOnline
                  ? 'Voice Sidecar Offline (Text Mode Active)'
                  : isLoading
                    ? `Synthesizing Father voice (${elapsedSec}s)…`
                    : isPlaying
                      ? 'Speaking (AI Voice Tribute)…'
                      : state === 'paused'
                        ? 'Paused'
                        : 'Listen in Father Voice Tribute'}
              </span>
            </span>
            <span className="text-[10px] font-mono text-stone-500 dark:text-slate-400 flex-shrink-0">
              {truncated ? 'concise excerpt · ' : ''}
              {engineLabel ? `${engineLabel} · ` : ''}
              {duration > 0 ? `${duration.toFixed(1)}s` : cached ? 'cached' : '24 kHz'}
            </span>
          </div>

          <div
            className="h-1 w-full rounded-full bg-teal-100 dark:bg-slate-700 overflow-hidden"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(progress * 100)}
            aria-label="Voice playback progress"
          >
            <div
              className="h-full bg-teal-600 dark:bg-teal-400 transition-[width] duration-150 ease-linear"
              style={{ width: `${Math.min(100, Math.round(progress * 100))}%` }}
            />
          </div>

          {error && (
            <p className="text-[11px] text-rose-800 dark:text-rose-300 leading-snug" role="alert">
              {error}
            </p>
          )}
        </div>

        <div className="flex items-center gap-1 flex-shrink-0">
          <button
            type="button"
            onClick={handleRestart}
            disabled={!voiceOnline || isLoading}
            aria-label="Restart spoken response"
            className={`${ICON_BTN} w-7 h-7 bg-white dark:bg-slate-900 border-stone-200 dark:border-slate-700 text-stone-500 dark:text-slate-300 hover:bg-stone-100 dark:hover:bg-slate-800`}
          >
            <RotateCcw className="w-3 h-3" />
          </button>
          <button
            type="button"
            onClick={handleStop}
            disabled={state === 'idle'}
            aria-label="Stop spoken response"
            className={`${ICON_BTN} w-7 h-7 bg-white dark:bg-slate-900 border-stone-200 dark:border-slate-700 text-stone-500 dark:text-slate-300 hover:bg-stone-100 dark:hover:bg-slate-800`}
          >
            <span className="block w-2.5 h-2.5 bg-stone-500 dark:bg-slate-300 rounded-[2px]" />
          </button>
        </div>
      </div>

      {/* Mandatory Shari'ah attribution disclaimer + engine selector */}
      <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-teal-200/70 dark:border-slate-700">
        <div className="flex items-center gap-1.5">
          <ShieldCheck className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400 flex-shrink-0" />
          <p className="text-[10px] leading-snug text-teal-900/80 dark:text-slate-300">
            {SYNTHETIC_TRIBUTE_LABEL}
            <span className="text-teal-800/60 dark:text-slate-400"> · AI-generated, not a real person</span>
          </p>
        </div>
        <div className="flex items-center gap-1 text-[10px]">
          <button
            type="button"
            disabled={isLoading}
            onClick={() => {
              if (tier !== 'openvoice') {
                resetAudioElement();
                setTier('openvoice');
              }
            }}
            className={`px-2 py-0.5 rounded-full border font-medium transition-colors ${
              tier === 'openvoice'
                ? 'bg-teal-700 text-white border-teal-700'
                : 'bg-white dark:bg-slate-900 text-stone-600 dark:text-slate-300 border-stone-200 dark:border-slate-700 hover:border-teal-400'
            }`}
          >
            OpenVoice (~3s)
          </button>
          {isBangla && (
            <button
              type="button"
              disabled={isLoading}
              onClick={() => {
                if (tier !== 'indicf5') {
                  resetAudioElement();
                  setTier('indicf5');
                }
              }}
              className={`px-2 py-0.5 rounded-full border font-medium transition-colors ${
                tier === 'indicf5'
                  ? 'bg-teal-700 text-white border-teal-700'
                  : 'bg-white dark:bg-slate-900 text-stone-600 dark:text-slate-300 border-stone-200 dark:border-slate-700 hover:border-teal-400'
              }`}
            >
              IndicF5 Clone
            </button>
          )}
          <button
            type="button"
            disabled={isLoading}
            onClick={() => {
              if (tier !== 'tier3') {
                resetAudioElement();
                setTier('tier3');
              }
            }}
            className={`px-2 py-0.5 rounded-full border font-medium transition-colors ${
              tier === 'tier3'
                ? 'bg-teal-700 text-white border-teal-700'
                : 'bg-white dark:bg-slate-900 text-stone-600 dark:text-slate-300 border-stone-200 dark:border-slate-700 hover:border-teal-400'
            }`}
          >
            Formant (0.2s)
          </button>
        </div>
      </div>
    </div>
  );
};

export default AudioPlayButton;
