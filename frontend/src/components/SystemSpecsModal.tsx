import React from 'react';
import { BookOpen, Cpu, Database, Volume2, X } from 'lucide-react';
import { HealthResponse } from '../types';
import { VoiceHealth } from '../services/voiceClient';
import { ACTIVE_NHS_TOPICS_LOCALIZED, SPECS_STRINGS, UiLang } from '../i18n';

interface SystemSpecsModalProps {
  isOpen: boolean;
  onClose: () => void;
  health: HealthResponse | null;
  voiceHealth: VoiceHealth | null;
  uiLang?: UiLang;
}

export const SystemSpecsModal: React.FC<SystemSpecsModalProps> = ({
  isOpen,
  onClose,
  health,
  voiceHealth,
  uiLang = 'en',
}) => {
  if (!isOpen) return null;
  const s = SPECS_STRINGS[uiLang];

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
              {s.title}
            </h2>
            <p className="text-xs text-stone-500 dark:text-slate-400 mt-0.5">
              {s.subtitle}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={s.title}
            className="p-1.5 rounded-lg border border-stone-200 dark:border-slate-700 text-stone-500 dark:text-slate-400 hover:text-stone-900 dark:hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="rounded-xl border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800/60 p-3.5 space-y-2">
          <div className="flex items-center gap-2 text-xs font-bold text-stone-900 dark:text-slate-100">
            <BookOpen className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>{s.topicsTitle}</span>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {ACTIVE_NHS_TOPICS_LOCALIZED.map((topic) => (
              <span
                key={topic.en}
                className="text-[11px] px-2 py-0.5 rounded-full bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 text-stone-700 dark:text-slate-300"
              >
                {uiLang === 'bn' ? topic.bn : topic.en}
              </span>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800/60 p-3.5 space-y-2">
          <div className="flex items-center gap-2 text-xs font-bold text-stone-900 dark:text-slate-100">
            <Cpu className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>{s.engineTitle}</span>
          </div>
          <div className="flex flex-wrap gap-2 text-[11px] font-mono text-stone-600 dark:text-slate-300">
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              {health?.retrieval_strategy ?? 'STRATEGY_5_DUAL_TOPICAL_LEXICAL_ANCHOR'}
            </span>
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              {health?.active_corpus_chunks ?? 119} {s.chunksSuffix}
            </span>
            <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
              {s.modePrefix} {health?.generation_enabled ? s.modeLlm : s.modeEvidence}
            </span>
          </div>
        </div>

        <div className="rounded-xl border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800/60 p-3.5 space-y-1.5">
          <div className="flex items-center gap-2 text-xs font-bold text-stone-900 dark:text-slate-100">
            <Volume2 className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>{s.voiceTitle}</span>
          </div>
          <p className="text-xs text-stone-600 dark:text-slate-300 leading-relaxed">
            {voiceHealth
              ? `${uiLang === 'bn' ? 'সংযুক্ত' : 'Connected'} (${voiceHealth.active_tier_mode || 'tier1_neural_clone'} · F0 ${voiceHealth.signature_f0_hz} Hz · ${
                  voiceHealth.tier1_local_openvoice_configured ? 'OpenVoiceV2 + ' : ''
                }${voiceHealth.tier1_local_indicf5_configured ? 'IndicF5-Local' : 'Formant'}).`
              : s.voiceOffline}{' '}
            <code>X-AI-Synthetic-Attribution</code>
          </p>
        </div>

        <div className="rounded-xl border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800/60 p-3.5 space-y-1">
          <div className="flex items-center gap-2 text-xs font-bold text-stone-900 dark:text-slate-100">
            <Database className="w-4 h-4 text-teal-700 dark:text-teal-400" />
            <span>{s.vivaTitle}</span>
          </div>
          <p className="text-xs text-stone-600 dark:text-slate-300 leading-relaxed">
            {s.vivaDesc}
          </p>
        </div>
      </div>
    </div>
  );
};
export default SystemSpecsModal;
