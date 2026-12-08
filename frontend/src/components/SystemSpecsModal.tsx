import React from 'react';
import { BookOpen, Cpu, Database, Volume2, X } from 'lucide-react';
import { HealthResponse } from '../types';
import { VoiceHealth } from '../services/voiceClient';
import { ACTIVE_NHS_TOPICS } from '../i18n';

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
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 backdrop-blur-sm p-4"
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
              Covered Topics &amp; System Architecture
            </h2>
            <p className="text-xs text-stone-500 dark:text-slate-400 mt-0.5">
              Evidence-only NHS retrieval with strict pre-retrieval safety gates ($0/mo hosted)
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
            <BookOpen className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>14 Active NHS First-Aid Topics</span>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {ACTIVE_NHS_TOPICS.map((topic) => (
              <span
                key={topic}
                className="text-[11px] px-2 py-0.5 rounded-full bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 text-stone-700 dark:text-slate-300"
              >
                {topic}
              </span>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800/60 p-3.5 space-y-2">
          <div className="flex items-center gap-2 text-xs font-bold text-stone-900 dark:text-slate-100">
            <Cpu className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>Retrieval Engine &amp; Evidence Contract</span>
          </div>
          <div className="flex flex-wrap gap-2 text-[11px] font-mono text-stone-600 dark:text-slate-300">
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              {health?.retrieval_strategy ?? 'STRATEGY_5_DUAL_TOPICAL_LEXICAL_ANCHOR'}
            </span>
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              {health?.active_corpus_chunks ?? 119} NHS OGL v3.0 chunks
            </span>
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              Mode: {health?.generation_enabled ? 'LLM Grounded' : 'Evidence-Only Extractive'}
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
              : 'Voice sidecar is offline; clinical text retrieval and safety gates operate independently.'}{' '}
            Synthetic streams always carry <code>X-AI-Synthetic-Attribution</code>.
          </p>
        </div>

        <div className="rounded-xl border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800/60 p-3.5 space-y-1">
          <div className="flex items-center gap-2 text-xs font-bold text-stone-900 dark:text-slate-100">
            <Database className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>Surgical Viva Separation</span>
          </div>
          <p className="text-xs text-stone-600 dark:text-slate-300 leading-relaxed">
            Learn Medicine (Surgical Viva) separates Dr. Md. Momenul Islam&apos;s ward notes from textbooks.
            Interactive viva grading is paused while running in $0 evidence-only mode.
          </p>
        </div>
      </div>
    </div>
  );
};
export default SystemSpecsModal;
