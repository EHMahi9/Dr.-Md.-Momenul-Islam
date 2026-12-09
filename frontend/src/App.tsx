import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Loader2,
  RefreshCw,
  ShieldCheck,
} from 'lucide-react';
import { Header } from './components/Header';
import { Sidebar, QuickScenarioItem } from './components/Sidebar';
import { ChatInput } from './components/ChatInput';
import { ChatMessageItem } from './components/ChatMessageItem';
import { VoiceStudioModal } from './components/VoiceStudioModal';
import { StudyWorkspace } from './components/StudyWorkspace';
import { SystemSpecsModal } from './components/SystemSpecsModal';
import { AccountModal } from './components/AccountModal';
import { ACCOUNT_STRINGS, APP_STRINGS, UiLang } from './i18n';
import { fetchHealth, sendChatMessage } from './services/api';
import {
  StudyApiError,
  fetchStudyMe,
  getStudyToken,
  logoutStudyAccount,
  redeemGoogleHandoff,
  takeGoogleLocale,
} from './services/studyApi';
import { VoiceHealth, clearVoiceCache, fetchVoiceHealth, stopAllVoiceAudio } from './services/voiceClient';
import {
  ConversationContextState,
  HealthResponse,
  Message,
  ProductMode,
  StudyQuotaStatus,
  ThemeMode,
} from './types';

interface UiErrorState {
  title: string;
  detail: string;
  retryKind: 'health' | 'chat';
  failedQuery?: { text: string; lang: 'auto' | 'bn' | 'en' };
}

const LANDING_EXAMPLES_EN = [
  {
    label: 'Minor burn first aid',
    query: 'How to treat a minor burn with cool running water?',
  },
  {
    label: 'বাচ্চার জ্বর (১১১ গাইড)',
    query: 'বাচ্চার জ্বর হলে কখন ১১১ কল করব?',
  },
  {
    label: 'Chest pain safety check',
    query: 'I have severe chest pain and cannot breathe',
  },
];

const LANDING_EXAMPLES_BN = [
  {
    label: 'সামান্য পোড়ার প্রাথমিক চিকিৎসা',
    query: 'সামান্য পুড়ে গেলে ঠান্ডা পানির প্রাথমিক চিকিৎসা কী?',
  },
  {
    label: 'বাচ্চার জ্বর (১১১ গাইড)',
    query: 'বাচ্চার জ্বর হলে কখন ১১১ কল করব?',
  },
  {
    label: 'বুকে ব্যথা জরুরি যাচাই',
    query: 'আমার বুকে প্রচণ্ড ব্যথা ও শ্বাস নিতে কষ্ট হচ্ছে',
  },
];

// Clear the callback fragment before the app renders or starts any requests.
const googleOutcome = new URLSearchParams(window.location.hash.slice(1));
const googleCode = googleOutcome.get('google_handoff');
const googleCallbackError = googleOutcome.get('google_error');
const hasGoogleOutcome = googleOutcome.has('google_handoff') || googleOutcome.has('google_error');
if (hasGoogleOutcome) {
  window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
}
const googleLocale = hasGoogleOutcome ? takeGoogleLocale() : null;
let googleRedemption: Promise<StudyQuotaStatus> | undefined;

export const App: React.FC = () => {
  const [messages, setMessages] = useState<Message[]>([]);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [voiceHealth, setVoiceHealth] = useState<VoiceHealth | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [responseLang, setResponseLang] = useState<'auto' | 'bn' | 'en'>(googleLocale ?? 'auto');
  const [currentContextState, setCurrentContextState] = useState<ConversationContextState | null>(null);
  const [recentPrompts, setRecentPrompts] = useState<string[]>([]);
  const [error, setError] = useState<UiErrorState | null>(null);

  const [sidebarOpen, setSidebarOpen] = useState<boolean>(() =>
    typeof window !== 'undefined' ? window.innerWidth >= 1024 : true
  );
  const [theme, setTheme] = useState<ThemeMode>(() => {
    if (typeof window === 'undefined') return 'light';
    return window.localStorage.getItem('drmomenul_theme') === 'dark' ? 'dark' : 'light';
  });
  const [productMode, setProductMode] = useState<ProductMode>(() => window.location.pathname === '/study' ? 'viva' : 'health');
  const [voiceEnabled, setVoiceEnabled] = useState<boolean>(true);
  const [voiceModalOpen, setVoiceModalOpen] = useState<boolean>(false);
  const [specsModalOpen, setSpecsModalOpen] = useState<boolean>(false);

  // Global authentication state (Option B1: shared across Health Info and Surgical Study)
  const [profile, setProfile] = useState<StudyQuotaStatus | null>(null);
  const [authLoading, setAuthLoading] = useState<boolean>(() => Boolean(googleCode || getStudyToken()));
  const [sessionError, setSessionError] = useState<string | null>(null);
  const [googleError, setGoogleError] = useState(googleCallbackError);
  const [googlePending, setGooglePending] = useState(Boolean(googleCode));
  const [authNotice, setAuthNotice] = useState<string | null>(null);
  const [authModalOpen, setAuthModalOpen] = useState<boolean>(false);
  const [studyPrefillPrompt, setStudyPrefillPrompt] = useState<string | null>(null);

  const uiLang: UiLang = responseLang === 'bn' ? 'bn' : 'en';
  const appStr = APP_STRINGS[uiLang];
  const accStr = ACCOUNT_STRINGS[uiLang];
  const landingExamples = uiLang === 'bn' ? LANDING_EXAMPLES_BN : LANDING_EXAMPLES_EN;

  const loadSession = useCallback(() => {
    if (!getStudyToken()) {
      setProfile(null);
      setSessionError(null);
      setAuthLoading(false);
      return;
    }
    setAuthLoading(true);
    setSessionError(null);
    fetchStudyMe()
      .then((me) => {
        setProfile(me);
        setSessionError(null);
      })
      .catch((err) => {
        if (err instanceof StudyApiError && err.status === 401) {
          setProfile(null);
          setSessionError(null);
        } else {
          setSessionError(accStr.sessionLoadError);
        }
      })
      .finally(() => {
        setAuthLoading(false);
      });
  }, [accStr.sessionLoadError]);

  const bootSession = useRef(loadSession);
  useEffect(() => {
    if (!googleCode) {
      bootSession.current();
      return;
    }

    let active = true;
    googleRedemption ??= redeemGoogleHandoff(googleCode);
    void googleRedemption.then((result) => {
      if (!active) return;
      setProfile(result);
      setAuthLoading(false);
    }).catch(() => {
      if (!active) return;
      setGoogleError('failed');
      bootSession.current();
    }).finally(() => {
      if (active) setGooglePending(false);
    });
    return () => { active = false; };
  }, []);

  const handleGlobalLogout = async () => {
    const res = await logoutStudyAccount();
    setProfile(null);
    setSessionError(null);
    setAuthNotice(res.revokedRemotely ? null : accStr.logoutPartialWarn);
  };

  useEffect(() => {
    document.documentElement.lang = uiLang;
  }, [uiLang]);

  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const conversationEpochRef = useRef<number>(0);
  const activeAbortRef = useRef<AbortController | null>(null);
  const lastHealthCheckAtRef = useRef<number>(0);
  const healthMissCountRef = useRef<number>(0);
  const voiceMissCountRef = useRef<number>(0);

  useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark');
    document.documentElement.setAttribute('data-theme', theme);
    window.localStorage.setItem('drmomenul_theme', theme);
  }, [theme]);

  const checkHealth = useCallback((force: boolean = false) => {
    const nowMs = Date.now();
    if (!force && nowMs - lastHealthCheckAtRef.current < 10000) {
      return;
    }
    lastHealthCheckAtRef.current = nowMs;

    fetchHealth()
      .then((data) => {
        healthMissCountRef.current = 0;
        setHealth(data);
        setError((prev) => (prev?.retryKind === 'health' ? null : prev));
      })
      .catch((err) => {
        console.warn('Backend health check failed:', err);
        healthMissCountRef.current += 1;
        if (healthMissCountRef.current >= 2) {
          setHealth(null);
        }
      });

    fetchVoiceHealth()
      .then((vh) => {
        voiceMissCountRef.current = 0;
        setVoiceHealth(vh);
      })
      .catch(() => {
        voiceMissCountRef.current += 1;
        if (voiceMissCountRef.current >= 2) {
          setVoiceHealth(null);
        }
      });
  }, []);

  useEffect(() => {
    checkHealth(true);
    const iv = window.setInterval(() => checkHealth(false), 60000);
    const onWake = () => checkHealth(false);
    window.addEventListener('focus', onWake);
    window.addEventListener('online', onWake);
    return () => {
      window.clearInterval(iv);
      window.removeEventListener('focus', onWake);
      window.removeEventListener('online', onWake);
    };
  }, [checkHealth]);

  useEffect(() => {
    return () => {
      activeAbortRef.current?.abort();
      clearVoiceCache();
    };
  }, []);

  useEffect(() => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (distanceFromBottom < 180 || messages.length <= 2) {
      messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }
  }, [messages, isLoading]);

  const handleResetConversation = () => {
    conversationEpochRef.current += 1;
    activeAbortRef.current?.abort();
    activeAbortRef.current = null;
    stopAllVoiceAudio();
    setMessages([]);
    setCurrentContextState(null);
    setError(null);
    setIsLoading(false);
  };

  const handleSelectMode = (mode: ProductMode) => {
    if (mode === 'viva') {
      conversationEpochRef.current += 1;
      activeAbortRef.current?.abort();
      activeAbortRef.current = null;
      setIsLoading(false);
    }
    setProductMode(mode);
  };

  const handleSendMessage = async (
    text: string,
    preferredLang: string = responseLang,
    appendUserMessage: boolean = true,
    options: { forceFreshContext?: boolean } = {}
  ) => {
    if (productMode === 'viva') {
      setProductMode('health');
    }

    const reqEpoch = conversationEpochRef.current;
    activeAbortRef.current?.abort();
    const controller = new AbortController();
    activeAbortRef.current = controller;

    // Only forward context_state during an active CLARIFY multi-turn flow
    const carryContext =
      options.forceFreshContext || currentContextState?.next_action !== 'CLARIFY'
        ? null
        : currentContextState;

    setError(null);
    const timeLocale = uiLang === 'bn' ? 'bn-BD' : 'en-US';
    const now = new Date().toLocaleTimeString(timeLocale, { hour: '2-digit', minute: '2-digit' });

    if (appendUserMessage) {
      const userMsg: Message = {
        id: `user-${Date.now()}`,
        sender: 'user',
        text,
        timestamp: now,
      };
      setMessages((prev) => [...prev, userMsg]);
      setRecentPrompts((prev) => [text, ...prev.filter((p) => p !== text)].slice(0, 6));
      window.requestAnimationFrame(() => messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' }));
    }
    setIsLoading(true);

    try {
      const response = await sendChatMessage(
        text,
        preferredLang,
        carryContext,
        carryContext?.session_id,
        controller.signal
      );

      if (reqEpoch !== conversationEpochRef.current || controller.signal.aborted) {
        return;
      }

      setCurrentContextState(
        response.next_action === 'CLARIFY' ? response.context_state || null : null
      );

      const assistantMsg: Message = {
        id: `assistant-${Date.now()}`,
        sender: 'assistant',
        text: response.synthetic_answer,
        timestamp: new Date().toLocaleTimeString(timeLocale, { hour: '2-digit', minute: '2-digit' }),
        responseLanguage: response.response_language || response.query_understanding?.resolved_response_language,
        outcomeState: response.outcome_state,
        confidenceAssessment: response.confidence_assessment,
        nextAction: response.next_action,
        clarificationState: response.clarification_state,
        contextState: response.context_state,
        evidence: response.evidence,
        generationEnabled: response.generation_enabled,
        retrievalMetadata: response.retrieval_metadata,
        generationResult: response.generation_result,
        queryUnderstanding: response.query_understanding,
        evidencePresentationPolicy: response.evidence_presentation_policy,
      };

      setMessages((prev) => [...prev, assistantMsg]);
    } catch (err: unknown) {
      if (reqEpoch !== conversationEpochRef.current || controller.signal.aborted) {
        return;
      }
      const typedLang: 'auto' | 'bn' | 'en' =
        preferredLang === 'bn' || preferredLang === 'en' ? preferredLang : 'auto';
      const msgText = err instanceof Error ? err.message : '';
      setError({
        title: appStr.requestNotice,
        detail: msgText || appStr.requestErrorFallback,
        retryKind: 'chat',
        failedQuery: { text, lang: typedLang },
      });
    } finally {
      if (reqEpoch === conversationEpochRef.current && activeAbortRef.current === controller) {
        activeAbortRef.current = null;
        setIsLoading(false);
      }
    }
  };

  const handleOpenVoiceAuditInChat = () => {
    handleResetConversation();
    setProductMode('health');
    const now = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    setMessages([
      {
        id: `user-audit-${Date.now()}`,
        sender: 'user',
        text: appStr.voiceAuditPrompt,
        timestamp: now,
      },
      {
        id: `assistant-audit-${Date.now() + 1}`,
        sender: 'assistant',
        isVoiceAuditDemo: true,
        text: appStr.voiceAuditSummary,
        timestamp: now,
      },
    ]);
  };

  const handleTriggerScenario = (item: QuickScenarioItem) => {
    if (item.kind === 'voice_audit') {
      handleOpenVoiceAuditInChat();
      return;
    }
    handleResetConversation();
    setProductMode('health');
    const qText = uiLang === 'bn' ? item.queryBn : item.queryEn;
    handleSendMessage(qText, responseLang, true, { forceFreshContext: true });
  };

  const handleRetryError = () => {
    if (!error) return;
    if (error.retryKind === 'chat' && error.failedQuery) {
      handleSendMessage(error.failedQuery.text, error.failedQuery.lang, false);
    } else {
      checkHealth();
    }
  };

  const lastAssistantIdx = messages.reduce(
    (lastIdx, m, idx) => (m.sender === 'assistant' ? idx : lastIdx),
    -1
  );

  return (
    <div className="flex h-[100dvh] overflow-hidden bg-stone-50 dark:bg-slate-950 text-stone-900 dark:text-slate-100 font-sans transition-colors">
      <Sidebar
        isOpen={sidebarOpen}
        uiLang={uiLang}
        onCloseMobile={() => setSidebarOpen(false)}
        productMode={productMode}
        onSelectMode={handleSelectMode}
        onNewQuestion={handleResetConversation}
        onTriggerScenario={handleTriggerScenario}
        onSelectStudyTopic={(promptText) => {
          handleSelectMode('viva');
          setStudyPrefillPrompt(promptText);
        }}
        recentPrompts={recentPrompts}
        onReplayPrompt={(q) => {
          handleResetConversation();
          handleSendMessage(q, responseLang, true, { forceFreshContext: true });
        }}
        backendHealthy={Boolean(health)}
        voiceOnline={Boolean(voiceHealth)}
        theme={theme}
        profile={profile}
        onToggleTheme={() => setTheme((prev) => (prev === 'light' ? 'dark' : 'light'))}
        onOpenSpecs={() => setSpecsModalOpen(true)}
        onOpenVoiceStudio={() => setVoiceModalOpen(true)}
        onOpenAccountModal={() => setAuthModalOpen(true)}
      />

      <div className="flex-1 flex flex-col min-w-0 overflow-hidden">
        <Header
          health={health}
          productMode={productMode}
          voiceOnline={Boolean(voiceHealth)}
          hasMessages={messages.length > 0}
          uiLang={uiLang}
          responseLang={responseLang}
          profile={profile}
          onResponseLangChange={setResponseLang}
          onToggleSidebar={() => setSidebarOpen((prev) => !prev)}
          onNewQuestion={handleResetConversation}
          onOpenSpecs={() => setSpecsModalOpen(true)}
          onOpenVoiceStudio={() => setVoiceModalOpen(true)}
          onOpenAccountModal={() => setAuthModalOpen(true)}
        />

        <div ref={scrollContainerRef} className="flex-1 overflow-y-auto">
          <main
            className={`${
              productMode === 'viva' ? 'max-w-5xl' : 'max-w-3xl'
            } w-full mx-auto px-4 sm:px-6 py-6 min-h-full flex flex-col`}
          >
            {googlePending && <div role="status">{accStr.googleSigningIn}</div>}
            {googleError && (
              <div role="alert" className="mb-3 rounded-xl border border-amber-300 p-3 text-sm">
                {googleError === 'cancelled' ? accStr.googleCancelled
                  : googleError === 'email_conflict' ? accStr.googleConflict : accStr.googleFailed}
                <button type="button" className="ms-3 underline" onClick={() => setGoogleError(null)}>
                  {accStr.closeModal}
                </button>
              </div>
            )}
            {authNotice && (
              <div className="mb-4 bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-amber-900 dark:text-amber-200 p-3 rounded-xl flex items-center justify-between gap-3 text-xs">
                <span>{authNotice}</span>
                <button
                  type="button"
                  onClick={() => setAuthNotice(null)}
                  className="font-semibold underline cursor-pointer"
                >
                  {accStr.closeModal}
                </button>
              </div>
            )}

            {productMode === 'health' && error && (
              <div className="mb-4 bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-amber-900 dark:text-amber-200 p-3.5 rounded-xl flex items-center justify-between gap-3 text-xs">
                <div className="flex items-start gap-2.5">
                  <AlertTriangle className="w-4 h-4 text-amber-600 dark:text-amber-400 flex-shrink-0 mt-0.5" />
                  <div>
                    <span className="font-semibold">{error.title}: </span>
                    <span>{error.detail}</span>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={handleRetryError}
                  className="inline-flex items-center gap-1 bg-white dark:bg-slate-900 border border-amber-300 dark:border-amber-800 px-2.5 py-1 rounded-lg font-semibold flex-shrink-0 cursor-pointer"
                >
                  <RefreshCw className="w-3 h-3" />
                  <span>{appStr.retry}</span>
                </button>
              </div>
            )}

            {productMode === 'viva' ? (
              <StudyWorkspace
                uiLang={uiLang}
                profile={profile}
                authLoading={authLoading}
                sessionError={sessionError}
                onRetrySession={loadSession}
                onAuthSuccess={(p) => {
                  setProfile(p);
                  setSessionError(null);
                  setAuthNotice(null);
                }}
                onProfileUpdate={setProfile}
                onOpenAccountModal={() => setAuthModalOpen(true)}
                prefillPrompt={studyPrefillPrompt}
                onClearPrefill={() => setStudyPrefillPrompt(null)}
              />
            ) : messages.length === 0 ? (
              <div className="my-auto py-8 text-center space-y-6">
                <div className="inline-flex items-center gap-1.5 bg-teal-50 dark:bg-teal-950/50 border border-teal-200/80 dark:border-teal-800 text-teal-800 dark:text-teal-300 px-3 py-1 rounded-full text-xs font-medium">
                  <ShieldCheck className="w-3.5 h-3.5" />
                  <span>{appStr.landingBadge}</span>
                </div>

                <div className="space-y-2.5 max-w-xl mx-auto">
                  <h2 className="text-2xl sm:text-3xl font-bold text-stone-900 dark:text-slate-100 tracking-tight">
                    {appStr.landingTitle}
                  </h2>
                  <p className="text-sm text-stone-600 dark:text-slate-400 leading-relaxed">
                    {appStr.landingSubtitle}
                  </p>
                </div>

                <div className="flex items-center justify-center gap-2 flex-wrap max-w-xl mx-auto pt-1">
                  {landingExamples.map((ex, i) => (
                    <button
                      key={i}
                      type="button"
                      onClick={() =>
                        handleSendMessage(ex.query, responseLang, true, { forceFreshContext: true })
                      }
                      className="px-3.5 py-2 rounded-full text-xs font-medium bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 text-stone-700 dark:text-slate-200 hover:border-teal-500 hover:text-teal-800 dark:hover:text-teal-300 transition-colors shadow-sm cursor-pointer"
                    >
                      {ex.label}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="space-y-2 pb-6">
                {messages.map((msg, idx) => (
                  <ChatMessageItem
                    key={msg.id}
                    message={msg}
                    preferredUiLang={uiLang}
                    isLatestAssistant={idx === lastAssistantIdx}
                    isLoading={isLoading}
                    voiceEnabled={voiceEnabled}
                    voiceOnline={Boolean(voiceHealth)}
                    onSelectOption={(opt) => handleSendMessage(opt)}
                    onOpenSpecs={() => setSpecsModalOpen(true)}
                    onResetQuestion={handleResetConversation}
                  />
                ))}

                {isLoading && (
                  <div className="flex gap-2.5 items-center text-stone-500 dark:text-slate-400 text-xs py-2 pl-10">
                    <Loader2 className="w-4 h-4 animate-spin text-teal-700 dark:text-teal-400" />
                    <span>{appStr.loadingText}</span>
                  </div>
                )}

                <div ref={messagesEndRef} />
              </div>
            )}
          </main>
        </div>

        {productMode === 'health' && (
          <ChatInput
            onSendMessage={(text, lang) => handleSendMessage(text, lang)}
            isLoading={isLoading}
            uiLang={uiLang}
            responseLang={responseLang}
            voiceEnabled={voiceEnabled}
            onToggleVoiceEnabled={() => setVoiceEnabled((prev) => !prev)}
          />
        )}
      </div>

      <AccountModal
        isOpen={authModalOpen && !googlePending}
        googleNext={productMode === 'viva' ? '/study' : '/'}
        onClose={() => setAuthModalOpen(false)}
        uiLang={uiLang}
        profile={profile}
        onAuthSuccess={(p) => {
          setProfile(p);
          setSessionError(null);
          setAuthNotice(null);
        }}
        onLogout={handleGlobalLogout}
      />

      {productMode === 'health' && (
        <VoiceStudioModal
          isOpen={voiceModalOpen}
          onClose={() => setVoiceModalOpen(false)}
          voiceHealth={voiceHealth}
          voiceOnline={Boolean(voiceHealth)}
          uiLang={uiLang}
          onVoiceTranscriptSubmit={(transcript) =>
            handleSendMessage(transcript, responseLang, true, { forceFreshContext: true })
          }
        />
      )}

      <SystemSpecsModal
        isOpen={specsModalOpen}
        onClose={() => setSpecsModalOpen(false)}
        health={health}
        voiceHealth={voiceHealth}
        uiLang={uiLang}
      />
    </div>
  );
};
export default App;
