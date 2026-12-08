import React, { useRef, useState, KeyboardEvent } from 'react';
import { Send, Loader2, Globe, Mic, MicOff, Volume2, VolumeX } from 'lucide-react';

interface ChatInputProps {
  onSendMessage: (msg: string, preferredLang: string) => void;
  isLoading: boolean;
  responseLang: 'auto' | 'bn' | 'en';
  onResponseLangChange: (lang: 'auto' | 'bn' | 'en') => void;
  voiceEnabled: boolean;
  onToggleVoiceEnabled: () => void;
}

const QUICK_PROMPTS = [
  { label: 'Burns', text: 'How to treat a minor burn with cool running water?' },
  { label: 'জ্বর', text: 'বাচ্চার জ্বর হলে কখন ১১১ কল করব?' },
  { label: 'Bleeding', text: 'kete geche bleeding thamtase na ki prothom shongshep korbo?' },
  { label: 'Nosebleed', text: 'nak die rokt porce koto minute chepe rakhbo?' },
];

interface BrowserSpeechRecognition {
  lang: string;
  interimResults: boolean;
  onresult: ((ev: { results?: ArrayLike<ArrayLike<{ transcript?: string }>> }) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

export const ChatInput: React.FC<ChatInputProps> = ({
  onSendMessage,
  isLoading,
  responseLang,
  onResponseLangChange,
  voiceEnabled,
  onToggleVoiceEnabled,
}) => {
  const [input, setInput] = useState('');
  const [isRecording, setIsRecording] = useState(false);
  const [micNote, setMicNote] = useState<string | null>(null);
  const recRef = useRef<BrowserSpeechRecognition | null>(null);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || isLoading) return;
    onSendMessage(input.trim(), responseLang);
    setInput('');
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) {
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit(e);
    }
  };

  const handleToggleMic = () => {
    setMicNote(null);
    const win = window as unknown as {
      SpeechRecognition?: new () => BrowserSpeechRecognition;
      webkitSpeechRecognition?: new () => BrowserSpeechRecognition;
    };
    const SR = win.SpeechRecognition || win.webkitSpeechRecognition;
    if (!SR) {
      setMicNote('Browser voice dictation is unavailable here; type Bangla, Banglish, or English.');
      return;
    }
    if (isRecording && recRef.current) {
      recRef.current.stop();
      setIsRecording(false);
      return;
    }
    const rec = new SR();
    rec.lang = responseLang === 'en' ? 'en-US' : 'bn-BD';
    rec.interimResults = false;
    rec.onresult = (ev) => {
      const transcript = ev.results?.[0]?.[0]?.transcript?.trim();
      if (transcript) {
        setInput((prev) => (prev ? `${prev} ${transcript}` : transcript));
      }
      setIsRecording(false);
    };
    rec.onerror = () => {
      setIsRecording(false);
      setMicNote('Microphone permission denied or unavailable.');
    };
    rec.onend = () => setIsRecording(false);
    recRef.current = rec;
    setIsRecording(true);
    rec.start();
  };

  return (
    <div className="bg-gradient-to-t from-stone-50 via-stone-50/95 to-transparent dark:from-slate-950 dark:via-slate-950/95 px-3 sm:px-4 pb-3 pt-2 sticky bottom-0 z-20">
      <div className="max-w-4xl mx-auto">
        <div className="bg-white dark:bg-slate-900 border border-stone-300 dark:border-slate-700 rounded-2xl shadow-lg p-3 space-y-2.5 focus-within:border-teal-600 dark:focus-within:border-teal-500 transition-colors">
          {/* Quick prompt chips + Controls bar */}
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
            <div className="flex items-center gap-1.5 overflow-x-auto text-xs py-0.5 no-scrollbar">
              <span className="text-[11px] text-stone-400 dark:text-slate-500 font-medium whitespace-nowrap pl-1">
                Sample queries:
              </span>
              {QUICK_PROMPTS.map((prompt, idx) => (
                <button
                  key={idx}
                  type="button"
                  onClick={() => setInput(prompt.text)}
                  className="bg-stone-100 dark:bg-slate-800 hover:bg-teal-50 dark:hover:bg-teal-950/60 hover:text-teal-900 dark:hover:text-teal-200 text-stone-600 dark:text-slate-300 px-2.5 py-1 rounded-full text-xs font-normal border border-stone-200 dark:border-slate-700 hover:border-teal-200 dark:hover:border-teal-700 transition-colors whitespace-nowrap flex items-center gap-1.5 cursor-pointer"
                >
                  <span className="font-semibold text-[10px] text-teal-800 dark:text-teal-300 bg-teal-100/70 dark:bg-teal-900/60 px-1 rounded">
                    {prompt.label}
                  </span>
                  <span className="truncate max-w-[180px]">{prompt.text}</span>
                </button>
              ))}
            </div>

            <div className="flex items-center gap-1.5 flex-wrap self-start sm:self-auto">
              {/* Voice Player Toggle */}
              <button
                type="button"
                onClick={onToggleVoiceEnabled}
                aria-pressed={voiceEnabled}
                className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-medium border transition-colors ${
                  voiceEnabled
                    ? 'bg-teal-50 dark:bg-teal-950/50 text-teal-800 dark:text-teal-200 border-teal-200 dark:border-teal-800'
                    : 'bg-stone-100 dark:bg-slate-800 text-stone-500 dark:text-slate-400 border-stone-200 dark:border-slate-700'
                }`}
                title="Show or hide Father Voice Tribute player on responses"
              >
                {voiceEnabled ? <Volume2 className="w-3 h-3" /> : <VolumeX className="w-3 h-3" />}
                <span>{voiceEnabled ? 'Voice On' : 'Text Only'}</span>
              </button>

              {/* Response Language Preference Selector */}
              <div className="flex items-center gap-0.5 bg-stone-100 dark:bg-slate-800 p-0.5 rounded-lg border border-stone-200 dark:border-slate-700 text-xs">
                <div className="flex items-center gap-1 text-stone-500 dark:text-slate-400 font-medium px-1.5">
                  <Globe className="w-3 h-3" />
                  <span className="text-[11px]">Output:</span>
                </div>
                {(['auto', 'bn', 'en'] as const).map((langOpt) => (
                  <button
                    key={langOpt}
                    type="button"
                    onClick={() => onResponseLangChange(langOpt)}
                    aria-pressed={responseLang === langOpt}
                    className={`px-2 py-0.5 rounded text-[11px] font-medium transition-all cursor-pointer ${
                      responseLang === langOpt
                        ? 'bg-white dark:bg-slate-900 text-teal-900 dark:text-teal-200 shadow-sm border border-stone-200 dark:border-slate-700 font-semibold'
                        : 'text-stone-600 dark:text-slate-400 hover:text-stone-900 dark:hover:text-white'
                    }`}
                  >
                    {langOpt === 'auto' ? 'Auto' : langOpt === 'bn' ? 'বাংলা' : 'English'}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {micNote && (
            <p className="text-[11px] text-amber-800 dark:text-amber-300 px-1">{micNote}</p>
          )}

          {/* Input Text Form */}
          <form onSubmit={handleSubmit} className="flex gap-2 items-end">
            <div className="relative flex-1">
              <textarea
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="Ask a health question in English, বাংলা, or Banglish..."
                rows={2}
                disabled={isLoading}
                className="w-full resize-none bg-stone-50 dark:bg-slate-950 focus:bg-white dark:focus:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 border border-stone-200 dark:border-slate-700 rounded-xl p-2.5 pr-16 focus:outline-none focus:ring-2 focus:ring-teal-600 focus:border-transparent transition-all placeholder:text-stone-400 dark:placeholder:text-slate-500 disabled:opacity-50 font-sans"
              />
              <div className="absolute right-3 bottom-2.5 text-[10px] text-stone-400 dark:text-slate-500 hidden sm:block pointer-events-none">
                <kbd className="bg-stone-200/80 dark:bg-slate-800 text-stone-600 dark:text-slate-300 px-1.5 py-0.5 rounded text-[10px] font-mono">
                  ↵ Send
                </kbd>
              </div>
            </div>

            <button
              type="button"
              onClick={handleToggleMic}
              disabled={isLoading}
              aria-label={isRecording ? 'Stop voice dictation' : 'Dictate question by voice'}
              className={`h-[48px] px-3 rounded-xl border text-xs font-semibold flex items-center justify-center gap-1.5 transition-colors flex-shrink-0 ${
                isRecording
                  ? 'bg-rose-600 text-white border-rose-600 animate-pulse'
                  : 'bg-stone-100 dark:bg-slate-800 text-stone-700 dark:text-slate-200 border-stone-200 dark:border-slate-700 hover:border-teal-500'
              }`}
              title="Browser speech-to-text dictation"
            >
              {isRecording ? <MicOff className="w-4 h-4" /> : <Mic className="w-4 h-4" />}
              <span className="hidden md:inline">{isRecording ? 'Listening' : 'Speak'}</span>
            </button>

            <button
              type="submit"
              disabled={!input.trim() || isLoading}
              className="h-[48px] px-4 sm:px-5 bg-teal-700 hover:bg-teal-800 disabled:bg-stone-200 dark:disabled:bg-slate-800 text-white disabled:text-stone-400 dark:disabled:text-slate-500 font-medium rounded-xl flex items-center justify-center gap-2 transition-all shadow-sm flex-shrink-0 cursor-pointer disabled:cursor-not-allowed"
            >
              {isLoading ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin text-teal-200" />
                  <span className="hidden sm:inline text-xs font-semibold">Consulting...</span>
                </>
              ) : (
                <>
                  <Send className="w-4 h-4" />
                  <span className="hidden sm:inline text-xs font-semibold">Search</span>
                </>
              )}
            </button>
          </form>
        </div>
        <p className="text-center text-[10.5px] text-stone-400 dark:text-slate-500 mt-1.5">
          Text safety &amp; NHS retrieval run independently even if audio synthesis is paused.
        </p>
      </div>
    </div>
  );
};
export default ChatInput;
