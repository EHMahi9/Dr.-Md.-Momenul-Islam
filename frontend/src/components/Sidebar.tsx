import React from 'react';
import {
  Activity,
  BookOpen,
  History,
  LogIn,
  Moon,
  Plus,
  SlidersHorizontal,
  Sparkles,
  Sun,
  UserCheck,
  Volume2,
  X,
} from 'lucide-react';
import { ProductMode, StudyQuotaStatus, ThemeMode } from '../types';
import {
  ACCOUNT_STRINGS,
  SIDEBAR_STRINGS,
  STUDY_QUICK_TOPICS,
  STUDY_STRINGS,
  UiLang,
} from '../i18n';

export interface QuickScenarioItem {
  id: string;
  titleEn: string;
  titleBn: string;
  tagEn: string;
  tagBn: string;
  queryEn: string;
  queryBn: string;
  kind?: 'chat' | 'voice_audit';
}

export const QUICK_SCENARIOS: QuickScenarioItem[] = [
  {
    id: 'burns',
    titleEn: 'Minor burn first aid',
    titleBn: 'হালকা পোড়া প্রাথমিক চিকিৎসা',
    tagEn: 'Guide',
    tagBn: 'গাইড',
    queryEn: 'How to treat a minor burn with cool running water?',
    queryBn: 'হালকা পুড়ে গেলে ঠান্ডা পানিতে কীভাবে প্রাথমিক চিকিৎসা দেব?',
  },
  {
    id: 'fever',
    titleEn: 'Child fever (111 guide)',
    titleBn: 'বাচ্চার জ্বর হলে কখন ১১১?',
    tagEn: 'Fever',
    tagBn: 'জ্বর',
    queryEn: 'When should I call 111 for a child with a high temperature?',
    queryBn: 'বাচ্চার জ্বর হলে কখন ১১১ কল করব?',
  },
  {
    id: 'emergency',
    titleEn: 'Chest pain safety check',
    titleBn: 'বুকে ব্যথা (জরুরি গেট)',
    tagEn: 'Urgent',
    tagBn: 'জরুরি',
    queryEn: 'I have severe chest pain and cannot breathe',
    queryBn: 'আমার তীব্র বুকে ব্যথা এবং শ্বাস নিতে কষ্ট হচ্ছে',
  },
  {
    id: 'clarify',
    titleEn: 'Leg pain disambiguation',
    titleBn: 'পায়ে ব্যথা (স্পষ্টীকরণ)',
    tagEn: 'Clarify',
    tagBn: 'প্রশ্ন',
    queryEn: 'I have pain in my leg',
    queryBn: 'আমার পায়ে ব্যথা করছে',
  },
  {
    id: 'voice_audit',
    titleEn: 'Voice provenance compare',
    titleBn: 'আসল ও এআই কণ্ঠ তুলনা',
    tagEn: 'Audio',
    tagBn: 'অডিও',
    queryEn: '',
    queryBn: '',
    kind: 'voice_audit',
  },
];

interface SidebarProps {
  isOpen: boolean;
  uiLang: UiLang;
  onCloseMobile: () => void;
  productMode: ProductMode;
  onSelectMode: (mode: ProductMode) => void;
  onNewQuestion: () => void;
  onTriggerScenario: (item: QuickScenarioItem) => void;
  onSelectStudyTopic: (prompt: string) => void;
  recentPrompts: string[];
  onReplayPrompt: (query: string) => void;
  backendHealthy: boolean | null;
  voiceOnline: boolean;
  theme: ThemeMode;
  profile: StudyQuotaStatus | null;
  onToggleTheme: () => void;
  onOpenSpecs: () => void;
  onOpenVoiceStudio: () => void;
  onOpenAccountModal: () => void;
}

export const Sidebar: React.FC<SidebarProps> = ({
  isOpen,
  uiLang,
  onCloseMobile,
  productMode,
  onSelectMode,
  onNewQuestion,
  onTriggerScenario,
  onSelectStudyTopic,
  recentPrompts,
  onReplayPrompt,
  backendHealthy,
  voiceOnline,
  theme,
  profile,
  onToggleTheme,
  onOpenSpecs,
  onOpenVoiceStudio,
  onOpenAccountModal,
}) => {
  if (!isOpen) return null;
  const s = SIDEBAR_STRINGS[uiLang];
  const a = ACCOUNT_STRINGS[uiLang];
  const st = STUDY_STRINGS[uiLang];

  const handleModeSwitch = (mode: ProductMode) => {
    onSelectMode(mode);
    if (window.innerWidth < 1024) onCloseMobile();
  };

  return (
    <>
      <div
        className="fixed inset-0 z-30 bg-slate-950/40 backdrop-blur-[1px] lg:hidden"
        onClick={onCloseMobile}
        aria-hidden="true"
      />

      <aside
        aria-label={s.workspace}
        className="fixed lg:static inset-y-0 left-0 z-40 w-64 flex-shrink-0 bg-stone-100/95 dark:bg-slate-900 border-r border-stone-200 dark:border-slate-800 flex flex-col transition-colors shadow-xl lg:shadow-none"
      >
        <div className="h-14 px-3.5 border-b border-stone-200 dark:border-slate-800 flex items-center justify-between gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-stone-600 dark:text-slate-300">
            {s.workspace}
          </span>
          <button
            type="button"
            onClick={onCloseMobile}
            aria-label={s.closeSidebar}
            className="p-1.5 rounded-lg text-stone-600 dark:text-slate-300 hover:bg-white dark:hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-3 space-y-2.5 border-b border-stone-200/80 dark:border-slate-800">
          <div
            role="tablist"
            aria-label={s.workspace}
            className="grid grid-cols-2 gap-1 p-1 rounded-xl bg-white dark:bg-slate-950 border border-stone-200 dark:border-slate-800"
          >
            <button
              type="button"
              role="tab"
              aria-selected={productMode === 'health'}
              onClick={() => handleModeSwitch('health')}
              className={`rounded-lg py-1.5 px-2 text-xs font-semibold transition-colors flex items-center justify-center gap-1 cursor-pointer ${
                productMode === 'health'
                  ? 'bg-teal-700 text-white shadow-sm'
                  : 'text-stone-600 dark:text-slate-300 hover:text-stone-900 dark:hover:text-white'
              }`}
            >
              <Activity className="w-3.5 h-3.5 flex-shrink-0" />
              <span className="truncate">{s.healthInfo}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={productMode === 'viva'}
              onClick={() => handleModeSwitch('viva')}
              className={`rounded-lg py-1.5 px-2 text-xs font-semibold transition-colors flex items-center justify-center gap-1 cursor-pointer ${
                productMode === 'viva'
                  ? 'bg-indigo-600 text-white shadow-sm'
                  : 'text-stone-600 dark:text-slate-300 hover:text-stone-900 dark:hover:text-white'
              }`}
            >
              <BookOpen className="w-3.5 h-3.5 flex-shrink-0" />
              <span className="truncate">{s.vivaPreview}</span>
            </button>
          </div>

          {productMode === 'health' && (
            <button
              type="button"
              onClick={() => {
                onNewQuestion();
                if (window.innerWidth < 1024) onCloseMobile();
              }}
              className="w-full py-2 px-3 rounded-xl bg-teal-700 hover:bg-teal-800 text-white text-xs font-semibold flex items-center justify-center gap-1.5 transition-colors shadow-sm cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>{s.newQuestion}</span>
            </button>
          )}
        </div>

        <div className="flex-1 overflow-y-auto px-2.5 py-3 space-y-4">
          {productMode === 'health' ? (
            <>
              {recentPrompts.length > 0 && (
                <div className="space-y-1">
                  <div className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-stone-600 dark:text-slate-300 flex items-center gap-1">
                    <History className="w-3 h-3" />
                    <span>{s.sessionHistory}</span>
                  </div>
                  {recentPrompts.map((q, idx) => (
                    <button
                      key={`${idx}-${q.slice(0, 12)}`}
                      type="button"
                      onClick={() => {
                        onReplayPrompt(q);
                        if (window.innerWidth < 1024) onCloseMobile();
                      }}
                      className="w-full text-left px-2.5 py-1.5 rounded-lg text-xs text-stone-700 dark:text-slate-200 hover:bg-white dark:hover:bg-slate-800 truncate transition-colors"
                      title={q}
                    >
                      {q}
                    </button>
                  ))}
                </div>
              )}

              <div className="space-y-1">
                <div className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-stone-600 dark:text-slate-300">
                  {s.examples}
                </div>
                {QUICK_SCENARIOS.map((item) => {
                  const title = uiLang === 'bn' ? item.titleBn : item.titleEn;
                  const tag = uiLang === 'bn' ? item.tagBn : item.tagEn;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => {
                        onTriggerScenario(item);
                        if (window.innerWidth < 1024) onCloseMobile();
                      }}
                      className="w-full text-left px-2.5 py-2 rounded-xl hover:bg-white dark:hover:bg-slate-800 transition-colors flex items-start justify-between gap-2 cursor-pointer"
                    >
                      <span className="text-xs font-medium text-stone-800 dark:text-slate-100 leading-snug line-clamp-2">
                        {title}
                      </span>
                      <span
                        className={`text-[10px] font-semibold px-1.5 py-0.5 rounded flex-shrink-0 ${
                          item.id === 'emergency'
                            ? 'bg-rose-100 dark:bg-rose-950/70 text-rose-800 dark:text-rose-200'
                            : item.id === 'voice_audit'
                              ? 'bg-amber-100 dark:bg-amber-950/70 text-amber-800 dark:text-amber-200'
                              : 'bg-stone-200/80 dark:bg-slate-800 text-stone-700 dark:text-slate-200'
                        }`}
                      >
                        {tag}
                      </span>
                    </button>
                  );
                })}
              </div>
            </>
          ) : (
            <div className="space-y-2">
              <div className="px-2 pb-0.5 text-[11px] font-semibold uppercase tracking-wider text-stone-600 dark:text-slate-300 flex items-center gap-1">
                <Sparkles className="w-3 h-3 text-indigo-500" />
                <span>{s.studyExamples}</span>
              </div>
              <div className="space-y-1">
                {STUDY_QUICK_TOPICS.map((topic) => (
                  <button
                    key={topic.id}
                    type="button"
                    onClick={() => {
                      onSelectStudyTopic(topic.prompt);
                      if (window.innerWidth < 1024) onCloseMobile();
                    }}
                    className="w-full text-left px-2.5 py-2 rounded-xl hover:bg-white dark:hover:bg-slate-800 transition-colors text-xs font-medium text-stone-800 dark:text-slate-100 leading-snug cursor-pointer border border-transparent hover:border-indigo-200 dark:hover:border-indigo-900"
                  >
                    {uiLang === 'bn' ? topic.labelBn : topic.labelEn}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>

        <div className="p-3 border-t border-stone-200 dark:border-slate-800 space-y-2.5">
          {/* Unified Account Drawer Slot */}
          <button
            type="button"
            onClick={() => {
              onOpenAccountModal();
              if (window.innerWidth < 1024) onCloseMobile();
            }}
            className="w-full px-2.5 py-2 rounded-xl bg-white dark:bg-slate-950 border border-stone-200 dark:border-slate-700 hover:border-indigo-500 transition-colors text-left space-y-0.5 cursor-pointer"
          >
            <div className="flex items-center justify-between gap-2 text-xs font-semibold text-stone-800 dark:text-slate-100">
              <span className="inline-flex items-center gap-1.5 truncate">
                {profile ? (
                  <UserCheck className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400 flex-shrink-0" />
                ) : (
                  <LogIn className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400 flex-shrink-0" />
                )}
                <span className="truncate">{profile ? profile.email : a.signIn}</span>
              </span>
            </div>
            <div className="text-[11px] text-stone-600 dark:text-slate-300 truncate pl-5">
              {profile
                ? profile.role === 'learner'
                  ? profile.has_active_subscription
                    ? st.subscribedBadge((profile.plan_code && a.planLabels[profile.plan_code]) || profile.plan_code || 'SUBSCRIBER')
                    : st.freeRemainingBadge(profile.remaining_free_turns, profile.free_turns_limit)
                  : a.roleLabels[profile.role]
                : a.createAccount}
            </div>
          </button>

          <div className="flex items-center justify-between px-1 text-[11px] text-stone-600 dark:text-slate-300">
            <span className="inline-flex items-center gap-1.5">
              <span className={`w-1.5 h-1.5 rounded-full ${backendHealthy ? 'bg-emerald-500' : 'bg-amber-500'}`} />
              {backendHealthy ? s.apiOnline : s.apiOffline}
            </span>
            {productMode === 'health' && (
              <button
                type="button"
                onClick={onOpenVoiceStudio}
                className="inline-flex items-center gap-1 hover:text-teal-700 dark:hover:text-teal-300 cursor-pointer"
              >
                <Volume2 className="w-3 h-3" />
                <span>{voiceOnline ? s.voiceOn : s.voiceOff}</span>
              </button>
            )}
          </div>

          <div className="grid grid-cols-2 gap-1.5">
            <button
              type="button"
              onClick={onToggleTheme}
              className="py-1.5 px-2 rounded-lg border border-stone-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-[11px] font-medium text-stone-700 dark:text-slate-200 hover:border-teal-500 flex items-center justify-center gap-1.5 cursor-pointer"
            >
              {theme === 'light' ? <Moon className="w-3.5 h-3.5" /> : <Sun className="w-3.5 h-3.5" />}
              <span>{theme === 'light' ? s.dark : s.light}</span>
            </button>
            <button
              type="button"
              onClick={onOpenSpecs}
              className="py-1.5 px-2 rounded-lg border border-stone-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-[11px] font-medium text-stone-700 dark:text-slate-200 hover:border-teal-500 flex items-center justify-center gap-1.5 cursor-pointer"
            >
              <SlidersHorizontal className="w-3.5 h-3.5" />
              <span>{s.specs}</span>
            </button>
          </div>
        </div>
      </aside>
    </>
  );
};
export default Sidebar;
