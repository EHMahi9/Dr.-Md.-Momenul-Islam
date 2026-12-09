import React, { useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  BookOpen,
  CheckCircle2,
  CreditCard,
  Eye,
  EyeOff,
  Loader2,
  RefreshCw,
  Shield,
  ShieldCheck,
  Sparkles,
  Terminal,
  UserCheck,
} from 'lucide-react';
import {
  AdminAccountSummary,
  DevDiagnostics,
  StudyQuotaStatus,
  StudyTurnResponse,
} from '../types';
import {
  QuotaExceededError,
  askStudyQuestion,
  fetchAdminAccounts,
  fetchDevDiagnostics,
  grantAdminEntitlement,
  loginStudyAccount,
  fetchGoogleStatus,
  googleSignInUrl,
  rememberGoogleLocale,
  registerStudyAccount,
} from '../services/studyApi';
import {
  ACCOUNT_STRINGS,
  STUDY_QUICK_TOPICS,
  STUDY_STRINGS,
  UiLang,
} from '../i18n';

interface StudyWorkspaceProps {
  uiLang: UiLang;
  profile: StudyQuotaStatus | null;
  authLoading: boolean;
  sessionError: string | null;
  onRetrySession: () => void;
  onAuthSuccess: (profile: StudyQuotaStatus) => void;
  onProfileUpdate: (profile: StudyQuotaStatus) => void;
  onOpenAccountModal: () => void;
  prefillPrompt?: string | null;
  onClearPrefill?: () => void;
}

export const StudyWorkspace: React.FC<StudyWorkspaceProps> = ({
  uiLang,
  profile,
  authLoading,
  sessionError,
  onRetrySession,
  onAuthSuccess,
  onProfileUpdate,
  onOpenAccountModal,
  prefillPrompt,
  onClearPrefill,
}) => {
  const s = STUDY_STRINGS[uiLang];
  const a = ACCOUNT_STRINGS[uiLang];
  const [googleEnabled, setGoogleEnabled] = useState(false);
  const showGoogle = !authLoading && !profile;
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

  const locale = uiLang === 'bn' ? 'bn-BD' : 'en-US';
  const fmtNum = (n: number) => new Intl.NumberFormat(locale).format(n);

  const [authMode, setAuthMode] = useState<'login' | 'register'>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPass, setShowPass] = useState(false);
  const [authSubmitting, setAuthSubmitting] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);

  // Study Q&A state
  const [prompt, setPrompt] = useState('');
  const [candidateAnswer, setCandidateAnswer] = useState('');
  const [asking, setAsking] = useState(false);
  const [studyError, setStudyError] = useState<string | null>(null);
  const [quotaBlocked, setQuotaBlocked] = useState(false);
  const [turnResult, setTurnResult] = useState<StudyTurnResponse | null>(null);

  // Admin state
  const [accounts, setAccounts] = useState<AdminAccountSummary[]>([]);
  const [adminLimit] = useState(50);
  const [adminOffset, setAdminOffset] = useState(0);
  const [hasMoreAccounts, setHasMoreAccounts] = useState(false);
  const [adminNote, setAdminNote] = useState<string | null>(null);
  const [grantLoadingId, setGrantLoadingId] = useState<string | null>(null);

  // Developer diagnostics state
  const [devDiag, setDevDiag] = useState<DevDiagnostics | null>(null);

  // Active ask request controller for unmount / profile change cleanup
  const activeAskAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      activeAskAbortRef.current?.abort();
    };
  }, [profile]);

  useEffect(() => {
    if (prefillPrompt) {
      setPrompt(prefillPrompt);
      onClearPrefill?.();
    }
  }, [prefillPrompt, onClearPrefill]);

  useEffect(() => {
    if (!profile) {
      activeAskAbortRef.current?.abort();
      setTurnResult(null);
      setAccounts([]);
      setDevDiag(null);
      setQuotaBlocked(false);
      return;
    }
    setQuotaBlocked(
      profile.role === 'learner' &&
        !profile.has_active_subscription &&
        profile.remaining_free_turns <= 0,
    );
    if (profile.role === 'admin') {
      fetchAdminAccounts(adminLimit, adminOffset)
        .then((res) => {
          setAccounts(res.accounts);
          setHasMoreAccounts(res.accounts.length === adminLimit);
        })
        .catch((err) => setStudyError(err instanceof Error ? err.message : a.sessionLoadError));
    } else if (profile.role === 'developer') {
      fetchDevDiagnostics()
        .then((d) => setDevDiag(d))
        .catch((err) => setStudyError(err instanceof Error ? err.message : a.sessionLoadError));
    }
  }, [profile, adminLimit, adminOffset, a.sessionLoadError]);

  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    setAuthSubmitting(true);
    try {
      const res =
        authMode === 'register'
          ? await registerStudyAccount(email.trim(), password)
          : await loginStudyAccount(email.trim(), password);
      onAuthSuccess(res.profile);
      setPassword('');
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : a.sessionLoadError);
    } finally {
      setAuthSubmitting(false);
    }
  };

  const handleStudyAsk = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prompt.trim() || asking) return;
    activeAskAbortRef.current?.abort();
    const controller = new AbortController();
    activeAskAbortRef.current = controller;

    setAsking(true);
    setStudyError(null);
    setQuotaBlocked(false);
    try {
      const res = await askStudyQuestion(prompt.trim(), candidateAnswer, undefined, controller.signal);
      if (controller.signal.aborted) return;
      setTurnResult(res);
      onProfileUpdate(res.quota);
    } catch (err) {
      if (controller.signal.aborted) return;
      if (err instanceof QuotaExceededError) {
        setQuotaBlocked(true);
        if (err.quota) onProfileUpdate(err.quota);
      } else {
        setStudyError(err instanceof Error ? err.message : a.sessionLoadError);
      }
    } finally {
      if (activeAskAbortRef.current === controller) {
        activeAskAbortRef.current = null;
        setAsking(false);
      }
    }
  };

  const handleGrant = async (
    accountId: string,
    planCode: 'FREE_TRIAL' | 'VOUCHER' | 'SUBSCRIBER' | 'SCHOLARSHIP',
    limit: number,
  ) => {
    setGrantLoadingId(accountId);
    setAdminNote(null);
    setStudyError(null);
    try {
      const updated = await grantAdminEntitlement({
        account_id: accountId,
        plan_code: planCode,
        status: 'ACTIVE',
        free_turns_limit: limit,
      });
      setAccounts((prev) =>
        prev.map((item) => (item.account_id === accountId ? { ...item, ...updated } : item)),
      );
      setAdminNote(`${updated.email} -> ${a.planLabels[planCode] || planCode}`);
    } catch (err) {
      setStudyError(err instanceof Error ? err.message : a.sessionLoadError);
    } finally {
      setGrantLoadingId(null);
    }
  };

  const outcomeLabel = (status: string) => {
    if (status === 'STUDY_EVIDENCE_DELIVERED') return s.outcomeDelivered;
    if (status === 'STUDY_EVIDENCE_REPLAY') return s.outcomeReplay;
    if (status === 'NO_SURGICAL_EVIDENCE') return s.outcomeEmpty;
    if (status === 'SAFETY_REDIRECTED_NO_CREDIT') return s.outcomeSafety;
    return status;
  };

  return (
    <div className="w-full space-y-5">
      {/* Studio Banner */}
      <div className="rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-800 p-5 sm:p-6 shadow-sm space-y-3">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-indigo-50 dark:bg-indigo-950/70 text-indigo-800 dark:text-indigo-200 border border-indigo-200 dark:border-indigo-800">
            <BookOpen className="w-3.5 h-3.5" />
            {s.badge}
          </span>
          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-medium bg-emerald-50 dark:bg-emerald-950/60 text-emerald-800 dark:text-emerald-200 border border-emerald-200 dark:border-emerald-800">
            <ShieldCheck className="w-3.5 h-3.5" />
            {s.healthAlwaysFreeBadge}
          </span>
        </div>

        <div className="space-y-1.5">
          <h2
            className={`text-xl sm:text-2xl font-bold text-stone-900 dark:text-slate-100 ${
              uiLang === 'bn' ? 'leading-snug' : 'tracking-tight'
            }`}
          >
            {s.title}
          </h2>
          <p className="text-sm text-stone-600 dark:text-slate-300 leading-relaxed max-w-3xl">
            {s.subtitle}
          </p>
        </div>
      </div>

      {/* Transient session check error */}
      {sessionError && (
        <div
          role="alert"
          className="rounded-2xl bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 p-4 flex items-center justify-between gap-3 text-xs text-amber-900 dark:text-amber-200"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4 flex-shrink-0" />
            <span>{sessionError}</span>
          </div>
          <button
            type="button"
            onClick={onRetrySession}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white dark:bg-slate-900 border border-amber-300 dark:border-amber-700 font-semibold cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            <span>{s.retryBtn}</span>
          </button>
        </div>
      )}

      {/* Main Studio Body */}
      {authLoading ? (
        <div className="rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-800 py-12 flex items-center justify-center gap-2 text-sm text-stone-600 dark:text-slate-300">
          <Loader2 className="w-4 h-4 animate-spin text-indigo-600" />
          <span>{s.checkingSession}</span>
        </div>
      ) : !profile ? (
        /* Signed-Out Clinical Study Onboarding Grid */
        <div className="grid lg:grid-cols-12 gap-5 items-start">
          <div className="lg:col-span-5 rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-800 p-5 space-y-3.5 shadow-sm">
            <h3 className="text-sm font-bold text-stone-900 dark:text-slate-100">
              {s.tierBenefitsTitle}
            </h3>
            <ul className="space-y-3 text-xs sm:text-sm text-stone-700 dark:text-slate-300 leading-relaxed">
              <li className="flex items-start gap-2.5">
                <CheckCircle2 className="w-4 h-4 text-emerald-600 dark:text-emerald-400 mt-0.5 flex-shrink-0" />
                <span>{s.benefit1}</span>
              </li>
              <li className="flex items-start gap-2.5">
                <CheckCircle2 className="w-4 h-4 text-indigo-600 dark:text-indigo-400 mt-0.5 flex-shrink-0" />
                <span>{s.benefit2}</span>
              </li>
              <li className="flex items-start gap-2.5">
                <CheckCircle2 className="w-4 h-4 text-teal-600 dark:text-teal-400 mt-0.5 flex-shrink-0" />
                <span>{s.benefit3}</span>
              </li>
            </ul>
          </div>

          <form
            onSubmit={handleAuthSubmit}
            className="lg:col-span-7 rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-800 p-5 sm:p-6 space-y-4 shadow-sm"
          >
            <div className="inline-flex p-1 rounded-xl bg-stone-100 dark:bg-slate-800 border border-stone-200 dark:border-slate-700 text-xs">
              <button
                type="button"
                onClick={() => {
                  setAuthMode('login');
                  setAuthError(null);
                }}
                className={`px-3.5 py-1.5 rounded-lg font-semibold transition-colors cursor-pointer ${
                  authMode === 'login'
                    ? 'bg-white dark:bg-slate-900 text-indigo-700 dark:text-indigo-300 shadow-sm'
                    : 'text-stone-600 dark:text-slate-300'
                }`}
              >
                {s.signInTab}
              </button>
              <button
                type="button"
                onClick={() => {
                  setAuthMode('register');
                  setAuthError(null);
                }}
                className={`px-3.5 py-1.5 rounded-lg font-semibold transition-colors cursor-pointer ${
                  authMode === 'register'
                    ? 'bg-white dark:bg-slate-900 text-indigo-700 dark:text-indigo-300 shadow-sm'
                    : 'text-stone-600 dark:text-slate-300'
                }`}
              >
                {s.registerTab}
              </button>
            </div>

            {authError && (
              <div
                role="alert"
                className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/50 border border-rose-200 dark:border-rose-800 text-xs text-rose-800 dark:text-rose-200 flex items-center gap-2"
              >
                <AlertCircle className="w-4 h-4 flex-shrink-0" />
                <span>{authError}</span>
              </div>
            )}

            <div className="space-y-3">
              <div className="space-y-1">
                <label
                  htmlFor="study-auth-email"
                  className="block text-xs font-medium text-stone-700 dark:text-slate-300"
                >
                  {s.emailLabel}
                </label>
                <input
                  id="study-auth-email"
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder={s.emailPlaceholder}
                  className="w-full px-3.5 py-2.5 rounded-xl border border-stone-300 dark:border-slate-600 bg-white dark:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-indigo-500"
                />
              </div>

              <div className="space-y-1">
                <label
                  htmlFor="study-auth-password"
                  className="block text-xs font-medium text-stone-700 dark:text-slate-300"
                >
                  {s.passwordLabel}
                </label>
                <div className="relative">
                  <input
                    id="study-auth-password"
                    type={showPass ? 'text' : 'password'}
                    required
                    minLength={8}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder={s.passwordPlaceholder}
                    className="w-full px-3.5 py-2.5 pr-10 rounded-xl border border-stone-300 dark:border-slate-600 bg-white dark:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-indigo-500"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPass((p) => !p)}
                    aria-label={showPass ? a.hidePassword : a.showPassword}
                    className="absolute inset-y-0 right-2.5 flex items-center text-stone-500 hover:text-stone-800 dark:text-slate-400 dark:hover:text-white"
                  >
                    {showPass ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  </button>
                </div>
              </div>
            </div>

            <button
              type="submit"
              disabled={authSubmitting}
              className="w-full py-2.5 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 disabled:opacity-60 text-white text-sm font-semibold inline-flex items-center justify-center gap-2 transition-colors cursor-pointer"
            >
              {authSubmitting && <Loader2 className="w-4 h-4 animate-spin" />}
              <span>{authMode === 'register' ? s.registerBtn : s.signInBtn}</span>
            </button>
          </form>
            {googleEnabled && (
              <a
                href={googleSignInUrl('/study')}
                onClick={() => rememberGoogleLocale(uiLang)}
                referrerPolicy="no-referrer"
                className="mt-3 block w-full rounded-xl border border-stone-300 px-3 py-2 text-center text-sm font-semibold hover:bg-stone-100 dark:border-slate-600 dark:hover:bg-slate-800"
              >
                {a.googleAction}
              </a>
            )}
        </div>
      ) : (
        /* Signed-In Workspace */
        <div className="space-y-5">
          {/* Compact Role & Quota Status Bar */}
          <div className="rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-800 px-4 py-3 flex items-center justify-between gap-3 flex-wrap shadow-sm">
            <div className="flex items-center gap-2.5 flex-wrap text-xs sm:text-sm">
              <UserCheck className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
              <span className="font-semibold text-stone-900 dark:text-slate-100">{profile.email}</span>
              <span className="px-2.5 py-0.5 rounded-full bg-indigo-100 dark:bg-indigo-950 text-indigo-800 dark:text-indigo-200 text-xs font-semibold">
                {a.roleLabels[profile.role]}
              </span>
              {profile.role === 'learner' && (
                <span className="px-2.5 py-0.5 rounded-full bg-teal-50 dark:bg-teal-950/60 text-teal-800 dark:text-teal-200 border border-teal-200 dark:border-teal-800 text-xs font-semibold">
                  {profile.has_active_subscription
                    ? s.subscribedBadge((profile.plan_code && a.planLabels[profile.plan_code]) || profile.plan_code || 'SUBSCRIBER')
                    : s.freeRemainingBadge(profile.remaining_free_turns, profile.free_turns_limit)}
                </span>
              )}
            </div>

            <button
              type="button"
              onClick={onOpenAccountModal}
              className="text-xs font-semibold text-indigo-700 dark:text-indigo-300 hover:underline cursor-pointer"
            >
              {a.accountDetails}
            </button>
          </div>

          {studyError && (
            <div
              role="alert"
              className="p-3.5 rounded-xl bg-rose-50 dark:bg-rose-950/50 border border-rose-200 dark:border-rose-800 text-xs sm:text-sm text-rose-800 dark:text-rose-200"
            >
              {studyError}
            </div>
          )}

          {/* ADMIN ROLE VIEW */}
          {profile.role === 'admin' && (
            <div className="rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-800 p-5 space-y-4 shadow-sm">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <h3 className="text-sm sm:text-base font-bold text-stone-900 dark:text-slate-100 flex items-center gap-2">
                  <Shield className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
                  <span>{s.adminConsoleTitle}</span>
                </h3>
                {adminNote && (
                  <span className="text-xs text-emerald-700 dark:text-emerald-300 font-semibold">
                    {adminNote}
                  </span>
                )}
              </div>
              <p className="text-xs sm:text-sm text-stone-600 dark:text-slate-300">
                {s.adminPrivacyNote}
              </p>

              <div className="overflow-x-auto border border-stone-200 dark:border-slate-800 rounded-xl">
                <table className="w-full text-left text-xs sm:text-sm">
                  <thead className="bg-stone-50 dark:bg-slate-950 text-stone-600 dark:text-slate-300">
                    <tr>
                      <th className="p-3 font-semibold">{s.colAccount}</th>
                      <th className="p-3 font-semibold">{s.colPlan}</th>
                      <th className="p-3 font-semibold">{s.colUsage}</th>
                      <th className="p-3 font-semibold">{s.colActions}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-stone-100 dark:divide-slate-800">
                    {accounts.length === 0 ? (
                      <tr>
                        <td colSpan={4} className="p-4 text-center text-stone-500 dark:text-slate-400">
                          {s.emptyAccounts}
                        </td>
                      </tr>
                    ) : (
                      accounts.map((acc) => (
                        <tr key={acc.account_id}>
                          <td className="p-3 font-medium text-stone-900 dark:text-slate-100">
                            {acc.email}{' '}
                            <span className="text-[11px] text-stone-500 dark:text-slate-400">
                              ({a.roleLabels[acc.role]})
                            </span>
                          </td>
                          <td className="p-3 text-stone-700 dark:text-slate-300">
                            {(acc.plan_code && a.planLabels[acc.plan_code]) || acc.plan_code || s.roleAccountTag}
                          </td>
                          <td className="p-3 font-mono text-stone-700 dark:text-slate-300">
                            {fmtNum(acc.free_turns_used)} / {fmtNum(acc.free_turns_limit)}
                          </td>
                          <td className="p-3 flex items-center gap-2 flex-wrap">
                            {acc.role === 'learner' ? (
                              <>
                                <button
                                  type="button"
                                  disabled={grantLoadingId === acc.account_id}
                                  onClick={() => handleGrant(acc.account_id, 'VOUCHER', acc.free_turns_limit + 20)}
                                  className="px-2.5 py-1 rounded-lg text-xs font-semibold bg-indigo-50 dark:bg-indigo-950/70 text-indigo-800 dark:text-indigo-200 border border-indigo-200 dark:border-indigo-800 hover:bg-indigo-100 dark:hover:bg-indigo-900 transition-colors cursor-pointer"
                                >
                                  {s.addVoucherBtn}
                                </button>
                                <button
                                  type="button"
                                  disabled={grantLoadingId === acc.account_id}
                                  onClick={() => handleGrant(acc.account_id, 'SUBSCRIBER', acc.free_turns_limit)}
                                  className="px-2.5 py-1 rounded-lg text-xs font-semibold bg-emerald-50 dark:bg-emerald-950/70 text-emerald-800 dark:text-emerald-200 border border-emerald-200 dark:border-emerald-800 hover:bg-emerald-100 dark:hover:bg-emerald-900 transition-colors cursor-pointer"
                                >
                                  {s.activateSubBtn}
                                </button>
                              </>
                            ) : (
                              <span className="text-xs text-stone-500 dark:text-slate-400">
                                {s.roleAccountTag}
                              </span>
                            )}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>

              {(adminOffset > 0 || hasMoreAccounts) && (
                <div className="flex items-center justify-between pt-1 text-xs">
                  <button
                    type="button"
                    disabled={adminOffset === 0}
                    onClick={() => setAdminOffset((prev) => Math.max(0, prev - adminLimit))}
                    className="px-3 py-1.5 rounded-lg border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800 text-stone-700 dark:text-slate-200 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
                  >
                    ← {fmtNum(Math.max(1, adminOffset + 1))}–{fmtNum(adminOffset + accounts.length)}
                  </button>
                  <button
                    type="button"
                    disabled={!hasMoreAccounts}
                    onClick={() => setAdminOffset((prev) => prev + adminLimit)}
                    className="px-3 py-1.5 rounded-lg border border-stone-200 dark:border-slate-700 bg-stone-50 dark:bg-slate-800 text-stone-700 dark:text-slate-200 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
                  >
                    {fmtNum(adminOffset + accounts.length + 1)}+ →
                  </button>
                </div>
              )}
            </div>
          )}

          {/* DEVELOPER ROLE VIEW */}
          {profile.role === 'developer' && (
            <div className="rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-800 p-5 space-y-4 shadow-sm">
              <h3 className="text-sm sm:text-base font-bold text-stone-900 dark:text-slate-100 flex items-center gap-2">
                <Terminal className="w-4 h-4 text-teal-600 dark:text-teal-400" />
                <span>{s.devConsoleTitle}</span>
              </h3>
              <p className="text-xs sm:text-sm text-stone-600 dark:text-slate-300">
                {s.devPrivacyNote}
              </p>
              {devDiag && (
                <div className="grid sm:grid-cols-3 gap-3 text-xs sm:text-sm">
                  <div className="p-3.5 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800 space-y-1">
                    <div className="text-stone-600 dark:text-slate-400 text-xs">{s.schemaRevisionLabel}</div>
                    <div className="font-mono font-semibold text-stone-900 dark:text-slate-100 break-all">
                      {devDiag.schema_revision}
                    </div>
                  </div>
                  <div className="p-3.5 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800 space-y-1">
                    <div className="text-stone-600 dark:text-slate-400 text-xs">{s.activeNhsCorpusLabel}</div>
                    <div className="font-mono font-semibold text-stone-900 dark:text-slate-100">
                      {fmtNum(devDiag.retrieval.chunk_count)} {s.chunksUnit} ({fmtNum(devDiag.retrieval.source_count)} {s.sourcesUnit})
                    </div>
                  </div>
                  <div className="p-3.5 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800 space-y-1">
                    <div className="text-stone-600 dark:text-slate-400 text-xs">{s.accountsLedgerLabel}</div>
                    <div className="font-mono font-semibold text-stone-900 dark:text-slate-100">
                      {fmtNum(devDiag.table_counts.accounts ?? 0)} / {fmtNum(devDiag.table_counts.study_usage_ledger ?? 0)}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* STUDY LEARNER VIEW */}
          {profile.role === 'learner' && (
            <div className="space-y-5">
              {quotaBlocked && (
                <div className="p-4 rounded-2xl bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 space-y-1.5">
                  <div className="flex items-center gap-2 text-sm font-bold text-amber-900 dark:text-amber-200">
                    <CreditCard className="w-4 h-4" />
                    <span>{s.quotaReachedTitle}</span>
                  </div>
                  <p className="text-xs sm:text-sm text-amber-900/90 dark:text-amber-200/90 leading-relaxed">
                    {s.quotaReachedBody}
                  </p>
                </div>
              )}

              <div className="rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-800 p-5 space-y-4 shadow-sm">
                <div className="space-y-1.5">
                  <div className="text-xs font-semibold text-stone-600 dark:text-slate-300 flex items-center gap-1.5">
                    <Sparkles className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400" />
                    <span>{s.studyTopicsLabel}</span>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {STUDY_QUICK_TOPICS.map((topic) => (
                      <button
                        key={topic.id}
                        type="button"
                        onClick={() => setPrompt(topic.prompt)}
                        className="px-3 py-1 rounded-full text-xs font-medium bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-700 text-stone-700 dark:text-slate-200 hover:border-indigo-500 hover:text-indigo-700 dark:hover:text-indigo-300 transition-colors cursor-pointer"
                      >
                        {uiLang === 'bn' ? topic.labelBn : topic.labelEn}
                      </button>
                    ))}
                  </div>
                </div>

                <form onSubmit={handleStudyAsk} className="space-y-3">
                  <div className="space-y-1">
                    <label
                      htmlFor="study-prompt-input"
                      className="block text-xs font-medium text-stone-700 dark:text-slate-300"
                    >
                      {s.studyPromptLabel}
                    </label>
                    <textarea
                      id="study-prompt-input"
                      rows={3}
                      value={prompt}
                      onChange={(e) => setPrompt(e.target.value)}
                      placeholder={s.studyPromptPlaceholder}
                      disabled={asking}
                      className="w-full px-3.5 py-2.5 rounded-xl border border-stone-300 dark:border-slate-600 bg-white dark:bg-slate-950 text-sm sm:text-base leading-relaxed text-stone-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-indigo-500"
                    />
                  </div>

                  <div className="space-y-1">
                    <label
                      htmlFor="study-candidate-input"
                      className="block text-xs font-medium text-stone-700 dark:text-slate-300"
                    >
                      {s.candidateAnswerLabel}
                    </label>
                    <input
                      id="study-candidate-input"
                      type="text"
                      value={candidateAnswer}
                      onChange={(e) => setCandidateAnswer(e.target.value)}
                      placeholder={s.candidateAnswerPlaceholder}
                      disabled={asking}
                      className="w-full px-3.5 py-2 rounded-xl border border-stone-300 dark:border-slate-600 bg-white dark:bg-slate-950 text-xs sm:text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-indigo-500"
                    />
                  </div>

                  <button
                    type="submit"
                    disabled={!prompt.trim() || asking}
                    className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-xs sm:text-sm font-semibold transition-colors cursor-pointer"
                  >
                    {asking && <Loader2 className="w-4 h-4 animate-spin" />}
                    <span>{s.askStudyBtn}</span>
                  </button>
                </form>
              </div>

              {turnResult && (
                <div className="rounded-2xl bg-white dark:bg-slate-900 border border-stone-200 dark:border-slate-800 p-5 space-y-4 shadow-sm">
                  <div className="flex items-center gap-2 flex-wrap text-xs">
                    <span className="px-2.5 py-0.5 rounded-full bg-indigo-50 dark:bg-indigo-950/70 text-indigo-800 dark:text-indigo-200 border border-indigo-200 dark:border-indigo-800 font-semibold">
                      {outcomeLabel(turnResult.outcome_status)}
                    </span>
                    {turnResult.safety_redirected && (
                      <span className="px-2.5 py-0.5 rounded-full bg-amber-50 dark:bg-amber-950/60 text-amber-800 dark:text-amber-200 border border-amber-200 dark:border-amber-800 font-semibold">
                        {s.noCreditUsedNotice}
                      </span>
                    )}
                    {typeof turnResult.rubric_score === 'number' && (
                      <span className="px-2.5 py-0.5 rounded-full bg-emerald-50 dark:bg-emerald-950/60 text-emerald-800 dark:text-emerald-200 border border-emerald-200 dark:border-emerald-800 font-mono font-semibold">
                        {s.rubricLabel}: {fmtNum(Math.round(turnResult.rubric_score * 100))}%
                      </span>
                    )}
                  </div>

                  {uiLang === 'bn' && s.englishSourceNote && turnResult.sources.length > 0 && (
                    <div className="px-3.5 py-2 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800 text-xs text-stone-700 dark:text-slate-300">
                      {s.englishSourceNote}
                    </div>
                  )}

                  <div className="text-sm sm:text-base text-stone-800 dark:text-slate-100 whitespace-pre-line leading-relaxed bg-stone-50 dark:bg-slate-950/70 p-4 rounded-xl border border-stone-200 dark:border-slate-800">
                    {turnResult.answer}
                  </div>

                  {turnResult.rubric_scores && (
                    <div className="flex flex-wrap gap-3 text-xs text-stone-700 dark:text-slate-300">
                      <span>
                        {s.anatomicalAccuracyLabel}:{' '}
                        <strong className="font-mono">
                          {fmtNum(Math.round((turnResult.rubric_scores.anatomical_accuracy ?? 0) * 100))}%
                        </strong>
                      </span>
                      <span>
                        {s.evidenceAdherenceLabel}:{' '}
                        <strong className="font-mono">
                          {fmtNum(Math.round((turnResult.rubric_scores.evidence_adherence ?? 0) * 100))}%
                        </strong>
                      </span>
                    </div>
                  )}

                  {turnResult.sources.length > 0 && (
                    <div className="grid md:grid-cols-2 gap-3">
                      {turnResult.sources.map((src) => (
                        <div
                          key={src.chunk_id}
                          className="p-3.5 rounded-xl border border-stone-200 dark:border-slate-800 bg-stone-50/70 dark:bg-slate-950 space-y-1.5 text-xs sm:text-sm"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span
                              className={`px-2 py-0.5 rounded text-[11px] font-semibold ${
                                src.source_bucket === 'ward_notes'
                                  ? 'bg-indigo-100 dark:bg-indigo-950 text-indigo-800 dark:text-indigo-200'
                                  : 'bg-teal-100 dark:bg-teal-950 text-teal-800 dark:text-teal-200'
                              }`}
                            >
                              {src.source_bucket === 'ward_notes' ? s.wardNotesTag : s.textbookTag}
                            </span>
                            <span className="text-xs font-mono text-stone-600 dark:text-slate-400">
                              {src.rerank_score.toFixed(2)}
                            </span>
                          </div>
                          <div className="font-semibold text-stone-900 dark:text-slate-100">
                            [{fmtNum(src.rank)}] {src.source_title}
                          </div>
                          <p className="text-xs text-stone-700 dark:text-slate-300 leading-relaxed line-clamp-4">
                            {src.text}
                          </p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export default StudyWorkspace;
