import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  LogOut,
  ShieldCheck,
  UserCheck,
  X,
} from 'lucide-react';
import { StudyQuotaStatus } from '../types';
import { ACCOUNT_STRINGS, STUDY_STRINGS, UiLang } from '../i18n';
import {
  changeStudyPassword,
  loginStudyAccount,
  fetchGoogleStatus,
  googleSignInUrl,
  rememberGoogleLocale,
  registerStudyAccount,
} from '../services/studyApi';

interface AccountModalProps {
  isOpen: boolean;
  onClose: () => void;
  uiLang: UiLang;
  profile: StudyQuotaStatus | null;
  googleNext: '/' | '/study';
  onAuthSuccess: (profile: StudyQuotaStatus) => void;
  onLogout: () => Promise<void>;
}

export const AccountModal: React.FC<AccountModalProps> = ({
  isOpen,
  onClose,
  uiLang,
  profile,
  googleNext,
  onAuthSuccess,
  onLogout,
}) => {
  const a = ACCOUNT_STRINGS[uiLang];
  const [googleEnabled, setGoogleEnabled] = useState(false);
  const showGoogle = isOpen && !profile;
  useEffect(() => {
    if (!showGoogle) {
      setGoogleEnabled(false);
      return;
    }
    let active = true;
    void fetchGoogleStatus().then((enabled) => {
      if (active) setGoogleEnabled(enabled);
    });
    return () => { active = false; };
  }, [showGoogle]);

  const s = STUDY_STRINGS[uiLang];

  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPass, setShowPass] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Change password form state
  const [curPass, setCurPass] = useState('');
  const [newPass, setNewPass] = useState('');
  const [showNewPass, setShowNewPass] = useState(false);
  const [pwMsg, setPwMsg] = useState<string | null>(null);

  useEffect(() => {
    setPassword('');
    setCurPass('');
    setNewPass('');
    setShowPass(false);
    setShowNewPass(false);
    setError(null);
    setPwMsg(null);
  }, [isOpen, profile]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const handleAuth = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const res =
        mode === 'register'
          ? await registerStudyAccount(email.trim(), password)
          : await loginStudyAccount(email.trim(), password);
      onAuthSuccess(res.profile);
      setPassword('');
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : a.sessionLoadError);
    } finally {
      setBusy(false);
    }
  };

  const handlePasswordChange = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setPwMsg(null);
    setBusy(true);
    try {
      const res = await changeStudyPassword(curPass, newPass);
      onAuthSuccess(res.profile);
      setCurPass('');
      setNewPass('');
      setPwMsg(a.passwordUpdatedMsg);
    } catch (err) {
      setError(err instanceof Error ? err.message : a.sessionLoadError);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-950/60 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="account-modal-title"
    >
      <div className="w-full max-w-md rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-700 shadow-2xl overflow-hidden">
        <div className="px-5 py-4 border-b border-stone-200 dark:border-slate-800 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <ShieldCheck className="w-5 h-5 text-teal-700 dark:text-teal-400 flex-shrink-0" />
            <h2
              id="account-modal-title"
              className="text-sm sm:text-base font-bold text-stone-900 dark:text-slate-100 truncate"
            >
              {a.modalTitle}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={a.closeModal}
            className="p-1.5 rounded-lg text-stone-600 dark:text-slate-300 hover:bg-stone-100 dark:hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 space-y-4">
          <p className="text-xs sm:text-sm text-stone-600 dark:text-slate-300 leading-relaxed">
            {a.modalSubtitle}
          </p>

          {error && (
            <div
              role="alert"
              className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/50 border border-rose-200 dark:border-rose-800 text-xs text-rose-800 dark:text-rose-200 flex items-start gap-2"
            >
              <AlertCircle className="w-4 h-4 flex-shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {pwMsg && (
            <div className="p-3 rounded-xl bg-emerald-50 dark:bg-emerald-950/50 border border-emerald-200 dark:border-emerald-800 text-xs text-emerald-800 dark:text-emerald-200 flex items-start gap-2">
              <CheckCircle2 className="w-4 h-4 flex-shrink-0 mt-0.5" />
              <span>{pwMsg}</span>
            </div>
          )}

          {!profile ? (
            <form onSubmit={handleAuth} className="space-y-3.5">
              <div className="grid grid-cols-2 p-1 rounded-xl bg-stone-100 dark:bg-slate-800 border border-stone-200 dark:border-slate-700 text-xs">
                <button
                  type="button"
                  onClick={() => {
                    setMode('login');
                    setError(null);
                  }}
                  className={`py-1.5 rounded-lg font-semibold transition-colors ${
                    mode === 'login'
                      ? 'bg-white dark:bg-slate-900 text-teal-800 dark:text-teal-300 shadow-sm'
                      : 'text-stone-600 dark:text-slate-300'
                  }`}
                >
                  {a.signIn}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMode('register');
                    setError(null);
                  }}
                  className={`py-1.5 rounded-lg font-semibold transition-colors ${
                    mode === 'register'
                      ? 'bg-white dark:bg-slate-900 text-teal-800 dark:text-teal-300 shadow-sm'
                      : 'text-stone-600 dark:text-slate-300'
                  }`}
                >
                  {a.createAccount}
                </button>
              </div>

              <div className="space-y-2.5">
                <div className="space-y-1">
                  <label
                    htmlFor="modal-auth-email"
                    className="block text-xs font-medium text-stone-700 dark:text-slate-300"
                  >
                    {s.emailLabel}
                  </label>
                  <input
                    id="modal-auth-email"
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder={s.emailPlaceholder}
                    className="w-full px-3 py-2 rounded-xl border border-stone-300 dark:border-slate-600 bg-white dark:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-teal-500"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="modal-auth-password"
                    className="block text-xs font-medium text-stone-700 dark:text-slate-300"
                  >
                    {s.passwordLabel}
                  </label>
                  <div className="relative">
                    <input
                      id="modal-auth-password"
                      type={showPass ? 'text' : 'password'}
                      required
                      minLength={8}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder={s.passwordPlaceholder}
                      className="w-full px-3 py-2 pr-10 rounded-xl border border-stone-300 dark:border-slate-600 bg-white dark:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-teal-500"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPass((p) => !p)}
                      aria-label={showPass ? a.hidePassword : a.showPassword}
                      className="absolute inset-y-0 right-2 flex items-center text-stone-500 hover:text-stone-800 dark:text-slate-400 dark:hover:text-white"
                    >
                      {showPass ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                    </button>
                  </div>
                </div>
              </div>

              <button
                type="submit"
                disabled={busy}
                className="w-full py-2.5 px-4 rounded-xl bg-teal-700 hover:bg-teal-800 disabled:opacity-60 text-white text-sm font-semibold inline-flex items-center justify-center gap-2 transition-colors"
              >
                {busy && <Loader2 className="w-4 h-4 animate-spin" />}
                <span>{mode === 'register' ? s.registerBtn : s.signInBtn}</span>
              </button>
              {googleEnabled && (
                <a
                  href={googleSignInUrl(googleNext)}
                  onClick={() => rememberGoogleLocale(uiLang)}
                  referrerPolicy="no-referrer"
                  className="mt-3 block w-full rounded-xl border border-stone-300 px-3 py-2 text-center text-sm font-semibold hover:bg-stone-100 dark:border-slate-600 dark:hover:bg-slate-800"
                >
                  {a.googleAction}
                </a>
              )}
            </form>
          ) : (
            <div className="space-y-4">
              <div className="p-3.5 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800 space-y-2 text-xs">
                <div className="text-stone-500 dark:text-slate-400">{a.signedInAs}</div>
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <span className="inline-flex items-center gap-1.5 font-semibold text-sm text-stone-900 dark:text-slate-100">
                    <UserCheck className="w-4 h-4 text-teal-700 dark:text-teal-400" />
                    {profile.email}
                  </span>
                  <span className="px-2 py-0.5 rounded-full bg-indigo-100 dark:bg-indigo-950 text-indigo-800 dark:text-indigo-200 font-semibold">
                    {a.roleLabels[profile.role]}
                  </span>
                </div>
                {profile.role === 'learner' && (
                  <div className="pt-1 flex items-center justify-between text-xs text-stone-700 dark:text-slate-300">
                    <span>
                      {(profile.plan_code && a.planLabels[profile.plan_code]) || profile.plan_code || 'FREE_TRIAL'}
                    </span>
                    <span className="font-semibold text-teal-800 dark:text-teal-300">
                      {profile.has_active_subscription
                        ? s.subscribedBadge((profile.plan_code && a.planLabels[profile.plan_code]) || profile.plan_code || 'SUBSCRIBER')
                        : s.freeRemainingBadge(profile.remaining_free_turns, profile.free_turns_limit)}
                    </span>
                  </div>
                )}
              </div>

              {profile.has_password !== false && (
                <form onSubmit={handlePasswordChange} className="space-y-2.5 border-t border-stone-200 dark:border-slate-800 pt-3.5">
                  <div className="text-xs font-semibold text-stone-800 dark:text-slate-200 flex items-center gap-1.5">
                    <KeyRound className="w-3.5 h-3.5 text-teal-700 dark:text-teal-400" />
                    <span>{a.changePassword}</span>
                  </div>
                  <input
                    type="password"
                    required
                    value={curPass}
                    onChange={(e) => setCurPass(e.target.value)}
                    placeholder={a.currentPasswordPlaceholder}
                    className="w-full px-3 py-2 rounded-xl border border-stone-300 dark:border-slate-600 bg-white dark:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-teal-500"
                  />
                  <div className="relative">
                    <input
                      type={showNewPass ? 'text' : 'password'}
                      required
                      minLength={8}
                      value={newPass}
                      onChange={(e) => setNewPass(e.target.value)}
                      placeholder={a.newPasswordPlaceholder}
                      className="w-full px-3 py-2 pr-10 rounded-xl border border-stone-300 dark:border-slate-600 bg-white dark:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-teal-500"
                    />
                    <button
                      type="button"
                      onClick={() => setShowNewPass((p) => !p)}
                      aria-label={showNewPass ? a.hidePassword : a.showPassword}
                      className="absolute inset-y-0 right-2 flex items-center text-stone-500 hover:text-stone-800 dark:text-slate-400 dark:hover:text-white"
                    >
                      {showNewPass ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                    </button>
                  </div>
                  <button
                    type="submit"
                    disabled={busy}
                    className="w-full py-2 px-3 rounded-xl border border-stone-300 dark:border-slate-600 bg-stone-50 dark:bg-slate-800 hover:bg-stone-100 dark:hover:bg-slate-700 text-xs font-semibold text-stone-800 dark:text-slate-100 transition-colors"
                  >
                    {a.updatePasswordBtn}
                  </button>
                </form>
              )}

              <button
                type="button"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    await onLogout();
                    onClose();
                  } finally {
                    setBusy(false);
                  }
                }}
                className="w-full py-2.5 px-4 rounded-xl bg-rose-50 dark:bg-rose-950/50 hover:bg-rose-100 dark:hover:bg-rose-900/60 border border-rose-200 dark:border-rose-800 text-rose-800 dark:text-rose-200 text-xs font-semibold inline-flex items-center justify-center gap-1.5 transition-colors"
              >
                <LogOut className="w-4 h-4" />
                <span>{busy ? a.signingOut : a.signOut}</span>
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

export default AccountModal;
