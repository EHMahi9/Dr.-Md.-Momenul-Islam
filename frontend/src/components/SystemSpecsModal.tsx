import React from 'react';
import { Cpu, Database, ShieldCheck, Volume2, X } from 'lucide-react';
import { HealthResponse } from '../types';
import { VoiceHealth } from '../services/voiceClient';

interface SystemSpecsModalProps {
  isOpen: boolean;
  onClose: () => void;
  health: HealthResponse | null;
  voiceHealth: VoiceHealth | null;
}

export const SystemSpecsModal: React.FC<SystemSpecsModalProps> = ({
  isOpen,
  onClose,
  health,
  voiceHealth,
}) => {
  if (!isOpen) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/65 backdrop-blur-sm p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="specs-modal-title"
    >
      <div className="w-full max-w-xl rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 shadow-2xl p-5 sm:p-6 space-y-4 max-h-[90vh] overflow-y-auto">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2
              id="specs-modal-title"
              className="text-base font-bold text-stone-900 dark:text-slate-100"
            >
              Locked System Specs &amp; Governance
            </h2>
            <p className="text-xs text-stone-500 dark:text-slate-400 mt-0.5">
              100% Free ($0/mo) Self-Hosted Clinical RAG + Decoupled Voice Sidecar
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close system specs"
            className="p-1.5 rounded-lg border border-stone-200 dark:border-slate-700 text-stone-500 dark:text-slate-400 hover:text-stone-900 dark:hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="rounded-xl border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800/60 p-3.5 space-y-2">
          <div className="flex items-center gap-2 text-xs font-bold text-stone-900 dark:text-slate-100">
            <Cpu className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>Locked Retrieval Baseline (Candidate B)</span>
          </div>
          <div className="flex flex-wrap gap-2 text-[11px] font-mono text-stone-600 dark:text-slate-300">
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              Strategy: {health?.retrieval_strategy ?? 'STRATEGY_5_DUAL_TOPICAL_LEXICAL_ANCHOR'}
            </span>
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              Corpus: {health?.active_corpus_chunks ?? 119} NHS OGL v3.0 chunks
            </span>
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              Generation: {health?.generation_enabled ? 'ENABLED' : 'DISABLED (Evidence-Only)'}
            </span>
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              Environment: {health?.environment ?? 'production'}
            </span>
          </div>
        </div>

        <div className="rounded-xl border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800/60 p-3.5 space-y-1.5">
          <div className="flex items-center gap-2 text-xs font-bold text-stone-900 dark:text-slate-100">
            <Volume2 className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>Voice Sidecar &amp; Ethical Provenance</span>
          </div>
          <p className="text-xs text-stone-600 dark:text-slate-300 leading-relaxed">
            {voiceHealth
              ? `Connected (${voiceHealth.active_tier_mode || 'tier1_neural_clone'} · F0 ${voiceHealth.signature_f0_hz} Hz · ${
                  voiceHealth.tier1_local_openvoice_configured ? 'OpenVoiceV2 + ' : ''
                }${voiceHealth.tier1_local_indicf5_configured ? 'IndicF5-Local' : 'Formant'}).`
              : 'Voice sidecar is currently offline; clinical text retrieval & safety gates operate independently.'}{' '}
            Every synthetic audio stream enforces{' '}
            <code className="text-[11px] bg-white dark:bg-slate-900 px-1 py-0.5 rounded border border-stone-200 dark:border-slate-700">
              X-AI-Synthetic-Attribution
            </code>{' '}
            so AI tribute speech is always distinguished from original recordings.
          </p>
        </div>

        <div className="rounded-xl border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800/60 p-3.5 space-y-1.5">
          <div className="flex items-center gap-2 text-xs font-bold text-stone-900 dark:text-slate-100">
            <Database className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>Dual-Mode Roadmap &amp; Safety Scope</span>
          </div>
          <p className="text-xs text-stone-600 dark:text-slate-300 leading-relaxed">
            <strong>Understand Health</strong> queries the live 14-topic NHS OGL v3.0 corpus via{' '}
            <code>POST /api/v1/chat</code> with pre-retrieval crisis/diagnosis gating and honest abstention.{' '}
            <strong>Learn Medicine (Surgical Viva)</strong> is shown as an interactive curriculum preview while LLM
            viva grading remains disabled in $0 evidence-only mode.
          </p>
        </div>

        <div className="flex items-center justify-between pt-2 border-t border-stone-200 dark:border-slate-800 text-[11px] text-stone-500 dark:text-slate-400">
          <span className="inline-flex items-center gap-1.5">
            <ShieldCheck className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400" />
            <span>Zero paid APIs · $0/mo local Docker + PG16 TLS</span>
          </span>
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1.5 rounded-lg bg-teal-700 text-white font-semibold text-xs hover:bg-teal-800"
          >
            Done
          </button>
        </div>
      </div>
    </div>
  );
};
