import React from 'react';
import { Activity, Info, Menu, Volume2 } from 'lucide-react';
import { HealthResponse, ProductMode } from '../types';

interface HeaderProps {
  health: HealthResponse | null;
  productMode: ProductMode;
  voiceOnline: boolean;
  onToggleSidebar: () => void;
  onOpenSpecs: () => void;
  onOpenVoiceStudio: () => void;
}

export const Header: React.FC<HeaderProps> = ({
  health,
  productMode,
  voiceOnline,
  onToggleSidebar,
  onOpenSpecs,
  onOpenVoiceStudio,
}) => {
  return (
    <header className="bg-white/95 dark:bg-slate-900/95 backdrop-blur-md border-b border-stone-200 dark:border-slate-800 sticky top-0 z-20 transition-colors">
      {/* Top Safety & Jurisdiction Strip */}
      <div
        className={`px-4 py-1.5 text-xs font-medium transition-colors ${
          productMode === 'viva'
            ? 'bg-indigo-950 text-indigo-100'
            : 'bg-teal-900 dark:bg-teal-950 text-teal-100'
        }`}
      >
        <div className="max-w-5xl mx-auto w-full flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 text-[11px] sm:text-xs truncate">
            <span className="inline-block w-2 h-2 rounded-full bg-emerald-400 animate-pulse flex-shrink-0" />
            <span className="truncate">
              {productMode === 'viva'
                ? 'Medical Education & Surgical Viva Preview • Original Notes vs Textbooks Split'
                : 'Clinical Information Prototype • NHS Evidence Retrieval'}
            </span>
          </div>
          <div className="text-[11px] text-teal-200/80 hidden md:block whitespace-nowrap">
            Not for direct medical diagnosis or emergency prescription
          </div>
        </div>
      </div>

      {/* Main Header Row */}
      <div className="max-w-5xl mx-auto px-3 sm:px-6 py-2.5 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2.5 min-w-0">
          <button
            type="button"
            onClick={onToggleSidebar}
            aria-label="Toggle workspace sidebar"
            className="p-2 rounded-lg border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800 text-stone-600 dark:text-slate-300 hover:border-teal-500 hover:text-teal-700 dark:hover:text-teal-300 transition-colors"
          >
            <Menu className="w-4 h-4" />
          </button>

          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-8 h-8 rounded-xl bg-teal-700 text-white flex items-center justify-center shadow-sm flex-shrink-0">
              <Activity className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <h1 className="text-sm sm:text-base font-semibold text-stone-900 dark:text-slate-100 tracking-tight leading-tight truncate">
                Dr. Md. Momenul Islam
              </h1>
              <p className="text-[11px] text-stone-500 dark:text-slate-400 truncate">
                Clinical Health Intelligence
              </p>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2 text-xs flex-shrink-0">
          {/* System Ready Badge */}
          <div
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border ${
              health
                ? 'bg-emerald-50 dark:bg-emerald-950/50 text-emerald-800 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800'
                : 'bg-stone-100 dark:bg-slate-800 text-stone-600 dark:text-slate-300 border-stone-200 dark:border-slate-700'
            }`}
          >
            <span
              className={`w-2 h-2 rounded-full ${
                health ? 'bg-emerald-500' : 'bg-amber-400 animate-ping'
              }`}
            />
            <span className="hidden sm:inline">{health ? 'System Ready' : 'Connecting...'}</span>
          </div>

          <button
            type="button"
            onClick={onOpenSpecs}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium text-stone-600 dark:text-slate-200 hover:text-teal-800 dark:hover:text-teal-300 bg-stone-100 dark:bg-slate-800 hover:bg-teal-50 dark:hover:bg-slate-700 border border-stone-200 dark:border-slate-700 transition-colors"
            title="View system architecture and active corpus specifications"
          >
            <Info className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400" />
            <span className="hidden sm:inline">System Specs</span>
          </button>

          <button
            type="button"
            onClick={onOpenVoiceStudio}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-teal-700 hover:bg-teal-800 text-white border border-teal-700 transition-colors shadow-sm"
            title="Open Two-Way Father Voice Tribute & Provenance Studio"
          >
            <Volume2 className="w-3.5 h-3.5" />
            <span className="hidden xs:inline sm:inline">
              {voiceOnline ? 'Live Voice Mode' : 'Voice Studio'}
            </span>
          </button>
        </div>
      </div>
    </header>
  );
};
export default Header;
