import React, { useEffect, useRef, useState, KeyboardEvent } from 'react';
import { Send, Loader2, Mic, MicOff, Volume2, VolumeX } from 'lucide-react';

interface ChatInputProps {
  onSendMessage: (msg: string, preferredLang: string) => void;
  isLoading: boolean;
  responseLang: 'auto' | 'bn' | 'en';
  onResponseLangChange: (lang: 'auto' | 'bn' | 'en') => void;
  voiceEnabled: boolean;
  onToggleVoiceEnabled: () => void;
}

const MAX_INPUT_CHARS = 1000;

interface BrowserSpeechRecognition {
  lang: string;
  interimResults: boolean;
  onresult: ((ev: { results?: ArrayLike<ArrayLike<{ transcript?: string }>> }) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort?: () => void;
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

  useEffect(() => {
    return () => {
      const rec = recRef.current;
      if (rec) {
        rec.onresult = null;
        rec.onerror = null;
        rec.onend = null;
        try {
          rec.abort ? rec.abort() : rec.stop();
        } catch {
          // ignore cleanup failure
        }
      }
    };
  }, []);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const clean = input.trim();
    if (!clean || isLoading) return;
    onSendMessage(clean, responseLang);
    setInput('');
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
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
      setMicNote('Speech dictation is unavailable in this browser.');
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
        setInput((prev) => `${prev ? `${prev} ` : ''}${transcript}`.slice(0, MAX_INPUT_CHARS));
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
    <div className="bg-gradient-to-t from-stone-50 via-stone-50/95 to-transparent dark:from-slate-950 dark:via-slate-950/95 px-3 sm:px-5 pb-3 pt-2 sticky bottom-0 z-20">
      <div className="max-w-3xl mx-auto">
        <form
          onSubmit={handleSubmit}
          className="bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 rounded-2xl shadow-sm focus-within:border-teal-600 dark:focus-within:border-teal-500 transition-colors p-2.5 sm:p-3 space-y-2"
        >
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value.slice(0, MAX_INPUT_CHARS))}
            onKeyDown={handleKeyDown}
            maxLength={MAX_INPUT_CHARS}
            placeholder="Ask a first-aid question in English, বাংলা, or Banglish..."
            rows={2}
            disabled={isLoading}
            className="w-full resize-none bg-transparent text-sm text-stone-900 dark:text-slate-100 px-1.5 py-1 focus:outline-none placeholder:text-stone-400 dark:placeholder:text-slate-500 disabled:opacity-50"
          />

          {micNote && (
            <p className="text-[11px] text-amber-700 dark:text-amber-300 px-1.5">{micNote}</p>
          )}

          <div className="flex items-center justify-between gap-2 pt-1 border-t border-stone-100 dark:border-slate-800">
            <div className="flex items-center gap-1.5 flex-wrap">
              <div
                role="group"
                aria-label="Response language"
                className="inline-flex items-center bg-stone-100 dark:bg-slate-800 p-0.5 rounded-lg border border-stone-200/80 dark:border-slate-700 text-[11px]"
              >
                {(['auto', 'bn', 'en'] as const).map((langOpt) => (
                  <button
                    key={langOpt}
                    type="button"
                    onClick={() => onResponseLangChange(langOpt)}
                    aria-pressed={responseLang === langOpt}
                    className={`px-2 py-0.5 rounded-md font-medium transition-colors cursor-pointer ${
                      responseLang === langOpt
                        ? 'bg-white dark:bg-slate-900 text-teal-800 dark:text-teal-200 shadow-sm'
                        : 'text-stone-500 dark:text-slate-400 hover:text-stone-800 dark:hover:text-white'
                    }`}
                  >
                    {langOpt === 'auto' ? 'Auto' : langOpt === 'bn' ? 'বাংলা' : 'EN'}
                  </button>
                ))}
              </div>

              <button
                type="button"
                onClick={onToggleVoiceEnabled}
                aria-pressed={voiceEnabled}
                className={`p-1.5 rounded-lg border transition-colors ${
                  voiceEnabled
                    ? 'bg-teal-50 dark:bg-teal-950/50 text-teal-700 dark:text-teal-300 border-teal-200 dark:border-teal-800'
                    : 'bg-stone-100 dark:bg-slate-800 text-stone-400 dark:text-slate-500 border-stone-200 dark:border-slate-700'
                }`}
                title={voiceEnabled ? 'Voice playback player shown' : 'Voice playback hidden'}
              >
                {voiceEnabled ? <Volume2 className="w-3.5 h-3.5" /> : <VolumeX className="w-3.5 h-3.5" />}
              </button>

              {input.length > 700 && (
                <span className="text-[10.5px] font-mono text-stone-400 dark:text-slate-500 pl-1">
                  {input.length}/{MAX_INPUT_CHARS}
                </span>
              )}
            </div>

            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={handleToggleMic}
                disabled={isLoading}
                aria-label={isRecording ? 'Stop voice dictation' : 'Dictate question'}
                className={`p-2 rounded-xl border transition-colors ${
                  isRecording
                    ? 'bg-rose-600 text-white border-rose-600 animate-pulse'
                    : 'bg-stone-50 dark:bg-slate-800 text-stone-600 dark:text-slate-300 border-stone-200 dark:border-slate-700 hover:border-teal-500'
                }`}
                title="Voice dictation"
              >
                {isRecording ? <MicOff className="w-4 h-4" /> : <Mic className="w-4 h-4" />}
              </button>

              <button
                type="submit"
                disabled={!input.trim() || isLoading}
                className="h-9 px-3.5 bg-teal-700 hover:bg-teal-800 disabled:bg-stone-200 dark:disabled:bg-slate-800 text-white disabled:text-stone-400 dark:disabled:text-slate-500 text-xs font-semibold rounded-xl inline-flex items-center gap-1.5 transition-colors cursor-pointer disabled:cursor-not-allowed"
              >
                {isLoading ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <>
                    <Send className="w-3.5 h-3.5" />
                    <span className="hidden sm:inline">Ask</span>
                  </>
                )}
              </button>
            </div>
          </div>
        </form>
        <p className="text-center text-[10.5px] text-stone-400 dark:text-slate-500 mt-1.5">
          General NHS first-aid information only · Not a diagnosis · Call 999 in emergencies
        </p>
      </div>
    </div>
  );
};
export default ChatInput;
