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
  studyExamples: string;
  accountSection: string;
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
    vivaPreview: 'Study Mode',
    studyExamples: 'Study Topics',
    accountSection: 'Account',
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
    vivaPreview: 'স্টাডি মোড',
    studyExamples: 'স্টাডি বিষয়সমূহ',
    accountSection: 'অ্যাকাউন্ট',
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
    verifiedBadge: 'Verified NHS Sources',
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
    locationLabel: 'Location',
    symptomLabel: 'Symptom',
    durationLabel: 'Duration',
    chunksLabel: 'chunks',
    detailsEmpty: '',
  },
  bn: {
    clarificationHeader: 'সংক্ষিপ্ত স্পষ্টীকরণ',
    urgentCareTitle: 'কখন জরুরি চিকিৎসা নেবেন',
    sourcesLabel: (count: number) => `তথ্যসূত্র (${count}টি এনএইচএস অনুচ্ছেদ)`,
    diagnosticsLabel: 'কেন এই উত্তর?',
    emergencyHelpline: 'জরুরি সেবা নম্বর',
    showTranslation: 'English অনুবাদ দেখুন',
    hideTranslation: 'English অনুবাদ লুকান',
    verifiedBadge: 'যাচাইকৃত এনএইচএস সূত্র',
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
    locationLabel: 'অবস্থান',
    symptomLabel: 'লক্ষণ',
    durationLabel: 'স্থায়ীত্ব',
    chunksLabel: 'অনুচ্ছেদ',
    detailsEmpty: '',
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

export const ACCOUNT_STRINGS: Record<UiLang, {
  googleAction: string;
  googleSigningIn: string;
  googleCancelled: string;
  googleFailed: string;
  googleConflict: string;
  signIn: string;
  createAccount: string;
  accountBtn: string;
  signOut: string;
  signingOut: string;
  closeModal: string;
  modalTitle: string;
  modalSubtitle: string;
  signedInAs: string;
  roleLabels: Record<'learner' | 'admin' | 'developer', string>;
  planLabels: Record<string, string>;
  changePassword: string;
  currentPasswordPlaceholder: string;
  newPasswordPlaceholder: string;
  updatePasswordBtn: string;
  passwordUpdatedMsg: string;
  logoutPartialWarn: string;
  sessionLoadError: string;
  showPassword: string;
  hidePassword: string;
  accountDetails: string;
}> = {
  en: {
    googleAction: 'Continue with Google',
    googleSigningIn: 'Signing in with Google…',
    googleCancelled: 'Google sign-in was cancelled.',
    googleFailed: 'Google sign-in failed or expired. Please try again.',
    googleConflict: 'This email is already registered. Sign in with your existing password.',
    signIn: 'Sign In',
    createAccount: 'Create Free Account',
    accountBtn: 'Account',
    signOut: 'Sign Out',
    signingOut: 'Signing out...',
    closeModal: 'Close account dialog',
    modalTitle: 'Dr. Md. Momenul Islam Account',
    modalSubtitle: 'Health Info is free forever with no overall question quota, with or without an account. Request rate limits apply. Surgical Study Mode includes 5 free trial turns per learner account.',
    signedInAs: 'Signed in as',
    roleLabels: {
      learner: 'Learner',
      admin: 'Administrator',
      developer: 'Developer',
    },
    planLabels: {
      FREE_TRIAL: 'Free Trial',
      VOUCHER: 'Study Voucher',
      SUBSCRIBER: 'Subscriber',
      SCHOLARSHIP: 'Scholarship',
    },
    changePassword: 'Change Password',
    currentPasswordPlaceholder: 'Current password',
    newPasswordPlaceholder: 'New password (min 8 characters)',
    updatePasswordBtn: 'Update Password',
    passwordUpdatedMsg: 'Password updated cleanly. Previous sessions invalidated.',
    logoutPartialWarn: 'Signed out locally, but the server token could not be revoked due to a network error.',
    sessionLoadError: 'Could not verify your session right now due to a temporary network issue.',
    showPassword: 'Show password',
    hidePassword: 'Hide password',
    accountDetails: 'Account & Security',
  },
  bn: {
    googleAction: 'Google দিয়ে চালিয়ে যান',
    googleSigningIn: 'Google দিয়ে সাইন ইন করা হচ্ছে…',
    googleCancelled: 'Google সাইন ইন বাতিল হয়েছে।',
    googleFailed: 'Google সাইন ইন ব্যর্থ হয়েছে বা মেয়াদ শেষ হয়েছে। আবার চেষ্টা করুন।',
    googleConflict: 'এই ইমেইল ইতিমধ্যে নিবন্ধিত। আপনার বর্তমান পাসওয়ার্ড দিয়ে সাইন ইন করুন।',
    signIn: 'সাইন ইন',
    createAccount: 'ফ্রি অ্যাকাউন্ট তৈরি করুন',
    accountBtn: 'অ্যাকাউন্ট',
    signOut: 'লগ আউট',
    signingOut: 'লগ আউট হচ্ছে...',
    closeModal: 'বন্ধ করুন',
    modalTitle: 'ডা. মো. মোমেনুল ইসলাম অ্যাকাউন্ট',
    modalSubtitle: 'অ্যাকাউন্ট থাকুক বা না থাকুক, স্বাস্থ্য তথ্য আজীবন বিনামূল্যে এবং মোট প্রশ্নের কোনো সীমা নেই। নির্দিষ্ট সময়ের মধ্যে অনুরোধের সংখ্যায় সীমা আছে। সার্জিক্যাল স্টাডি মোডে প্রতি শিক্ষার্থী অ্যাকাউন্টে ৫টি ফ্রি ট্রায়াল প্রশ্ন রয়েছে।',
    signedInAs: 'সক্রিয় অ্যাকাউন্ট',
    roleLabels: {
      learner: 'শিক্ষার্থী',
      admin: 'অ্যাডমিন',
      developer: 'ডেভেলপার',
    },
    planLabels: {
      FREE_TRIAL: 'ফ্রি ট্রায়াল',
      VOUCHER: 'স্টাডি ভাউচার',
      SUBSCRIBER: 'সাবস্ক্রাইবার',
      SCHOLARSHIP: 'স্কলারশিপ',
    },
    changePassword: 'পাসওয়ার্ড পরিবর্তন',
    currentPasswordPlaceholder: 'বর্তমান পাসওয়ার্ড',
    newPasswordPlaceholder: 'নতুন পাসওয়ার্ড (কমপক্ষে ৮ অক্ষর)',
    updatePasswordBtn: 'পাসওয়ার্ড হালনাগাদ করুন',
    passwordUpdatedMsg: 'পাসওয়ার্ড সফলভাবে পরিবর্তিত হয়েছে। আগের সেশনগুলো বাতিল করা হয়েছে।',
    logoutPartialWarn: 'স্থানীয় সেশন বন্ধ হয়েছে, তবে নেটওয়ার্ক ত্রুটির কারণে সার্ভার টোকেন বাতিল করা যায়নি।',
    sessionLoadError: 'সাময়িক সংযোগ সমস্যার কারণে সেশন যাচাই করা যায়নি।',
    showPassword: 'পাসওয়ার্ড দেখান',
    hidePassword: 'পাসওয়ার্ড লুকান',
    accountDetails: 'অ্যাকাউন্ট ও নিরাপত্তা',
  },
};

export const STUDY_QUICK_TOPICS: Array<{
  id: string;
  labelEn: string;
  labelBn: string;
  prompt: string;
}> = [
  {
    id: 'hesselbach',
    labelEn: "Hesselbach's triangle",
    labelBn: 'হেসেলবাখের ত্রিভুজ',
    prompt: "Describe the anatomical boundaries of Hesselbach's triangle and clinical significance in hernia.",
  },
  {
    id: 'hernia-diff',
    labelEn: 'Indirect vs direct hernia',
    labelBn: 'ইনডাইরেক্ট বনাম ডাইরেক্ট হার্নিয়া',
    prompt: 'Differentiate indirect and direct inguinal hernia relative to the inferior epigastric vessels and surgical repair.',
  },
  {
    id: 'burns-fluid',
    labelEn: 'Burns resuscitation',
    labelBn: 'বার্ন ফ্লুইড রিসাসিটেশন',
    prompt: 'Outline initial airway, cooling, and fluid resuscitation principles for acute major thermal burns.',
  },
  {
    id: 'cholecystitis',
    labelEn: 'Acute cholecystitis',
    labelBn: 'অ্যাকিউট কোলেসিস্টাইটিস',
    prompt: 'Explain the pathophysiology, Murphy sign, and management pathway for acute calculous cholecystitis.',
  },
];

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
  emailLabel: string;
  passwordLabel: string;
  emailPlaceholder: string;
  passwordPlaceholder: string;
  signInBtn: string;
  registerBtn: string;
  signOut: string;
  freeRemainingBadge: (rem: number, lim: number) => string;
  subscribedBadge: (plan: string) => string;
  quotaReachedTitle: string;
  quotaReachedBody: string;
  studyPromptLabel: string;
  studyPromptPlaceholder: string;
  candidateAnswerLabel: string;
  candidateAnswerPlaceholder: string;
  askStudyBtn: string;
  noCreditUsedNotice: string;
  wardNotesTag: string;
  textbookTag: string;
  adminConsoleTitle: string;
  adminPrivacyNote: string;
  devConsoleTitle: string;
  devPrivacyNote: string;
  colAccount: string;
  colPlan: string;
  colUsage: string;
  colActions: string;
  addVoucherBtn: string;
  activateSubBtn: string;
  roleAccountTag: string;
  schemaRevisionLabel: string;
  activeNhsCorpusLabel: string;
  accountsLedgerLabel: string;
  chunksUnit: string;
  sourcesUnit: string;
  rubricLabel: string;
  anatomicalAccuracyLabel: string;
  evidenceAdherenceLabel: string;
  studyTopicsLabel: string;
  retryBtn: string;
  englishSourceNote: string;
  outcomeDelivered: string;
  outcomeReplay: string;
  outcomeEmpty: string;
  outcomeSafety: string;
  emptyAccounts: string;
}> = {
  en: {
    badge: 'Surgical Study & Viva',
    healthAlwaysFreeBadge: 'Health Info: Always Free',
    title: 'Surgical Viva & Ward Note Practice',
    subtitle: 'Surgical Study Mode includes 5 free trial turns per learner account. Health Info is free forever with no overall question quota and works without an account.',
    backToHealth: 'Switch to Health Info',
    checkingSession: 'Verifying account session...',
    tierBenefitsTitle: 'Two Clear Modes & Verified Sources',
    benefit1: 'Health Info remains open, anonymous, and completely free for emergency and general NHS care guidance.',
    benefit2: 'Surgical Study unlocks 5 free grounded queries across 7,962 Dr. Momenul Ward Notes & Bailey & Love excerpts.',
    benefit3: 'Bedside Ward Notes and Reference Textbook citations are shown separately; personal clinical prompts cost 0 credits.',
    signInTab: 'Sign In',
    registerTab: 'Create Free Account',
    emailLabel: 'Email address',
    passwordLabel: 'Password',
    emailPlaceholder: 'you@example.com',
    passwordPlaceholder: 'Minimum 8 characters',
    signInBtn: 'Sign In to Workspace',
    registerBtn: 'Create Free Account',
    signOut: 'Sign Out',
    freeRemainingBadge: (rem, lim) => `${rem} / ${lim} free turns left`,
    subscribedBadge: (plan) => `${plan} active`,
    quotaReachedTitle: '5 Free Study Turns Completed — Subscription or Voucher Required',
    quotaReachedBody: 'Your 5 free Surgical Study turns have been used. Contact Admin for a voucher or upgrade once billing launches. Health Info remains free with no overall question quota.',
    studyPromptLabel: 'Surgical viva or anatomy question',
    studyPromptPlaceholder: 'Ask a surgical viva or anatomy question (e.g., borders of Hesselbach triangle, burn fluid resuscitation)...',
    candidateAnswerLabel: 'Your draft viva answer (optional self-check)',
    candidateAnswerPlaceholder: 'Optional: write your own viva answer for deterministic anatomical & evidence rubric feedback...',
    askStudyBtn: 'Ask Study Assistant',
    noCreditUsedNotice: 'Safety redirect — 0 Study credits used',
    wardNotesTag: 'Dr. Momenul Ward Notes',
    textbookTag: 'Bailey & Love Textbook',
    adminConsoleTitle: 'Admin Entitlements & Voucher Console',
    adminPrivacyNote: 'RBAC enforced: Admin manages plans and vouchers (audit-logged) with zero access to raw clinical transcripts.',
    devConsoleTitle: 'Developer Diagnostics Console',
    devPrivacyNote: 'RBAC enforced: Redacted infrastructure/schema counts only — zero user PII or billing records.',
    colAccount: 'Account',
    colPlan: 'Plan',
    colUsage: 'Usage',
    colActions: 'Actions',
    addVoucherBtn: '+Voucher (+20)',
    activateSubBtn: 'Activate Sub',
    roleAccountTag: 'Staff Role',
    schemaRevisionLabel: 'Schema Revision',
    activeNhsCorpusLabel: 'Active NHS Corpus',
    accountsLedgerLabel: 'Accounts / Ledger',
    chunksUnit: 'chunks',
    sourcesUnit: 'sources',
    rubricLabel: 'Rubric Score',
    anatomicalAccuracyLabel: 'Anatomical accuracy',
    evidenceAdherenceLabel: 'Evidence adherence',
    studyTopicsLabel: 'Suggested Study Topics',
    retryBtn: 'Retry',
    englishSourceNote: '',
    outcomeDelivered: 'Grounded Study Synthesis',
    outcomeReplay: 'Cached Replay (0 Credits)',
    outcomeEmpty: 'No Matching Surgical Excerpt',
    outcomeSafety: 'Clinical Safety Redirect',
    emptyAccounts: 'No accounts registered yet.',
  },
  bn: {
    badge: 'সার্জিক্যাল স্টাডি ও ভাইভা',
    healthAlwaysFreeBadge: 'স্বাস্থ্য তথ্য: সবার জন্য বিনামূল্যে',
    title: 'সার্জিক্যাল ভাইভা ও ওয়ার্ড নোট অনুশীলন',
    subtitle: 'সার্জিক্যাল স্টাডি মোডে প্রতি শিক্ষার্থী অ্যাকাউন্টে ৫টি ফ্রি ট্রায়াল প্রশ্ন রয়েছে। স্বাস্থ্য তথ্য অ্যাকাউন্ট ছাড়াই আজীবন বিনামূল্যে ব্যবহার করা যায় এবং মোট প্রশ্নের কোনো সীমা নেই।',
    backToHealth: 'স্বাস্থ্য তথ্য মোডে ফিরুন',
    checkingSession: 'অ্যাকাউন্ট সেশন যাচাই হচ্ছে...',
    tierBenefitsTitle: 'দুইটি স্বচ্ছ মোড ও যাচাইকৃত উৎস',
    benefit1: 'জরুরি ও সাধারণ এনএইচএস স্বাস্থ্য তথ্য সাইন ইন ছাড়াই সবার জন্য সম্পূর্ণ বিনামূল্যে।',
    benefit2: 'সার্জিক্যাল স্টাডিতে ডা. মোমেনুলের ওয়ার্ড নোট ও Bailey & Love-এর ৭,৯৬২টি অনুচ্ছেদে প্রথম ৫টি প্রশ্ন বিনামূল্যে।',
    benefit3: 'বেডসাইড ওয়ার্ড নোট ও টেক্সটবুক আলাদাভাবে প্রদর্শিত হয়; ব্যক্তিগত জরুরি প্রশ্নে কোনো ক্রেডিট কাটা হয় না।',
    signInTab: 'সাইন ইন',
    registerTab: 'ফ্রি অ্যাকাউন্ট তৈরি করুন',
    emailLabel: 'ইমেইল ঠিকানা',
    passwordLabel: 'পাসওয়ার্ড',
    emailPlaceholder: 'you@example.com',
    passwordPlaceholder: 'কমপক্ষে ৮ অক্ষর',
    signInBtn: 'সাইন ইন করুন',
    registerBtn: 'ফ্রি অ্যাকাউন্ট তৈরি করুন',
    signOut: 'লগ আউট',
    freeRemainingBadge: (rem, lim) => `বাকি ফ্রি প্রশ্ন: ${rem} / ${lim}`,
    subscribedBadge: (plan) => `${plan} সক্রিয়`,
    quotaReachedTitle: '৫টি ফ্রি স্টাডি প্রশ্ন শেষ — সাবস্ক্রিপশন বা ভাউচার প্রয়োজন',
    quotaReachedBody: 'আপনার প্রথম ৫টি ফ্রি স্টাডি প্রশ্ন সম্পন্ন হয়েছে। ভাউচার বা সাবস্ক্রিপশনের জন্য অ্যাডমিনের সাথে যোগাযোগ করুন। স্বাস্থ্য তথ্য বিনামূল্যে ব্যবহার চালিয়ে যেতে পারবেন এবং মোট প্রশ্নের কোনো সীমা নেই।',
    studyPromptLabel: 'সার্জিক্যাল ভাইভা বা অ্যানাটমি প্রশ্ন',
    studyPromptPlaceholder: 'সার্জারি ভাইভা বা অ্যানাটমি বিষয়ক প্রশ্ন লিখুন (যেমন: borders of inguinal canal, acute burn management)...',
    candidateAnswerLabel: 'আপনার নিজের ভাইভা উত্তর (ঐচ্ছিক যাচাই)',
    candidateAnswerPlaceholder: 'ঐচ্ছিক: অ্যানাটমি ও রেফারেন্স রুব্রিক যাচাইয়ের জন্য আপনার উত্তর লিখুন...',
    askStudyBtn: 'স্টাডি প্রশ্ন করুন',
    noCreditUsedNotice: 'নিরাপত্তা রিডাইরেক্ট — ক্রেডিট কাটা হয়নি',
    wardNotesTag: 'ডা. মোমেনুল ওয়ার্ড নোট',
    textbookTag: 'Bailey & Love টেক্সটবুক',
    adminConsoleTitle: 'অ্যাডমিন এনটাইটেলমেন্ট ও ভাউচার কনসোল',
    adminPrivacyNote: 'RBAC সুরক্ষা: অ্যাডমিন কেবল প্ল্যান ও ভাউচার নিয়ন্ত্রণ করেন (প্রতিটি পরিবর্তন অডিট-লগড), কোনো রোগীর প্রশ্ন দেখতে পারেন না।',
    devConsoleTitle: 'ডেভেলপার ডায়াগনস্টিকস কনসোল',
    devPrivacyNote: 'RBAC সুরক্ষা: কেবল সিস্টেম ও স্কিমা পরিসংখ্যান দৃশ্যমান; কোনো ব্যবহারকারীর ব্যক্তিগত তথ্য নয়।',
    colAccount: 'অ্যাকাউন্ট',
    colPlan: 'প্ল্যান',
    colUsage: 'ব্যবহার',
    colActions: 'কার্যক্রম',
    addVoucherBtn: '+ভাউচার (+২০)',
    activateSubBtn: 'সাবস্ক্রিপশন চালু',
    roleAccountTag: 'স্টাফ অ্যাকাউন্ট',
    schemaRevisionLabel: 'স্কিমা সংস্করণ',
    activeNhsCorpusLabel: 'সক্রিয় এনএইচএস কর্পাস',
    accountsLedgerLabel: 'অ্যাকাউন্ট / লেজার',
    chunksUnit: 'অনুচ্ছেদ',
    sourcesUnit: 'উৎস',
    rubricLabel: 'রুব্রিক স্কোর',
    anatomicalAccuracyLabel: 'অ্যানাটমি নির্ভুলতা',
    evidenceAdherenceLabel: 'তথ্যসূত্র অনুসরণ',
    studyTopicsLabel: 'প্রস্তাবিত স্টাডি বিষয়',
    retryBtn: 'আবার চেষ্টা',
    englishSourceNote: 'মেডিকেল টেক্সটবুক ও ওয়ার্ড নোটের মূল উদ্ধৃতি নিরাপত্তার স্বার্থে ইংরেজি পাঠ্যক্রমে প্রদর্শিত হয়েছে।',
    outcomeDelivered: 'তথ্য-ভিত্তিক স্টাডি উত্তর',
    outcomeReplay: 'সংরক্ষিত উত্তর (০ ক্রেডিট)',
    outcomeEmpty: 'প্রাসঙ্গিক স্টাডি অনুচ্ছেদ পাওয়া যায়নি',
    outcomeSafety: 'নিরাপত্তা রিডাইরেক্ট',
    emptyAccounts: 'এখনো কোনো অ্যাকাউন্ট নিবন্ধিত হয়নি।',
  },
};
