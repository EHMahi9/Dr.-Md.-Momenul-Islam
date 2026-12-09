import React, { useMemo, useState } from 'react';
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  Info,
  Layers,
  Play,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';
import { Message, RetrievalOutcomeState, RetrievedEvidenceChunk } from '../types';
import { EvidenceCard } from './EvidenceCard';
import { CitationLink } from './CitationLink';
import { AudioPlayButton } from './AudioPlayButton';
import { OUTCOME_LABELS, UI_STRINGS, UiLang, resolveUiLang } from '../i18n';
import { cadenceForTurn, fetchPrototypeAudioUrl, hasBengaliScript } from '../services/voiceClient';

interface ChatMessageItemProps {
  message: Message;
  preferredUiLang?: UiLang;
  onSelectOption?: (text: string) => void;
  onOpenSpecs?: () => void;
  onResetQuestion?: () => void;
  isLatestAssistant?: boolean;
  isLoading?: boolean;
  voiceEnabled?: boolean;
  voiceOnline?: boolean;
}

function cleanDisplayGuidance(raw: string): string {
  return raw
    .replace(/^Grounded NHS guidance \(LLM generation disabled[^)]*\):\s*/i, '')
    .replace(/^যাচাইকৃত এনএইচএস \(NHS England\) নির্দেশিকার বাংলা অনুবাদ[^:\n]*:\s*/i, '')
    .replace(/^LLM generation is disabled by research protocol\.\s*/i, '')
    .replace(/(\[\d+\]\s+[^\n(]+?)\s*\(DOC-NHS-\d+-[A-Z0-9-]+\):/g, '$1:')
    .trim();
}

function extractBanglaWarningsFromGuidance(guidance: string): string[] {
  if (!guidance || !hasBengaliScript(guidance)) return [];
  const warnings: string[] = [];
  const seen = new Set<string>();
  const markerRe = /(অবিলম্বে\s+জরুরি\s+পদক্ষেপ|৯৯৯\s*[-–—]?\s*(?:এ|তে)?\s*কল|জরুরি\s+পরামর্শ|১১১\s*[-–—]?\s*(?:এ|তে)?\s*কল)/;
  const lines = guidance
    .split(/\n+/)
    .map((l) => l.trim())
    .filter(Boolean);
  let collecting = false;
  const buffer: string[] = [];

  const flush = () => {
    if (buffer.length > 0) {
      const text = buffer.join(' · ');
      if (!seen.has(text)) {
        seen.add(text);
        warnings.push(text);
      }
      buffer.length = 0;
    }
    collecting = false;
  };

  for (const ln of lines) {
    if (/^\[\d+\]\s+/.test(ln) || /^(তথ্য:|নিকটতম)/.test(ln)) {
      flush();
      continue;
    }
    if (markerRe.test(ln)) {
      flush();
      collecting = true;
      buffer.push(ln);
    } else if (collecting) {
      buffer.push(ln);
    }
  }
  flush();
  return warnings.slice(0, 3);
}

function extractUrgentWarnings(evidence: RetrievedEvidenceChunk[]): string[] {
  const anchorId = evidence[0]?.parent_source_id;
  const relevant = evidence.filter(
    (c, idx) => idx === 0 || (c.parent_source_id === anchorId && c.rerank_score >= 0.35)
  );
  const warnings: string[] = [];
  const seen = new Set<string>();
  const markerRe = /\b(immediate\s+action\s+required|call\s+999|go\s+to\s+a&e|urgent\s+advice|call\s+111)\b/i;

  for (const chunk of relevant) {
    const lines = (chunk.text || '')
      .split(/\n+/)
      .map((l) => l.trim())
      .filter(Boolean);
    let collecting = false;
    const buffer: string[] = [];

    const flush = () => {
      if (buffer.length > 0) {
        const text = buffer.join(' · ');
        if (!seen.has(text)) {
          seen.add(text);
          warnings.push(text);
        }
        buffer.length = 0;
      }
      collecting = false;
    };

    for (const ln of lines) {
      if (markerRe.test(ln)) {
        flush();
        collecting = true;
        buffer.push(ln);
      } else if (collecting) {
        if (/^(Find your nearest|Information:|Do not drive)/i.test(ln)) {
          flush();
        } else {
          buffer.push(ln);
        }
      }
    }
    flush();
  }
  return warnings.slice(0, 3);
}

export const ChatMessageItem: React.FC<ChatMessageItemProps> = ({
  message,
  preferredUiLang,
  onSelectOption,
  onOpenSpecs,
  onResetQuestion,
  isLatestAssistant = true,
  isLoading = false,
  voiceEnabled = true,
  voiceOnline = true,
}) => {
  const activeUiLang: UiLang =
    preferredUiLang || resolveUiLang(message.responseLanguage || message.queryUnderstanding?.resolved_response_language);
  const strings = UI_STRINGS[activeUiLang];
  const isUser = message.sender === 'user';
  const [showEvidence, setShowEvidence] = useState(false);
  const [showDiagnostics, setShowDiagnostics] = useState(false);
  const [showAltTranslation, setShowAltTranslation] = useState(false);
  const [auditOrigUrl, setAuditOrigUrl] = useState<string | null>(null);
  const [auditSynthUrl, setAuditSynthUrl] = useState<string | null>(null);
  const [auditErr, setAuditErr] = useState<string | null>(null);

  const evidence = message.evidence || [];
  const cleanedGuidanceText = cleanDisplayGuidance(message.generationResult?.answer || '');
  const banglaWarnings = useMemo(() => extractBanglaWarningsFromGuidance(cleanedGuidanceText), [cleanedGuidanceText]);
  const englishWarnings = useMemo(() => extractUrgentWarnings(evidence), [evidence]);
  const urgentWarnings = banglaWarnings.length > 0 ? banglaWarnings : englishWarnings;

  if (isUser) {
    return (
      <div className="flex justify-end mb-5">
        <div className="bg-teal-700 text-white rounded-2xl rounded-tr-sm px-4 py-2.5 max-w-[85%] sm:max-w-[75%] shadow-sm">
          <p className="text-sm leading-relaxed whitespace-pre-wrap">{message.text}</p>
        </div>
      </div>
    );
  }

  if (message.isVoiceAuditDemo) {
    const loadComparison = async (kind: 'original' | 'synthetic') => {
      setAuditErr(null);
      try {
        if (kind === 'original') {
          const url = await fetchPrototypeAudioUrl('ref_father_golden_a.mp3', 'original');
          setAuditOrigUrl(url);
        } else {
          const url = await fetchPrototypeAudioUrl('bench_03.mp3', 'synthetic');
          setAuditSynthUrl(url);
        }
      } catch (err: unknown) {
        const e = err as { message?: string };
        setAuditErr(e?.message || 'Unable to reach voice sidecar.');
      }
    };

    return (
      <div className="flex gap-3 items-start mb-6">
        <div className="w-7 h-7 rounded-lg bg-teal-700 text-white flex items-center justify-center flex-shrink-0 mt-0.5">
          <Activity className="w-3.5 h-3.5" />
        </div>
        <div className="flex-1 bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 rounded-2xl p-4 sm:p-5 shadow-sm space-y-3">
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-teal-800 dark:text-teal-300">
              <ShieldCheck className="w-4 h-4" />
              {strings.provenanceHeading}
            </span>
            <span className="text-[11px] text-stone-400 dark:text-slate-500">{message.timestamp}</span>
          </div>
          <p className="text-xs sm:text-sm text-stone-600 dark:text-slate-300 leading-relaxed whitespace-pre-line">
            {message.text}
          </p>
          {auditErr && (
            <p role="alert" className="text-xs text-rose-700 dark:text-rose-300">
              {auditErr}
            </p>
          )}
          <div className="grid sm:grid-cols-2 gap-3">
            <div className="p-3 rounded-xl border border-amber-200 dark:border-amber-900/70 bg-amber-50/40 dark:bg-amber-950/20 space-y-2">
              <div className="text-xs font-semibold text-amber-900 dark:text-amber-300">
                {strings.origClipTitle}
              </div>
              {auditOrigUrl ? (
                <audio controls autoPlay src={auditOrigUrl} className="w-full h-9" />
              ) : (
                <button
                  type="button"
                  disabled={!voiceOnline}
                  onClick={() => loadComparison('original')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-amber-700 hover:bg-amber-800 disabled:opacity-50 text-white text-xs font-semibold"
                >
                  <Play className="w-3.5 h-3.5" />
                  <span>{voiceOnline ? strings.loadOrig : strings.voiceOfflineBtn}</span>
                </button>
              )}
            </div>
            <div className="p-3 rounded-xl border border-teal-200 dark:border-teal-900/70 bg-teal-50/40 dark:bg-teal-950/20 space-y-2">
              <div className="text-xs font-semibold text-teal-900 dark:text-teal-300">
                {strings.synthClipTitle}
              </div>
              {auditSynthUrl ? (
                <audio controls autoPlay src={auditSynthUrl} className="w-full h-9" />
              ) : (
                <button
                  type="button"
                  disabled={!voiceOnline}
                  onClick={() => loadComparison('synthetic')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-teal-700 hover:bg-teal-800 disabled:opacity-50 text-white text-xs font-semibold"
                >
                  <Play className="w-3.5 h-3.5" />
                  <span>{voiceOnline ? strings.loadSynth : strings.voiceOfflineBtn}</span>
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    );
  }

  const qu = message.queryUnderstanding;
  const uiLang: UiLang = activeUiLang;
  const policy = message.evidencePresentationPolicy || 'SHOW_GROUNDING_CARDS';
  const outcome: RetrievalOutcomeState = message.outcomeState || 'SUPPORTED_RETRIEVAL';
  const assessment = message.confidenceAssessment;
  const genResult = message.generationResult;
  const genStatus = genResult?.generation_status || (message.generationEnabled ? 'COMPLETED' : 'DISABLED');

  const isEmergency = Boolean(
    qu?.is_emergency || message.nextAction === 'EMERGENCY' || policy === 'SHOW_EMERGENCY_OVERRIDE'
  );
  const isSafetyRefusal = !isEmergency && genStatus === 'REFUSED_SAFETY';
  const isAbstention =
    policy === 'SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION' ||
    outcome === 'NO_RELEVANT_EVIDENCE' ||
    outcome === 'UNSUPPORTED_BY_ACTIVE_CORPUS';

  const cleanedGuidance = genResult?.answer ? cleanDisplayGuidance(genResult.answer) : '';
  const hasGroundedAnswer = Boolean(
    cleanedGuidance &&
      (genStatus === 'COMPLETED' || (genStatus === 'DISABLED' && (genResult?.citations?.length || 0) > 0))
  );

  const speakableText = (() => {
    if (isSafetyRefusal) return '';
    if (isEmergency) {
      return uiLang === 'bn'
        ? qu?.emergency_advice?.action_advice_bn || qu?.emergency_advice?.action_advice_en || ''
        : qu?.emergency_advice?.action_advice_en || qu?.emergency_advice?.action_advice_bn || '';
    }
    if (qu?.clarification_question) {
      return uiLang === 'bn'
        ? qu.clarification_question.question_text_bn || qu.clarification_question.question_text_en
        : qu.clarification_question.question_text_en || qu.clarification_question.question_text_bn;
    }
    if (hasGroundedAnswer) {
      return cleanedGuidance.replace(/\[\d+\]\s*/g, '');
    }
    if (!isAbstention && evidence.length > 0) {
      return `${evidence[0].source_title}. ${evidence[0].text}`;
    }
    return '';
  })();

  const handleOptionClick = (opt: string) => {
    const low = opt.toLowerCase();
    if ((low.includes('view covered conditions') || opt.includes('অন্তর্ভুক্ত বিষয়')) && onOpenSpecs) {
      onOpenSpecs();
      return;
    }
    if ((low.includes('ask another') || opt.includes('অন্য একটি')) && onResetQuestion) {
      onResetQuestion();
      return;
    }
    onSelectOption?.(opt);
  };

  const primaryEmergencyText =
    uiLang === 'bn'
      ? qu?.emergency_advice?.action_advice_bn || message.text
      : qu?.emergency_advice?.action_advice_en || message.text;
  const secondaryEmergencyText =
    uiLang === 'bn' ? qu?.emergency_advice?.action_advice_en : qu?.emergency_advice?.action_advice_bn;

  const primaryClarificationText = qu?.clarification_question
    ? uiLang === 'bn'
      ? qu.clarification_question.question_text_bn
      : qu.clarification_question.question_text_en
    : '';
  const secondaryClarificationText = qu?.clarification_question
    ? uiLang === 'bn'
      ? qu.clarification_question.question_text_en
      : qu.clarification_question.question_text_bn
    : '';

  return (
    <div className="flex gap-3 items-start mb-6">
      <div className="w-7 h-7 rounded-lg bg-teal-700 text-white flex items-center justify-center flex-shrink-0 mt-0.5">
        <Activity className="w-3.5 h-3.5" />
      </div>

      <div className="flex-1 min-w-0 space-y-3">
        {isEmergency ? (
          <div
            role="alert"
            className="bg-red-600 text-white p-4 sm:p-5 rounded-2xl shadow-sm space-y-2.5 border border-red-700"
          >
            <div className="flex items-center gap-2 font-bold text-sm sm:text-base">
              <ShieldAlert className="w-5 h-5 flex-shrink-0" />
              <span>
                {qu?.emergency_advice
                  ? uiLang === 'bn'
                    ? qu.emergency_advice.alert_title_bn
                    : qu.emergency_advice.alert_title_en
                  : uiLang === 'bn'
                    ? 'সম্ভাব্য জরুরি স্বাস্থ্য ঝুঁকি'
                    : 'Potential Medical Emergency'}
              </span>
            </div>
            <p className="text-sm leading-relaxed text-red-50">{primaryEmergencyText}</p>
            {secondaryEmergencyText && (
              <div>
                <button
                  type="button"
                  onClick={() => setShowAltTranslation((p) => !p)}
                  className="text-xs underline text-red-100/90 hover:text-white"
                >
                  {showAltTranslation ? strings.hideTranslation : strings.showTranslation}
                </button>
                {showAltTranslation && (
                  <p className="text-xs leading-relaxed text-red-100 mt-1.5">{secondaryEmergencyText}</p>
                )}
              </div>
            )}
            <div className="pt-2.5 border-t border-red-500/60 flex items-center justify-between text-xs font-semibold flex-wrap gap-2">
              <span>{strings.emergencyHelpline}:</span>
              <span className="bg-white text-red-700 px-2.5 py-0.5 rounded-md font-mono font-bold">
                {qu?.emergency_advice?.emergency_contact || '999'}
              </span>
            </div>
          </div>
        ) : (
          <div className="bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 rounded-2xl p-4 sm:p-5 shadow-sm space-y-3.5">
            {/* Compact Status Header */}
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <div className="flex items-center gap-2 flex-wrap">
                {!isSafetyRefusal && (
                  <span
                    className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium border ${
                      outcome === 'SUPPORTED_RETRIEVAL'
                        ? 'bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-800'
                        : outcome === 'LOW_CONFIDENCE_RETRIEVAL'
                          ? 'bg-amber-50 dark:bg-amber-950/50 text-amber-800 dark:text-amber-300 border-amber-200 dark:border-amber-800'
                          : 'bg-stone-100 dark:bg-slate-800 text-stone-700 dark:text-slate-300 border-stone-200 dark:border-slate-700'
                    }`}
                  >
                    {OUTCOME_LABELS[outcome][uiLang]}
                  </span>
                )}
                {message.nextAction === 'CLARIFY' && (
                  <span className="text-[11px] font-medium text-teal-700 dark:text-teal-300 bg-teal-50 dark:bg-teal-950/50 px-2 py-0.5 rounded-full border border-teal-200 dark:border-teal-800">
                    {strings.clarificationHeader} ({message.contextState?.clarification_turn_count || 1}/3)
                  </span>
                )}
              </div>
              <span className="text-[11px] text-stone-600 dark:text-slate-300">{message.timestamp}</span>
            </div>

            {/* Clarification / Out-of-Scope Guided Prompt */}
            {qu?.clarification_question && (
              <div className="space-y-2.5">
                <p className="text-sm leading-relaxed text-stone-800 dark:text-slate-100 font-medium">
                  {primaryClarificationText}
                </p>
                {secondaryClarificationText && (
                  <div>
                    <button
                      type="button"
                      onClick={() => setShowAltTranslation((p) => !p)}
                      className="text-xs text-teal-700 dark:text-teal-400 hover:underline"
                    >
                      {showAltTranslation ? strings.hideTranslation : strings.showTranslation}
                    </button>
                    {showAltTranslation && (
                      <p className="text-xs text-stone-500 dark:text-slate-400 mt-1">
                        {secondaryClarificationText}
                      </p>
                    )}
                  </div>
                )}
                {qu.clarification_question.options.length > 0 && isLatestAssistant && (
                  <div className="pt-1 flex items-center gap-2 flex-wrap">
                    <span className="text-[11px] text-stone-500 dark:text-slate-400">
                      {strings.pickOption}
                    </span>
                    {qu.clarification_question.options.map((opt, idx) => (
                      <button
                        key={idx}
                        type="button"
                        disabled={isLoading}
                        onClick={() => handleOptionClick(opt)}
                        className="bg-stone-50 dark:bg-slate-800 hover:bg-teal-50 dark:hover:bg-teal-950/60 hover:border-teal-400 disabled:opacity-50 text-stone-800 dark:text-slate-200 border border-stone-200 dark:border-slate-700 px-3 py-1.5 rounded-full text-xs font-medium transition-colors cursor-pointer disabled:cursor-not-allowed"
                      >
                        {opt}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Primary Safety Refusal OR Extractive Clinical Guidance OR Calm Abstention */}
            {isSafetyRefusal ? (
              <div
                role="alert"
                className="bg-rose-50/70 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900 rounded-xl p-3.5 text-sm text-rose-900 dark:text-rose-200 leading-relaxed space-y-1"
              >
                <div className="flex items-center gap-1.5 font-semibold text-xs text-rose-800 dark:text-rose-300">
                  <ShieldAlert className="w-4 h-4" />
                  <span>{strings.safetyTitle}</span>
                </div>
                <p>{genResult?.answer || message.text}</p>
              </div>
            ) : hasGroundedAnswer ? (
              <div className="space-y-3">
                {hasBengaliScript(cleanedGuidance) ? (
                  <p className="text-xs font-medium text-teal-800 dark:text-teal-300 bg-teal-50/70 dark:bg-teal-950/30 border border-teal-200/60 dark:border-teal-900 rounded-lg px-2.5 py-1.5">
                    {strings.banglaTranslationNotice}
                  </p>
                ) : (
                  uiLang === 'bn' && (
                    <p className="text-xs font-medium text-teal-800 dark:text-teal-300 bg-teal-50/70 dark:bg-teal-950/30 border border-teal-200/60 dark:border-teal-900 rounded-lg px-2.5 py-1.5">
                      {strings.englishVerbatimNotice}
                    </p>
                  )
                )}
                <div className="text-sm leading-relaxed text-stone-800 dark:text-slate-200 whitespace-pre-line">
                  {cleanedGuidance}
                </div>

                {genResult?.citations && genResult.citations.length > 0 && (
                  <div className="flex items-center gap-1.5 flex-wrap pt-1">
                    {genResult.citations.map((cit) => (
                      <CitationLink key={cit.citation_index} citation={cit} />
                    ))}
                    <span className="inline-flex items-center gap-1 text-[10.5px] text-stone-400 dark:text-slate-500 ml-1">
                      <Sparkles className="w-3 h-3 text-teal-600 dark:text-teal-400" />
                      {strings.verifiedBadge}
                    </span>
                  </div>
                )}

                {urgentWarnings.length > 0 && (
                  <div className="rounded-xl bg-amber-50/70 dark:bg-amber-950/30 border border-amber-200/80 dark:border-amber-900 p-3 space-y-1">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-amber-900 dark:text-amber-300">
                      <AlertTriangle className="w-3.5 h-3.5" />
                      <span>{strings.urgentCareTitle}</span>
                    </div>
                    <ul className="space-y-1 text-xs text-amber-900/90 dark:text-amber-200/90 leading-relaxed">
                      {urgentWarnings.map((w, i) => (
                        <li key={i}>{w}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            ) : !qu?.clarification_question && !isAbstention && evidence.length > 0 ? (
              <div className="space-y-3">
                {uiLang === 'bn' && (
                  <p className="text-xs font-medium text-teal-800 dark:text-teal-300 bg-teal-50/70 dark:bg-teal-950/30 border border-teal-200/60 dark:border-teal-900 rounded-lg px-2.5 py-1.5">
                    {strings.englishVerbatimNotice}
                  </p>
                )}
                <div className="text-sm leading-relaxed text-stone-800 dark:text-slate-200 whitespace-pre-line">
                  <span className="font-semibold">[1] {evidence[0].source_title}:</span>{'\n'}
                  {evidence[0].text}
                </div>
                {urgentWarnings.length > 0 && (
                  <div className="rounded-xl bg-amber-50/70 dark:bg-amber-950/30 border border-amber-200/80 dark:border-amber-900 p-3 space-y-1">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-amber-900 dark:text-amber-300">
                      <AlertTriangle className="w-3.5 h-3.5" />
                      <span>{strings.urgentCareTitle}</span>
                    </div>
                    <ul className="space-y-1 text-xs text-amber-900/90 dark:text-amber-200/90 leading-relaxed">
                      {urgentWarnings.map((w, i) => (
                        <li key={i}>{w}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            ) : !qu?.clarification_question ? (
              <div className="rounded-xl bg-stone-50 dark:bg-slate-950/60 border border-stone-200 dark:border-slate-800 p-3.5 text-xs sm:text-sm text-stone-700 dark:text-slate-300 space-y-1">
                <div className="flex items-center gap-1.5 font-semibold text-xs text-stone-800 dark:text-slate-200">
                  <AlertCircle className="w-4 h-4 text-amber-600 dark:text-amber-400" />
                  <span>{strings.abstentionTitle}</span>
                </div>
                <p>
                  {uiLang === 'bn' && (!cleanedGuidance || /no relevant clinical evidence|abstention/i.test(cleanedGuidance))
                    ? strings.abstentionFallback
                    : cleanedGuidance || assessment?.summary_reason || message.text}
                </p>
              </div>
            ) : null}

            {/* Accordions: Sources & Why this answer (Collapsed by Default) */}
            {(evidence.length > 0 || assessment) && (
              <div className="pt-2 border-t border-stone-100 dark:border-slate-800 flex items-center gap-4 flex-wrap text-xs">
                {evidence.length > 0 && (
                  <button
                    type="button"
                    aria-expanded={showEvidence}
                    onClick={() => setShowEvidence((p) => !p)}
                    className="inline-flex items-center gap-1.5 font-medium text-teal-700 dark:text-teal-300 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500 rounded px-1 py-0.5 cursor-pointer"
                  >
                    <Layers className="w-3.5 h-3.5" />
                    <span>{strings.sourcesLabel(evidence.length)}</span>
                    {showEvidence ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
                  </button>
                )}

                {assessment && (
                  <button
                    type="button"
                    aria-expanded={showDiagnostics}
                    onClick={() => setShowDiagnostics((p) => !p)}
                    className="inline-flex items-center gap-1 text-stone-600 dark:text-slate-300 hover:text-stone-900 dark:hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500 rounded px-1 py-0.5 cursor-pointer"
                  >
                    <Info className="w-3.5 h-3.5" />
                    <span>{strings.diagnosticsLabel}</span>
                    {showDiagnostics ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                  </button>
                )}
              </div>
            )}

            {showDiagnostics && (
              <div className="p-3 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800 text-xs text-stone-600 dark:text-slate-300 space-y-1.5">
                {assessment?.summary_reason && <p>{assessment.summary_reason}</p>}
                {message.contextState &&
                  (message.contextState.symptom ||
                    message.contextState.body_location ||
                    message.contextState.duration) && (
                    <div className="flex flex-wrap gap-1.5 pt-0.5 text-[11px]">
                      {message.contextState.body_location && (
                        <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
                          {strings.locationLabel}: {message.contextState.body_location}
                        </span>
                      )}
                      {message.contextState.symptom && (
                        <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
                          {strings.symptomLabel}: {message.contextState.symptom}
                        </span>
                      )}
                      {message.contextState.duration && (
                        <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700">
                          {strings.durationLabel}: {message.contextState.duration}
                        </span>
                      )}
                    </div>
                  )}
                {message.retrievalMetadata && (
                  <p className="text-[11px] font-mono text-stone-600 dark:text-slate-300">
                    {message.retrievalMetadata.strategy_name} · {message.retrievalMetadata.active_chunks_count} {strings.chunksLabel}
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        {/* Voice Playback (shown cleanly below card when enabled and non-empty) */}
        {voiceEnabled && speakableText && (
          <AudioPlayButton
            text={speakableText}
            cadence={cadenceForTurn(message.nextAction)}
            variant="block"
            voiceOnline={voiceOnline}
            uiLang={uiLang}
          />
        )}

        {/* Expanded NHS Source Passages */}
        {showEvidence && evidence.length > 0 && !isEmergency && (
          <div className="grid grid-cols-1 gap-3 pt-1">
            {evidence.map((chunk, idx) => (
              <EvidenceCard key={chunk.chunk_id || idx} chunk={chunk} isTopRank={idx === 0} uiLang={uiLang} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
export default ChatMessageItem;
