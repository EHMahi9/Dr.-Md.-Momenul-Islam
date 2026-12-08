import React from 'react';
import { Activity, Info, Menu, Plus, Volume2 } from 'lucide-react';
import { HealthResponse, ProductMode } from '../types';

interface HeaderProps {
  health: HealthResponse | null;
  productMode: ProductMode;
  voiceOnline: boolean;
  hasMessages: boolean;
  onToggleSidebar: () => void;
  onNewQuestion: () => void;
  onOpenSpecs: () => void;
  onOpenVoiceStudio: () => void;
}

export const Header: React.FC<HeaderProps> = ({
  health,
  productMode,
  voiceOnline,
  hasMessages,
  onToggleSidebar,
  onNewQuestion,
  onOpenSpecs,
  onOpenVoiceStudio,
}) => {
  return (
    <header className="bg-white/90 dark:bg-slate-900/90 backdrop-blur-md border-b border-stone-200/80 dark:border-slate-800 sticky top-0 z-20 transition-colors">
      <div className="max-w-4xl mx-auto h-14 px-3 sm:px-5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2.5 min-w-0">
          <button
            type="button"
            onClick={onToggleSidebar}
            aria-label="Toggle sidebar"
            className="p-2 rounded-lg text-stone-600 dark:text-slate-300 hover:bg-stone-100 dark:hover:bg-slate-800 transition-colors"
          >
            <Menu className="w-4 h-4" />
          </button>

          <div className="flex items-center gap-2 min-w-0">
            <div
              className={`w-7 h-7 rounded-lg text-white flex items-center justify-center flex-shrink-0 ${
                productMode === 'viva' ? 'bg-indigo-600' : 'bg-teal-700'
              }`}
            >
              <Activity className="w-3.5 h-3.5" />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h1 className="text-sm font-semibold text-stone-900 dark:text-slate-100 tracking-tight truncate">
                  Dr. Md. Momenul Islam
                </h1>
                <span
                  title={health ? 'NHS Clinical Retrieval Ready' : 'Connecting to Retrieval Service'}
                  className={`inline-flex items-center gap-1 text-[11px] font-medium px-2 py-0.5 rounded-full ${
                    health
                      ? 'bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300'
                      : 'bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300'
                  }`}
                >
                  <span
                    className={`w-1.5 h-1.5 rounded-full ${
                      health ? 'bg-emerald-500' : 'bg-amber-500 animate-pulse'
                    }`}
                  />
                  <span className="hidden sm:inline">{health ? 'Ready' : 'Connecting'}</span>
                </span>
              </div>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1.5 flex-shrink-0">
          {hasMessages && (
            <button
              type="button"
              onClick={onNewQuestion}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-stone-700 dark:text-slate-200 hover:bg-stone-100 dark:hover:bg-slate-800 border border-stone-200 dark:border-slate-700 transition-colors"
              title="Start a new question"
            >
              <Plus className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">New</span>
            </button>
          )}

          <button
            type="button"
            onClick={onOpenSpecs}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium text-stone-600 dark:text-slate-300 hover:bg-stone-100 dark:hover:bg-slate-800 border border-stone-200/80 dark:border-slate-700 transition-colors"
            title="Covered NHS topics & architecture specs"
          >
            <Info className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400" />
            <span className="hidden sm:inline">Topics &amp; Specs</span>
          </button>

          <button
            type="button"
            onClick={onOpenVoiceStudio}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-teal-700 hover:bg-teal-800 text-white transition-colors"
            title="Father Voice Tribute & Audio Provenance Studio"
          >
            <Volume2 className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">Voice</span>
            {voiceOnline && <span className="w-1.5 h-1.5 rounded-full bg-emerald-300" />}
          </button>
        </div>
      </div>
    </header>
  );
};
export default Header;
