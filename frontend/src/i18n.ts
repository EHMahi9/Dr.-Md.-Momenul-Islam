import { RetrievalOutcomeState } from './types';

export type UiLang = 'en' | 'bn';

export function resolveUiLang(lang?: string | null): UiLang {
  return lang === 'bn' ? 'bn' : 'en';
}

export const OUTCOME_LABELS: Record<RetrievalOutcomeState, { en: string; bn: string }> = {
  SUPPORTED_RETRIEVAL: {
    en: 'Strong NHS Evidence',
    bn: 'নির্ভরযোগ্য এনএইচএস তথ্য পাওয়া গেছে',
  },
  LOW_CONFIDENCE_RETRIEVAL: {
    en: 'Partial Evidence Match',
    bn: 'সীমিত এনএইচএস তথ্য পাওয়া গেছে',
  },
  POSSIBLE_MISMATCH: {
    en: 'Low Topic Match',
    bn: 'প্রাসঙ্গিকতা কম',
  },
  UNSUPPORTED_BY_ACTIVE_CORPUS: {
    en: 'Outside Covered Topics',
    bn: 'অন্তর্ভুক্ত বিষয়ের বাইরে',
  },
  NO_RELEVANT_EVIDENCE: {
    en: 'No Supporting Evidence',
    bn: 'সহায়ক তথ্য পাওয়া যায়নি',
  },
  INVALID_QUERY: {
    en: 'Invalid Query',
    bn: 'অবৈধ প্রশ্ন',
  },
};

export const HEADER_STRINGS: Record<UiLang, {
  brandTitle: string;
  ready: string;
  connecting: string;
  newBtn: string;
  topicsSpecs: string;
  voice: string;
  toggleSidebar: string;
  langTooltip: string;
}> = {
  en: {
    brandTitle: 'Dr. Md. Momenul Islam',
    ready: 'Ready',
    connecting: 'Connecting',
    newBtn: 'New',
    topicsSpecs: 'Topics & Specs',
    voice: 'Voice',
    toggleSidebar: 'Toggle sidebar',
    langTooltip: 'Switch interface and answer language',
  },
  bn: {
    brandTitle: 'ডা. মো. মোমেনুল ইসলাম',
    ready: 'প্রস্তুত',
    connecting: 'সংযুক্ত হচ্ছে',
    newBtn: 'নতুন',
    topicsSpecs: 'বিষয় ও তথ্য',
    voice: 'কণ্ঠস্বর',
    toggleSidebar: 'সাইডবার খুলুন/বন্ধ করুন',
    langTooltip: 'অ্যাপ ও উত্তরের ভাষা পরিবর্তন করুন',
  },
};

export const SIDEBAR_STRINGS: Record<UiLang, {
  workspace: string;
  closeSidebar: string;
  newQuestion: string;
  healthInfo: string;
  vivaPreview: string;
  sessionHistory: string;
  examples: string;
  apiOnline: string;
  apiOffline: string;
  voiceOn: string;
  voiceOff: string;
  dark: string;
  light: string;
  specs: string;
}> = {
  en: {
    workspace: 'Workspace',
    closeSidebar: 'Close sidebar',
    newQuestion: 'New Question',
    healthInfo: 'Health Info',
    vivaPreview: 'Viva Preview',
    sessionHistory: 'Session History',
    examples: 'Examples',
    apiOnline: 'API Online',
    apiOffline: 'API Offline',
    voiceOn: 'Voice On',
    voiceOff: 'Voice Off',
    dark: 'Dark',
    light: 'Light',
    specs: 'Specs',
  },
  bn: {
    workspace: 'ওয়ার্কস্পেস',
    closeSidebar: 'সাইডবার বন্ধ করুন',
    newQuestion: 'নতুন প্রশ্ন',
    healthInfo: 'স্বাস্থ্য তথ্য',
    vivaPreview: 'ভাইভা প্রিভিউ',
    sessionHistory: 'সেশন ইতিহাস',
    examples: 'উদাহরণ প্রশ্ন',
    apiOnline: 'এপিআই সচল',
    apiOffline: 'এপিআই অফলাইন',
    voiceOn: 'ভয়েস সচল',
    voiceOff: 'ভয়েস বন্ধ',
    dark: 'ডার্ক মোড',
    light: 'লাইট মোড',
    specs: 'তথ্য ও নিয়ম',
  },
};

export const INPUT_STRINGS: Record<UiLang, {
  placeholder: string;
  ask: string;
  micUnavailable: string;
  micDenied: string;
  voiceShownTitle: string;
  voiceHiddenTitle: string;
  dictateTitle: string;
  stopDictation: string;
  footerDisclaimer: string;
}> = {
  en: {
    placeholder: 'Ask a first-aid question in English, বাংলা, or Banglish...',
    ask: 'Ask',
    micUnavailable: 'Speech dictation is unavailable in this browser.',
    micDenied: 'Microphone permission denied or unavailable.',
    voiceShownTitle: 'Voice playback player shown',
    voiceHiddenTitle: 'Voice playback hidden',
    dictateTitle: 'Voice dictation',
    stopDictation: 'Stop voice dictation',
    footerDisclaimer: 'General NHS first-aid information only · Not a diagnosis · Call 999 in emergencies',
  },
  bn: {
    placeholder: 'বাংলা, Banglish অথবা ইংরেজিতে প্রাথমিক চিকিৎসার প্রশ্ন লিখুন...',
    ask: 'জিজ্ঞাসা',
    micUnavailable: 'এই ব্রাউজারে ভয়েস টাইপিং সাপোর্ট করছে না।',
    micDenied: 'মাইক্রোফোনের অনুমতি পাওয়া যায়নি বা চালু নেই।',
    voiceShownTitle: 'ভয়েস প্লেয়ার চালু আছে',
    voiceHiddenTitle: 'ভয়েস প্লেয়ার বন্ধ আছে',
    dictateTitle: 'ভয়েস টাইপিং',
    stopDictation: 'ভয়েস টাইপিং বন্ধ করুন',
    footerDisclaimer: 'শুধুমাত্র সাধারণ এনএইচএস প্রাথমিক চিকিৎসা তথ্য · রোগ নির্ণয় নয় · জরুরি অবস্থায় ৯৯৯-এ কল করুন',
  },
};

export const APP_STRINGS: Record<UiLang, {
  landingBadge: string;
  landingTitle: string;
  landingSubtitle: string;
  loadingText: string;
  retry: string;
  requestNotice: string;
  requestErrorFallback: string;
  vivaBadge: string;
  vivaPaused: string;
  vivaTitle: string;
  vivaDesc: string;
  vivaNotesTitle: string;
  vivaNotesDesc: string;
  vivaTextTitle: string;
  vivaTextDesc: string;
  vivaBackBtn: string;
  voiceAuditPrompt: string;
  voiceAuditSummary: string;
}> = {
  en: {
    landingBadge: 'Verified NHS First-Aid · English & বাংলা',
    landingTitle: 'How can I help with first-aid guidance?',
    landingSubtitle:
      'Ask in English, বাংলা, or Banglish for cited NHS guidance and optional Father Voice playback.',
    loadingText: 'Checking verified NHS guidance...',
    retry: 'Retry',
    requestNotice: 'Request Notice',
    requestErrorFallback: 'Unable to reach the clinical retrieval service right now. Please try again.',
    vivaBadge: 'Surgical Viva Preview',
    vivaPaused: 'Grading Paused ($0 Evidence Mode)',
    vivaTitle: 'Learn Medicine — Source Provenance Split',
    vivaDesc:
      "In LLM-enabled mode, interactive Surgical Viva separates Dr. Md. Momenul Islam's original bedside ward notes from reference textbooks (Bailey & Love). Live viva scoring is paused on this $0/mo server.",
    vivaNotesTitle: 'Bedside Ward Notes',
    vivaNotesDesc: 'Inspection-before-palpation discipline, localized guarding & red-flag signs.',
    vivaTextTitle: 'Reference Textbooks',
    vivaTextDesc: 'Bailey & Love differentials tagged separately from original clinical notes.',
    vivaBackBtn: 'Return to Health Information',
    voiceAuditPrompt: 'Compare Original Recording vs. AI Voice Tribute',
    voiceAuditSummary:
      '1) Authentic Original Recording: Verified historical clip (X-Voice-Provenance).\n' +
      '2) IndicF5 AI Synthetic Tribute: Zero-shot cloned speech carrying mandatory attribution disclosure (X-AI-Synthetic-Attribution).',
  },
  bn: {
    landingBadge: 'যাচাইকৃত এনএইচএস প্রাথমিক চিকিৎসা · বাংলা ও English',
    landingTitle: 'প্রাথমিক চিকিৎসায় কীভাবে সাহায্য করতে পারি?',
    landingSubtitle:
      'বাংলা, Banglish বা ইংরেজিতে প্রশ্ন করুন — পাবেন নির্ভরযোগ্য এনএইচএস নির্দেশিকা ও ডা. মো. মোমেনুল ইসলামের এআই কণ্ঠস্বর।',
    loadingText: 'যাচাইকৃত এনএইচএস নির্দেশিকা খোঁজা হচ্ছে...',
    retry: 'আবার চেষ্টা',
    requestNotice: 'অনুরোধ বার্তা',
    requestErrorFallback: 'এই মুহূর্তে সার্ভারে সংযোগ পাওয়া যাচ্ছে না। অনুগ্রহ করে আবার চেষ্টা করুন।',
    vivaBadge: 'সার্জিক্যাল ভাইভা প্রিভিউ',
    vivaPaused: 'মূল্যায়ন বিরতি ($0 এভিডেন্স মোড)',
    vivaTitle: 'মেডিসিন লার্নিং — উৎসের স্বচ্ছ পৃথকীকরণ',
    vivaDesc:
      'পূর্ণ এলএলএম মোডে সার্জিক্যাল ভাইভা ডা. মো. মোমেনুল ইসলামের মূল ওয়ার্ড নোট এবং রেফারেন্স টেক্সটবুক (Bailey & Love) আলাদাভাবে প্রদর্শন করে। $০/মাস সার্ভারে লাইভ নম্বর প্রদান আপাতত বন্ধ আছে।',
    vivaNotesTitle: 'মূল বেডসাইড ওয়ার্ড নোট',
    vivaNotesDesc: 'পরীক্ষার নিয়ম, ক্লিনিক্যাল সাইন ও জরুরি সতর্কতা নির্দেশিকা।',
    vivaTextTitle: 'রেফারেন্স টেক্সটবুক',
    vivaTextDesc: 'Bailey & Love-এর তথ্য মূল নোট থেকে স্পষ্টভাবে আলাদা রাখা হয়।',
    vivaBackBtn: 'স্বাস্থ্য তথ্য মোডে ফিরে যান',
    voiceAuditPrompt: 'মূল সাক্ষাৎকার অডিও ও এআই ভয়েস ট্রিবিউটের তুলনা দেখুন',
    voiceAuditSummary:
      '১) আসল মূল রেকর্ডিং: যাচাইকৃত ঐতিহাসিক সাক্ষাৎকার অডিও (X-Voice-Provenance).\n' +
      '২) IndicF5 এআই ভয়েস ট্রিবিউট: বাধ্যতামূলক কৃত্রিম কণ্ঠস্বর ডিসক্লোজারসহ জেনারেট করা অডিও (X-AI-Synthetic-Attribution)।',
  },
};

export const UI_STRINGS = {
  en: {
    clarificationHeader: 'Quick Clarification',
    urgentCareTitle: 'When to seek urgent care',
    sourcesLabel: (count: number) => `Sources (${count} NHS ${count === 1 ? 'Passage' : 'Passages'})`,
    diagnosticsLabel: 'Why this answer?',
    emergencyHelpline: 'Emergency Helpline',
    showTranslation: 'Show বাংলা translation',
    hideTranslation: 'Hide বাংলা translation',
    verifiedBadge: 'Verified NHS Guidance · Extractive',
    banglaTranslationNotice: 'যাচাইকৃত এনএইচএস (NHS England) নির্দেশিকার বাংলা অনুবাদ (মূল ইংরেজি উদ্ধৃতি নিচের তথ্যসূত্রে):',
    englishVerbatimNotice: '',
    safetyTitle: 'Safety Notice',
    abstentionTitle: 'No Grounded Answer Available',
    abstentionFallback: 'No sufficiently grounded NHS first-aid passage was found in the active 14 topics for this query.',
    pickOption: 'Select one:',
    origClipTitle: '1. Authentic Original Recording',
    synthClipTitle: '2. IndicF5 AI Synthetic Tribute',
    loadOrig: 'Load Original Clip',
    loadSynth: 'Load AI Attribution Clip',
    voiceOfflineBtn: 'Voice Offline',
    provenanceHeading: 'Voice Provenance Comparison',
  },
  bn: {
    clarificationHeader: 'সংক্ষিপ্ত স্পষ্টীকরণ',
    urgentCareTitle: 'কখন জরুরি চিকিৎসা নেবেন',
    sourcesLabel: (count: number) => `তথ্যসূত্র (${count}টি এনএইচএস অনুচ্ছেদ)`,
    diagnosticsLabel: 'কেন এই উত্তর?',
    emergencyHelpline: 'জরুরি সেবা নম্বর',
    showTranslation: 'English অনুবাদ দেখুন',
    hideTranslation: 'English অনুবাদ লুকান',
    verifiedBadge: 'যাচাইকৃত এনএইচএস নির্দেশিকা',
    banglaTranslationNotice: 'যাচাইকৃত এনএইচএস (NHS England) নির্দেশিকার বাংলা অনুবাদ (মূল ইংরেজি উদ্ধৃতি নিচের তথ্যসূত্রে):',
    englishVerbatimNotice: 'যাচাইকৃত এনএইচএস (NHS England) ইংরেজি মূল নির্দেশিকা (নিরাপত্তার স্বার্থে মূল উৎস অপরিবর্তিত রাখা হয়েছে):',
    safetyTitle: 'নিরাপত্তা সতর্কতা',
    abstentionTitle: 'প্রাসঙ্গিক তথ্য পাওয়া যায়নি',
    abstentionFallback: 'আমাদের সক্রিয় ১৪টি এনএইচএস প্রাথমিক চিকিৎসা বিষয়ের মধ্যে এই প্রশ্নের জন্য পর্যাপ্ত তথ্য পাওয়া যায়নি। প্রয়োজনে চিকিৎসকের পরামর্শ নিন।',
    pickOption: 'একটি বেছে নিন:',
    origClipTitle: '১. আসল মূল রেকর্ডিং',
    synthClipTitle: '২. IndicF5 এআই ভয়েস ট্রিবিউট',
    loadOrig: 'মূল অডিও শুনুন',
    loadSynth: 'এআই ভয়েস অডিও শুনুন',
    voiceOfflineBtn: 'ভয়েস অফলাইন',
    provenanceHeading: 'ভয়েস প্রমাণের তুলনা',
  },
};

export const EVIDENCE_STRINGS: Record<UiLang, {
  evidenceNum: (rank: number) => string;
  nhsPublisher: string;
  nhsSource: string;
  excerptHeading: string;
  oglNote: string;
  showMetrics: string;
  hideMetrics: string;
}> = {
  en: {
    evidenceNum: (rank: number) => `Evidence #${rank}`,
    nhsPublisher: 'NHS England',
    nhsSource: 'NHS Source',
    excerptHeading: 'Clinical Guidance Excerpt',
    oglNote: 'Open Government Licence v3.0 Grounding',
    showMetrics: 'Technical Metrics',
    hideMetrics: 'Hide Technical Metrics',
  },
  bn: {
    evidenceNum: (rank: number) => `প্রমাণ #${rank}`,
    nhsPublisher: 'এনএইচএস ইংল্যান্ড',
    nhsSource: 'এনএইচএস লিংক',
    excerptHeading: 'মূল ক্লিনিক্যাল নির্দেশিকার অংশ (ইংরেজি)',
    oglNote: 'Open Government Licence v3.0 উৎস যাচাইকৃত',
    showMetrics: 'প্রযুক্তিগত স্কোর',
    hideMetrics: 'স্কোর লুকান',
  },
};

export const VOICE_STRINGS: Record<UiLang, {
  playLabel: string;
  pauseLabel: string;
  offlineText: string;
  synthProgress: (sec: number) => string;
  speaking: string;
  paused: string;
  listenTitle: string;
  excerptTag: string;
  cachedTag: string;
  tributeBanner: string;
  aiNotice: string;
  studioTitle: string;
  studioSubtitle: string;
  studioReadyStatus: string;
  studioListening: string;
  speakBtn: string;
  stopListeningBtn: string;
  returnChatBtn: string;
  auditClipsHeading: string;
}> = {
  en: {
    playLabel: 'Play spoken response',
    pauseLabel: 'Pause spoken response',
    offlineText: 'Voice Sidecar Offline (Text Mode Active)',
    synthProgress: (sec: number) => `Synthesizing Father voice (${sec}s)…`,
    speaking: 'Speaking (AI Voice Tribute)…',
    paused: 'Paused',
    listenTitle: 'Listen in Father Voice Tribute',
    excerptTag: 'concise excerpt',
    cachedTag: 'cached',
    tributeBanner: 'AI Synthetic Voice Tribute — Dr. Md. Momenul Islam',
    aiNotice: 'AI-generated, not a real person',
    studioTitle: 'Two-Way Voice & Provenance Studio',
    studioSubtitle: 'Routes spoken input through identical safety, retrieval & abstention guardrails.',
    studioReadyStatus: 'Compare authentic interview audio vs verified IndicF5 tribute or speak your question',
    studioListening: 'Listening in Bangla / English… speak your clinical question',
    speakBtn: 'Speak Question (Mic)',
    stopListeningBtn: 'Stop Listening',
    returnChatBtn: 'Return to Text Chat',
    auditClipsHeading: 'Instant Audio Provenance Audit (Original vs IndicF5 Tribute)',
  },
  bn: {
    playLabel: 'অডিও চালান',
    pauseLabel: 'অডিও থামান',
    offlineText: 'ভয়েস সার্ভিস অফলাইন (টেক্সট মোড সচল)',
    synthProgress: (sec: number) => `কণ্ঠস্বর তৈরি হচ্ছে (${sec} সে.)…`,
    speaking: 'শোনানো হচ্ছে (এআই কণ্ঠস্বর)…',
    paused: 'বিরতি',
    listenTitle: 'ডা. মো. মোমেনুল ইসলামের এআই কণ্ঠস্বরে শুনুন',
    excerptTag: 'সংক্ষিপ্ত অংশ',
    cachedTag: 'ক্যাশড',
    tributeBanner: 'এআই সিন্থেটিক ভয়েস ট্রিবিউট — ডা. মো. মোমেনুল ইসলাম',
    aiNotice: 'এআই তৈরি কণ্ঠ, সরাসরি মানুষ নয়',
    studioTitle: 'টু-ওয়ে ভয়েস ও প্রমাণ স্টুডিও',
    studioSubtitle: 'ভয়েস প্রশ্নও একই নিরাপত্তা ও এনএইচএস যাচাইকরণ প্রক্রিয়ায় পরিচালিত হয়।',
    studioReadyStatus: 'মূল সাক্ষাৎকার অডিও ও IndicF5 এআই কণ্ঠের তুলনা শুনুন অথবা প্রশ্ন বলুন',
    studioListening: 'বাংলা বা ইংরেজিতে শুনছি… আপনার প্রশ্ন বলুন',
    speakBtn: 'মুখে প্রশ্ন করুন (মাইক)',
    stopListeningBtn: 'শোনা বন্ধ করুন',
    returnChatBtn: 'চ্যাটে ফিরে যান',
    auditClipsHeading: 'তাৎক্ষণিক ভয়েস প্রমাণ (মূল রেকর্ডিং বনাম এআই)',
  },
};

export const SPECS_STRINGS: Record<UiLang, {
  title: string;
  subtitle: string;
  topicsTitle: string;
  engineTitle: string;
  chunksSuffix: string;
  modePrefix: string;
  modeEvidence: string;
  modeLlm: string;
  voiceTitle: string;
  voiceOffline: string;
  vivaTitle: string;
  vivaDesc: string;
}> = {
  en: {
    title: 'Covered Topics & System Architecture',
    subtitle: 'Evidence-only NHS retrieval with strict pre-retrieval safety gates ($0/mo hosted)',
    topicsTitle: '14 Active NHS First-Aid Topics',
    engineTitle: 'Retrieval Engine & Evidence Contract',
    chunksSuffix: 'NHS OGL v3.0 chunks',
    modePrefix: 'Mode',
    modeEvidence: 'Evidence-Only Extractive',
    modeLlm: 'LLM Grounded',
    voiceTitle: 'Voice Sidecar & Ethical Provenance',
    voiceOffline: 'Voice sidecar is offline; clinical text retrieval and safety gates operate independently.',
    vivaTitle: 'Surgical Viva Separation',
    vivaDesc:
      "Learn Medicine (Surgical Viva) separates Dr. Md. Momenul Islam's ward notes from textbooks. Interactive viva grading is paused while running in $0 evidence-only mode.",
  },
  bn: {
    title: 'অন্তর্ভুক্ত বিষয় ও সিস্টেম তথ্য',
    subtitle: 'সম্পূর্ণ বিনামূল্যে ($০/মাস) স্ব-হোস্টেড এনএইচএস প্রাথমিক চিকিৎসা ও নিরাপত্তা ব্যবস্থা',
    topicsTitle: '১৪টি সক্রিয় এনএইচএস প্রাথমিক চিকিৎসা বিষয়',
    engineTitle: 'রিট্রিভাল ইঞ্জিন ও প্রমাণ কাঠামো',
    chunksSuffix: 'টি এনএইচএস OGL v3.0 অনুচ্ছেদ',
    modePrefix: 'মোড',
    modeEvidence: 'এভিডেন্স-অনলি (ভ্রান্তিহীন উদ্ধৃতি)',
    modeLlm: 'এলএলএম গ্রাউন্ডেড',
    voiceTitle: 'ভয়েস সাইডকার ও নৈতিক প্রমাণ',
    voiceOffline: 'ভয়েস সার্ভার বর্তমানে অফলাইন; টেক্সট অনুসন্ধান ও নিরাপত্তা গেট স্বাধীনভাবে সচল আছে।',
    vivaTitle: 'সার্জিক্যাল ভাইভা পৃথকীকরণ',
    vivaDesc:
      'মেডিসিন লার্নিং মোডে ডা. মো. মোমেনুল ইসলামের ওয়ার্ড নোট ও টেক্সটবুক আলাদা থাকে। $০ এভিডেন্স-অনলি মোডে লাইভ ভাইভা নম্বর দেওয়া বন্ধ রয়েছে।',
  },
};

export const ACTIVE_NHS_TOPICS_LOCALIZED: Array<{ en: string; bn: string }> = [
  { en: 'Allergic rhinitis (hay fever & sneezing)', bn: 'অ্যালার্জিক রাইনাইটিস (হাঁচি ও সর্দি-অ্যালার্জি)' },
  { en: 'Anaphylaxis (severe allergic reaction)', bn: 'অ্যানাফিল্যাক্সিস (তীব্র অ্যালার্জির প্রতিক্রিয়া)' },
  { en: 'Asthma (inhalers & acute attacks)', bn: 'হাঁপানি / অ্যাজমা (ইনহেলার ও শ্বাসকষ্ট)' },
  { en: 'Burns and scalds', bn: 'পোড়া ও ঝলসে যাওয়া' },
  { en: 'Chest pain safety guidance', bn: 'বুকে ব্যথা ও জরুরি সতর্কতা' },
  { en: 'Cuts and grazes', bn: 'কাটা ও ছড়ে যাওয়া' },
  { en: 'Dehydration', bn: 'পানিশূন্যতা (ডিহাইড্রেশন)' },
  { en: 'Diarrhoea and vomiting', bn: 'ডায়রিয়া ও বমি' },
  { en: 'Headaches & migraine', bn: 'মাথাব্যথা ও মাইগ্রেন' },
  { en: 'High temperature (fever) in children', bn: 'শিশুদের জ্বর' },
  { en: 'Meningitis red-flag awareness', bn: 'মেনিনজাইটিস সতর্কতা ও লক্ষণ' },
  { en: 'Nosebleeds', bn: 'নাক দিয়ে রক্ত পড়া' },
  { en: 'Sepsis emergency signs', bn: 'সেপসিস (জরুরি সংক্রমণ সতর্কতা)' },
  { en: 'Symptoms of a stroke (FAST)', bn: 'স্ট্রোকের লক্ষণ ও জরুরি সতর্কতা' },
];

export const ACTIVE_NHS_TOPICS: string[] = ACTIVE_NHS_TOPICS_LOCALIZED.map((t) => t.en);

export const STUDY_STRINGS: Record<UiLang, {
  badge: string;
  healthAlwaysFreeBadge: string;
  title: string;
  subtitle: string;
  backToHealth: string;
  checkingSession: string;
  tierBenefitsTitle: string;
  benefit1: string;
  benefit2: string;
  benefit3: string;
  signInTab: string;
  registerTab: string;
  emailPlaceholder: string;
  passwordPlaceholder: string;
  signInBtn: string;
  registerBtn: string;
  signOut: string;
  freeRemainingBadge: (rem: number, lim: number) => string;
  subscribedBadge: (plan: string) => string;
  quotaReachedTitle: string;
  quotaReachedBody: string;
  studyPromptPlaceholder: string;
  candidateAnswerPlaceholder: string;
  askStudyBtn: string;
  noCreditUsedNotice: string;
  wardNotesTag: string;
  textbookTag: string;
  adminConsoleTitle: string;
  adminPrivacyNote: string;
  devConsoleTitle: string;
  devPrivacyNote: string;
}> = {
  en: {
    badge: 'Study Mode ($0 Extractive Beta)',
    healthAlwaysFreeBadge: 'Health Info: Always Free',
    title: 'Learn Medicine — Dr. Md. Momenul Islam Surgical Viva',
    subtitle: 'First 5 substantive Study queries are free per verified account; Health Info remains 100% free and anonymous for everyone.',
    backToHealth: 'Health Info Mode',
    checkingSession: 'Checking Study account session...',
    tierBenefitsTitle: 'Two User Tiers & Provenance',
    benefit1: 'Health Info mode stays completely free and account-free for everyone.',
    benefit2: 'Study Mode grants 5 free substantive turns across 7,962 Ward Notes & Bailey & Love chunks.',
    benefit3: 'Bedside Ward Notes and Textbook sources are labeled separately; personal symptom prompts never deduct credits.',
    signInTab: 'Sign In',
    registerTab: 'Create Free Account (5 Turns)',
    emailPlaceholder: 'Email address',
    passwordPlaceholder: 'Password (min 8 chars)',
    signInBtn: 'Sign In to Study Mode',
    registerBtn: 'Start Free 5-Turn Study Trial',
    signOut: 'Sign Out',
    freeRemainingBadge: (rem, lim) => `${rem} / ${lim} Free Turns Left`,
    subscribedBadge: (plan) => `${plan} Active`,
    quotaReachedTitle: '5 Free Study Turns Completed — Subscription or Voucher Required',
    quotaReachedBody: 'Your 5 free Study Mode turns have been used. Contact Admin for a Study Voucher or activate a subscription once billing launches. Free Health Info remains unlimited.',
    studyPromptPlaceholder: 'Ask a surgical viva or anatomy question (e.g., borders of Hesselbach triangle, burn fluid resuscitation)...',
    candidateAnswerPlaceholder: 'Optional: Enter your viva answer for rubric checking...',
    askStudyBtn: 'Ask Study Assistant',
    noCreditUsedNotice: 'Safety redirect — 0 Study credits used',
    wardNotesTag: 'Dr. Momenul Ward Notes',
    textbookTag: 'Bailey & Love Textbook',
    adminConsoleTitle: 'Admin Entitlements & Voucher Console',
    adminPrivacyNote: 'RBAC enforced: Admin manages plans and vouchers (all changes logged) with zero access to raw clinical transcripts.',
    devConsoleTitle: 'Developer Diagnostics Console',
    devPrivacyNote: 'RBAC enforced: Redacted infrastructure/schema counts only — zero user PII or billing records.',
  },
  bn: {
    badge: 'স্টাডি মোড ($০ এভিডেন্স-অনলি)',
    healthAlwaysFreeBadge: 'স্বাস্থ্য তথ্য: সবার জন্য বিনামূল্যে',
    title: 'মেডিসিন লার্নিং — ডা. মো. মোমেনুল ইসলাম সার্জিক্যাল ভাইভা',
    subtitle: 'ভেরিফায়েড অ্যাকাউন্টে প্রথম ৫টি স্টাডি প্রশ্ন বিনামূল্যে; সাধারণ স্বাস্থ্য তথ্য সবার জন্য আজীবন বিনামূল্যে ও অ্যাকাউন্ট ছাড়াই সচল।',
    backToHealth: 'স্বাস্থ্য তথ্য মোডে ফিরুন',
    checkingSession: 'স্টাডি অ্যাকাউন্ট যাচাই হচ্ছে...',
    tierBenefitsTitle: 'ব্যবহারকারী স্তর ও স্বচ্ছ উৎস',
    benefit1: 'সাধারণ স্বাস্থ্য তথ্য সবার জন্য অ্যাকাউন্ট ছাড়াই সম্পূর্ণ বিনামূল্যে।',
    benefit2: 'স্টাডি মোডে প্রতিটি অ্যাকাউন্টে ৭,৯৬২টি ওয়ার্ড নোট ও Bailey & Love অনুচ্ছেদে প্রথম ৫টি প্রশ্ন বিনামূল্যে।',
    benefit3: 'বেডসাইড ওয়ার্ড নোট ও টেক্সটবুক আলাদাভাবে দেখানো হয়; জরুরি স্বাস্থ্য প্রশ্নে কোনো ক্রেডিট কাটা হয় না।',
    signInTab: 'সাইন ইন',
    registerTab: 'ফ্রি অ্যাকাউন্ট (৫টি প্রশ্ন)',
    emailPlaceholder: 'ইমেইল ঠিকানা',
    passwordPlaceholder: 'পাসওয়ার্ড (কমপক্ষে ৮ অক্ষর)',
    signInBtn: 'স্টাডি মোডে প্রবেশ করুন',
    registerBtn: 'ফ্রি ৫টি স্টাডি ট্রায়াল শুরু করুন',
    signOut: 'লগ আউট',
    freeRemainingBadge: (rem, lim) => `বাকি ফ্রি প্রশ্ন: ${rem} / ${lim}`,
    subscribedBadge: (plan) => `${plan} সক্রিয়`,
    quotaReachedTitle: '৫টি ফ্রি স্টাডি প্রশ্ন শেষ — সাবস্ক্রিপশন বা ভাউচার প্রয়োজন',
    quotaReachedBody: 'আপনার প্রথম ৫টি ফ্রি স্টাডি প্রশ্ন সম্পন্ন হয়েছে। ভাউচার বা সাবস্ক্রিপশন চালুর জন্য অ্যাডমিনের সাথে যোগাযোগ করুন। সাধারণ স্বাস্থ্য তথ্য মোড বিনামূল্যে ব্যবহার চালিয়ে যেতে পারবেন।',
    studyPromptPlaceholder: 'সার্জারি ভাইভা বা অ্যানাটমি বিষয়ক প্রশ্ন লিখুন (যেমন: borders of inguinal canal, acute burn management)...',
    candidateAnswerPlaceholder: 'ঐচ্ছিক: মূল্যায়নের জন্য আপনার নিজের উত্তর লিখুন...',
    askStudyBtn: 'স্টাডি প্রশ্ন করুন',
    noCreditUsedNotice: 'নিরাপত্তা রিডাইরেক্ট — ক্রেডিট কাটা হয়নি',
    wardNotesTag: 'ডা. মোমেনুল ওয়ার্ড নোট',
    textbookTag: 'Bailey & Love টেক্সটবুক',
    adminConsoleTitle: 'অ্যাডমিন এনটাইটেলমেন্ট ও ভাউচার কনসোল',
    adminPrivacyNote: 'RBAC সুরক্ষা: অ্যাডমিন কেবল প্ল্যান ও ভাউচার নিয়ন্ত্রণ করেন (প্রতিটি পরিবর্তন অডিট-লগড), কোনো রোগীর প্রশ্ন দেখতে পারেন না।',
    devConsoleTitle: 'ডেভেলপার ডায়াগনস্টিকস কনসোল',
    devPrivacyNote: 'RBAC সুরক্ষা: কেবল সিস্টেম ও স্কিমা পরিসংখ্যান দৃশ্যমান; কোনো ব্যবহারকারীর ব্যক্তিগত তথ্য নয়।',
  },
};
