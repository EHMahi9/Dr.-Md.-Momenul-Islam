import React, { useState } from 'react';
import {
  User,
  Activity,
  AlertCircle,
  ChevronDown,
  ChevronUp,
  Layers,
  CheckCircle2,
  AlertTriangle,
  HelpCircle,
  XCircle,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  BookOpen,
  Info,
  Play,
} from 'lucide-react';
import { Message, RetrievalOutcomeState } from '../types';
import { EvidenceCard } from './EvidenceCard';
import { CitationLink } from './CitationLink';
import { AudioPlayButton } from './AudioPlayButton';
import { cadenceForTurn, fetchPrototypeAudioUrl } from '../services/voiceClient';

interface ChatMessageItemProps {
  message: Message;
  onSelectOption?: (text: string) => void;
  isLatestAssistant?: boolean;
  isLoading?: boolean;
  voiceEnabled?: boolean;
}

export const ChatMessageItem: React.FC<ChatMessageItemProps> = ({
  message,
  onSelectOption,
  isLatestAssistant = true,
  isLoading = false,
  voiceEnabled = true,
}) => {
  const isUser = message.sender === 'user';
  const policy = message.evidencePresentationPolicy || 'SHOW_GROUNDING_CARDS';
  const isAbstention =
    policy === 'SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION' ||
    message.outcomeState === 'NO_RELEVANT_EVIDENCE' ||
    message.outcomeState === 'UNSUPPORTED_BY_ACTIVE_CORPUS';

  const [showEvidence, setShowEvidence] = useState(!isAbstention);
  const [showDiagnostics, setShowDiagnostics] = useState(false);
  const [auditOrigUrl, setAuditOrigUrl] = useState<string | null>(null);
  const [auditSynthUrl, setAuditSynthUrl] = useState<string | null>(null);
  const [auditErr, setAuditErr] = useState<string | null>(null);

  if (isUser) {
    return (
      <div className="flex gap-3 justify-end items-start mb-6">
        <div className="bg-teal-700 text-white rounded-2xl rounded-tr-sm px-4 py-3 max-w-[85%] sm:max-w-[70%] shadow-sm">
          <p className="text-sm leading-relaxed whitespace-pre-wrap">{message.text}</p>
          <div className="text-[10px] text-teal-200 mt-1 text-right">{message.timestamp}</div>
        </div>
        <div className="w-8 h-8 rounded-full bg-stone-200 dark:bg-slate-800 text-stone-600 dark:text-slate-300 flex items-center justify-center flex-shrink-0 text-xs font-semibold">
          <User className="w-4 h-4" />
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
      <div className="flex gap-3 justify-start items-start mb-8">
        <div className="w-8 h-8 rounded-full bg-teal-700 text-white flex items-center justify-center flex-shrink-0 shadow-sm">
          <Activity className="w-4 h-4" />
        </div>
        <div className="flex-1 max-w-full sm:max-w-[90%] bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 rounded-2xl p-4 sm:p-5 shadow-sm space-y-3">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <span className="inline-flex items-center gap-1.5 bg-emerald-50 dark:bg-emerald-950/50 text-emerald-800 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 px-2.5 py-1 rounded-full text-xs font-medium">
              <ShieldCheck className="w-3.5 h-3.5" />
              Ethical Voice Provenance Audit
            </span>
            <span className="text-[11px] text-stone-400 dark:text-slate-500">{message.timestamp}</span>
          </div>
          <p className="text-xs sm:text-sm text-stone-700 dark:text-slate-200 leading-relaxed whitespace-pre-line">
            {message.text}
          </p>
          {auditErr && (
            <p role="alert" className="text-xs text-rose-700 dark:text-rose-300">
              {auditErr}
            </p>
          )}
          <div className="grid sm:grid-cols-2 gap-3">
            <div className="p-3 rounded-xl border border-amber-200 dark:border-amber-900/70 bg-amber-50/50 dark:bg-amber-950/20 space-y-2">
              <div className="text-xs font-bold text-amber-900 dark:text-amber-300">
                1. Authentic Original Interview Audio
              </div>
              <p className="text-[11px] text-stone-600 dark:text-slate-400">
                Historical clip of Dr. Md. Momenul Islam (`X-Voice-Provenance` verified).
              </p>
              {auditOrigUrl ? (
                <audio controls autoPlay src={auditOrigUrl} className="w-full h-9" />
              ) : (
                <button
                  type="button"
                  onClick={() => loadComparison('original')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-amber-700 hover:bg-amber-800 text-white text-xs font-semibold"
                >
                  <Play className="w-3.5 h-3.5" />
                  <span>Load Authentic Clip</span>
                </button>
              )}
            </div>
            <div className="p-3 rounded-xl border border-teal-200 dark:border-teal-900/70 bg-teal-50/50 dark:bg-teal-950/20 space-y-2">
              <div className="text-xs font-bold text-teal-900 dark:text-teal-300">
                2. IndicF5 AI Synthetic Tribute
              </div>
              <p className="text-[11px] text-stone-600 dark:text-slate-400">
                Zero-shot synthetic attribution statement (`X-AI-Synthetic-Attribution` verified).
              </p>
              {auditSynthUrl ? (
                <audio controls autoPlay src={auditSynthUrl} className="w-full h-9" />
              ) : (
                <button
                  type="button"
                  onClick={() => loadComparison('synthetic')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-teal-700 hover:bg-teal-800 text-white text-xs font-semibold"
                >
                  <Play className="w-3.5 h-3.5" />
                  <span>Load AI Attribution Clip</span>
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    );
  }

  const evidence = message.evidence || [];
  const outcome = message.outcomeState || 'SUPPORTED_RETRIEVAL';
  const assessment = message.confidenceAssessment;
  const genResult = message.generationResult;
  const genStatus = genResult?.generation_status || (message.generationEnabled ? 'COMPLETED' : 'DISABLED');
  const qu = message.queryUnderstanding;
  const isEmergency = Boolean(
    qu?.is_emergency || message.nextAction === 'EMERGENCY' || policy === 'SHOW_EMERGENCY_OVERRIDE'
  );
  const isSafetyRefusal = !isEmergency && genStatus === 'REFUSED_SAFETY';

  // Choose concise, verified speakable text strictly from grounded/clarification/emergency content
  const speakableText = (() => {
    if (isSafetyRefusal) return '';
    if (isEmergency) {
      return qu?.emergency_advice?.action_advice_bn || qu?.emergency_advice?.action_advice_en || message.text || '';
    }
    if (qu?.clarification_question) {
      return qu.clarification_question.question_text_bn || qu.clarification_question.question_text_en || '';
    }
    if (genResult?.answer && genStatus === 'COMPLETED') {
      return genResult.answer;
    }
    if (!isAbstention && evidence.length > 0) {
      const top = evidence[0];
      return `${top.source_title}. ${top.text.slice(0, 420)}`;
    }
    return assessment?.summary_reason || message.text || '';
  })();

  const renderOutcomeBadge = (state: RetrievalOutcomeState) => {
    switch (state) {
      case 'SUPPORTED_RETRIEVAL':
        return (
          <div className="flex items-center gap-1.5 bg-emerald-50 dark:bg-emerald-950/50 text-emerald-800 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 px-2.5 py-1 rounded-full text-xs font-medium">
            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
            <span>Strong Clinical Evidence Found</span>
          </div>
        );
      case 'LOW_CONFIDENCE_RETRIEVAL':
        return (
          <div className="flex items-center gap-1.5 bg-amber-50 dark:bg-amber-950/50 text-amber-800 dark:text-amber-300 border border-amber-200 dark:border-amber-800 px-2.5 py-1 rounded-full text-xs font-medium">
            <AlertTriangle className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400" />
            <span>Limited Evidence Coverage</span>
          </div>
        );
      case 'POSSIBLE_MISMATCH':
        return (
          <div className="flex items-center gap-1.5 bg-stone-100 dark:bg-slate-800 text-stone-700 dark:text-slate-300 border border-stone-200 dark:border-slate-700 px-2.5 py-1 rounded-full text-xs font-medium">
            <HelpCircle className="w-3.5 h-3.5 text-stone-500" />
            <span>Possible Topic Mismatch</span>
          </div>
        );
      case 'UNSUPPORTED_BY_ACTIVE_CORPUS':
        return (
          <div className="flex items-center gap-1.5 bg-rose-50 dark:bg-rose-950/50 text-rose-800 dark:text-rose-300 border border-rose-200 dark:border-rose-800 px-2.5 py-1 rounded-full text-xs font-medium">
            <XCircle className="w-3.5 h-3.5 text-rose-600 dark:text-rose-400" />
            <span>Topic Not in Active Knowledge Base</span>
          </div>
        );
      case 'NO_RELEVANT_EVIDENCE':
      default:
        return (
          <div className="flex items-center gap-1.5 bg-stone-100 dark:bg-slate-800 text-stone-700 dark:text-slate-300 border border-stone-300 dark:border-slate-700 px-2.5 py-1 rounded-full text-xs font-medium">
            <ShieldAlert className="w-3.5 h-3.5 text-stone-500" />
            <span>No Supporting Evidence Found</span>
          </div>
        );
    }
  };

  const renderGenerationContent = () => {
    switch (genStatus) {
      case 'COMPLETED':
        if (!genResult) return null;
        return (
          <div className="space-y-3 pt-1">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-teal-800 dark:text-teal-300 border-b border-stone-100 dark:border-slate-800 pb-2">
              <Sparkles className="w-3.5 h-3.5 text-teal-600 dark:text-teal-400" />
              <span>Evidence-Grounded Synthesis ({genResult.provider_name})</span>
            </div>

            <div className="text-sm leading-relaxed text-stone-800 dark:text-slate-200 whitespace-pre-line font-sans">
              {genResult.answer}
            </div>

            {genResult.citations && genResult.citations.length > 0 && (
              <div className="pt-2 flex items-center gap-1.5 flex-wrap">
                <span className="text-[11px] font-medium text-stone-500 dark:text-slate-400 mr-1">
                  Grounded References:
                </span>
                {genResult.citations.map((cit) => (
                  <CitationLink key={cit.citation_index} citation={cit} />
                ))}
              </div>
            )}

            <div className="text-[11px] text-stone-400 dark:text-slate-500 italic pt-1 border-t border-stone-100 dark:border-slate-800">
              {genResult.disclaimer}
            </div>
          </div>
        );

      case 'REFUSED_SAFETY':
        return (
          <div className="bg-rose-50/80 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900 rounded-xl p-4 text-xs text-rose-900 dark:text-rose-200 leading-relaxed space-y-1.5">
            <div className="flex items-center gap-1.5 font-semibold text-xs text-rose-800 dark:text-rose-300">
              <ShieldAlert className="w-4 h-4 text-rose-600 dark:text-rose-400" />
              <span>Safety Guardrail Triggered</span>
            </div>
            <p className="text-xs leading-relaxed">
              {genResult?.refusal_reason || 'Direct synthesis refused for potential emergency or high-risk inquiry.'}
            </p>
          </div>
        );

      case 'REFUSED_INSUFFICIENT_EVIDENCE':
        return (
          <div className="bg-amber-50/80 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-900 rounded-xl p-4 text-xs text-amber-900 dark:text-amber-200 leading-relaxed space-y-1.5">
            <div className="flex items-center gap-1.5 font-semibold text-xs text-amber-800 dark:text-amber-300">
              <BookOpen className="w-4 h-4 text-amber-600 dark:text-amber-400" />
              <span>Insufficient Evidence for Grounded Answer</span>
            </div>
            <p className="text-xs leading-relaxed">
              {genResult?.refusal_reason || 'The retrieved NHS evidence does not contain sufficient clinical detail for this query.'}
            </p>
          </div>
        );

      case 'FAILED':
        return (
          <div className="bg-rose-50/80 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900 rounded-xl p-4 text-xs text-rose-900 dark:text-rose-200 leading-relaxed">
            <div className="flex items-center gap-1.5 font-semibold mb-1 text-xs text-rose-800 dark:text-rose-300">
              <AlertCircle className="w-4 h-4 text-rose-600 dark:text-rose-400" />
              <span>Generation Error</span>
            </div>
            <p className="text-xs">
              {genResult?.refusal_reason || 'Synthesis failed post-generation validation checks.'}
            </p>
          </div>
        );

      case 'DISABLED':
      default:
        return (
          <div className="bg-stone-50 dark:bg-slate-950/60 border border-stone-200/80 dark:border-slate-800 rounded-xl p-3.5 text-xs text-stone-600 dark:text-slate-300 leading-relaxed">
            <div className="flex items-center gap-1.5 font-medium text-stone-700 dark:text-slate-200 mb-1">
              <ShieldAlert className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400" />
              <span>Direct Evidence Grounding (Synthetic LLM Generation Disabled)</span>
            </div>
            <p className="text-[11px] text-stone-500 dark:text-slate-400 leading-normal">
              To eliminate AI hallucinations, answers are presented as verified NHS passages retrieved directly by dual-anchor semantic ranking.
            </p>
          </div>
        );
    }
  };

  return (
    <div className="flex gap-3 justify-start items-start mb-8">
      <div className="w-8 h-8 rounded-full bg-teal-700 text-white flex items-center justify-center flex-shrink-0 shadow-sm">
        <Activity className="w-4 h-4" />
      </div>

      <div className="flex-1 max-w-full sm:max-w-[90%] space-y-3.5">
        {/* Urgent Emergency Alert Banner (Takes Priority Over Routine Retrieval UI) */}
        {isEmergency && (
          <div
            role="alert"
            className="bg-red-600 text-white p-4 sm:p-5 rounded-2xl shadow-md space-y-2 border border-red-700"
          >
            <div className="flex items-center gap-2 font-bold text-sm sm:text-base">
              <ShieldAlert className="w-5 h-5 text-white flex-shrink-0" />
              <span>
                {qu?.emergency_advice
                  ? `${qu.emergency_advice.alert_title_bn} / ${qu.emergency_advice.alert_title_en}`
                  : 'Potential Medical Emergency Detected'}
              </span>
            </div>
            <p className="text-xs sm:text-sm leading-relaxed text-red-50">
              {qu?.emergency_advice?.action_advice_bn || message.text}
            </p>
            {qu?.emergency_advice?.action_advice_en && (
              <p className="text-xs leading-relaxed text-red-100 italic">
                {qu.emergency_advice.action_advice_en}
              </p>
            )}
            <div className="pt-2 border-t border-red-500/60 flex items-center justify-between text-xs font-semibold flex-wrap gap-2">
              <span>জরুরি সেবা / Emergency Helpline:</span>
              <span className="bg-white text-red-700 px-2 py-0.5 rounded font-mono font-bold">
                {qu?.emergency_advice?.emergency_contact || '999 (UK) / 999 (BD) / Local Emergency Services'}
              </span>
            </div>
          </div>
        )}

        {/* Emergency Spoken Tribute Player (Optional, never crowds out banner) */}
        {isEmergency && voiceEnabled && speakableText && (
          <AudioPlayButton
            text={speakableText}
            cadence={cadenceForTurn(message.nextAction)}
            variant="block"
          />
        )}

        {/* Routine Clinical Verification Card (Suppressed during active emergency priority) */}
        {!isEmergency && (
          <div className="bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 rounded-2xl p-4 sm:p-5 shadow-sm space-y-3.5 transition-colors">
            {/* Verification & Outcome Header */}
            <div className="flex items-center justify-between flex-wrap gap-2">
              <div className="flex items-center gap-2 flex-wrap">
                {!isSafetyRefusal && renderOutcomeBadge(outcome)}

                {message.nextAction === 'CLARIFY' && (
                  <span className="inline-flex items-center gap-1 bg-teal-50 dark:bg-teal-950/50 text-teal-800 dark:text-teal-300 border border-teal-200 dark:border-teal-800 px-2.5 py-0.5 rounded-full text-xs font-medium">
                    <HelpCircle className="w-3 h-3 text-teal-600 dark:text-teal-400" />
                    Clarification Needed ({message.contextState?.clarification_turn_count || 1}/3)
                  </span>
                )}
                {message.nextAction === 'ABSTAIN' && !isSafetyRefusal && (
                  <span className="inline-flex items-center gap-1 bg-stone-100 dark:bg-slate-800 text-stone-700 dark:text-slate-300 border border-stone-300 dark:border-slate-700 px-2.5 py-0.5 rounded-full text-xs font-medium">
                    <ShieldAlert className="w-3 h-3 text-stone-500" />
                    Cautious Abstention
                  </span>
                )}
              </div>
              <span className="text-[11px] text-stone-400 dark:text-slate-500">{message.timestamp}</span>
            </div>

            {/* Active Session Slots */}
            {message.contextState &&
              (message.contextState.symptom || message.contextState.body_location || message.contextState.duration) && (
                <div className="flex items-center gap-1.5 flex-wrap text-[11px] bg-stone-50/70 dark:bg-slate-950/60 px-2.5 py-1.5 rounded-lg border border-stone-100 dark:border-slate-800">
                  <span className="text-stone-400 dark:text-slate-500 font-medium uppercase tracking-wider text-[9.5px] mr-1">
                    Context:
                  </span>
                  {message.contextState.body_location && (
                    <span className="bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 text-stone-700 dark:text-slate-200 px-2 py-0.5 rounded font-medium">
                      {message.contextState.body_location}
                    </span>
                  )}
                  {message.contextState.symptom && (
                    <span className="bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 text-stone-700 dark:text-slate-200 px-2 py-0.5 rounded font-medium">
                      {message.contextState.symptom}
                    </span>
                  )}
                  {message.contextState.duration && (
                    <span className="bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 text-stone-700 dark:text-slate-200 px-2 py-0.5 rounded font-medium">
                      {message.contextState.duration}
                    </span>
                  )}
                </div>
              )}

            {/* Retrieval Assessment Explanation */}
            {assessment && !isSafetyRefusal && (
              <p className="text-xs sm:text-sm text-stone-700 dark:text-slate-200 leading-relaxed font-sans bg-stone-50/70 dark:bg-slate-950/60 p-3 rounded-xl border border-stone-100 dark:border-slate-800">
                <strong className="text-stone-900 dark:text-white font-semibold">Retrieval Assessment:</strong>{' '}
                {assessment.summary_reason}
              </p>
            )}

            {/* Symptom Clarification Card for Underspecified Queries (Interactive only on active latest turn) */}
            {qu?.clarification_question && (
              <div className="bg-teal-50/70 dark:bg-teal-950/30 border border-teal-200 dark:border-teal-800 rounded-xl p-4 text-xs text-teal-950 dark:text-teal-100 space-y-2.5">
                <div className="flex items-center gap-1.5 font-semibold text-xs text-teal-900 dark:text-teal-300">
                  <HelpCircle className="w-4 h-4 text-teal-700 dark:text-teal-400" />
                  <span>লক্ষণ স্পষ্টীকরণ &bull; Symptom Clarification</span>
                </div>
                <p className="text-xs sm:text-sm leading-relaxed text-teal-950 dark:text-teal-100 font-medium">
                  {qu.clarification_question.question_text_bn}
                </p>
                <p className="text-xs text-teal-800/80 dark:text-teal-300/80 italic">
                  {qu.clarification_question.question_text_en}
                </p>

                {qu.clarification_question.options.length > 0 && isLatestAssistant && (
                  <div className="pt-2 flex items-center gap-2 flex-wrap">
                    <span className="text-[11px] text-teal-800 dark:text-teal-300 font-medium">
                      Select an option:
                    </span>
                    {qu.clarification_question.options.map((opt, idx) => (
                      <button
                        key={idx}
                        type="button"
                        disabled={isLoading}
                        onClick={() => onSelectOption && onSelectOption(opt)}
                        className="bg-white dark:bg-slate-900 hover:bg-teal-100 dark:hover:bg-teal-900/60 disabled:opacity-50 text-teal-900 dark:text-teal-200 border border-teal-300 dark:border-teal-700 px-3 py-1 rounded-full text-xs font-medium shadow-sm transition-colors cursor-pointer disabled:cursor-not-allowed"
                      >
                        {opt}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Grounded Generation / Safety Content */}
            {isSafetyRefusal ? (
              <div
                role="alert"
                className="bg-rose-50/80 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900 rounded-xl p-4 text-xs text-rose-900 dark:text-rose-200 leading-relaxed space-y-1.5"
              >
                <div className="flex items-center gap-1.5 font-semibold text-xs text-rose-800 dark:text-rose-300">
                  <ShieldAlert className="w-4 h-4 text-rose-600 dark:text-rose-400" />
                  <span>Safety Guardrail Triggered</span>
                </div>
                <p className="text-xs sm:text-sm leading-relaxed">
                  {genResult?.answer || message.text}
                </p>
              </div>
            ) : (
              renderGenerationContent()
            )}

            {/* Father Voice Tribute Playback Control (when enabled & safe) */}
            {voiceEnabled && speakableText && (
              <AudioPlayButton
                text={speakableText}
                cadence={cadenceForTurn(message.nextAction)}
                variant="block"
              />
            )}
          </div>
        )}

        {/* Evidence Section */}
        {evidence.length > 0 && !isEmergency && (
          <div className="space-y-2.5 pt-1">
            <div className="flex items-center justify-between px-1">
              <button
                type="button"
                onClick={() => setShowEvidence(!showEvidence)}
                className="flex items-center gap-2 text-xs sm:text-sm font-semibold text-stone-800 dark:text-slate-200 hover:text-teal-800 dark:hover:text-teal-300 transition-colors cursor-pointer"
              >
                <Layers className="w-4 h-4 text-teal-700 dark:text-teal-400" />
                <span>
                  {isAbstention
                    ? `Retrieved Candidates (${evidence.length} Unrelated Passages)`
                    : `Grounded Clinical Evidence (${evidence.length} NHS Passages)`}
                </span>
                {showEvidence ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
              </button>

              <button
                type="button"
                onClick={() => setShowDiagnostics(!showDiagnostics)}
                className="text-[11px] text-stone-400 dark:text-slate-500 hover:text-teal-700 dark:hover:text-teal-300 flex items-center gap-1 transition-colors cursor-pointer"
              >
                <Info className="w-3 h-3" />
                <span>Diagnostics</span>
              </button>
            </div>

            {showDiagnostics && message.retrievalMetadata && (
              <div className="p-3 bg-stone-100 dark:bg-slate-900 rounded-xl text-xs font-mono text-stone-600 dark:text-slate-300 border border-stone-200 dark:border-slate-700 space-y-1">
                <div className="flex justify-between">
                  <span>Strategy:</span>
                  <span>{message.retrievalMetadata.strategy_name}</span>
                </div>
                <div className="flex justify-between">
                  <span>Candidate:</span>
                  <span>{message.retrievalMetadata.active_candidate}</span>
                </div>
                <div className="flex justify-between">
                  <span>Corpus Chunks:</span>
                  <span>{message.retrievalMetadata.active_chunks_count}</span>
                </div>
              </div>
            )}

            {isAbstention && !showEvidence && (
              <div className="text-xs text-stone-500 dark:text-slate-400 italic px-1">
                Candidate passages collapsed by default to prevent misleading clinical guidance. Expand above to inspect raw retrieval candidates.
              </div>
            )}

            {showEvidence && (
              <div className="grid grid-cols-1 gap-3 pt-1">
                {evidence.map((chunk, idx) => (
                  <EvidenceCard key={chunk.chunk_id || idx} chunk={chunk} isTopRank={idx === 0} />
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};
export default ChatMessageItem;
