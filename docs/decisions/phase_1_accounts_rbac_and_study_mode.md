# Governing Decision Amendment: Phase 1 Accounts, Role RBAC, Retention, and $0 Extractive Study Mode

- **Status:** APPROVED (Joint Tri-Agent Plan — Antigravity, Codex, OpenCode)
- **Scope:** Phase 1 Implementation (`main`)
- **Affected Specs:** `docs/00-project-charter.md`, `docs/05-user-stories.md`, `docs/06-system-architecture.md`, `docs/08-api-specification.md`, `docs/09-data-model.md`, `docs/10-ui-specification.md`

## 1. Free Anonymous Health Info Boundary
- Public `POST /api/v1/chat` and `POST /api/v1/retrieve` remain **100% free and anonymous**, requiring no account, token, or billing plan.
- They operate strictly on the frozen verified 119-chunk NHS primary health-information corpus (`promoted_corpus_manifest.json`).

## 2. Accounts, Role Separation, and Secrets
- Application roles implemented in `accounts.role`:
  - `learner` (self-registration via `POST /api/v1/auth/register` with `>=8` char password; role field forbidden on registration to prevent privilege escalation).
  - `admin` (account provisioning & voucher/subscription entitlement management via `GET /api/v1/admin/accounts`, `POST /api/v1/admin/entitlements/grant`, audited in `admin_audit_logs`; **zero access** to clinical transcripts or learner Study prompts).
  - `developer` (redacted operational diagnostics via `GET /api/v1/dev/diagnostics`: schema revision, retrieval counts, table row counts only; **zero PII or clinical transcripts**).
- Production startup strictly requires **distinct** non-weak JWT secrets: `VIVA_AUTH_SECRET`, `ADMIN_JWT_SECRET`, and `DEV_JWT_SECRET`.
- Option **B1** Global Account Shell UI exposes unified Sign-In / Registration / Password Change (`POST /api/v1/auth/change-password`) / Sign-Out across Header & Sidebar while keeping emergency and general `Health Info` zero-friction for guests (`PR-02`, `SP-04`).
- Privileged staff provisioning/deactivation & password reset are handled safely offline via `scripts/manage_accounts.py` (with automatic `token_version` bump & `admin_audit_logs` entry); `/auth/login` (12/min) and `/auth/register` (6/min) use dedicated rate-limit buckets isolated from public `Health Info`.
- Logout revokes caller token `jti` immediately via `revoked_tokens`.

## 3. $0 Extractive Study Mode & 5-Turn Trial Policy
- Authenticated endpoints: `GET /api/v1/study`, `GET /api/v1/study/quota`, and `POST /api/v1/study/ask`.
- **Corpus separation:** Lazily retrieves exclusively from the surgical study corpus (`DR_MOMENUL_ISLAM_SURGICAL_CORPUS`, 7,962 chunks) and separates **Dr. Md. Momenul Islam Ward Notes & Thesis Excerpts** (`ward_notes`) from **Bailey & Love Textbook Reference** (`textbook` — `DOC-MMI-BL*`).
- **Quota rules (`study_entitlements` + `study_usage_ledger`):**
  1. New learner accounts receive **5 free substantive turns** (`FREE_TRIAL`).
  2. Exhausted free accounts receive `HTTP 402` until granted an active subscription or voucher by an Admin.
  3. **Safety-first zero-credit rule:** Pre-retrieval emergency red flags, crisis prompts, personal symptom triage, medication dosing, or diagnosis requests are safely redirected (`safety_redirected: true, credit_deducted: false`) **without** checking quota exhaustion or charging credits.
  4. **Failure & replay zero-credit rule:** `X-Idempotency-Key` replays and retrieval errors (`HTTP 503` or `NO_SURGICAL_EVIDENCE`) never charge extra credits.
- **Stage 3.2 preservation:** `/api/v1/sessions/*/turns` remains governed by `GENERATION_ENABLED` (`503` in production `$0` mode) with no relaxation of Stage 3.2 RC contracts.

## 4. Retention & Explicit Deletion (PR-05)
- `DELETE /api/v1/sessions/{session_id}` enables immediate candidate-owned cascade deletion of viva sessions, turns, and evaluations via `delete_session_atomic`, complementing background expired-session purge (`purge_expired_sessions_atomic`).
- Alembic baseline advanced to `0003_accounts_rbac_study` (`accounts`, `study_entitlements`, `study_usage_ledger`, `admin_audit_logs`, `revoked_tokens`, `candidates.account_id`).
