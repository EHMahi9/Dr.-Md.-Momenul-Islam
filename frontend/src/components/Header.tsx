import React from 'react';
import { Activity, Info, LogIn, Menu, Plus, UserCheck, Volume2 } from 'lucide-react';
import { HealthResponse, ProductMode, StudyQuotaStatus } from '../types';
import { ACCOUNT_STRINGS, HEADER_STRINGS, UiLang } from '../i18n';

interface HeaderProps {
  health: HealthResponse | null;
  productMode: ProductMode;
  voiceOnline: boolean;
  hasMessages: boolean;
  uiLang: UiLang;
  responseLang: 'auto' | 'bn' | 'en';
  profile: StudyQuotaStatus | null;
  onResponseLangChange: (lang: 'auto' | 'bn' | 'en') => void;
  onToggleSidebar: () => void;
  onNewQuestion: () => void;
  onOpenSpecs: () => void;
  onOpenVoiceStudio: () => void;
  onOpenAccountModal: () => void;
}

export const Header: React.FC<HeaderProps> = ({
  health,
  productMode,
  voiceOnline,
  hasMessages,
  uiLang,
  responseLang,
  profile,
  onResponseLangChange,
  onToggleSidebar,
  onNewQuestion,
  onOpenSpecs,
  onOpenVoiceStudio,
  onOpenAccountModal,
}) => {
  const s = HEADER_STRINGS[uiLang];
  const a = ACCOUNT_STRINGS[uiLang];

  return (
    <header className="bg-white/95 dark:bg-slate-900/95 backdrop-blur-md border-b border-stone-200/80 dark:border-slate-800 sticky top-0 z-20 transition-colors">
      <div className="max-w-5xl mx-auto h-14 px-3 sm:px-5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <button
            type="button"
            onClick={onToggleSidebar}
            aria-label={s.toggleSidebar}
            className="p-2 rounded-lg text-stone-600 dark:text-slate-300 hover:bg-stone-100 dark:hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500 transition-colors"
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
            <div className="flex items-center gap-2 min-w-0">
              <h1
                className={`text-sm font-semibold text-stone-900 dark:text-slate-100 truncate ${
                  uiLang === 'bn' ? '' : 'tracking-tight'
                }`}
              >
                {s.brandTitle}
              </h1>
              <span
                title={health ? s.ready : s.connecting}
                className={`inline-flex items-center gap-1 text-[11px] font-medium px-2 py-0.5 rounded-full flex-shrink-0 ${
                  health
                    ? 'bg-emerald-50 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-300'
                    : 'bg-amber-50 dark:bg-amber-950/60 text-amber-700 dark:text-amber-300'
                }`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    health ? 'bg-emerald-500' : 'bg-amber-500 animate-pulse'
                  }`}
                />
                <span className="hidden md:inline">{health ? s.ready : s.connecting}</span>
              </span>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1.5 flex-shrink-0">
          <div
            role="group"
            aria-label={s.langTooltip}
            title={s.langTooltip}
            className="inline-flex items-center bg-stone-100 dark:bg-slate-800 p-0.5 rounded-lg border border-stone-200 dark:border-slate-700 text-[11px]"
          >
            {(['auto', 'bn', 'en'] as const).map((langOpt) => (
              <button
                key={langOpt}
                type="button"
                onClick={() => onResponseLangChange(langOpt)}
                aria-pressed={responseLang === langOpt}
                className={`px-2 py-1 rounded-md font-semibold transition-colors cursor-pointer ${
                  responseLang === langOpt
                    ? 'bg-white dark:bg-slate-900 text-teal-800 dark:text-teal-200 shadow-sm'
                    : 'text-stone-600 dark:text-slate-300 hover:text-stone-900 dark:hover:text-white'
                }`}
              >
                {langOpt === 'auto'
                  ? uiLang === 'bn'
                    ? 'স্বয়ংক্রিয়'
                    : 'Auto'
                  : langOpt === 'bn'
                    ? 'বাংলা'
                    : 'EN'}
              </button>
            ))}
          </div>

          {productMode === 'health' && (
            <>
              {hasMessages && (
                <button
                  type="button"
                  onClick={onNewQuestion}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium text-stone-700 dark:text-slate-200 hover:bg-stone-100 dark:hover:bg-slate-800 border border-stone-200 dark:border-slate-700 transition-colors"
                  title={s.newBtn}
                >
                  <Plus className="w-3.5 h-3.5" />
                  <span className="hidden sm:inline">{s.newBtn}</span>
                </button>
              )}

              <button
                type="button"
                onClick={onOpenSpecs}
                className="hidden sm:inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium text-stone-700 dark:text-slate-200 hover:bg-stone-100 dark:hover:bg-slate-800 border border-stone-200/80 dark:border-slate-700 transition-colors"
                title={s.topicsSpecs}
              >
                <Info className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400" />
                <span className="hidden md:inline">{s.topicsSpecs}</span>
              </button>

              <button
                type="button"
                onClick={onOpenVoiceStudio}
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-teal-700 hover:bg-teal-800 text-white transition-colors"
                title={s.voice}
              >
                <Volume2 className="w-3.5 h-3.5" />
                <span className="hidden md:inline">{s.voice}</span>
                {voiceOnline && <span className="w-1.5 h-1.5 rounded-full bg-emerald-300" />}
              </button>
            </>
          )}

          {/* Global Account CTA visible uniformly in BOTH modes */}
          <button
            type="button"
            onClick={onOpenAccountModal}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-semibold border transition-colors ${
              profile
                ? 'bg-indigo-50 dark:bg-indigo-950/60 text-indigo-800 dark:text-indigo-200 border-indigo-200 dark:border-indigo-800 hover:bg-indigo-100 dark:hover:bg-indigo-900'
                : 'bg-stone-900 dark:bg-slate-100 text-white dark:text-slate-900 border-stone-900 dark:border-slate-100 hover:opacity-90'
            }`}
            title={profile ? profile.email : a.signIn}
          >
            {profile ? (
              <>
                <UserCheck className="w-3.5 h-3.5 flex-shrink-0" />
                <span className="hidden sm:inline max-w-[110px] truncate">{profile.email.split('@')[0]}</span>
                {profile.role === 'learner' && !profile.has_active_subscription && (
                  <span className="px-1.5 py-0.2 rounded bg-white/80 dark:bg-slate-900/80 text-[10.5px] font-mono">
                    {profile.remaining_free_turns}/{profile.free_turns_limit}
                  </span>
                )}
              </>
            ) : (
              <>
                <LogIn className="w-3.5 h-3.5 flex-shrink-0" />
                <span className="hidden sm:inline">{a.signIn}</span>
              </>
            )}
          </button>
        </div>
      </div>
    </header>
  );
};
export default Header;
