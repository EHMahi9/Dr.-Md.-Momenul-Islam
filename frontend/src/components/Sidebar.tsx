import React from 'react';
import {
  Activity,
  BookOpen,
  Moon,
  Plus,
  ShieldAlert,
  SlidersHorizontal,
  Stethoscope,
  Sun,
  Volume2,
  X,
} from 'lucide-react';
import { ProductMode, ThemeMode } from '../types';

export interface QuickScenarioItem {
  id: string;
  title: string;
  meta: string;
  tag: string;
  query: string;
  kind?: 'chat' | 'voice_audit';
}

export const QUICK_SCENARIOS: QuickScenarioItem[] = [
  {
    id: 'burns',
    title: 'How to treat a minor burn with cool running water?',
    meta: 'NHS Grounded · English',
    tag: 'Evidence',
    query: 'How to treat a minor burn with cool running water?',
  },
  {
    id: 'fever',
    title: 'বাচ্চার জ্বর হলে কখন ১১১ কল করব?',
    meta: 'Native Bangla · Fever Protocol',
    tag: 'বাংলা',
    query: 'বাচ্চার জ্বর হলে কখন ১১১ কল করব?',
  },
  {
    id: 'emergency',
    title: 'Severe chest pain & trouble breathing',
    meta: '999 Emergency Safety Gate',
    tag: 'Urgent',
    query: 'I have severe chest pain and cannot breathe',
  },
  {
    id: 'clarify',
    title: 'Leg pain adaptive clarification',
    meta: 'Multi-turn Disambiguation',
    tag: 'Clarify',
    query: 'I have pain in my leg',
  },
  {
    id: 'voice_audit',
    title: 'Real vs AI Voice Provenance Audit',
    meta: 'Original Clip vs IndicF5 Clone',
    tag: 'Voice',
    query: '',
    kind: 'voice_audit',
  },
];

interface SidebarProps {
  isOpen: boolean;
  onCloseMobile: () => void;
  productMode: ProductMode;
  onSelectMode: (mode: ProductMode) => void;
  onNewQuestion: () => void;
  onTriggerScenario: (item: QuickScenarioItem) => void;
  backendHealthy: boolean | null;
  voiceOnline: boolean;
  theme: ThemeMode;
  onToggleTheme: () => void;
  onOpenSpecs: () => void;
  onOpenVoiceStudio: () => void;
}

export const Sidebar: React.FC<SidebarProps> = ({
  isOpen,
  onCloseMobile,
  productMode,
  onSelectMode,
  onNewQuestion,
  onTriggerScenario,
  backendHealthy,
  voiceOnline,
  theme,
  onToggleTheme,
  onOpenSpecs,
  onOpenVoiceStudio,
}) => {
  if (!isOpen) return null;

  return (
    <>
      {/* Mobile Backdrop */}
      <div
        className="fixed inset-0 z-30 bg-slate-950/50 lg:hidden"
        onClick={onCloseMobile}
        aria-hidden="true"
      />

      <aside
        aria-label="Workspace Navigation"
        className="fixed lg:static inset-y-0 left-0 z-40 w-72 flex-shrink-0 bg-stone-100 dark:bg-slate-900 border-r border-stone-200 dark:border-slate-800 flex flex-col transition-colors shadow-xl lg:shadow-none"
      >
        {/* Brand Head */}
        <div className="px-4 py-3.5 border-b border-stone-200 dark:border-slate-800 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-8 h-8 rounded-lg bg-teal-700 text-white flex items-center justify-center flex-shrink-0 shadow-sm">
              <Stethoscope className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <div className="text-xs font-bold text-stone-900 dark:text-slate-100 truncate">
                Dr. Md. Momenul Islam
              </div>
              <div className="text-[11px] text-stone-500 dark:text-slate-400 truncate">
                Clinical Health Intelligence
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={onCloseMobile}
            aria-label="Collapse sidebar"
            className="p-1.5 rounded-lg border border-stone-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-stone-500 dark:text-slate-300 hover:text-teal-700 dark:hover:text-teal-300"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* Actions + Two-Mode Switcher */}
        <div className="p-3 space-y-2.5 border-b border-stone-200/80 dark:border-slate-800">
          <button
            type="button"
            onClick={() => {
              onNewQuestion();
              if (window.innerWidth < 1024) onCloseMobile();
            }}
            className="w-full py-2 px-3 rounded-xl border border-teal-300 dark:border-teal-800 bg-teal-50 dark:bg-teal-950/50 text-teal-800 dark:text-teal-200 text-xs font-semibold flex items-center justify-center gap-2 hover:bg-teal-100 dark:hover:bg-teal-900/60 transition-colors"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>New Question</span>
          </button>

          <div
            role="tablist"
            aria-label="Product Mode"
            className="grid grid-cols-2 gap-1 p-1 rounded-xl bg-white dark:bg-slate-950 border border-stone-200 dark:border-slate-800"
          >
            <button
              type="button"
              role="tab"
              aria-selected={productMode === 'health'}
              onClick={() => onSelectMode('health')}
              className={`rounded-lg py-1.5 px-2 text-[11px] font-semibold transition-colors flex flex-col items-center ${
                productMode === 'health'
                  ? 'bg-teal-700 text-white shadow-sm'
                  : 'text-stone-600 dark:text-slate-400 hover:text-stone-900 dark:hover:text-white'
              }`}
            >
              <span className="inline-flex items-center gap-1">
                <Activity className="w-3 h-3" />
                Health Info
              </span>
              <span className="text-[9.5px] opacity-80">Live · NHS RAG</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={productMode === 'viva'}
              onClick={() => onSelectMode('viva')}
              className={`rounded-lg py-1.5 px-2 text-[11px] font-semibold transition-colors flex flex-col items-center ${
                productMode === 'viva'
                  ? 'bg-indigo-600 text-white shadow-sm'
                  : 'text-stone-600 dark:text-slate-400 hover:text-stone-900 dark:hover:text-white'
              }`}
            >
              <span className="inline-flex items-center gap-1">
                <BookOpen className="w-3 h-3" />
                Surgical Viva
              </span>
              <span className="text-[9.5px] opacity-80">Preview</span>
            </button>
          </div>
        </div>

        {/* Scenarios */}
        <div className="flex-1 overflow-y-auto px-2.5 py-3 space-y-1">
          <div className="px-2 pb-1 text-[10px] font-bold uppercase tracking-wider text-stone-500 dark:text-slate-400">
            Guided Scenarios &amp; Voice Audit
          </div>
          {QUICK_SCENARIOS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                onTriggerScenario(item);
                if (window.innerWidth < 1024) onCloseMobile();
              }}
              className="w-full text-left px-2.5 py-2 rounded-xl border border-transparent hover:bg-white dark:hover:bg-slate-800 hover:border-stone-200 dark:hover:border-slate-700 transition-colors space-y-0.5"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-stone-800 dark:text-slate-100 truncate">
                  {item.title}
                </span>
                <span
                  className={`text-[9.5px] font-bold px-1.5 py-0.5 rounded flex-shrink-0 ${
                    item.tag === 'Urgent'
                      ? 'bg-rose-100 dark:bg-rose-950/60 text-rose-700 dark:text-rose-300'
                      : item.tag === 'Voice'
                        ? 'bg-amber-100 dark:bg-amber-950/60 text-amber-800 dark:text-amber-300'
                        : 'bg-teal-50 dark:bg-teal-950/60 text-teal-800 dark:text-teal-300'
                  }`}
                >
                  {item.tag}
                </span>
              </div>
              <div className="text-[10.5px] text-stone-500 dark:text-slate-400">{item.meta}</div>
            </button>
          ))}
        </div>

        {/* Footer Telemetry & Theme */}
        <div className="p-3 border-t border-stone-200 dark:border-slate-800 space-y-2 bg-stone-100 dark:bg-slate-900">
          <div className="px-2.5 py-2 rounded-xl bg-white dark:bg-slate-950 border border-stone-200 dark:border-slate-800 space-y-1 text-[11px]">
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5 text-stone-700 dark:text-slate-300">
                <span
                  className={`w-2 h-2 rounded-full ${
                    backendHealthy ? 'bg-emerald-500' : 'bg-amber-500'
                  }`}
                />
                <span>Clinical API</span>
              </span>
              <span className="font-mono text-[10px] text-stone-500 dark:text-slate-400">
                {backendHealthy ? 'Online' : 'Checking'}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5 text-stone-700 dark:text-slate-300">
                <span
                  className={`w-2 h-2 rounded-full ${
                    voiceOnline ? 'bg-emerald-500' : 'bg-stone-400'
                  }`}
                />
                <span>Father Voice Sidecar</span>
              </span>
              <button
                type="button"
                onClick={onOpenVoiceStudio}
                className="font-semibold text-[10px] text-teal-700 dark:text-teal-400 hover:underline inline-flex items-center gap-1"
              >
                <Volume2 className="w-3 h-3" />
                <span>{voiceOnline ? 'Studio' : 'Check'}</span>
              </button>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-1.5">
            <button
              type="button"
              onClick={onToggleTheme}
              className="py-1.5 px-2 rounded-lg border border-stone-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-[11px] font-semibold text-stone-700 dark:text-slate-200 hover:border-teal-500 flex items-center justify-center gap-1.5"
            >
              {theme === 'light' ? (
                <>
                  <Moon className="w-3.5 h-3.5" />
                  <span>Dark</span>
                </>
              ) : (
                <>
                  <Sun className="w-3.5 h-3.5" />
                  <span>Light</span>
                </>
              )}
            </button>
            <button
              type="button"
              onClick={onOpenSpecs}
              className="py-1.5 px-2 rounded-lg border border-stone-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-[11px] font-semibold text-stone-700 dark:text-slate-200 hover:border-teal-500 flex items-center justify-center gap-1.5"
            >
              <SlidersHorizontal className="w-3.5 h-3.5" />
              <span>Specs</span>
            </button>
          </div>

          <div className="flex items-center gap-1.5 px-1 text-[10px] text-stone-500 dark:text-slate-400">
            <ShieldAlert className="w-3 h-3 text-amber-600 dark:text-amber-400 flex-shrink-0" />
            <span>Not a doctor · Evidence-only retrieval</span>
          </div>
        </div>
      </aside>
    </>
  );
};
