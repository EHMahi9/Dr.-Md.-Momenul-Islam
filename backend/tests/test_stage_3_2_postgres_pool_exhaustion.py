"""
Stage 3.2-B.4.20 #1E-E PostgreSQL Pool Exhaustion Verification Suite.

Covers:
1. Accepted B1 DB_POOL_TIMEOUT_SEC == 10 and READINESS_DB_TIMEOUT_SEC == 2.5 defaults preserved.
2. Explicit recognition of sqlalchemy.exc.TimeoutError -> HTTP 503 DATABASE_POOL_EXHAUSTED,
   Retry-After: 5, sqlstate=None (never fabricated), invalidate_connection=False.
3. Builtin Python TimeoutError / asyncio.TimeoutError and generic SQLAlchemyError are NOT
   misclassified as DATABASE_POOL_EXHAUSTED; B1 55P03/57014/25P03/DATABASE_CONNECTION_LOST
   classifications remain untouched.
4. Live PostgreSQL 16.2 (`verify-full` TLS) small-pool exhaustion tests through actual FastAPI
   routes (POST /api/v1/sessions, POST /api/v1/sessions/{id}/turns, GET /api/v1/ready):
   - Confirms 503 + DATABASE_POOL_EXHAUSTED + Retry-After: 5 on route exhaustion.
   - Confirms zero automatic retries on non-idempotent POST operations.
   - Confirms sanitized error responses with no DSN/SQL/password/stacktrace leakage.
   - Confirms /api/v1/ready fails bounded (~2.5s) with 503 + Retry-After: 5 and leaves 0 leaked
     background tasks or checked-out connections.
   - Confirms clean recovery (`checkedout() == 0`, 201 / 200 responses) once held connection releases.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
import uuid

import httpx
import pytest
from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.readiness import check_readiness
from app.core.auth import create_candidate_token, get_authenticated_candidate
from app.core.config import (
    DB_POOL_TIMEOUT_SEC,
    READINESS_DB_TIMEOUT_SEC,
    resolve_database_config,
)
from app.core.database import (
    classify_pg_timeout_exception,
    configure_engine_options,
    get_db,
)
from app.main import create_app
from app.models.schema import Base, Candidate
from tests.test_stage_3_2_postgres_tls import (
    create_ephemeral_pki,
    find_pg_bin_dir,
    run_ephemeral_tls_postgres,
)


def _resolve_pg_bin() -> str:
    pg_bin = find_pg_bin_dir()
    if pg_bin is None:
        cand = Path("/tmp/pg_venv/lib/python3.12/site-packages/pgserver/pginstall/bin")
        if (cand / "pg_ctl").is_file() and (cand / "initdb").is_file():
            return str(cand)
        pytest.fail("pg_ctl/initdb binaries are required to validate live PostgreSQL pool exhaustion")
    return pg_bin


def _make_small_pg_tls_engine(
    pg_url: str,
    ca_crt: str,
    *,
    pool_size: int = 1,
    max_overflow: int = 0,
    pool_timeout: float = 0.6,
):
    cfg = resolve_database_config(
        env="production",
        database_url=pg_url,
        db_ssl_mode="verify-full",
        db_ssl_root_cert=ca_crt,
    )
    opts = configure_engine_options(cfg.normalized_url, db_config=cfg)
    opts["pool_size"] = pool_size
    opts["max_overflow"] = max_overflow
    opts["pool_timeout"] = pool_timeout
    eng = create_async_engine(cfg.normalized_url, **opts)
    sf = async_sessionmaker(
        bind=eng,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )
    return eng, sf


def test_b1_pool_defaults_and_strict_pool_timeout_classification():
    assert DB_POOL_TIMEOUT_SEC == 10
    assert READINESS_DB_TIMEOUT_SEC == 2.5

    cfg_dev = resolve_database_config(
        env="development",
        database_url="postgresql+asyncpg://u:p@localhost:5432/app",
    )
    default_opts = configure_engine_options(
        cfg_dev.normalized_url,
        db_config=cfg_dev,
    )
    assert default_opts["pool_timeout"] == 10
    assert default_opts["pool_size"] == 5
    assert default_opts["max_overflow"] == 2

    # Positive identification: sqlalchemy.exc.TimeoutError
    pool_err = SQLAlchemyTimeoutError("QueuePool limit of size 5 overflow 2 reached, connection timed out, timeout 10.00")
    cls_pool = classify_pg_timeout_exception(pool_err)
    assert cls_pool is not None
    assert cls_pool.status_code == 503
    assert cls_pool.error_code == "DATABASE_POOL_EXHAUSTED"
    assert cls_pool.retry_after == "5"
    assert cls_pool.sqlstate is None
    assert cls_pool.invalidate_connection is False

    # Wrapped SQLAlchemy TimeoutError inside an OperationalError / cause chain also recognized
    wrapped = RuntimeError("checkout failure")
    wrapped.__cause__ = pool_err
    cls_wrapped = classify_pg_timeout_exception(wrapped)
    assert cls_wrapped is not None
    assert cls_wrapped.error_code == "DATABASE_POOL_EXHAUSTED"
    assert cls_wrapped.sqlstate is None
    assert cls_wrapped.invalidate_connection is False

    # Negative controls: builtin TimeoutError / asyncio.TimeoutError / generic OperationalError NOT misclassified
    assert classify_pg_timeout_exception(TimeoutError("generic timeout")) is None
    assert classify_pg_timeout_exception(asyncio.TimeoutError()) is None
    assert classify_pg_timeout_exception(OperationalError("SELECT 1", {}, Exception("other error"))) is None

    # Preserved B1 SQLSTATE classifications take precedence
    class _SqlStateExc(Exception):
        def __init__(self, code: str) -> None:
            super().__init__(code)
            self.sqlstate = code

    stmt_err = OperationalError("SELECT 1", {}, _SqlStateExc("57014"))
    assert classify_pg_timeout_exception(stmt_err).error_code == "DATABASE_QUERY_TIMEOUT"


@pytest.mark.asyncio
async def test_live_pg_pool_exhaustion_routes_non_retry_readiness_and_recovery():
    pg_bin = _resolve_pg_bin()
    secret = "pool-exhaustion-test-secret-32-bytes!"

    with tempfile.TemporaryDirectory(prefix="pg_pool_exhaust_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["valid_crt"], key_file=pki["valid_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as tls_url:
            eng, sf = _make_small_pg_tls_engine(
                tls_url,
                pki["ca_crt"],
                pool_size=1,
                max_overflow=0,
                pool_timeout=0.5,
            )
            try:
                async with eng.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)

                cand_id = str(uuid.uuid4())
                ext_id = f"cand-pool-{uuid.uuid4().hex[:8]}"
                now = datetime.now(timezone.utc)
                cand_obj = Candidate(id=cand_id, external_id=ext_id, status="ACTIVE", created_at=now)
                async with sf() as seed_db:
                    seed_db.add(cand_obj)
                    await seed_db.commit()

                # Seed 1 active session via normal pool before saturating
                token = create_candidate_token(cand_id, exp_sec=3600, secret=secret)
                hdr = {"Authorization": f"Bearer {token}", "X-Nonce": uuid.uuid4().hex}

                checkout_calls = 0
                pool_get_attempts = 0
                orig_do_get = eng.sync_engine.pool._do_get

                def _counted_do_get():
                    nonlocal pool_get_attempts
                    pool_get_attempts += 1
                    return orig_do_get()

                eng.sync_engine.pool._do_get = _counted_do_get

                async def _tracked_get_db():
                    nonlocal checkout_calls
                    checkout_calls += 1
                    async with sf() as db:
                        yield db

                app_test = create_app()
                app_test.dependency_overrides[get_db] = _tracked_get_db

                @app_test.get("/__test_global_pool_exhaustion")
                async def _global_handler_probe(db: AsyncSession = Depends(get_db)):
                    await db.execute(text("SELECT 1"))
                    return {"ok": True}

                transport = httpx.ASGITransport(app=app_test)

                data_dir = BACKEND_DIR / "app" / "data"
                manifest_p = str(data_dir / "dr_momenul_surgical_corpus_manifest.json")
                embeddings_p = str(data_dir / "dr_momenul_surgical_embeddings.npy")

                with (
                    patch.dict(os.environ, {"VIVA_AUTH_SECRET": secret, "ENVIRONMENT": "development"}),
                    patch("app.core.database.async_session_factory", sf),
                    patch("app.api.endpoints.get_retrieval_service", return_value=SimpleNamespace(get_chunk_count=lambda: 119)),
                    patch("app.api.endpoints.is_retrieval_executor_ready", return_value=True),
                ):
                    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                        # 1. Create a real viva session while pool has capacity
                        r_create = await client.post(
                            "/api/v1/sessions",
                            json={"process_generation_id": "pool-init"},
                            headers={**hdr, "X-Idempotency-Key": uuid.uuid4().hex},
                        )
                        assert r_create.status_code == 201, r_create.text
                        session_id = r_create.json()["session_id"]
                        assert eng.pool.checkedout() == 0

                        # 2. Saturate the single pool connection (pool_size=1, max_overflow=0)
                        async with eng.connect() as held_conn:
                            await held_conn.execute(text("SELECT 1"))
                            assert eng.pool.checkedout() == 1

                            # 2a. Auth path: non-idempotent POST /sessions -> fails once with 503 DATABASE_POOL_EXHAUSTED, ZERO retries
                            calls_before_post = checkout_calls
                            gets_before_post = pool_get_attempts
                            r_sat_post = await client.post(
                                "/api/v1/sessions",
                                json={"process_generation_id": "pool-exhaust-post"},
                                headers={"Authorization": f"Bearer {token}", "X-Nonce": uuid.uuid4().hex},
                            )
                            assert checkout_calls - calls_before_post == 1, "Non-idempotent POST must never auto-retry on pool exhaustion"
                            assert pool_get_attempts - gets_before_post == 1
                            assert r_sat_post.status_code == 503, r_sat_post.text
                            assert r_sat_post.headers.get("retry-after") == "5"
                            body_post = r_sat_post.json()
                            assert body_post["detail"]["error"] == "DATABASE_POOL_EXHAUSTED"
                            assert "postgres" not in r_sat_post.text.lower()
                            assert "queuepool" not in r_sat_post.text.lower()

                            # 2b. Auth path on valid POST /turns (with expected_version + X-Nonce) -> 503 DATABASE_POOL_EXHAUSTED + Retry-After: 5
                            calls_before_turn = checkout_calls
                            gets_before_turn = pool_get_attempts
                            r_sat_turn = await client.post(
                                f"/api/v1/sessions/{session_id}/turns",
                                json={"user_input": "Post-op drain fever", "expected_version": 1},
                                headers={
                                    "Authorization": f"Bearer {token}",
                                    "X-Nonce": uuid.uuid4().hex,
                                    "X-Idempotency-Key": uuid.uuid4().hex,
                                },
                            )
                            assert checkout_calls - calls_before_turn == 1
                            assert pool_get_attempts - gets_before_turn == 1
                            assert r_sat_turn.status_code == 503, r_sat_turn.text
                            assert r_sat_turn.headers.get("retry-after") == "5"
                            assert r_sat_turn.json()["detail"]["error"] == "DATABASE_POOL_EXHAUSTED"

                            # 2b-route. Route-body handler path (_handle_viva_db_exception) exercised independently of auth
                            app_test.dependency_overrides[get_authenticated_candidate] = lambda: cand_obj
                            try:
                                gets_before_route_sess = pool_get_attempts
                                r_route_sess = await client.post(
                                    "/api/v1/sessions",
                                    json={"process_generation_id": "pool-exhaust-route-body"},
                                    headers={"Authorization": f"Bearer {token}", "X-Nonce": uuid.uuid4().hex},
                                )
                                assert pool_get_attempts - gets_before_route_sess == 1
                                assert r_route_sess.status_code == 503, r_route_sess.text
                                assert r_route_sess.headers.get("retry-after") == "5"
                                assert r_route_sess.json()["detail"]["error"] == "DATABASE_POOL_EXHAUSTED"

                                gets_before_route_turn = pool_get_attempts
                                r_route_turn = await client.post(
                                    f"/api/v1/sessions/{session_id}/turns",
                                    json={"user_input": "Post-op drain fever", "expected_version": 1},
                                    headers={
                                        "Authorization": f"Bearer {token}",
                                        "X-Nonce": uuid.uuid4().hex,
                                        "X-Idempotency-Key": uuid.uuid4().hex,
                                    },
                                )
                                assert pool_get_attempts - gets_before_route_turn == 1
                                assert r_route_turn.status_code == 503, r_route_turn.text
                                assert r_route_turn.headers.get("retry-after") == "5"
                                assert r_route_turn.json()["detail"]["error"] == "DATABASE_POOL_EXHAUSTED"
                            finally:
                                app_test.dependency_overrides.pop(get_authenticated_candidate, None)

                            # 2b-global. Global SQLAlchemyError handler path (main.py) exercised independently
                            gets_before_global = pool_get_attempts
                            r_global = await client.get("/__test_global_pool_exhaustion")
                            assert pool_get_attempts - gets_before_global == 1
                            assert r_global.status_code == 503, r_global.text
                            assert r_global.headers.get("retry-after") == "5"
                            assert r_global.json()["detail"]["error"] == "DATABASE_POOL_EXHAUSTED"
                            assert "queuepool" not in r_global.text.lower()

                            # 2b-bis. Concurrent burst via asyncio.gather (4 parallel requests exhausting pool)
                            calls_before_burst = checkout_calls
                            burst_resps = await asyncio.gather(
                                *(
                                    client.post(
                                        "/api/v1/sessions",
                                        json={"process_generation_id": f"burst-{i}"},
                                        headers={
                                            "Authorization": f"Bearer {token}",
                                            "X-Nonce": uuid.uuid4().hex,
                                        },
                                    )
                                    for i in range(4)
                                )
                            )
                            assert checkout_calls - calls_before_burst == 4
                            for br in burst_resps:
                                assert br.status_code == 503
                                assert br.headers.get("retry-after") == "5"
                                assert br.json()["detail"]["error"] == "DATABASE_POOL_EXHAUSTED"

                            # 2c-1. GET /api/v1/ready when SQLAlchemy QueuePool exhaustion occurs (< READINESS_DB_TIMEOUT_SEC)
                            #       carries error="DATABASE_POOL_EXHAUSTED", Retry-After: 5, and preserves all 7 checks.
                            r_ready_exhaust = await client.get("/api/v1/ready")
                            assert r_ready_exhaust.status_code == 503
                            assert r_ready_exhaust.headers.get("retry-after") == "5"
                            ready_exhaust_body = r_ready_exhaust.json()
                            assert ready_exhaust_body["status"] == "unhealthy"
                            assert ready_exhaust_body["error"] == "DATABASE_POOL_EXHAUSTED"
                            assert ready_exhaust_body["checks"]["database"] is False
                            assert set(ready_exhaust_body["checks"].keys()) == {
                                "database", "manifest", "embeddings", "secrets", "retrieval", "generation", "viva_turns"
                            }

                            # 2c-2. GET /api/v1/ready with pool_timeout=10.0 fails bounded at ~2.5s probe deadline
                            #       (distinct from SQLAlchemyTimeoutError / DATABASE_POOL_EXHAUSTED), with 0 orphan tasks.
                            eng_10s, sf_10s = _make_small_pg_tls_engine(
                                tls_url, pki["ca_crt"], pool_size=1, max_overflow=0, pool_timeout=10.0
                            )
                            try:
                                async with eng_10s.connect() as held_10s:
                                    await held_10s.execute(text("SELECT 1"))
                                    tasks_before = len(asyncio.all_tasks())
                                    t0 = time.monotonic()
                                    with patch("app.core.database.async_session_factory", sf_10s):
                                        r_ready_sat = await client.get("/api/v1/ready")
                                    elapsed = time.monotonic() - t0
                                    tasks_after = len(asyncio.all_tasks())

                                    assert r_ready_sat.status_code == 503
                                    assert r_ready_sat.headers.get("retry-after") is None
                                    sat_body = r_ready_sat.json()
                                    assert sat_body["checks"]["database"] is False
                                    assert sat_body["status"] == "unhealthy"
                                    assert sat_body.get("error") is None
                                    assert elapsed < 5.0, f"Readiness probe must fail well below DB_POOL_TIMEOUT_SEC=10s (took {elapsed:.2f}s)"
                                    assert tasks_after <= tasks_before, "Readiness timeout must not leave background tasks behind"
                                assert eng_10s.pool.checkedout() == 0
                            finally:
                                await eng_10s.dispose()

                        # 3. Held connection released -> pool recovers immediately with 0 leaked connections
                        assert eng.pool.checkedout() == 0

                        # 3a. Post-checkout readiness timeout (SELECT pg_sleep(3) exceeding probe deadline):
                        #     proves bounded fail-fast, 0 leaked tasks, and clean return of the checked-out PG connection.
                        orig_execute = AsyncSession.execute

                        async def _slow_select1(self, statement, *args, **kwargs):
                            if str(statement).strip() == "SELECT 1":
                                return await orig_execute(self, text("SELECT pg_sleep(3)"), *args, **kwargs)
                            return await orig_execute(self, statement, *args, **kwargs)

                        tasks_before_post = len(asyncio.all_tasks())
                        t_post0 = time.monotonic()
                        with (
                            patch("app.core.config.READINESS_DB_TIMEOUT_SEC", 0.4),
                            patch.object(AsyncSession, "execute", _slow_select1),
                        ):
                            r_ready_post_timeout = await client.get("/api/v1/ready")
                        elapsed_post = time.monotonic() - t_post0
                        tasks_after_post = len(asyncio.all_tasks())
                        assert r_ready_post_timeout.status_code == 503
                        assert r_ready_post_timeout.headers.get("retry-after") is None
                        post_body = r_ready_post_timeout.json()
                        assert post_body["status"] == "unhealthy"
                        assert post_body["checks"]["database"] is False
                        assert post_body.get("error") is None
                        assert elapsed_post < 2.0, f"Post-checkout readiness timeout took too long ({elapsed_post:.2f}s)"
                        assert tasks_after_post <= tasks_before_post
                        assert eng.pool.checkedout() == 0

                        r_ready_ok = await client.get("/api/v1/ready")
                        assert r_ready_ok.status_code == 200, r_ready_ok.text
                        assert r_ready_ok.json()["checks"]["database"] is True

                        r_recover = await client.post(
                            "/api/v1/sessions",
                            json={"process_generation_id": "pool-recover-ok"},
                            headers={"Authorization": f"Bearer {token}", "X-Nonce": uuid.uuid4().hex},
                        )
                        assert r_recover.status_code == 201, r_recover.text
                        assert eng.pool.checkedout() == 0

                        # Direct check_readiness() bounded timeout sanity check
                        async with sf() as s_ok:
                            ok, rep = await check_readiness(s_ok, manifest_p, embeddings_p, retrieval_ready=True, db_timeout_sec=2.5)
                            assert ok is True
                            assert rep["checks"]["database"] is True
            finally:
                await eng.dispose()


@pytest.mark.asyncio
async def test_unrelated_readiness_exception_has_no_database_retry_after():
    app_test = create_app()
    transport = httpx.ASGITransport(app=app_test)

    with (
        patch("app.api.endpoints.is_retrieval_executor_ready", return_value=False),
        patch(
            "app.core.database.async_session_factory",
            side_effect=RuntimeError("unrelated readiness failure"),
        ),
    ):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/v1/ready")

    assert response.status_code == 503
    assert response.headers.get("retry-after") is None
    assert response.json()["checks"]["database"] is False
    assert response.json().get("error") is None
    assert "unrelated readiness failure" not in response.text


@pytest.mark.asyncio
async def test_check_readiness_unrelated_operational_error_has_no_retry_after():
    app_test = create_app()
    transport = httpx.ASGITransport(app=app_test)

    class _FailSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def execute(self, *_args, **_kwargs):
            raise OperationalError("SELECT 1", {}, Exception("unrelated operational error"))

    with (
        patch("app.api.endpoints.is_retrieval_executor_ready", return_value=False),
        patch("app.core.database.async_session_factory", return_value=_FailSession()),
    ):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/v1/ready")

    assert response.status_code == 503
    assert response.headers.get("retry-after") is None
    body = response.json()
    assert body["checks"]["database"] is False
    assert body.get("error") is None
    assert "unrelated operational error" not in response.text
