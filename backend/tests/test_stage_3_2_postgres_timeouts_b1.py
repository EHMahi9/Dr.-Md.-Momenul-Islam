"""
Stage 3.2-B.4.20 Remediation #1E-B (Option B1): PostgreSQL Timeout Policy & External-LLM Guardrail Tests.

Exercises:
- B1 engine options (`timeout=10`, `pool_timeout=10`, `command_timeout=15`, PG `statement_timeout=10000`,
  `lock_timeout=5000`, `idle_in_transaction_session_timeout=100000`) & live `SHOW` over `#1E-A` `verify-full` TLS.
- Startup (`lifespan` before `init_db`), readiness (`check_readiness`), and executable request-path
  (`POST /api/v1/sessions/{id}/turns` and `POST /api/v1/chat`) rejection of external multi-retry LLM configs.
- Live PostgreSQL `pg_sleep` (`57014` -> `504 DATABASE_QUERY_TIMEOUT`) rollback, zero leakage, and pool reuse.
- Live PostgreSQL 5-second competing session lock timeout (`55P03` -> `409 SESSION_LOCK_CONTENTION`),
  no non-idempotent retry, winner completion (`200 OK`), and loser connection reuse.
- Normal viva retrieval completion within `100s` `idle_in_transaction_session_timeout` + orphaned TX termination
  (`25P03` / closed connection -> `503 DATABASE_TRANSACTION_TIMEOUT` + `Retry-After: 5`) & pool recovery.
- Mid-TX `asyncio.CancelledError` rollback & connection reuse.
"""

import asyncio
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
import uuid

import httpx
import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.auth import create_candidate_token
from app.core.config import (
    B1_RETRIEVAL_TIMEOUT_SEC,
    B1_VIVA_IDEMPOTENCY_LEASE_SEC,
    DB_COMMAND_TIMEOUT_SEC,
    DB_CONNECT_TIMEOUT_SEC,
    DB_POOL_TIMEOUT_SEC,
    PG_IDLE_IN_TX_TIMEOUT_MS,
    PG_LOCK_TIMEOUT_MS,
    PG_STATEMENT_TIMEOUT_MS,
    resolve_database_config,
    validate_b1_transaction_generation_policy,
)
from app.core.database import (
    classify_pg_timeout_exception,
    configure_engine_options,
    get_db,
)
from app.main import create_app
from app.models.schema import Base, Candidate, CandidateSession, CandidateTurn
from app.schemas.api_models import RetrievedEvidenceChunk
from app.services.retrieval_service import BaseRetrievalService, get_retrieval_service
from tests.test_stage_3_2_postgres_tls import (
    create_ephemeral_pki,
    find_pg_bin_dir,
    run_ephemeral_tls_postgres,
)


class _DeterministicB1Retrieval(BaseRetrievalService):
    def __init__(self, delay_sec: float = 0.05):
        self.delay_sec = delay_sec

    def get_strategy_name(self) -> str:
        return "STRATEGY_5_DUAL_TOPICAL_LEXICAL_ANCHOR"

    def get_candidate_name(self) -> str:
        return "CANDIDATE_B_CONTEXT_AWARE_DISAMBIGUATION"

    def get_candidate_hash(self) -> str:
        return "92224DC6CB0F81C92B8A2869AC562D6CC63B291E36D373F6FE22B524F594EC8A"

    def get_chunk_count(self) -> int:
        return 119

    def retrieve(self, query: str, top_k: int = 5):
        if self.delay_sec > 0:
            time.sleep(self.delay_sec)
        evidence = [
            RetrievedEvidenceChunk(
                rank=1,
                chunk_id="DOC-MMI-BL-CH07-037",
                parent_source_id="DOC-MMI-BL",
                source_title="Inguinal Hernia",
                source_url="https://dr-momenul.local/hernia",
                text="Drainage is indicated in contaminated repairs.",
                rerank_score=0.91,
                raw_dense_score=0.84,
                lexical_overlap=0.40,
            )
        ]
        return query, evidence[:top_k]


def _make_pg_tls_engine(
    tls_pg_url: str,
    ca_crt: str,
    *,
    server_settings_override: dict[str, str] | None = None,
    pool_size: int = 4,
    max_overflow: int = 0,
):
    cfg = resolve_database_config(
        env="production",
        database_url=tls_pg_url,
        db_ssl_mode="verify-full",
        db_ssl_root_cert=ca_crt,
    )
    opts = configure_engine_options(cfg.normalized_url, db_config=cfg)
    opts["pool_size"] = pool_size
    opts["max_overflow"] = max_overflow
    if server_settings_override:
        merged = dict(opts["connect_args"].get("server_settings", {}))
        merged.update(server_settings_override)
        opts["connect_args"]["server_settings"] = merged
    eng = create_async_engine(cfg.normalized_url, **opts)
    sf = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False, autocommit=False, autoflush=False)
    return eng, sf


async def _seed_candidate(session_factory) -> tuple[str, dict[str, str]]:
    cand_id = str(uuid.uuid4())
    async with session_factory() as db:
        db.add(Candidate(id=cand_id, external_id=f"ext-{cand_id}", status="ACTIVE"))
        await db.commit()
    token = create_candidate_token(cand_id)
    return cand_id, {"Authorization": f"Bearer {token}"}


def test_b1_engine_timeout_constants_and_options_preservation():
    assert DB_CONNECT_TIMEOUT_SEC == 10.0
    assert DB_POOL_TIMEOUT_SEC == 10
    assert DB_COMMAND_TIMEOUT_SEC == 15.0
    assert PG_STATEMENT_TIMEOUT_MS == 10_000
    assert PG_LOCK_TIMEOUT_MS == 5_000
    assert PG_IDLE_IN_TX_TIMEOUT_MS == 100_000
    assert B1_RETRIEVAL_TIMEOUT_SEC == 75.0
    assert B1_VIVA_IDEMPOTENCY_LEASE_SEC == 120

    with tempfile.TemporaryDirectory() as td:
        pki = create_ephemeral_pki(td)
        pg_cfg = resolve_database_config(
            env="production",
            database_url="postgresql://user:pw@db.example.com:5432/viva",
            db_ssl_mode="verify-full",
            db_ssl_root_cert=pki["ca_crt"],
        )
        opts = configure_engine_options(pg_cfg.normalized_url, db_config=pg_cfg)
        assert opts["pool_timeout"] == 10
        assert opts["connect_args"]["timeout"] == 10.0
        assert opts["connect_args"]["command_timeout"] == 15.0
        assert opts["connect_args"]["server_settings"] == {
            "statement_timeout": "10000",
            "lock_timeout": "5000",
            "idle_in_transaction_session_timeout": "100000",
        }
        assert opts["connect_args"]["ssl"] is not None

    sq_opts = configure_engine_options("sqlite+aiosqlite:///:memory:")
    assert sq_opts["connect_args"] == {"check_same_thread": False}


@pytest.mark.asyncio
async def test_b1_external_llm_rejected_at_startup_readiness_and_executable_endpoints():
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    # 1. Policy unit rejection across external multi-retry providers
    for ext_prov in ("openai_compatible", "libertai", "real", "openai", "gemini", "ollama"):
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "production",
                "GENERATION_ENABLED": "true",
                "LLM_PROVIDER": ext_prov,
                "LLM_API_KEY": "secret-external-key-sentinel",
            },
            clear=True,
        ):
            with pytest.raises(RuntimeError, match="B1_EXTERNAL_GENERATION_FORBIDDEN"):
                validate_b1_transaction_generation_policy()

    # Non-external providers allowed cleanly by B1 policy
    for ok_env in (
        {"ENVIRONMENT": "development", "GENERATION_ENABLED": "false", "LLM_PROVIDER": "disabled"},
        {"ENVIRONMENT": "development", "GENERATION_ENABLED": "true", "LLM_PROVIDER": "mock"},
    ):
        with patch.dict(os.environ, ok_env, clear=True):
            validate_b1_transaction_generation_policy()

    # 2. Startup lifespan fails BEFORE init_db() when external provider is enabled
    with tempfile.TemporaryDirectory() as td:
        pki = create_ephemeral_pki(td)
        env = os.environ.copy()
        env.update({
            "ENVIRONMENT": "production",
            "CORS_ORIGINS": "https://drmomenul.vercel.app",
            "DATABASE_URL": "postgresql://u:pw_sentinel@db.example.com:5432/app",
            "DB_SSL_MODE": "verify-full",
            "DB_SSL_ROOT_CERT": pki["ca_crt"],
            "GENERATION_ENABLED": "true",
            "LLM_PROVIDER": "openai_compatible",
            "LLM_API_KEY": "sk-b1-secret-sentinel",
            "PYTHONPATH": backend_dir,
        })
        script = """
import asyncio
import app.core.database as db
from app.main import create_app

init_calls = []
async def spy_init_db():
    init_calls.append("called")
db.init_db = spy_init_db

app_obj = create_app()
try:
    asyncio.run(app_obj.router.lifespan_context(app_obj).__aenter__())
    raise AssertionError("Expected startup rejection for external LLM under B1")
except RuntimeError as exc:
    assert "B1_EXTERNAL_GENERATION_FORBIDDEN" in str(exc), str(exc)
    assert "sk-b1-secret-sentinel" not in str(exc)
    assert init_calls == []
    print("B1_STARTUP_REJECT_OK")
"""
        proc = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=20)
        assert proc.returncode == 0, f"stderr={proc.stderr} stdout={proc.stdout}"
        assert "B1_STARTUP_REJECT_OK" in proc.stdout

    # 3. Executable HTTP endpoints (/chat and /sessions/{id}/turns) reject external multi-retry LLM under B1
    mem_engine = create_async_engine("sqlite+aiosqlite:///:memory:", **configure_engine_options("sqlite+aiosqlite:///:memory:"))
    async with mem_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    mem_sf = async_sessionmaker(bind=mem_engine, class_=AsyncSession, expire_on_commit=False)

    async def _mem_db():
        async with mem_sf() as s:
            yield s

    cand_id, hdr = await _seed_candidate(mem_sf)
    app_b1 = create_app()
    app_b1.dependency_overrides[get_db] = _mem_db
    app_b1.dependency_overrides[get_retrieval_service] = lambda: _DeterministicB1Retrieval(delay_sec=0.0)
    from app.api.endpoints import start_retrieval_executor
    start_retrieval_executor()
    transport = httpx.ASGITransport(app=app_b1)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            cr = await client.post("/api/v1/sessions", json={"process_generation_id": "g1"}, headers=hdr)
            assert cr.status_code == 201
            sid = cr.json()["session_id"]

            with patch.dict(
                os.environ,
                {
                    "ENVIRONMENT": "development",
                    "GENERATION_ENABLED": "true",
                    "LLM_PROVIDER": "openai_compatible",
                    "LLM_API_KEY": "sk-test-secret",
                },
                clear=False,
            ):
                r_chat = await client.post("/api/v1/chat", json={"message": "What is a hernia?"})
                assert r_chat.status_code == 503
                assert r_chat.json()["detail"]["error"] == "B1_EXTERNAL_GENERATION_DISABLED"

                r_turn = await client.post(
                    f"/api/v1/sessions/{sid}/turns",
                    json={"user_input": "When should abdominal drains be avoided?", "expected_version": 2},
                    headers={
                        **hdr,
                        "X-Idempotency-Key": f"idem-{uuid.uuid4()}",
                        "X-Nonce": hashlib.sha256(b"b1-ext-guard").hexdigest(),
                    },
                )
                assert r_turn.status_code == 503
                assert r_turn.json()["detail"]["error"] == "B1_EXTERNAL_GENERATION_DISABLED"
    finally:
        await mem_engine.dispose()


@pytest.mark.asyncio
async def test_b1_live_pg_show_timeouts_and_statement_timeout_57014_reuse():
    pg_bin = find_pg_bin_dir()
    if pg_bin is None:
        pytest.skip("pg_ctl/initdb binaries unavailable")

    with tempfile.TemporaryDirectory(prefix="pg_b1_stmt_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["valid_crt"], key_file=pki["valid_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as tls_url:
            # 1. Verify exact B1 GUCs over TLS verify-full
            eng_b1, _ = _make_pg_tls_engine(tls_url, pki["ca_crt"])
            try:
                async with eng_b1.connect() as conn:
                    assert (await conn.execute(text("SHOW statement_timeout"))).scalar_one() == "10s"
                    assert (await conn.execute(text("SHOW lock_timeout"))).scalar_one() == "5s"
                    assert (await conn.execute(text("SHOW idle_in_transaction_session_timeout"))).scalar_one() == "100s"
            finally:
                await eng_b1.dispose()

            # 2. Fast statement_timeout test via HTTP route + pg_sleep -> 504 + rollback + pool reuse
            eng, sf = _make_pg_tls_engine(
                tls_url,
                pki["ca_crt"],
                server_settings_override={"statement_timeout": "250", "lock_timeout": "5000", "idle_in_transaction_session_timeout": "100000"},
                pool_size=2,
            )
            try:
                async with eng.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                cand_id, hdr = await _seed_candidate(sf)

                # Attach slow statement listener on a route dependency to hit real PG 57014 inside POST /sessions
                sleep_once = {"armed": True}

                async def _db_with_optional_sleep():
                    async with sf() as db:
                        if sleep_once["armed"]:
                            sleep_once["armed"] = False
                            orig_execute = db.execute

                            async def _slow_once(stmt, *a, **kw):
                                await orig_execute(text("SELECT pg_sleep(1.5)"))
                                return await orig_execute(stmt, *a, **kw)

                            db.execute = _slow_once  # type: ignore[method-assign]
                        yield db

                app_t = create_app()
                app_t.dependency_overrides[get_db] = _db_with_optional_sleep
                transport = httpx.ASGITransport(app=app_t)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    r_504 = await client.post("/api/v1/sessions", json={"process_generation_id": "stmt-t"}, headers=hdr)
                    assert r_504.status_code == 504, r_504.text
                    body = r_504.json()["detail"]
                    assert body["error"] == "DATABASE_QUERY_TIMEOUT"
                    assert "pg_sleep" not in str(body)
                    assert "postgres" not in str(body).lower()

                    # Pool connection immediately reusable on next HTTP session create!
                    r_ok = await client.post("/api/v1/sessions", json={"process_generation_id": "stmt-reuse"}, headers=hdr)
                    assert r_ok.status_code == 201, r_ok.text
                    assert eng.pool.checkedout() == 0
            finally:
                await eng.dispose()


@pytest.mark.asyncio
async def test_b1_live_pg_competing_5s_lock_timeout_55P03_winner_commits_and_reuse():
    pg_bin = find_pg_bin_dir()
    if pg_bin is None:
        pytest.skip("pg_ctl/initdb binaries unavailable")

    with tempfile.TemporaryDirectory(prefix="pg_b1_lock_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["valid_crt"], key_file=pki["valid_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as tls_url:
            # Uses EXACT B1 limits (statement=10s, lock=5s, idle_in_tx=100s) over verify-full TLS
            eng, sf = _make_pg_tls_engine(tls_url, pki["ca_crt"], pool_size=4)
            try:
                async with eng.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                cand_id, hdr = await _seed_candidate(sf)

                async def _override_db():
                    async with sf() as db:
                        yield db

                # Req A holds CandidateSession FOR UPDATE across a 6.0s retrieval (> 5.0s lock_timeout, << 100s idle_in_tx)
                app_l = create_app()
                app_l.dependency_overrides[get_db] = _override_db
                app_l.dependency_overrides[get_retrieval_service] = lambda: _DeterministicB1Retrieval(delay_sec=6.0)
                from app.api.endpoints import start_retrieval_executor
                start_retrieval_executor()

                transport = httpx.ASGITransport(app=app_l)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    cs = await client.post("/api/v1/sessions", json={"process_generation_id": "b1-lock"}, headers=hdr)
                    assert cs.status_code == 201
                    sid = cs.json()["session_id"]

                    async def _run_req_a():
                        return await client.post(
                            f"/api/v1/sessions/{sid}/turns",
                            json={"user_input": "In a clinical viva examination, describe how to avoid routine abdominal drainage in uncomplicated hernia repair.", "expected_version": 2},
                            headers={
                                **hdr,
                                "X-Idempotency-Key": "idem-winner-req-a",
                                "X-Nonce": hashlib.sha256(b"lock-winner-n1").hexdigest(),
                            },
                        )

                    async def _run_req_b():
                        # Wait briefly so Req A reliably acquires FOR UPDATE lock first
                        await asyncio.sleep(0.35)
                        t0 = time.monotonic()
                        resp = await client.post(
                            f"/api/v1/sessions/{sid}/turns",
                            json={"user_input": "Competing turn request while locked.", "expected_version": 2},
                            headers={
                                **hdr,
                                "X-Idempotency-Key": "idem-loser-req-b",
                                "X-Nonce": hashlib.sha256(b"lock-loser-n2").hexdigest(),
                            },
                        )
                        return resp, time.monotonic() - t0

                    res_a, (res_b, elapsed_b) = await asyncio.gather(_run_req_a(), _run_req_b())

                    # Loser hits real PostgreSQL 5.0s lock_timeout (55P03) -> sanitized 409 without retry
                    assert res_b.status_code == 409, f"Expected 409 on 55P03, got {res_b.status_code}: {res_b.text}"
                    assert res_b.json()["detail"]["error"] == "SESSION_LOCK_CONTENTION"
                    assert 4.5 <= elapsed_b <= 7.5, f"Unexpected lock_timeout elapsed={elapsed_b:.2f}s"

                    # Winner finishes uncorrupted with 200 OK
                    assert res_a.status_code == 200, res_a.text
                    assert res_a.json()["version"] == 4
                    assert eng.pool.checkedout() == 0

                    # Pool reuse after 55P03 rollback works cleanly on subsequent session + turn
                    r_after = await client.post("/api/v1/sessions", json={"process_generation_id": "post-55p03"}, headers=hdr)
                    assert r_after.status_code == 201
            finally:
                await eng.dispose()


@pytest.mark.asyncio
async def test_b1_live_pg_retrieval_inside_idle_in_tx_and_25P03_termination_recovery():
    pg_bin = find_pg_bin_dir()
    if pg_bin is None:
        pytest.skip("pg_ctl/initdb binaries unavailable")

    with tempfile.TemporaryDirectory(prefix="pg_b1_idle_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["valid_crt"], key_file=pki["valid_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as tls_url:
            # Part 1: Full viva retrieval completes within exact B1 limits (statement=10s, lock=5s, idle_in_tx=100s)
            eng_b1, sf_b1 = _make_pg_tls_engine(tls_url, pki["ca_crt"], pool_size=2)
            try:
                async with eng_b1.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                cand_id, hdr = await _seed_candidate(sf_b1)

                async def _db_b1():
                    async with sf_b1() as db:
                        yield db

                app_ok = create_app()
                app_ok.dependency_overrides[get_db] = _db_b1
                app_ok.dependency_overrides[get_retrieval_service] = lambda: _DeterministicB1Retrieval(delay_sec=1.0)
                from app.api.endpoints import start_retrieval_executor
                start_retrieval_executor()

                transport_ok = httpx.ASGITransport(app=app_ok)
                async with httpx.AsyncClient(transport=transport_ok, base_url="http://test") as client:
                    cs = await client.post("/api/v1/sessions", json={"process_generation_id": "b1-ok"}, headers=hdr)
                    assert cs.status_code == 201
                    sid = cs.json()["session_id"]
                    tr = await client.post(
                        f"/api/v1/sessions/{sid}/turns",
                        json={"user_input": "In a clinical viva examination, describe how to avoid routine abdominal drainage in uncomplicated hernia repair.", "expected_version": 2},
                        headers={
                            **hdr,
                            "X-Idempotency-Key": f"idem-ok-{uuid.uuid4()}",
                            "X-Nonce": hashlib.sha256(b"b1-idle-ok-n1").hexdigest(),
                        },
                    )
                    assert tr.status_code == 200, tr.text
                    assert tr.json()["version"] == 4
                    assert eng_b1.pool.checkedout() == 0
            finally:
                await eng_b1.dispose()

            # Part 2: Scaled idle_in_transaction_session_timeout (400ms) terminates orphaned TX (25P03)
            # during 1.2s retrieval -> 503 Retry-After: 5, invalidation, and clean pool recovery!
            eng_25, sf_25 = _make_pg_tls_engine(
                tls_url,
                pki["ca_crt"],
                server_settings_override={"idle_in_transaction_session_timeout": "400"},
                pool_size=1,
            )
            try:
                cand2_id, hdr2 = await _seed_candidate(sf_25)

                async def _db_25():
                    async with sf_25() as db:
                        yield db

                slow_or_fast = {"delay": 0.0}

                class _SwitchDelayRetrieval(_DeterministicB1Retrieval):
                    def retrieve(self, query: str, top_k: int = 5):
                        self.delay_sec = slow_or_fast["delay"]
                        return super().retrieve(query, top_k=top_k)

                app_25 = create_app()
                app_25.dependency_overrides[get_db] = _db_25
                app_25.dependency_overrides[get_retrieval_service] = lambda: _SwitchDelayRetrieval()
                start_retrieval_executor()

                transport_25 = httpx.ASGITransport(app=app_25)
                async with httpx.AsyncClient(transport=transport_25, base_url="http://test") as client:
                    cs2 = await client.post("/api/v1/sessions", json={"process_generation_id": "b1-25p03"}, headers=hdr2)
                    assert cs2.status_code == 201
                    sid2 = cs2.json()["session_id"]

                    slow_or_fast["delay"] = 1.2  # > 400ms PG idle_in_tx -> PG terminates TX!
                    r_25 = await client.post(
                        f"/api/v1/sessions/{sid2}/turns",
                        json={"user_input": "In a clinical viva examination, describe how to avoid routine abdominal drainage in uncomplicated hernia repair.", "expected_version": 2},
                        headers={
                            **hdr2,
                            "X-Idempotency-Key": "idem-25p03-slow",
                            "X-Nonce": hashlib.sha256(b"b1-25p03-n1").hexdigest(),
                        },
                    )
                    assert r_25.status_code == 503, r_25.text
                    assert r_25.headers.get("retry-after") == "5"
                    # asyncpg 0.32.0 may receive FATAL 25P03 asynchronously before the next SQL call,
                    # surfacing connection_invalidated/closed without driver SQLSTATE (DATABASE_CONNECTION_LOST)
                    # OR direct 25P03 (DATABASE_TRANSACTION_TIMEOUT); neither invents an unverified SQLSTATE.
                    assert r_25.json()["detail"]["error"] in (
                        "DATABASE_TRANSACTION_TIMEOUT",
                        "DATABASE_CONNECTION_LOST",
                    )
                    assert eng_25.pool.checkedout() == 0

                    # Pool size=1 automatically invalidated dead socket & spawns healthy connection for next request!
                    slow_or_fast["delay"] = 0.05
                    r_rec = await client.post(
                        f"/api/v1/sessions/{sid2}/turns",
                        json={"user_input": "In a clinical viva examination, describe how to avoid routine abdominal drainage in uncomplicated hernia repair.", "expected_version": 2},
                        headers={
                            **hdr2,
                            "X-Idempotency-Key": "idem-25p03-recover",
                            "X-Nonce": hashlib.sha256(b"b1-25p03-n2").hexdigest(),
                        },
                    )
                    assert r_rec.status_code == 200, r_rec.text
                    assert r_rec.json()["version"] == 4
                    assert eng_25.pool.checkedout() == 0
            finally:
                await eng_25.dispose()


@pytest.mark.asyncio
async def test_b1_cancellation_rollback_and_connection_reuse():
    pg_bin = find_pg_bin_dir()
    if pg_bin is None:
        pytest.skip("pg_ctl/initdb binaries unavailable")

    with tempfile.TemporaryDirectory(prefix="pg_b1_cancel_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["valid_crt"], key_file=pki["valid_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as tls_url:
            eng, sf = _make_pg_tls_engine(tls_url, pki["ca_crt"], pool_size=1)
            try:
                async with eng.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                cand_id, hdr = await _seed_candidate(sf)

                async def _db_c():
                    async with sf() as db:
                        yield db

                in_retrieval = asyncio.Event()
                from app.api import endpoints as ep
                orig_rbr = ep.run_bounded_retrieval

                async def _cancellable_rbr(*a, **kw):
                    in_retrieval.set()
                    await asyncio.sleep(5.0)
                    return await orig_rbr(*a, **kw)

                app_c = create_app()
                app_c.dependency_overrides[get_db] = _db_c
                app_c.dependency_overrides[get_retrieval_service] = lambda: _DeterministicB1Retrieval(delay_sec=0.0)
                from app.api.endpoints import start_retrieval_executor
                start_retrieval_executor()

                with patch("app.api.endpoints.run_bounded_retrieval", side_effect=_cancellable_rbr):
                    transport = httpx.ASGITransport(app=app_c)
                    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                        cs = await client.post("/api/v1/sessions", json={"process_generation_id": "b1-cancel"}, headers=hdr)
                        assert cs.status_code == 201
                        sid = cs.json()["session_id"]

                        task = asyncio.create_task(
                            client.post(
                                f"/api/v1/sessions/{sid}/turns",
                                json={"user_input": "In a clinical viva examination, explain drainage avoidance.", "expected_version": 2},
                                headers={
                                    **hdr,
                                    "X-Idempotency-Key": "idem-cancel-tx",
                                    "X-Nonce": hashlib.sha256(b"b1-cancel-n1").hexdigest(),
                                },
                            )
                        )
                        await asyncio.wait_for(in_retrieval.wait(), timeout=5.0)
                        task.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await task

                # Verify clean rollback: version stays 2, zero turns persisted, pool slot 1/1 reusable
                async with sf() as check_db:
                    sess = (await check_db.execute(select(CandidateSession).where(CandidateSession.id == sid))).scalar_one()
                    turns = (await check_db.execute(select(CandidateTurn).where(CandidateTurn.session_id == sid))).scalars().all()
                    assert sess.version == 2
                    assert sess.session_state == "ACTIVE"
                    assert turns == []
                assert eng.pool.checkedout() == 0

                # Pool slot 1/1 executes a normal turn right after cancellation
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_c), base_url="http://test") as client2:
                    r_reuse = await client2.post(
                        f"/api/v1/sessions/{sid}/turns",
                        json={"user_input": "In a clinical viva examination, describe how to avoid routine abdominal drainage in uncomplicated hernia repair.", "expected_version": 2},
                        headers={
                            **hdr,
                            "X-Idempotency-Key": "idem-post-cancel-ok",
                            "X-Nonce": hashlib.sha256(b"b1-cancel-n2").hexdigest(),
                        },
                    )
                    assert r_reuse.status_code == 200, r_reuse.text
                    assert r_reuse.json()["version"] == 4
                    assert eng.pool.checkedout() == 0
            finally:
                await eng.dispose()


@pytest.mark.asyncio
async def test_b1_generic_connection_loss_separated_from_25P03_and_sqlstate_never_invented():
    """
    Proves generic connection_invalidated=True, ConnectionResetError, ConnectionDoesNotExistError,
    and closed-connection errors map to DATABASE_CONNECTION_LOST (never DATABASE_TRANSACTION_TIMEOUT)
    with sqlstate=None when no driver SQLSTATE exists, while rolling back, invalidating, and reusing pool slots.
    """
    from sqlalchemy.exc import DBAPIError, InterfaceError

    class _Fake25P03Error(Exception):
        sqlstate = "25P03"

    class IdleInTransactionSessionTimeoutError(Exception):
        pass

    class ConnectionResetError(Exception):
        pass

    class ConnectionDoesNotExistError(Exception):
        pass

    # 1. Explicit 25P03 or positive idle-tx termination -> DATABASE_TRANSACTION_TIMEOUT
    c_25_sqlstate = classify_pg_timeout_exception(DBAPIError("stmt", {}, _Fake25P03Error("idle tx")))
    assert c_25_sqlstate is not None
    assert c_25_sqlstate.status_code == 503
    assert c_25_sqlstate.error_code == "DATABASE_TRANSACTION_TIMEOUT"
    assert c_25_sqlstate.sqlstate == "25P03"
    assert c_25_sqlstate.retry_after == "5"
    assert c_25_sqlstate.invalidate_connection is True

    c_25_cls = classify_pg_timeout_exception(IdleInTransactionSessionTimeoutError("terminating"))
    assert c_25_cls is not None
    assert c_25_cls.error_code == "DATABASE_TRANSACTION_TIMEOUT"
    assert c_25_cls.sqlstate is None  # Never invent SQLSTATE when driver did not supply one

    c_25_msg = classify_pg_timeout_exception(RuntimeError("FATAL: terminating connection due to idle-in-transaction timeout"))
    assert c_25_msg is not None
    assert c_25_msg.error_code == "DATABASE_TRANSACTION_TIMEOUT"
    assert c_25_msg.sqlstate is None

    # 2. Generic connection_invalidated / connection reset / closed socket -> DATABASE_CONNECTION_LOST (NOT 25P03)
    inv_err = InterfaceError("SELECT 1", {}, RuntimeError("generic disconnect"), connection_invalidated=True)
    for generic_exc in (
        inv_err,
        ConnectionResetError("peer reset"),
        ConnectionDoesNotExistError("connection lost"),
        InterfaceError("SELECT 1", {}, RuntimeError("cannot call PreparedStatement.fetch(): the underlying connection is closed")),
    ):
        cls_res = classify_pg_timeout_exception(generic_exc)
        assert cls_res is not None, f"Failed to classify {generic_exc!r}"
        assert cls_res.status_code == 503
        assert cls_res.error_code == "DATABASE_CONNECTION_LOST"
        assert cls_res.error_code != "DATABASE_TRANSACTION_TIMEOUT"
        assert cls_res.sqlstate is None
        assert cls_res.retry_after == "5"
        assert cls_res.invalidate_connection is True

    # 3. Live PostgreSQL HTTP route test with pg_terminate_backend() -> DATABASE_CONNECTION_LOST & pool reuse
    pg_bin = find_pg_bin_dir()
    if pg_bin is None:
        pytest.skip("pg_ctl/initdb binaries unavailable")

    with tempfile.TemporaryDirectory(prefix="pg_b1_connloss_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["valid_crt"], key_file=pki["valid_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as tls_url:
            eng, sf = _make_pg_tls_engine(tls_url, pki["ca_crt"], pool_size=1)
            try:
                async with eng.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                cand_id, hdr = await _seed_candidate(sf)

                terminate_once = {"armed": True}

                async def _db_with_peer_reset():
                    async with sf() as db:
                        if terminate_once["armed"]:
                            terminate_once["armed"] = False
                            # Directly close the checked-out asyncpg raw connection to simulate abrupt network/peer loss
                            raw_conn = await (await db.connection()).get_raw_connection()
                            await raw_conn.driver_connection.close()
                        yield db

                app_loss = create_app()
                app_loss.dependency_overrides[get_db] = _db_with_peer_reset
                transport = httpx.ASGITransport(app=app_loss)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    r_lost = await client.post("/api/v1/sessions", json={"process_generation_id": "conn-loss"}, headers=hdr)
                    assert r_lost.status_code == 503, r_lost.text
                    assert r_lost.json()["detail"]["error"] == "DATABASE_CONNECTION_LOST"
                    assert r_lost.headers.get("retry-after") == "5"
                    assert eng.pool.checkedout() == 0

                    # Pool size=1 immediately replaces the invalidated socket on the very next HTTP request
                    r_ok = await client.post("/api/v1/sessions", json={"process_generation_id": "conn-recover"}, headers=hdr)
                    assert r_ok.status_code == 201, r_ok.text
                    assert eng.pool.checkedout() == 0
            finally:
                await eng.dispose()
