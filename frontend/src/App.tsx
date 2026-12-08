import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  BookOpen,
  Globe,
  Loader2,
  MessageSquare,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Volume2,
} from 'lucide-react';
import { Header } from './components/Header';
import { Sidebar, QUICK_SCENARIOS, QuickScenarioItem } from './components/Sidebar';
import { ChatInput } from './components/ChatInput';
import { ChatMessageItem } from './components/ChatMessageItem';
import { VoiceStudioModal } from './components/VoiceStudioModal';
import { SystemSpecsModal } from './components/SystemSpecsModal';
import { fetchHealth, sendChatMessage } from './services/api';
import { VoiceHealth, clearVoiceCache, fetchVoiceHealth } from './services/voiceClient';
import {
  ConversationContextState,
  HealthResponse,
  Message,
  ProductMode,
  ThemeMode,
} from './types';

interface UiErrorState {
  title: string;
  detail: string;
  retryKind: 'health' | 'chat';
  failedQuery?: { text: string; lang: 'auto' | 'bn' | 'en' };
}

export const App: React.FC = () => {
  const [messages, setMessages] = useState<Message[]>([]);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [voiceHealth, setVoiceHealth] = useState<VoiceHealth | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [responseLang, setResponseLang] = useState<'auto' | 'bn' | 'en'>('auto');
  const [currentContextState, setCurrentContextState] = useState<ConversationContextState | null>(
    null
  );
  const [error, setError] = useState<UiErrorState | null>(null);

  const [sidebarOpen, setSidebarOpen] = useState<boolean>(() =>
    typeof window !== 'undefined' ? window.innerWidth >= 1024 : true
  );
  const [theme, setTheme] = useState<ThemeMode>(() => {
    if (typeof window === 'undefined') return 'light';
    const saved = window.localStorage.getItem('drmomenul_theme');
    return saved === 'dark' ? 'dark' : 'light';
  });
  const [productMode, setProductMode] = useState<ProductMode>('health');
  const [voiceEnabled, setVoiceEnabled] = useState<boolean>(true);
  const [voiceModalOpen, setVoiceModalOpen] = useState<boolean>(false);
  const [specsModalOpen, setSpecsModalOpen] = useState<boolean>(false);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const conversationEpochRef = useRef<number>(0);
  const activeAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    document.documentElement.classList.toggle('dark', theme === 'dark');
    document.documentElement.setAttribute('data-theme', theme);
    window.localStorage.setItem('drmomenul_theme', theme);
  }, [theme]);

  const checkHealth = () => {
    fetchHealth()
      .then((data) => {
        setHealth(data);
        setError((prev) => (prev?.retryKind === 'health' ? null : prev));
      })
      .catch((err) => {
        console.warn('Backend health check failed:', err);
        setError({
          title: 'Retrieval Service Connecting',
          detail:
            'The clinical knowledge base service is initializing. If this persists, please ensure the backend is active.',
          retryKind: 'health',
        });
      });

    fetchVoiceHealth()
      .then((vh) => setVoiceHealth(vh))
      .catch(() => setVoiceHealth(null));
  };

  useEffect(() => {
    checkHealth();
    return () => {
      activeAbortRef.current?.abort();
      clearVoiceCache();
    };
  }, []);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isLoading]);

  const handleResetConversation = () => {
    conversationEpochRef.current += 1;
    activeAbortRef.current?.abort();
    activeAbortRef.current = null;
    setMessages([]);
    setCurrentContextState(null);
    setError(null);
    setIsLoading(false);
  };

  const handleSendMessage = async (
    text: string,
    preferredLang: string = responseLang,
    appendUserMessage: boolean = true
  ) => {
    if (productMode === 'viva') {
      setProductMode('health');
    }

    const reqEpoch = conversationEpochRef.current;
    activeAbortRef.current?.abort();
    const controller = new AbortController();
    activeAbortRef.current = controller;

    setError(null);
    const now = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

    if (appendUserMessage) {
      const userMsg: Message = {
        id: `user-${Date.now()}`,
        sender: 'user',
        text,
        timestamp: now,
      };
      setMessages((prev) => [...prev, userMsg]);
    }
    setIsLoading(true);

    try {
      const response = await sendChatMessage(
        text,
        preferredLang,
        currentContextState,
        currentContextState?.session_id,
        controller.signal
      );

      if (reqEpoch !== conversationEpochRef.current || controller.signal.aborted) {
        return;
      }

      setCurrentContextState(response.context_state || null);

      const assistantMsg: Message = {
        id: `assistant-${Date.now()}`,
        sender: 'assistant',
        text: response.synthetic_answer,
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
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
        title: 'Evidence Retrieval Notice',
        detail:
          msgText ||
          'Unable to retrieve evidence for this query. Please verify your connection or try again.',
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
        text: 'Verify Original Father Voice Recording vs. AI-Synthesized Speech',
        timestamp: now,
      },
      {
        id: `assistant-audit-${Date.now() + 1}`,
        sender: 'assistant',
        isVoiceAuditDemo: true,
        text:
          'Compare authentic historical recordings side-by-side with the synthetic voice tribute:\n' +
          '1) Authentic Original Recording: Extracted directly from interview archives (X-Voice-Provenance header verified).\n' +
          '2) IndicF5 AI Synthetic Tribute: Cloned speech carrying mandatory disclosure (X-AI-Synthetic-Attribution verified).',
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
    handleSendMessage(item.query, responseLang, true);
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
    <div className="flex h-screen overflow-hidden bg-stone-50 dark:bg-slate-950 text-stone-900 dark:text-slate-100 font-sans transition-colors">
      <Sidebar
        isOpen={sidebarOpen}
        onCloseMobile={() => setSidebarOpen(false)}
        productMode={productMode}
        onSelectMode={(mode) => setProductMode(mode)}
        onNewQuestion={handleResetConversation}
        onTriggerScenario={handleTriggerScenario}
        backendHealthy={Boolean(health)}
        voiceOnline={Boolean(voiceHealth)}
        theme={theme}
        onToggleTheme={() => setTheme((prev) => (prev === 'light' ? 'dark' : 'light'))}
        onOpenSpecs={() => setSpecsModalOpen(true)}
        onOpenVoiceStudio={() => setVoiceModalOpen(true)}
      />

      <div className="flex-1 flex flex-col min-w-0 overflow-hidden">
        <Header
          health={health}
          productMode={productMode}
          voiceOnline={Boolean(voiceHealth)}
          onToggleSidebar={() => setSidebarOpen((prev) => !prev)}
          onOpenSpecs={() => setSpecsModalOpen(true)}
          onOpenVoiceStudio={() => setVoiceModalOpen(true)}
        />

        <div className="flex-1 overflow-y-auto">
          <main className="max-w-4xl w-full mx-auto p-4 sm:p-6 min-h-full flex flex-col justify-between">
            {error && (
              <div className="mb-4 bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 text-amber-900 dark:text-amber-200 p-4 rounded-2xl flex items-start justify-between gap-3 text-xs shadow-sm">
                <div className="flex items-start gap-2.5">
                  <AlertTriangle className="w-4 h-4 text-amber-600 dark:text-amber-400 flex-shrink-0 mt-0.5" />
                  <div>
                    <p className="font-semibold text-amber-950 dark:text-amber-100 text-xs">
                      {error.title}
                    </p>
                    <p className="mt-0.5 leading-relaxed text-[11px]">{error.detail}</p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={handleRetryError}
                  className="inline-flex items-center gap-1 bg-amber-100 dark:bg-amber-900/60 hover:bg-amber-200 dark:hover:bg-amber-900 text-amber-900 dark:text-amber-100 px-2.5 py-1 rounded-lg text-xs font-semibold transition-colors flex-shrink-0 cursor-pointer"
                >
                  <RefreshCw className="w-3 h-3" />
                  <span>Retry</span>
                </button>
              </div>
            )}

            {/* Screen A: Landing Screen (or Surgical Viva Preview if Viva mode selected with empty chat) */}
            {messages.length === 0 ? (
              <div className="my-auto py-6 sm:py-8 space-y-6">
                {productMode === 'viva' ? (
                  <div className="max-w-2xl mx-auto rounded-2xl bg-white dark:bg-slate-900 border border-indigo-200 dark:border-indigo-900 p-6 shadow-sm space-y-4">
                    <div className="flex items-center justify-between flex-wrap gap-2">
                      <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800">
                        <BookOpen className="w-3.5 h-3.5" />
                        Learn Medicine · Surgical Viva Preview
                      </span>
                      <span className="text-[11px] font-mono text-amber-700 dark:text-amber-300 bg-amber-50 dark:bg-amber-950/50 px-2 py-0.5 rounded border border-amber-200 dark:border-amber-800">
                        Live Scoring Disabled ($0 Evidence-Only Mode)
                      </span>
                    </div>
                    <h2 className="text-lg font-bold text-stone-900 dark:text-slate-100">
                      Surgical Viva Practice — Source Provenance Split
                    </h2>
                    <p className="text-xs sm:text-sm text-stone-600 dark:text-slate-300 leading-relaxed">
                      In full LLM-enabled mode, <strong>Learn Medicine</strong> drills medical
                      students on acute surgical cases while visibly separating{' '}
                      <strong>Dr. Md. Momenul Islam’s original bedside ward notes</strong> from
                      reference textbooks (Bailey &amp; Love). Because paid LLM providers are disabled
                      in the <code>$0/mo</code> deployment, live Viva turn scoring is paused.
                    </p>
                    <div className="grid sm:grid-cols-2 gap-3 text-xs">
                      <div className="p-3 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800 space-y-1">
                        <strong className="text-indigo-700 dark:text-indigo-300">
                          Original Bedside Notes (Separate Tier)
                        </strong>
                        <p className="text-stone-600 dark:text-slate-400 leading-relaxed">
                          Ward inspection-before-palpation discipline, localized guarding, Rovsing
                          sign &amp; safety red-flag checklist.
                        </p>
                      </div>
                      <div className="p-3 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800 space-y-1">
                        <strong className="text-indigo-700 dark:text-indigo-300">
                          Reference Textbook Split
                        </strong>
                        <p className="text-stone-600 dark:text-slate-400 leading-relaxed">
                          Bailey &amp; Love differentials (appendicitis, ureteric colic, Meckel
                          diverticulitis) tagged distinctly from father notes.
                        </p>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => setProductMode('health')}
                      className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-teal-700 hover:bg-teal-800 text-white text-xs font-semibold transition-colors"
                    >
                      <Activity className="w-3.5 h-3.5" />
                      <span>Switch Back to Live Health Information Mode</span>
                    </button>
                  </div>
                ) : (
                  <div className="space-y-6">
                    {/* Hero Card */}
                    <div className="max-w-2xl mx-auto text-center space-y-3">
                      <div className="inline-flex items-center gap-2 bg-teal-50 dark:bg-teal-950/60 border border-teal-200 dark:border-teal-800 text-teal-800 dark:text-teal-300 px-3 py-1 rounded-full text-xs font-medium mx-auto">
                        <ShieldCheck className="w-4 h-4 text-teal-700 dark:text-teal-400" />
                        <span>Evidence-Only Retrieval &bull; Grounded NHS Knowledge &bull; Voice Tribute</span>
                      </div>

                      <h2 className="text-2xl sm:text-3xl font-bold text-stone-900 dark:text-slate-100 tracking-tight">
                        Clinical Evidence Assistant
                      </h2>
                      <p className="text-sm sm:text-base text-stone-600 dark:text-slate-300 max-w-xl mx-auto leading-relaxed">
                        Ask clinical questions in <strong>English, বাংলা, or Banglish</strong>.
                        Inspect verified NHS passages with explicit citations, strict medical safety
                        gating, and optional <strong>Father Voice Tribute</strong> playback.
                      </p>
                    </div>

                    {/* Bilingual Prompt & Voice Disclosure Notice */}
                    <div className="bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 rounded-2xl p-4 sm:p-5 max-w-xl mx-auto space-y-3 shadow-sm">
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-center gap-2 text-xs font-semibold text-stone-800 dark:text-slate-100">
                          <MessageSquare className="w-4 h-4 text-teal-700 dark:text-teal-400" />
                          <span>একটি প্রশ্ন লিখুন বা নিচের উদাহরণ বেছে নিন</span>
                        </div>
                        <button
                          type="button"
                          onClick={() => setVoiceModalOpen(true)}
                          className="inline-flex items-center gap-1 text-[11px] font-semibold text-teal-700 dark:text-teal-300 hover:underline flex-shrink-0"
                        >
                          <Volume2 className="w-3.5 h-3.5" />
                          <span>Voice Audit</span>
                        </button>
                      </div>
                      <p className="text-xs text-stone-600 dark:text-slate-400 leading-relaxed">
                        Supports <strong>Bangla script</strong> (জ্বর, পোড়া),{' '}
                        <strong>Banglish</strong> (amar paye betha), or <strong>English</strong>.
                        Audio uses synthetic AI tribute (<code>IndicF5 / OpenVoiceV2</code>) with
                        mandatory attribution headers and never replaces medical evaluation.
                      </p>
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-[11px]">
                        <div className="flex items-center gap-2 bg-stone-50 dark:bg-slate-950 p-2.5 rounded-xl border border-stone-200/80 dark:border-slate-800 text-stone-700 dark:text-slate-300">
                          <BookOpen className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400 flex-shrink-0" />
                          <span>Strict NHS source grounding (no unverified guesses)</span>
                        </div>
                        <div className="flex items-center gap-2 bg-stone-50 dark:bg-slate-950 p-2.5 rounded-xl border border-stone-200/80 dark:border-slate-800 text-stone-700 dark:text-slate-300">
                          <Globe className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400 flex-shrink-0" />
                          <span>Auto-adapts to Bangla &amp; English preferences</span>
                        </div>
                      </div>
                    </div>

                    {/* Core Scenario Cards */}
                    <div className="max-w-2xl mx-auto grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                      {QUICK_SCENARIOS.slice(0, 4).map((sc) => (
                        <button
                          key={sc.id}
                          type="button"
                          onClick={() => handleTriggerScenario(sc)}
                          className="text-left p-3.5 rounded-xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 hover:border-teal-500 dark:hover:border-teal-500 transition-all shadow-sm space-y-1 cursor-pointer"
                        >
                          <div className="flex items-center justify-between text-[10.5px] font-bold text-teal-700 dark:text-teal-400">
                            <span>{sc.meta}</span>
                            <span>-&gt;</span>
                          </div>
                          <div className="text-xs font-semibold text-stone-900 dark:text-slate-100">
                            {sc.title}
                          </div>
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              /* Screen B: Conversation Stream */
              <div className="space-y-4 pb-8 pt-2">
                <div className="flex items-center justify-between border-b border-stone-200/80 dark:border-slate-800 pb-2.5 mb-2">
                  <div className="flex items-center gap-2 text-xs font-semibold text-stone-500 dark:text-slate-400">
                    <span className="w-2 h-2 rounded-full bg-teal-600" />
                    <span>Evidence Session</span>
                    {currentContextState?.clarification_turn_count ? (
                      <span className="bg-teal-50 dark:bg-teal-950/60 text-teal-800 dark:text-teal-300 border border-teal-200 dark:border-teal-800 px-2 py-0.5 rounded-full text-[10px] font-semibold">
                        Turn {currentContextState.clarification_turn_count}
                      </span>
                    ) : null}
                  </div>
                  <button
                    type="button"
                    onClick={handleResetConversation}
                    className="inline-flex items-center gap-1.5 text-xs font-medium text-stone-500 dark:text-slate-400 hover:text-teal-800 dark:hover:text-teal-300 bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 hover:border-teal-300 px-2.5 py-1 rounded-lg transition-colors cursor-pointer shadow-sm"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                    <span>New Question</span>
                  </button>
                </div>

                {messages.map((msg, idx) => (
                  <ChatMessageItem
                    key={msg.id}
                    message={msg}
                    isLatestAssistant={idx === lastAssistantIdx}
                    isLoading={isLoading}
                    voiceEnabled={voiceEnabled}
                    onSelectOption={(opt) => handleSendMessage(opt)}
                  />
                ))}

                {isLoading && (
                  <div className="flex gap-3 justify-start items-center text-stone-500 dark:text-slate-400 text-xs py-2 pl-2">
                    <Loader2 className="w-4 h-4 animate-spin text-teal-700 dark:text-teal-400" />
                    <span>Searching trusted clinical evidence...</span>
                  </div>
                )}

                <div ref={messagesEndRef} />
              </div>
            )}
          </main>
        </div>

        <ChatInput
          onSendMessage={(text, lang) => handleSendMessage(text, lang)}
          isLoading={isLoading}
          responseLang={responseLang}
          onResponseLangChange={setResponseLang}
          voiceEnabled={voiceEnabled}
          onToggleVoiceEnabled={() => setVoiceEnabled((prev) => !prev)}
        />
      </div>

      <VoiceStudioModal
        isOpen={voiceModalOpen}
        onClose={() => setVoiceModalOpen(false)}
        voiceHealth={voiceHealth}
        voiceOnline={Boolean(voiceHealth)}
        onVoiceTranscriptSubmit={(transcript) => handleSendMessage(transcript, responseLang)}
      />

      <SystemSpecsModal
        isOpen={specsModalOpen}
        onClose={() => setSpecsModalOpen(false)}
        health={health}
        voiceHealth={voiceHealth}
      />
    </div>
  );
};
export default App;
