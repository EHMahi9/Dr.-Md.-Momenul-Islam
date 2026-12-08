import React, { useEffect, useRef, useState } from 'react';
import { Mic, MicOff, Play, ShieldAlert, ShieldCheck, Square, Volume2, X } from 'lucide-react';
import {
  SYNTHETIC_TRIBUTE_LABEL,
  VoiceHealth,
  clearActiveAudio,
  fetchPrototypeAudioUrl,
  registerActiveAudio,
} from '../services/voiceClient';

interface VoiceStudioModalProps {
  isOpen: boolean;
  onClose: () => void;
  voiceHealth: VoiceHealth | null;
  voiceOnline: boolean;
  onVoiceTranscriptSubmit: (transcript: string) => void;
}

type ClipKey = 'orig' | 'bench_01' | 'bench_02' | 'bench_03';

interface DemoClip {
  key: ClipKey;
  filename: 'ref_father_golden_a.mp3' | 'bench_01.mp3' | 'bench_02.mp3' | 'bench_03.mp3';
  kind: 'original' | 'synthetic';
  badge: string;
  title: string;
  subtitle: string;
}

const DEMO_CLIPS: DemoClip[] = [
  {
    key: 'orig',
    filename: 'ref_father_golden_a.mp3',
    kind: 'original',
    badge: 'Authentic Original Recording · Sim 0.946',
    title: 'Dr. Md. Momenul Islam — Original Interview Audio',
    subtitle: 'Verified pure historical interview recording (separate from AI synthesis)',
  },
  {
    key: 'bench_01',
    filename: 'bench_01.mp3',
    kind: 'synthetic',
    badge: 'IndicF5 Tribute · Sim 0.938',
    title: 'বাচ্চার জ্বর হলে কোন তাপমাত্রায় চিকিৎসকের পরামর্শ নেওয়া উচিত?',
    subtitle: 'AI Synthetic Voice Tribute — Pediatric Fever Advisory',
  },
  {
    key: 'bench_02',
    filename: 'bench_02.mp3',
    kind: 'synthetic',
    badge: 'IndicF5 Emergency · Sim 0.916',
    title: 'যদি তীব্র বুকে ব্যথা বা শ্বাসকষ্ট দেখা দেয়... বা ৯৯৯ এ কল করুন।',
    subtitle: 'AI Synthetic Voice Tribute — Red-Flag 999 Emergency Triage',
  },
  {
    key: 'bench_03',
    filename: 'bench_03.mp3',
    kind: 'synthetic',
    badge: 'Mandatory Attribution Intro · Sim 0.909',
    title: 'আমি ড. মোমেনুল ইসলামের ভয়েস মডেলের একটি কৃত্রিম বুদ্ধিমত্তা সংস্করণ।',
    subtitle: 'Shari’ah Governance Disclosure Statement',
  },
];

interface BrowserSpeechRecognition {
  lang: string;
  interimResults: boolean;
  onresult: ((ev: { results?: ArrayLike<ArrayLike<{ transcript?: string }>> }) => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort?: () => void;
}

export const VoiceStudioModal: React.FC<VoiceStudioModalProps> = ({
  isOpen,
  onClose,
  voiceHealth,
  voiceOnline,
  onVoiceTranscriptSubmit,
}) => {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const clipAbortRef = useRef<AbortController | null>(null);
  const recognitionRef = useRef<BrowserSpeechRecognition | null>(null);

  const [activeClip, setActiveClip] = useState<ClipKey | null>(null);
  const [loadingClip, setLoadingClip] = useState<ClipKey | null>(null);
  const [statusMsg, setStatusMsg] = useState<string>(
    'Compare authentic interview audio vs verified IndicF5 tribute or speak your question'
  );
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [listening, setListening] = useState(false);

  useEffect(() => {
    if (!isOpen) {
      clipAbortRef.current?.abort();
      clipAbortRef.current = null;
      if (audioRef.current) {
        audioRef.current.pause();
        clearActiveAudio(audioRef.current);
      }
      const rec = recognitionRef.current;
      if (rec) {
        rec.onresult = null;
        rec.onerror = null;
        rec.onend = null;
        try {
          rec.abort ? rec.abort() : rec.stop();
        } catch {
          // ignore recognition cleanup error
        }
        recognitionRef.current = null;
      }
      setListening(false);
      setLoadingClip(null);
      setActiveClip(null);
      setErrorMsg(null);
    }
  }, [isOpen]);

  if (!isOpen) return null;

  const stopAudio = () => {
    clipAbortRef.current?.abort();
    clipAbortRef.current = null;
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
      clearActiveAudio(audioRef.current);
    }
    setActiveClip(null);
  };

  const playClip = async (clip: DemoClip) => {
    setErrorMsg(null);
    if (activeClip === clip.key) {
      stopAudio();
      return;
    }
    clipAbortRef.current?.abort();
    const ctrl = new AbortController();
    clipAbortRef.current = ctrl;
    setLoadingClip(clip.key);
    try {
      const url = await fetchPrototypeAudioUrl(clip.filename, clip.kind, ctrl.signal);
      if (ctrl.signal.aborted) return;
      if (!audioRef.current) {
        audioRef.current = new Audio();
      }
      const aud = audioRef.current;
      registerActiveAudio(aud, () => setActiveClip(null));
      aud.pause();
      aud.src = url;
      aud.onended = () => {
        clearActiveAudio(aud);
        setActiveClip(null);
      };
      await aud.play();
      setActiveClip(clip.key);
      setStatusMsg(clip.title);
    } catch (err: unknown) {
      const e = err as { name?: string; message?: string };
      if (e?.name === 'AbortError') return;
      setErrorMsg(e?.message || 'Voice sidecar is offline — text clinical chat remains active.');
    } finally {
      if (clipAbortRef.current === ctrl) {
        clipAbortRef.current = null;
      }
      setLoadingClip(null);
    }
  };

  const toggleMic = () => {
    setErrorMsg(null);
    const win = window as unknown as {
      SpeechRecognition?: new () => BrowserSpeechRecognition;
      webkitSpeechRecognition?: new () => BrowserSpeechRecognition;
    };
    const SR = win.SpeechRecognition || win.webkitSpeechRecognition;
    if (!SR) {
      setErrorMsg(
        'Browser speech recognition is unavailable in this browser. Close modal and type Bangla, Banglish, or English directly.'
      );
      return;
    }
    if (listening && recognitionRef.current) {
      recognitionRef.current.stop();
      setListening(false);
      return;
    }
    const rec = new SR();
    rec.lang = 'bn-BD';
    rec.interimResults = false;
    rec.onresult = (ev) => {
      const transcript = ev.results?.[0]?.[0]?.transcript?.trim();
      setListening(false);
      if (transcript) {
        onClose();
        onVoiceTranscriptSubmit(transcript);
      }
    };
    rec.onerror = (ev) => {
      setListening(false);
      setErrorMsg(`Microphone error: ${ev.error || 'permission denied or unavailable'}.`);
    };
    rec.onend = () => setListening(false);
    recognitionRef.current = rec;
    setListening(true);
    setStatusMsg('Listening in Bangla / English… speak your clinical question');
    rec.start();
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/65 backdrop-blur-sm p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="voice-studio-title"
    >
      <div className="w-full max-w-xl rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 shadow-2xl p-5 sm:p-6 space-y-4 max-h-[90vh] overflow-y-auto">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2
              id="voice-studio-title"
              className="text-base font-bold text-stone-900 dark:text-slate-100 flex items-center gap-2"
            >
              <Volume2 className="w-4 h-4 text-teal-700 dark:text-teal-400" />
              <span>Two-Way Voice &amp; Provenance Studio</span>
            </h2>
            <p className="text-xs text-stone-500 dark:text-slate-400 mt-0.5">
              Routes spoken input through identical safety, retrieval &amp; abstention guardrails.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close voice studio"
            className="p-1.5 rounded-lg border border-stone-200 dark:border-slate-700 text-stone-500 dark:text-slate-400 hover:text-stone-900 dark:hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Pulsing Voice Orb */}
        <div className="flex flex-col items-center gap-3 py-3 rounded-xl bg-stone-50 dark:bg-slate-950/60 border border-stone-200/80 dark:border-slate-800 px-4">
          <div
            className={`w-20 h-20 rounded-full flex items-center justify-center text-white shadow-lg transition-transform ${
              activeClip || listening
                ? 'bg-gradient-to-br from-teal-400 to-teal-700 ring-8 ring-teal-500/20 animate-pulse scale-105'
                : 'bg-gradient-to-br from-teal-600 to-teal-800 ring-4 ring-teal-500/10'
            }`}
          >
            <Mic className="w-8 h-8" />
          </div>
          <div className="text-center space-y-1">
            <p className="text-xs sm:text-sm font-semibold text-stone-900 dark:text-slate-100 px-2">
              {statusMsg}
            </p>
            <div className="inline-flex items-center gap-1.5 text-[11px] text-teal-800 dark:text-teal-300">
              <ShieldCheck className="w-3.5 h-3.5" />
              <span>
                {voiceOnline
                  ? `${SYNTHETIC_TRIBUTE_LABEL} · F0 ${voiceHealth?.signature_f0_hz ?? 136.75} Hz`
                  : 'Voice sidecar offline · Text clinical retrieval remains active'}
              </span>
            </div>
          </div>
        </div>

        {errorMsg && (
          <div
            role="alert"
            className="text-xs text-rose-800 dark:text-rose-200 bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-900 rounded-lg px-3 py-2 flex items-center gap-2"
          >
            <ShieldAlert className="w-4 h-4 flex-shrink-0" />
            <span>{errorMsg}</span>
          </div>
        )}

        {/* Provenance & Benchmark Comparison Clips */}
        <div className="space-y-2">
          <p className="text-[11px] font-bold uppercase tracking-wider text-stone-500 dark:text-slate-400">
            Instant Audio Provenance Audit (Original vs IndicF5 Tribute)
          </p>
          <div className="grid gap-2">
            {DEMO_CLIPS.map((clip) => {
              const isThisPlaying = activeClip === clip.key;
              const isThisLoading = loadingClip === clip.key;
              return (
                <button
                  key={clip.key}
                  type="button"
                  onClick={() => playClip(clip)}
                  disabled={!voiceOnline || isThisLoading}
                  className={`w-full text-left p-3 rounded-xl border transition-all flex items-center justify-between gap-3 disabled:opacity-50 disabled:cursor-not-allowed ${
                    isThisPlaying
                      ? 'bg-teal-50 dark:bg-teal-950/40 border-teal-400 dark:border-teal-600'
                      : 'bg-white dark:bg-slate-800/60 border-stone-200 dark:border-slate-700 hover:border-teal-400'
                  }`}
                >
                  <div className="min-w-0">
                    <span
                      className={`inline-block text-[10px] font-bold uppercase tracking-wide px-2 py-0.5 rounded-full mb-1 ${
                        clip.kind === 'original'
                          ? 'bg-amber-100 dark:bg-amber-950/60 text-amber-800 dark:text-amber-300'
                          : 'bg-teal-100 dark:bg-teal-950/60 text-teal-800 dark:text-teal-300'
                      }`}
                    >
                      {clip.badge}
                    </span>
                    <div className="text-xs font-semibold text-stone-900 dark:text-slate-100 truncate">
                      {clip.title}
                    </div>
                    <div className="text-[11px] text-stone-500 dark:text-slate-400">{clip.subtitle}</div>
                  </div>
                  <span className="w-8 h-8 rounded-full flex items-center justify-center bg-teal-700 text-white flex-shrink-0">
                    {isThisPlaying ? <Square className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5 translate-x-[1px]" />}
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {/* Footer Actions */}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-stone-200 dark:border-slate-800">
          <button
            type="button"
            onClick={toggleMic}
            className={`inline-flex items-center gap-2 px-3.5 py-2 rounded-xl text-xs font-semibold border transition-colors ${
              listening
                ? 'bg-rose-600 text-white border-rose-600'
                : 'bg-teal-700 text-white border-teal-700 hover:bg-teal-800'
            }`}
          >
            {listening ? <MicOff className="w-3.5 h-3.5" /> : <Mic className="w-3.5 h-3.5" />}
            <span>{listening ? 'Stop Listening' : 'Speak Question (Mic)'}</span>
          </button>

          <button
            type="button"
            onClick={onClose}
            className="px-3.5 py-2 rounded-xl text-xs font-semibold border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800 text-stone-700 dark:text-slate-200 hover:bg-stone-100 dark:hover:bg-slate-700"
          >
            Return to Text Chat
          </button>
        </div>
      </div>
    </div>
  );
};
