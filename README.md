# Dr. Md. Momenul Islam — Clinical Health Intelligence

**Two-tier, evidence-grounded bilingual Health Info & RBAC Surgical Study platform — built in memory of Dr. Md. Momenul Islam.**

> [!WARNING]
> **Research Prototype & Medical Disclaimer [NOT CLINICALLY VALIDATED]:**  
> This software is an educational and clinical-informatics research platform. It is **not** a licensed physician, diagnostic engine, or prescribing tool, and has **not** undergone clinical trials or regulatory medical approval. Red-flag triage routes are deterministic software heuristics; users experiencing severe symptoms should seek immediate emergency care.

---

## 1. Two-Tier Product Architecture

The platform strictly isolates **anonymous public health guidance** from **authenticated surgical study workflows** (different corpora, separate signing keys, isolated quotas):

| Tier | Route | Access | Corpus | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Health Info** | `/` | Always free, anonymous | **119 chunks** from 14 NHS acute conditions (EN + বাংলা `nhs_bn_translations.json` + Banglish) | Conversational, evidence-grounded guidance with adaptive clarification (Phase 7C), honest abstention, and emergency escalation. |
| **Study Mode & Viva** | `/study` | RBAC authenticated (`learner`, `admin`, `developer`) | **7,962 chunks** across **167 sources** (Dr. Md. Momenul Islam Ward Notes & Thesis + *Bailey & Love's Short Practice of Surgery* 28th Ed.) | Source-separated extractive synthesis, viva rubric self-assessment (`anatomical_accuracy`, `evidence_adherence`), and atomic quota ledger (`X-Idempotency-Key`). |

### Core Design Principles
- **Zero-hallucination evidence boundaries:** Extractive synthesis is separated by source (`ward_notes` vs `textbook`). Unconstrained external LLM generation is disabled by default (`GENERATION_ENABLED=false`).
- **Ask the smallest number of useful questions:** Phase 7C Adaptive Clarification Planner uses a 6-factor question-utility model with early stopping and duplicate suppression.
- **Cryptographic provenance:** Active surgical corpus assets are staged offline and validated against SHA-256 checksums (`backend/scripts/stage_rc_corpus_assets.py` & `backend/app/data/SURGICAL_CORPUS_CHECKSUMS.sha256`).
- **Fail-closed security & privacy:** Separate signing keys per role, bounded streaming request caps, strict CSP/security headers, and explicit synthetic-voice attribution attestation.

---

## 2. Backend Security & Auth Hardening

Implemented in `backend/app/main.py`, `backend/app/core/auth.py`, `backend/app/api/auth_routes.py`, `backend/app/api/google_oauth.py`, and `backend/app/api/role_routes.py`:

- **4 Pure-ASGI Security Middlewares (`backend/app/main.py`):**
  1. `RequestBodySizeLimitMiddleware` — 128 KiB streaming body cap with HTTP-smuggling rejection (duplicate `Content-Length`, conflicting `Transfer-Encoding`).
  2. `SlidingWindowRateLimitMiddleware` — bounded LRU per-endpoint sliding-window rate limits (fails closed with `503` on limiter errors).
  3. `SanitizedInternalErrorMiddleware` — prevents leaking stack traces or sensitive DB strings in error responses.
  4. `SecurityHeadersMiddleware` — attaches `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, strict `Content-Security-Policy`, and `Cache-Control: no-store` on sensitive endpoints and `>=400` responses.
- **Authentication & RBAC (`backend/app/core/auth.py`):**
  - Role-isolated HS256 signing secrets (`get_role_secret`, startup validation requiring strong UTF-8 byte lengths).
  - Password hashing via PBKDF2-SHA256 (210,000 iterations, 16-byte salt, constant-time comparison).
  - Token revocation (`jti` + `token_version` + `RevokedToken` table) and fail-closed CORS validation (`get_validated_cors_origins`).
- **Cookie-Free Google Sign-In (`backend/app/api/google_oauth.py`):**
  - OAuth 2.0 **PKCE S256** (`GET /auth/google/start`, `GET /auth/google/callback`) with `state` + `nonce` constant-time checks, delivering a single-use SHA-256-hashed handoff token in the URL `#fragment` redeemed via `POST /auth/google/session`.
- **Database Schema & Migrations (`backend/alembic/versions/`):**
  - `0001_initial_viva_schema.py`
  - `0002_bounded_retention_purge_indexes.py`
  - `0003_accounts_rbac_study.py`
  - `0004_google_oauth.py`

---

## 3. API Route Map

- **System:** `GET /health`, `GET /ready`, `GET /corpus`
- **Health Info & Retrieval:** `POST /query/understand`, `POST /retrieve`, `POST /chat`
- **Surgical Viva Sessions:** `POST /sessions`, `POST /sessions/{session_id}/turns`, `POST /sessions/{session_id}/resume`, `DELETE /sessions/{session_id}`
- **Auth & Google OAuth:** `POST /auth/register`, `POST /auth/login`, `POST /auth/change-password`, `POST /auth/logout`, `GET /auth/me`, `GET /auth/google/status`, `GET /auth/google/start`, `GET /auth/google/callback`, `POST /auth/google/session`
- **Study Mode (RBAC):** `GET /study`, `GET /study/quota`, `POST /study/ask` (supports `X-Idempotency-Key` replay safety)
- **Admin & Diagnostics (RBAC):** `GET /admin/accounts`, `POST /admin/entitlements/grant`, `GET /dev/diagnostics`

---

## 4. Neural Tribute Voice Sidecar

The frontend connects to an optional decoupled voice microservice via `frontend/src/services/voiceClient.ts` (`VITE_VOICE_API_BASE_URL` or `${VITE_API_BASE_URL}/voice-api`, local proxy `:8010`).

- Supports **OpenVoiceV2** and **IndicF5-Local** tiers (`VoiceHealth`, `VoiceStudioModal.tsx`, `AudioPlayButton.tsx`).
- **Mandatory ethical attestation:** Playback is strictly blocked unless the response carries `X-AI-Synthetic-Attribution: AI-Synthetic-Tribute-Dr-Momenul-Islam-Verified`.

---

## 5. Technology Stack

- **Frontend (`frontend/`):** React 18, TypeScript 5.2, Vite 5, Tailwind CSS 3, Lucide React, EN/বাংলা UI (`src/i18n.ts`), dark/light mode with CSP-safe external `public/theme.js` preload, strict headers and catch-all SPA rewrite in `frontend/vercel.json`.
- **Backend (`backend/`):** Python 3.12+, FastAPI, SQLAlchemy 2 (`asyncpg`), Alembic, PyTorch, `sentence-transformers` (`intfloat/multilingual-e5-small`), cross-encoder reranker (`BAAI/bge-reranker-v2-m3`), PyJWT.
- **Deployment Configs:** Vercel frontend (`https://drmomenul.vercel.app`), Render Docker web service (`render.yaml`, `backend/Dockerfile`), PostgreSQL 16 TLS.

---

## 6. Automated Verification

The backend test suite under `backend/tests/` contains **404 `def test_` functions across 31 test files**, covering:
- Retrieval, multilingual/Banglish normalization, and adaptive clarification (Phase 7C)
- Accounts, RBAC isolation, and atomic Study Mode quota ledger (`test_phase_1_auth_rbac.py`, `test_phase_1_study_mode.py`)
- Google OAuth PKCE & fragment handoff (`test_google_oauth.py`)
- Security headers, smuggling rejection, rate limits, and error sanitization (`test_stage_3_2_security_hardening.py`)
- Stage 3.2 runtime & PostgreSQL 16 concurrency integration (`integration/test_stage_3_2_runtime_integration.py`, `integration/test_package_6_postgres_live.py`)

```bash
# Run backend tests (Linux / macOS)
PYTHONPATH=backend pytest backend/tests -q

# Verify surgical corpus SHA-256 staging (explicit source dir required; strictly offline)
python3 backend/scripts/stage_rc_corpus_assets.py --source-dir /path/to/verified-corpus-assets
```

---

## 7. Quickstart (Local Development)

### Backend
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
alembic upgrade head
PYTHONPATH=. python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Frontend
```bash
cd frontend
npm install
npm run dev
```

*(Production build check: `npm run build` runs `tsc && vite build`.)*

---

## 8. Honest Limitations & Open Items

1. **Clinical scope:** Health Info is bounded to **14 NHS acute conditions (119 chunks)**; topics outside this corpus abstain cleanly. Not clinically validated or certified for medical diagnosis.
2. **Corpus staging dependency:** Large surgical corpus binaries (`.npy` embeddings & manifest JSON) are excluded from git and must be staged offline via `backend/scripts/stage_rc_corpus_assets.py` (see `backend/app/data/RC_CORPUS_ASSET_DEPENDENCY.md`).
3. **CI & frontend tests:** GitHub Actions CI (`.github/workflows/ci.yml`) runs backend Python syntax checks plus frontend `typecheck` and production `build`. Frontend unit/E2E tests are not yet configured, and full ML-backed `pytest` runs remain local due to staged corpus assets and PyTorch model weight size.
4. **Live backend hosting:** `render.yaml` is configured for Docker deployment; full live availability depends on active cloud database, environment secrets, and staged corpus assets.

---

## 9. License & Attribution

Developed by **Ebnul Hasan Mahi** in memory of **Dr. Md. Momenul Islam**. Public health guidance passages are sourced from NHS.uk under the Open Government Licence v3.0 (OGL v3.0).
