import React, { useEffect, useState } from 'react';
import {
  Activity,
  AlertCircle,
  BookOpen,
  CheckCircle2,
  CreditCard,
  Loader2,
  LogOut,
  Shield,
  ShieldCheck,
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
  fetchStudyMe,
  getStudyToken,
  grantAdminEntitlement,
  loginStudyAccount,
  logoutStudyAccount,
  registerStudyAccount,
} from '../services/studyApi';
import { STUDY_STRINGS, UiLang } from '../i18n';

interface StudyWorkspaceProps {
  uiLang: UiLang;
  onSwitchToHealth: () => void;
}

export const StudyWorkspace: React.FC<StudyWorkspaceProps> = ({ uiLang, onSwitchToHealth }) => {
  const s = STUDY_STRINGS[uiLang];

  const [profile, setProfile] = useState<StudyQuotaStatus | null>(null);
  const [authMode, setAuthMode] = useState<'login' | 'register'>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [authLoading, setAuthLoading] = useState(Boolean(getStudyToken()));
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
  const [adminNote, setAdminNote] = useState<string | null>(null);
  const [grantLoadingId, setGrantLoadingId] = useState<string | null>(null);

  // Developer diagnostics state
  const [devDiag, setDevDiag] = useState<DevDiagnostics | null>(null);

  useEffect(() => {
    if (!getStudyToken()) {
      setAuthLoading(false);
      return;
    }
    let mounted = true;
    fetchStudyMe()
      .then((me) => {
        if (mounted) setProfile(me);
      })
      .catch(() => {
        if (mounted) setProfile(null);
      })
      .finally(() => {
        if (mounted) setAuthLoading(false);
      });
    return () => {
      mounted = false;
    };
  }, []);

  useEffect(() => {
    if (!profile) return;
    if (profile.role === 'admin') {
      fetchAdminAccounts()
        .then((res) => setAccounts(res.accounts))
        .catch((err) => setStudyError(err instanceof Error ? err.message : 'Failed to load accounts'));
    } else if (profile.role === 'developer') {
      fetchDevDiagnostics()
        .then((d) => setDevDiag(d))
        .catch((err) => setStudyError(err instanceof Error ? err.message : 'Failed to load diagnostics'));
    }
  }, [profile]);

  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    setAuthLoading(true);
    try {
      const res =
        authMode === 'register'
          ? await registerStudyAccount(email.trim(), password)
          : await loginStudyAccount(email.trim(), password);
      setProfile(res.profile);
      setQuotaBlocked(
        res.profile.role === 'learner' &&
          !res.profile.has_active_subscription &&
          res.profile.remaining_free_turns <= 0,
      );
      setPassword('');
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : 'Authentication failed.');
    } finally {
      setAuthLoading(false);
    }
  };

  const handleLogout = async () => {
    await logoutStudyAccount();
    setProfile(null);
    setTurnResult(null);
    setAccounts([]);
    setDevDiag(null);
    setQuotaBlocked(false);
    setStudyError(null);
  };

  const handleStudyAsk = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prompt.trim() || asking) return;
    setAsking(true);
    setStudyError(null);
    setQuotaBlocked(false);
    try {
      const res = await askStudyQuestion(prompt.trim(), candidateAnswer);
      setTurnResult(res);
      setProfile(res.quota);
    } catch (err) {
      if (err instanceof QuotaExceededError) {
        setQuotaBlocked(true);
        if (err.quota) setProfile(err.quota);
      } else {
        setStudyError(err instanceof Error ? err.message : 'Study query failed.');
      }
    } finally {
      setAsking(false);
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
        prev.map((a) => (a.account_id === accountId ? { ...a, ...updated } : a)),
      );
      setAdminNote(`${updated.email} -> ${planCode}`);
    } catch (err) {
      setStudyError(err instanceof Error ? err.message : 'Entitlement update failed.');
    } finally {
      setGrantLoadingId(null);
    }
  };

  return (
    <div className="my-auto max-w-3xl mx-auto rounded-2xl bg-white dark:bg-slate-900 border border-indigo-200 dark:border-indigo-900 p-5 sm:p-6 shadow-sm space-y-5">
      {/* Header Tier Summary */}
      <div className="flex items-start justify-between gap-3 flex-wrap border-b border-stone-100 dark:border-slate-800 pb-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-semibold bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800">
              <BookOpen className="w-3.5 h-3.5" />
              {s.badge}
            </span>
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800">
              <ShieldCheck className="w-3 h-3" />
              {s.healthAlwaysFreeBadge}
            </span>
          </div>
          <h2 className="text-lg sm:text-xl font-bold text-stone-900 dark:text-slate-100">{s.title}</h2>
          <p className="text-xs sm:text-sm text-stone-600 dark:text-slate-300">{s.subtitle}</p>
        </div>

        <button
          type="button"
          onClick={onSwitchToHealth}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-teal-700 hover:bg-teal-800 text-white text-xs font-semibold transition-colors"
        >
          <Activity className="w-3.5 h-3.5" />
          <span>{s.backToHealth}</span>
        </button>
      </div>

      {/* Loading */}
      {authLoading ? (
        <div className="py-8 flex items-center justify-center gap-2 text-xs text-stone-500 dark:text-slate-400">
          <Loader2 className="w-4 h-4 animate-spin text-indigo-600" />
          <span>{s.checkingSession}</span>
        </div>
      ) : !profile ? (
        /* Signed-Out Auth Card */
        <div className="grid md:grid-cols-5 gap-5 items-start">
          <div className="md:col-span-2 space-y-3 bg-stone-50 dark:bg-slate-950/70 p-4 rounded-xl border border-stone-200 dark:border-slate-800 text-xs">
            <h3 className="font-semibold text-stone-900 dark:text-slate-100">{s.tierBenefitsTitle}</h3>
            <ul className="space-y-2 text-stone-600 dark:text-slate-300 leading-relaxed">
              <li className="flex items-start gap-1.5">
                <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 mt-0.5 flex-shrink-0" />
                <span>{s.benefit1}</span>
              </li>
              <li className="flex items-start gap-1.5">
                <CheckCircle2 className="w-3.5 h-3.5 text-indigo-600 mt-0.5 flex-shrink-0" />
                <span>{s.benefit2}</span>
              </li>
              <li className="flex items-start gap-1.5">
                <CheckCircle2 className="w-3.5 h-3.5 text-teal-600 mt-0.5 flex-shrink-0" />
                <span>{s.benefit3}</span>
              </li>
            </ul>
          </div>

          <form onSubmit={handleAuthSubmit} className="md:col-span-3 space-y-3">
            <div className="inline-flex p-0.5 rounded-lg bg-stone-100 dark:bg-slate-800 border border-stone-200 dark:border-slate-700 text-xs">
              <button
                type="button"
                onClick={() => {
                  setAuthMode('login');
                  setAuthError(null);
                }}
                className={`px-3 py-1 rounded-md font-semibold transition-colors ${
                  authMode === 'login'
                    ? 'bg-white dark:bg-slate-900 text-indigo-700 dark:text-indigo-300 shadow-sm'
                    : 'text-stone-500 dark:text-slate-400'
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
                className={`px-3 py-1 rounded-md font-semibold transition-colors ${
                  authMode === 'register'
                    ? 'bg-white dark:bg-slate-900 text-indigo-700 dark:text-indigo-300 shadow-sm'
                    : 'text-stone-500 dark:text-slate-400'
                }`}
              >
                {s.registerTab}
              </button>
            </div>

            {authError && (
              <div role="alert" className="p-2.5 rounded-lg bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-900 text-xs text-rose-800 dark:text-rose-200 flex items-center gap-1.5">
                <AlertCircle className="w-3.5 h-3.5 flex-shrink-0" />
                <span>{authError}</span>
              </div>
            )}

            <div className="space-y-2">
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder={s.emailPlaceholder}
                className="w-full px-3 py-2 rounded-xl border border-stone-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
              />
              <input
                type="password"
                required
                minLength={8}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={s.passwordPlaceholder}
                className="w-full px-3 py-2 rounded-xl border border-stone-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
              />
            </div>

            <button
              type="submit"
              disabled={authLoading}
              className="w-full py-2.5 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs sm:text-sm font-semibold transition-colors"
            >
              {authMode === 'register' ? s.registerBtn : s.signInBtn}
            </button>
          </form>
        </div>
      ) : (
        /* Signed-In Role Dashboard */
        <div className="space-y-4">
          <div className="flex items-center justify-between gap-2 flex-wrap bg-stone-50 dark:bg-slate-950/70 px-3.5 py-2.5 rounded-xl border border-stone-200 dark:border-slate-800 text-xs">
            <div className="flex items-center gap-2 flex-wrap">
              <UserCheck className="w-4 h-4 text-indigo-600" />
              <span className="font-semibold text-stone-900 dark:text-slate-100">{profile.email}</span>
              <span className="px-2 py-0.5 rounded-full bg-indigo-100 dark:bg-indigo-950 text-indigo-800 dark:text-indigo-200 font-mono text-[10.5px] uppercase">
                {profile.role}
              </span>
              {profile.role === 'learner' && (
                <span className="px-2 py-0.5 rounded-full bg-teal-50 dark:bg-teal-950/60 text-teal-800 dark:text-teal-200 border border-teal-200 dark:border-teal-800 font-semibold">
                  {profile.has_active_subscription
                    ? s.subscribedBadge(profile.plan_code)
                    : s.freeRemainingBadge(profile.remaining_free_turns, profile.free_turns_limit)}
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={handleLogout}
              className="inline-flex items-center gap-1 text-stone-500 hover:text-rose-600 dark:text-slate-400 font-medium"
            >
              <LogOut className="w-3.5 h-3.5" />
              <span>{s.signOut}</span>
            </button>
          </div>

          {studyError && (
            <div role="alert" className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-900 text-xs text-rose-800 dark:text-rose-200">
              {studyError}
            </div>
          )}

          {/* ADMIN ROLE VIEW */}
          {profile.role === 'admin' && (
            <div className="space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-bold text-stone-900 dark:text-slate-100 flex items-center gap-1.5">
                  <Shield className="w-4 h-4 text-indigo-600" />
                  <span>{s.adminConsoleTitle}</span>
                </h3>
                {adminNote && (
                  <span className="text-xs text-emerald-700 dark:text-emerald-300 font-medium">{adminNote}</span>
                )}
              </div>
              <p className="text-xs text-stone-500 dark:text-slate-400">{s.adminPrivacyNote}</p>
              <div className="overflow-x-auto border border-stone-200 dark:border-slate-800 rounded-xl">
                <table className="w-full text-left text-xs">
                  <thead className="bg-stone-50 dark:bg-slate-950 text-stone-500 dark:text-slate-400">
                    <tr>
                      <th className="p-2.5">Account</th>
                      <th className="p-2.5">Plan</th>
                      <th className="p-2.5">Usage</th>
                      <th className="p-2.5">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-stone-100 dark:divide-slate-800">
                    {accounts.map((acc) => (
                      <tr key={acc.account_id}>
                        <td className="p-2.5 font-medium text-stone-800 dark:text-slate-200">
                          {acc.email} <span className="text-[10px] text-stone-400">({acc.role})</span>
                        </td>
                        <td className="p-2.5 font-mono">{acc.plan_code}</td>
                        <td className="p-2.5">{acc.free_turns_used}/{acc.free_turns_limit}</td>
                        <td className="p-2.5 flex items-center gap-1.5 flex-wrap">
                          {acc.role === 'learner' ? (
                            <>
                              <button
                                type="button"
                                disabled={grantLoadingId === acc.account_id}
                                onClick={() => handleGrant(acc.account_id, 'VOUCHER', acc.free_turns_limit + 20)}
                                className="px-2 py-1 rounded bg-indigo-50 dark:bg-indigo-950 text-indigo-700 dark:text-indigo-200 border border-indigo-200 dark:border-indigo-800 hover:bg-indigo-100"
                              >
                                +Voucher (+20)
                              </button>
                              <button
                                type="button"
                                disabled={grantLoadingId === acc.account_id}
                                onClick={() => handleGrant(acc.account_id, 'SUBSCRIBER', acc.free_turns_limit)}
                                className="px-2 py-1 rounded bg-emerald-50 dark:bg-emerald-950 text-emerald-700 dark:text-emerald-200 border border-emerald-200 dark:border-emerald-800 hover:bg-emerald-100"
                              >
                                Activate Sub
                              </button>
                            </>
                          ) : (
                            <span className="text-[11px] text-stone-400">Role account</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* DEVELOPER ROLE VIEW */}
          {profile.role === 'developer' && (
            <div className="space-y-3">
              <h3 className="text-sm font-bold text-stone-900 dark:text-slate-100 flex items-center gap-1.5">
                <Terminal className="w-4 h-4 text-teal-600" />
                <span>{s.devConsoleTitle}</span>
              </h3>
              <p className="text-xs text-stone-500 dark:text-slate-400">{s.devPrivacyNote}</p>
              {devDiag && (
                <div className="grid sm:grid-cols-3 gap-2.5 text-xs">
                  <div className="p-3 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800">
                    <div className="text-stone-400">Schema Revision</div>
                    <div className="font-mono font-semibold text-stone-900 dark:text-slate-100">{devDiag.schema_revision}</div>
                  </div>
                  <div className="p-3 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800">
                    <div className="text-stone-400">Active NHS Corpus</div>
                    <div className="font-mono font-semibold text-stone-900 dark:text-slate-100">
                      {devDiag.retrieval.chunk_count} chunks ({devDiag.retrieval.source_count} sources)
                    </div>
                  </div>
                  <div className="p-3 rounded-xl bg-stone-50 dark:bg-slate-950 border border-stone-200 dark:border-slate-800">
                    <div className="text-stone-400">Accounts / Ledger</div>
                    <div className="font-mono font-semibold text-stone-900 dark:text-slate-100">
                      {devDiag.table_counts.accounts ?? 0} / {devDiag.table_counts.study_usage_ledger ?? 0}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* STUDY LEARNER VIEW */}
          {profile.role === 'learner' && (
            <div className="space-y-4">
              {quotaBlocked && (
                <div className="p-4 rounded-xl bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 space-y-1.5">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-amber-900 dark:text-amber-200">
                    <CreditCard className="w-4 h-4" />
                    <span>{s.quotaReachedTitle}</span>
                  </div>
                  <p className="text-xs text-amber-900/90 dark:text-amber-200/90 leading-relaxed">{s.quotaReachedBody}</p>
                </div>
              )}

              <form onSubmit={handleStudyAsk} className="space-y-2.5">
                <textarea
                  rows={2}
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  placeholder={s.studyPromptPlaceholder}
                  disabled={asking}
                  className="w-full px-3 py-2 rounded-xl border border-stone-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-sm text-stone-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
                />
                <input
                  type="text"
                  value={candidateAnswer}
                  onChange={(e) => setCandidateAnswer(e.target.value)}
                  placeholder={s.candidateAnswerPlaceholder}
                  disabled={asking}
                  className="w-full px-3 py-2 rounded-xl border border-stone-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-xs text-stone-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
                />
                <button
                  type="submit"
                  disabled={!prompt.trim() || asking}
                  className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-xs font-semibold transition-colors"
                >
                  {asking && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                  <span>{s.askStudyBtn}</span>
                </button>
              </form>

              {turnResult && (
                <div className="space-y-3 pt-2 border-t border-stone-100 dark:border-slate-800">
                  <div className="flex items-center gap-2 flex-wrap text-[11px]">
                    <span className="px-2 py-0.5 rounded-full bg-indigo-50 dark:bg-indigo-950 text-indigo-700 dark:text-indigo-200 font-semibold">
                      {turnResult.outcome_status}
                    </span>
                    {turnResult.safety_redirected && (
                      <span className="px-2 py-0.5 rounded-full bg-amber-50 dark:bg-amber-950 text-amber-800 dark:text-amber-200 font-semibold">
                        {s.noCreditUsedNotice}
                      </span>
                    )}
                    {typeof turnResult.rubric_score === 'number' && (
                      <span className="px-2 py-0.5 rounded-full bg-emerald-50 dark:bg-emerald-950 text-emerald-700 dark:text-emerald-200 font-mono font-semibold">
                        Rubric: {Math.round(turnResult.rubric_score * 100)}%
                      </span>
                    )}
                  </div>

                  <div className="text-sm text-stone-800 dark:text-slate-200 whitespace-pre-line leading-relaxed bg-stone-50 dark:bg-slate-950/60 p-3.5 rounded-xl border border-stone-200 dark:border-slate-800">
                    {turnResult.answer}
                  </div>

                  {turnResult.sources.length > 0 && (
                    <div className="grid sm:grid-cols-2 gap-2.5">
                      {turnResult.sources.map((src) => (
                        <div
                          key={src.chunk_id}
                          className="p-3 rounded-xl border border-stone-200 dark:border-slate-800 bg-white dark:bg-slate-950 space-y-1 text-xs"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span
                              className={`px-2 py-0.5 rounded text-[10px] font-semibold ${
                                src.source_bucket === 'ward_notes'
                                  ? 'bg-indigo-100 dark:bg-indigo-950 text-indigo-800 dark:text-indigo-200'
                                  : 'bg-teal-100 dark:bg-teal-950 text-teal-800 dark:text-teal-200'
                              }`}
                            >
                              {src.source_bucket === 'ward_notes' ? s.wardNotesTag : s.textbookTag}
                            </span>
                            <span className="text-[10px] font-mono text-stone-400">
                              {src.rerank_score.toFixed(2)}
                            </span>
                          </div>
                          <div className="font-semibold text-stone-800 dark:text-slate-200 truncate">
                            [{src.rank}] {src.source_title}
                          </div>
                          <p className="text-stone-600 dark:text-slate-400 line-clamp-3">{src.text}</p>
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
