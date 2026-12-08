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
    bn: 'সীমিত তথ্য পাওয়া গেছে',
  },
  POSSIBLE_MISMATCH: {
    en: 'Low Topic Match',
    bn: 'সঠিক মিল পাওয়া যায়নি',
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
    safetyTitle: 'Safety Notice',
    abstentionTitle: 'No Grounded Answer Available',
    pickOption: 'Select one:',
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
    safetyTitle: 'নিরাপত্তা সতর্কতা',
    abstentionTitle: 'পর্যাপ্ত প্রমাণ পাওয়া যায়নি',
    pickOption: 'একটি বেছে নিন:',
  },
};

export const ACTIVE_NHS_TOPICS: string[] = [
  'Allergic rhinitis / Hay fever',
  'Asthma (inhalers & attacks)',
  'Burns and scalds',
  'Chest pain & Heartburn safety',
  'Cuts and grazes',
  'Dehydration',
  'Diarrhoea and vomiting',
  'Earache',
  'Headaches',
  'High temperature (fever) in children',
  'Insect bites & stings / Anaphylaxis',
  'Nosebleeds',
  'Sore throat',
  'Sprains and strains (care & red flags)',
];
