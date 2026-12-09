# Live Runtime Topology, Voice Sidecar Exception & Phase 0 Reconciliation

- **Date:** 2026-12-09
- **Status:** Active (`$0/mo` Evidence-Only Production Stack)

## 1. Live Deployment Architecture Reconciled
Rather than the older Render free-tier proposal (`render.yaml`, preserved for portability), the live `$0/mo` deployment runs on Linux host Docker + Vercel:
- **Frontend:** `https://drmomenul.vercel.app/` (Vercel CDN)
- **Ingress & Edge:** `drmomenul-tunnel` (Cloudflare Tunnel; migrate from ephemeral Quick Tunnel to a Named Cloudflare Tunnel via `cloudflared tunnel login` for permanent URL stability) -> `drmomenul-gateway` (`nginx:alpine` on `:8088`, enforcing `X-Forwarded-For`, `192k` body limit, and edge `limit_req`)
- **Backend API:** `drmomenul-api` (`127.0.0.1:8000`, `GENERATION_ENABLED=false`, `--proxy-headers`, `TRUSTED_PROXY_CIDRS`, `DB_SSL_MODE=verify-full`) -> `drmomenul-pg` (`postgres:16-alpine`, TLS enabled, `scripts/backup_pg.sh`)

## 2. Hardened Voice Sidecar Scope Exception
Although `AGENTS.md` §4 and early design docs originally marked voice features out of scope, optional browser voice playback (`Dr. Md. Momenul Islam AI Synthetic Voice Tribute`) was shipped and audited with strict safeguards:
- Binds `127.0.0.1:8010` (`MOMENUL_VOICE_HOST`), never `0.0.0.0` directly to the public internet.
- Serves synthesis strictly via `POST /api/v1/synthesize` (with `X-AI-Synthetic-Attribution` header attestation), keeping Swagger `/docs`, `/openapi.json`, HTML `/prototype`, and URL-leaking `GET /api/v1/stream_speech` disabled (`404`) in production.
- Applies `SecurityHeadersMiddleware`, restricted production CORS (`https://drmomenul.vercel.app`), loopback-trusted `X-Forwarded-For` per-client rate limiting, and zero server-side persistence of spoken medical text.
