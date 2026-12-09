import hashlib
import logging
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.requests import Request

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.api import readiness  # noqa: E402
from app.api.endpoints import (  # noqa: E402
    chat_endpoint,
    retrieve_evidence,
    start_retrieval_executor,
    stop_retrieval_executor,
)
from app.services.retrieval_service import get_retrieval_service  # noqa: E402
from app.core.auth import create_candidate_token, get_authenticated_candidate  # noqa: E402
from app.core.config import (  # noqa: E402
    PROD_ALLOWED_CORS_HEADERS,
    PROD_ALLOWED_CORS_METHODS,
    PROD_EXPOSED_CORS_HEADERS,
    get_validated_cors_origins,
    is_hsts_enabled,
    parse_trusted_proxy_networks,
    resolve_client_ip_from_request,
    resolve_security_config,
)
from app.main import (  # noqa: E402
    MAX_PAYLOAD_BYTES,
    SecurityHeadersMiddleware,
    SlidingWindowRateLimiter,
    _extract_verified_candidate_sub,
    _resolve_client_identity_ip,
    create_app,
)
from app.schemas.api_models import ChatRequest, RetrievalRequest  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Trusted Proxy & CIDR Parsing / XFF Resolution
# ---------------------------------------------------------------------------

def test_trusted_proxy_empty_config_preserves_peer_ip_and_ignores_xff():
    with patch.dict(os.environ, {}, clear=True):
        assert parse_trusted_proxy_networks() == ()
    assert parse_trusted_proxy_networks("") == ()
    assert parse_trusted_proxy_networks("   ") == ()
    assert parse_trusted_proxy_networks(frozenset()) == ()

    limiter = SlidingWindowRateLimiter(trusted_proxies=frozenset())
    assert limiter.trusted_proxies == frozenset()
    assert limiter.trusted_proxy_networks == ()

    scope = {
        "type": "http",
        "client": ("198.51.100.77", 44321),
        "headers": [(b"x-forwarded-for", b"203.0.113.5, 10.0.0.1")],
    }
    assert _resolve_client_identity_ip(scope, limiter.trusted_proxy_networks) == "198.51.100.77"


def test_trusted_proxy_cidr_and_single_ip_frozenset_compatibility():
    # Preserves existing frozenset({"10.0.0.1"}) attribute contract
    legacy_limiter = SlidingWindowRateLimiter(trusted_proxies=frozenset({"10.0.0.1"}))
    assert "10.0.0.1" in legacy_limiter.trusted_proxies

    # Accepts single IPs, IPv4 CIDRs, IPv6 CIDRs, IPv4-mapped IPv6, and RATE_LIMIT_TRUSTED_PROXIES alias
    with patch.dict(
        os.environ,
        {"RATE_LIMIT_TRUSTED_PROXIES": "10.0.0.0/8,100.64.0.0/10,2400:cb00::/32,::ffff:192.0.2.10"},
        clear=True,
    ):
        nets = parse_trusted_proxy_networks()
        assert len(nets) == 4
        assert any(str(n) == "10.0.0.0/8" for n in nets)
        assert any(str(n) == "192.0.2.10/32" for n in nets)

        # Multi-hop XFF right-to-left: untrusted spoofed leftmost IP ignored, rightmost untrusted returned
        scope_multi = {
            "type": "http",
            "client": ("::ffff:10.12.34.56", 9000),
            "headers": [(b"x-forwarded-for", b"1.2.3.4, 203.0.113.42, 100.64.1.5")],
        }
        assert _resolve_client_identity_ip(scope_multi, nets) == "203.0.113.42"

        # Untrusted direct peer CANNOT spoof XFF even if header mentions trusted CIDR
        scope_spoof = {
            "type": "http",
            "client": ("198.51.100.99", 9000),
            "headers": [(b"x-forwarded-for", b"203.0.113.42, 10.0.0.2")],
        }
        assert _resolve_client_identity_ip(scope_spoof, nets) == "198.51.100.99"

        # Absent XFF from trusted proxy falls back safely to canonical peer IP
        scope_absent = {"type": "http", "client": ("::ffff:10.12.34.56", 9000), "headers": []}
        assert _resolve_client_identity_ip(scope_absent, nets) == "10.12.34.56"

        # All-trusted XFF hops fall back safely to canonical peer IP
        scope_all_trusted = {
            "type": "http",
            "client": ("10.1.2.3", 9000),
            "headers": [(b"x-forwarded-for", b"100.64.0.1, 10.0.0.5")],
        }
        assert _resolve_client_identity_ip(scope_all_trusted, nets) == "10.1.2.3"

        # Malformed, blank segment, or non-ASCII XFF hops fail closed to peer IP
        for bad_xff in (b"garbage-ip", b"203.0.113.42, ", b"203.0.113.42, bad-hop", b"203.0.113.\xff"):
            scope_bad = {
                "type": "http",
                "client": ("10.1.2.3", 9000),
                "headers": [(b"x-forwarded-for", bad_xff)],
            }
            assert _resolve_client_identity_ip(scope_bad, nets) == "10.1.2.3"


@pytest.mark.parametrize(
    "bad_proxy_spec",
    [
        "0.0.0.0/0",
        "::/0",
        "128.0.0.0/1",
        "10.0.0.0/7",
        "2000::/3",
        "2400::/31",
        "::ffff:0:0/96",
        "::ffff:128.0.0.0/97",
        "not-an-ip",
        "10.0.0.1,",
        ",10.0.0.1",
    ],
)
def test_trusted_proxy_rejects_invalid_and_overbroad_cidrs(bad_proxy_spec):
    with pytest.raises(ValueError):
        parse_trusted_proxy_networks(bad_proxy_spec)


# ---------------------------------------------------------------------------
# 2. Production CORS & HSTS Validation (Including Expected Render Config Failure)
# ---------------------------------------------------------------------------

def test_production_cors_fail_closed_validation_and_nonprod_defaults():
    # Non-production keeps localhost defaults cleanly
    with patch.dict(os.environ, {"ENVIRONMENT": "development"}, clear=True):
        dev_origins = get_validated_cors_origins()
        assert "http://localhost:5173" in dev_origins
        assert "https://drmomenul.vercel.app" in dev_origins

    # Production requires explicit non-empty HTTPS origins (including expected fail-closed for render.yaml localhost)
    invalid_prod_cases = [
        {"ENVIRONMENT": "production"},  # missing CORS_ORIGINS
        {"ENVIRONMENT": "production", "CORS_ORIGINS": ""},
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "*"},
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://*.vercel.app"},
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "http://drmomenul.vercel.app"},
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://localhost:5173"},
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://127.0.0.1:5173"},
        {"ENVIRONMENT": "prod", "CORS_ORIGINS": "https://[::1]:5173"},
        {"ENVIRONMENT": "live", "CORS_ORIGINS": "https://drmomenul.vercel.app/api"},
        # Expected fail-closed rejection of current render.yaml value (until separate render.yaml petition):
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://drmomenul.vercel.app,http://localhost:5173,http://127.0.0.1:5173"},
    ]
    for env_map in invalid_prod_cases:
        with patch.dict(os.environ, env_map, clear=True):
            with pytest.raises((ValueError, RuntimeError)):
                resolve_security_config()
            with pytest.raises((ValueError, RuntimeError)):
                create_app()

    # Valid production HTTPS configuration succeeds with strict allowlists
    with patch.dict(
        os.environ,
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://drmomenul.vercel.app"},
        clear=True,
    ):
        sec = resolve_security_config()
        assert sec.is_production is True
        assert sec.cors_origins == ("https://drmomenul.vercel.app",)
        assert sec.cors_methods == PROD_ALLOWED_CORS_METHODS
        assert sec.cors_headers == PROD_ALLOWED_CORS_HEADERS
        assert sec.cors_expose_headers == PROD_EXPOSED_CORS_HEADERS
        assert sec.docs_enabled is False
        assert sec.hsts_enabled is False  # Never inferred merely from ENVIRONMENT=production


def test_hsts_requires_production_plus_explicit_tls_attestation():
    with patch.dict(os.environ, {"ENVIRONMENT": "development", "ENABLE_HSTS": "true"}, clear=True):
        assert is_hsts_enabled() is False
    with patch.dict(os.environ, {"ENVIRONMENT": "production"}, clear=True):
        assert is_hsts_enabled() is False
    with patch.dict(os.environ, {"ENVIRONMENT": "production", "ENABLE_HSTS": "false"}, clear=True):
        assert is_hsts_enabled() is False
    with patch.dict(os.environ, {"ENVIRONMENT": "production", "ENABLE_HSTS": "true"}, clear=True):
        assert is_hsts_enabled() is True


# ---------------------------------------------------------------------------
# 3. Configuration Drift Between App Construction & Lifespan Startup
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_lifespan_fails_closed_on_security_config_drift():
    async def assert_drift(initial_env, mutated_env):
        with patch.dict(os.environ, initial_env, clear=True):
            test_app = create_app()
        with patch.dict(os.environ, mutated_env, clear=True):
            with pytest.raises(RuntimeError, match="SECURITY_CONFIG_DRIFT"):
                async with test_app.router.lifespan_context(test_app):
                    pass

    # Environment drift: dev -> production
    await assert_drift(
        {"ENVIRONMENT": "development"},
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://drmomenul.vercel.app"},
    )
    # CORS origin drift in production
    await assert_drift(
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://drmomenul.vercel.app"},
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://other.example.com"},
    )
    # Trusted proxy CIDR drift
    await assert_drift(
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://drmomenul.vercel.app", "TRUSTED_PROXY_CIDRS": "10.0.0.0/24"},
        {"ENVIRONMENT": "production", "CORS_ORIGINS": "https://drmomenul.vercel.app", "TRUSTED_PROXY_CIDRS": "10.0.0.0/16"},
    )


# ---------------------------------------------------------------------------
# 4. Security Headers, CORS Methods/Headers, Docs Policy, Error Sanitization
# ---------------------------------------------------------------------------

def _attach_test_probe_routes(target_app):
    probe = APIRouter()

    class ProbePayload(BaseModel):
        token: str
        count: int

    @probe.post("/__test/validate")
    async def _validate(payload: ProbePayload):
        return {"ok": True}

    @probe.get("/__test/boom")
    async def _boom():
        raise RuntimeError(
            "Leak postgres://dbuser:supersecretpass@db.internal:5432/prod /opt/hidden/path.py sk-live-secret-99999"
        )

    @probe.get("/__test/preset")
    async def _preset():
        return JSONResponse(
            content={"ok": True},
            headers={"X-Frame-Options": "SAMEORIGIN", "Cache-Control": "private, max-age=10"},
        )

    @probe.get("/__test/http_exc")
    async def _http_exc():
        raise HTTPException(status_code=403, detail="FORBIDDEN_DOMAIN_CHECK")

    @probe.get("/api/v1/sessions/mock-check")
    async def _sensitive():
        return {"session": "ok"}

    target_app.include_router(probe)


def _assert_base_security_headers(headers: httpx.Headers, *, expect_hsts: bool, expect_no_store: bool):
    assert headers.get("x-content-type-options") == "nosniff"
    assert "x-frame-options" in headers
    assert headers.get("referrer-policy") == "no-referrer"
    assert headers.get("permissions-policy") == "geolocation=(), microphone=(), camera=()"
    assert "frame-ancestors 'none'" in (headers.get("content-security-policy") or "")
    if expect_hsts:
        assert headers.get("strict-transport-security") == "max-age=31536000; includeSubDomains"
    else:
        assert "strict-transport-security" not in headers
    if expect_no_store:
        assert headers.get("cache-control") == "no-store"
        assert headers.get("pragma") == "no-cache"


@pytest.mark.asyncio
async def test_production_app_security_headers_cors_docs_and_error_sanitization(caplog):
    prod_env = {
        "ENVIRONMENT": "production",
        "CORS_ORIGINS": "https://drmomenul.vercel.app",
        "ENABLE_HSTS": "true",
        "TRUSTED_PROXY_CIDRS": "10.0.0.0/8",
        "VIVA_AUTH_SECRET": "prod-test-secret-material-at-least-32-bytes",
        "ADMIN_JWT_SECRET": "prod-test-admin-secret-at-least-32-bytes",
        "DEV_JWT_SECRET": "prod-test-dev-secret-at-least-32-bytes!!",
        "GEMINI_API_KEY": "gm-secret-sentinel-value-987654",
    }
    with patch.dict(os.environ, prod_env, clear=True):
        limiter = SlidingWindowRateLimiter(trusted_proxies=frozenset({"10.0.0.0/8"}))
        prod_app = create_app(rate_limiter=limiter)
        prod_app.dependency_overrides[get_retrieval_service] = lambda: object()
        _attach_test_probe_routes(prod_app)

        transport = httpx.ASGITransport(app=prod_app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="https://api.example.com") as client:
            # 1. Normal 200 GET / -> docs link omitted, HSTS & strict CSP present
            r_root = await client.get("/", headers={"Origin": "https://drmomenul.vercel.app"})
            assert r_root.status_code == 200
            assert "docs" not in r_root.json()
            _assert_base_security_headers(r_root.headers, expect_hsts=True, expect_no_store=False)
            assert r_root.headers.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
            assert r_root.headers.get("access-control-allow-origin") == "https://drmomenul.vercel.app"
            assert set(h.strip() for h in (r_root.headers.get("access-control-expose-headers") or "").split(",") if h.strip()) == set(PROD_EXPOSED_CORS_HEADERS)

            # 2. CORS preflight: allowed POST passes with explicit methods/headers; DELETE rejected cleanly; security headers present
            r_opt_ok = await client.options(
                "/api/v1/sessions",
                headers={
                    "Origin": "https://drmomenul.vercel.app",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Authorization, X-Nonce",
                },
            )
            assert r_opt_ok.status_code == 200
            _assert_base_security_headers(r_opt_ok.headers, expect_hsts=True, expect_no_store=False)
            assert r_opt_ok.headers.get("access-control-allow-methods") == "GET, POST, OPTIONS"

            r_opt_del = await client.options(
                "/api/v1/sessions",
                headers={
                    "Origin": "https://drmomenul.vercel.app",
                    "Access-Control-Request-Method": "DELETE",
                },
            )
            assert r_opt_del.status_code == 400
            _assert_base_security_headers(r_opt_del.headers, expect_hsts=True, expect_no_store=True)

            # 3. Docs & OpenAPI strictly disabled (404) in production
            for doc_path in ("/docs", "/redoc", "/openapi.json"):
                r_doc = await client.get(doc_path)
                assert r_doc.status_code == 404
                _assert_base_security_headers(r_doc.headers, expect_hsts=True, expect_no_store=True)

            # 4. Sensitive route receives Cache-Control: no-store
            r_sens = await client.get("/api/v1/sessions/mock-check")
            assert r_sens.status_code == 200
            _assert_base_security_headers(r_sens.headers, expect_hsts=True, expect_no_store=True)

            # 5. Pre-existing headers are NOT blindly overwritten
            r_preset = await client.get("/__test/preset")
            assert r_preset.status_code == 200
            assert r_preset.headers.get("x-frame-options") == "SAMEORIGIN"
            assert r_preset.headers.get("cache-control") == "private, max-age=10"

            # 6. Validation error (422) strips echoed input secret + emits security headers
            with caplog.at_level(logging.WARNING):
                r_422 = await client.post(
                    "/__test/validate",
                    json={"token": "RAW_SENSITIVE_INPUT_SENTINEL", "count": "not-an-int"},
                )
            assert r_422.status_code == 422
            assert "RAW_SENSITIVE_INPUT_SENTINEL" not in r_422.text
            assert "RAW_SENSITIVE_INPUT_SENTINEL" not in caplog.text
            assert "input" not in r_422.text
            _assert_base_security_headers(r_422.headers, expect_hsts=True, expect_no_store=True)

            # 7. Unhandled exception (500) sanitized publicly + redacted in internal log + security headers
            caplog.clear()
            with caplog.at_level(logging.ERROR):
                r_500 = await client.get("/__test/boom", headers={"Origin": "https://drmomenul.vercel.app"})
            assert r_500.status_code == 500
            assert r_500.json() == {"detail": "INTERNAL_SERVER_ERROR: An unexpected internal error occurred."}
            for leaked in ("supersecretpass", "/opt/hidden/path.py", "postgres://", "sk-live-secret-99999", "Traceback"):
                assert leaked not in r_500.text
            for log_secret in ("supersecretpass", "sk-live-secret-99999", "gm-secret-sentinel-value-987654"):
                assert log_secret not in caplog.text
            _assert_base_security_headers(r_500.headers, expect_hsts=True, expect_no_store=True)
            assert r_500.headers.get("access-control-allow-origin") == "https://drmomenul.vercel.app"

            # 8. Expected FastAPI HTTPException (e.g. 403 domain check and 400 retrieve validation) stays preserved, NOT 500
            r_403_ep = await client.get("/__test/http_exc")
            assert r_403_ep.status_code == 403
            assert r_403_ep.json()["detail"] == "FORBIDDEN_DOMAIN_CHECK"
            _assert_base_security_headers(r_403_ep.headers, expect_hsts=True, expect_no_store=True)

            r_400_ep = await client.post("/api/v1/retrieve", json={"query": "   "})
            assert r_400_ep.status_code == 400
            _assert_base_security_headers(r_400_ep.headers, expect_hsts=True, expect_no_store=True)

            # 9. Body size middleware short-circuit 413 and malformed Content-Length 400 carry security headers
            r_400_hdr = await client.post(
                "/api/v1/sessions",
                content=b"{}",
                headers={"Content-Length": "-5", "Content-Type": "application/json"},
            )
            assert r_400_hdr.status_code == 400
            _assert_base_security_headers(r_400_hdr.headers, expect_hsts=True, expect_no_store=True)

            r_413 = await client.post(
                "/api/v1/sessions",
                content=b"x" * (MAX_PAYLOAD_BYTES + 1),
                headers={"Content-Type": "application/json"},
            )
            assert r_413.status_code == 413
            _assert_base_security_headers(r_413.headers, expect_hsts=True, expect_no_store=True)

            # 10. Limiter short-circuit 429 & fail-closed 503 carry security headers
            for _ in range(60):
                await client.get("/")
            r_429 = await client.get("/")
            assert r_429.status_code == 429
            _assert_base_security_headers(r_429.headers, expect_hsts=True, expect_no_store=True)

            def _broken_clock():
                raise RuntimeError("clock failure")

            limiter.clock_fn = _broken_clock
            r_503 = await client.get("/")
            assert r_503.status_code == 503
            _assert_base_security_headers(r_503.headers, expect_hsts=True, expect_no_store=True)


@pytest.mark.asyncio
async def test_nonprod_docs_enabled_and_csp_compatibility():
    with patch.dict(os.environ, {"ENVIRONMENT": "development", "ENABLE_HSTS": "true"}, clear=True):
        dev_app = create_app()
        transport = httpx.ASGITransport(app=dev_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_root = await client.get("/")
            assert r_root.status_code == 200
            assert r_root.json()["docs"] == "/docs"
            _assert_base_security_headers(r_root.headers, expect_hsts=False, expect_no_store=False)
            assert r_root.headers.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"

            for p in ("/docs", "/redoc", "/openapi.json"):
                r_doc = await client.get(p)
                assert r_doc.status_code == 200
                _assert_base_security_headers(r_doc.headers, expect_hsts=False, expect_no_store=False)
                if p in ("/docs", "/redoc"):
                    assert "cdn.jsdelivr.net" in (r_doc.headers.get("content-security-policy") or "")


# ---------------------------------------------------------------------------
# 5. Narrow Retrieval / Chat Logging Privacy Correction (endpoints.py)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_endpoints_error_logs_omit_user_query_and_message_prefixes(caplog):
    class FailingRetrieval:
        def retrieve(self, query: str, top_k: int = 5):
            raise RuntimeError("SECRET_EXC_RETRIEVAL_DO_NOT_LOG_789")

    class StubQU:
        def analyze_query(self, msg: str, preferred_language: str = "auto"):
            raise RuntimeError("SECRET_EXC_CHAT_DO_NOT_LOG_987")

    q_sentinel = "PATIENT_SYMPTOM_QUERY_DO_NOT_LOG_123"
    m_sentinel = "PATIENT_CHAT_MESSAGE_DO_NOT_LOG_456"

    test_app = FastAPI()
    test_app.dependency_overrides[get_retrieval_service] = FailingRetrieval
    request = Request({"type": "http", "app": test_app})

    caplog.clear()
    start_retrieval_executor()
    try:
        with caplog.at_level(logging.ERROR, logger="dr_momenul_islam.api"):
            with pytest.raises(Exception) as exc_r:
                await retrieve_evidence(
                    RetrievalRequest(query=q_sentinel),
                    retrieval_service=FailingRetrieval(),
                    qu_service=StubQU(),
                )
            assert getattr(exc_r.value, "status_code", None) == 500

            with pytest.raises(Exception) as exc_c:
                await chat_endpoint(
                    ChatRequest(message=m_sentinel),
                    request=request,
                    generation_service=None,
                    qu_service=StubQU(),
                    conv_service=None,
                )
            assert getattr(exc_c.value, "status_code", None) == 500
    finally:
        try:
            assert await stop_retrieval_executor() is True
        finally:
            start_retrieval_executor()

    # Verify exception class logged safely while complete rendered caplog.text (including tracebacks)
    # contains neither raw user inputs nor arbitrary exception message strings.
    full_logs = caplog.text
    assert "Retrieval endpoint internal error (RuntimeError)" in full_logs
    assert "Chat endpoint internal error (RuntimeError)" in full_logs
    assert "Traceback" not in full_logs
    for forbidden in (
        q_sentinel,
        q_sentinel[:20],
        m_sentinel,
        m_sentinel[:20],
        "SECRET_EXC_RETRIEVAL_DO_NOT_LOG_789",
        "SECRET_EXC_CHAT_DO_NOT_LOG_987",
    ):
        assert forbidden not in full_logs
    for rec in caplog.records:
        msg = rec.getMessage()
        assert q_sentinel[:20] not in msg
        assert m_sentinel[:20] not in msg


def test_request_client_identity_uses_trusted_proxy_cidrs(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_CIDRS", "127.0.0.1,10.0.0.0/8")
    scope = {
        "type": "http",
        "client": ("127.0.0.1", 12345),
        "headers": [(b"x-forwarded-for", b"192.0.2.99, 203.0.113.42, 10.0.0.1")],
    }
    assert resolve_client_ip_from_request(Request(scope)) == "203.0.113.42"
    assert resolve_client_ip_from_request(Request(scope), trusted_proxies=()) == "127.0.0.1"
    assert resolve_client_ip_from_request(None) is None


@pytest.mark.asyncio
async def test_double_space_bearer_authenticates_and_resolves_rate_limit_subject():
    candidate = SimpleNamespace(id="test-candidate", status="ACTIVE")
    token = create_candidate_token(candidate.id)
    authorization = f"Bearer  {token}"
    scope = {"headers": [(b"authorization", authorization.encode("ascii"))]}
    db = AsyncMock()
    db.execute.return_value.scalar_one_or_none = Mock(return_value=candidate)

    assert _extract_verified_candidate_sub(scope) == candidate.id
    assert await get_authenticated_candidate(authorization=authorization, db=db) is candidate


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("environment", "secret", "expected_ready"),
    [
        ("production", None, False),
        ("production", "too-short", False),
        ("production", "test-auth-secret-for-readiness-only", True),
        ("test", None, True),
    ],
)
async def test_readiness_checks_auth_secret_with_generation_disabled(
    monkeypatch, tmp_path, environment, secret, expected_ready
):
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv("GENERATION_ENABLED", "false")
    monkeypatch.delenv("JWT_HMAC_SECRET", raising=False)
    monkeypatch.delenv("VIVA_AUTH_SECRET", raising=False)
    monkeypatch.setenv("ADMIN_JWT_SECRET", "test-admin-secret-for-readiness-only")
    monkeypatch.setenv("DEV_JWT_SECRET", "test-dev-secret-for-readiness-only!!")
    if secret is not None:
        monkeypatch.setenv("VIVA_AUTH_SECRET", secret)

    artifact = tmp_path / "fixture"
    artifact.write_bytes(b"readiness fixture")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    monkeypatch.setattr(readiness, "FROZEN_MANIFEST_SHA256", digest.upper())
    monkeypatch.setattr(readiness, "FROZEN_EMBEDDINGS_SHA256", digest.upper())
    monkeypatch.setattr(readiness, "FROZEN_NHS_CORPUS_MANIFEST_SHA256", digest)
    db = AsyncMock()
    db.execute.return_value.scalar = Mock(return_value=1)

    ready, payload = await readiness.check_readiness(
        db, str(artifact), str(artifact),
        nhs_manifest_path=str(artifact), active_manifest_sha256=digest,
    )

    assert ready is expected_ready
    assert payload["checks"]["secrets"] is expected_ready
    if environment == "production":
        assert payload["checks"]["generation"] is False
        assert payload["checks"]["viva_turns"] is False
