"""
STAGE 3.2-B.4.20 PACKAGE 6: Live PostgreSQL Integration & Gate 3.2-C Evidence Suite.

Executes real PostgreSQL (postgresql+asyncpg://) verification covering:
1. Live schema state, column defaults, CHECK constraints, and engine pooling configuration.
2. Live PostgreSQL ensure_schema_upgrades() migrations and fail-closed invariants.
3. Production ENVIRONMENT=production PostgreSQL URL normalization and init_db() startup.
4. Transaction boundaries, INSERT ... ON CONFLICT DO NOTHING collision safety, and CancelledError rollbacks.
5. Multi-process (spawn) PostgreSQL concurrency, SELECT ... FOR UPDATE locking, lease fencing, and zombie blocking.
6. Candidate ownership authorization and SQL-level conditional delete atomicity (CASCADE / SET NULL).
7. Full FastAPI HTTP viva lifecycle, replay, resume, timeout persistence, and purge atomicity over PostgreSQL.
"""

import asyncio
import hashlib
import multiprocessing
import os
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, urlunparse

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

try:
    from app.core.auth import create_candidate_token
    from app.core.database import (
        Base,
        configure_engine_options,
        ensure_schema_upgrades,
        get_db,
    )
    from app.main import app
    from app.models.schema import (
        Candidate,
        CandidateSession,
        CandidateTurn,
        EmergencyAudit,
        Evaluation,
        IdempotencyRecord,
        NonceLedger,
    )
    from app.services.idempotency_service import (
        IdempotencyConflictError,
        acquire_or_query_lease,
        acquire_or_query_lease_in_tx,
        check_and_register_nonce,
        check_and_register_nonce_in_tx,
        cleanup_expired_idempotency_records,
        cleanup_expired_nonces,
        finalize_idempotency_in_tx,
    )
    from app.services.session_service import (
        OptimisticLockError,
        SessionTimeoutError,
        UnauthorizedSessionError,
        activate_session,
        advance_turn_atomic,
        create_session,
        delete_session_atomic,
        finalize_turn_atomic,
        intercept_personal_request_pre_turn,
        pause_safety_hold_atomic,
        purge_expired_sessions_atomic,
        resume_session_atomic,
    )
except ImportError:
    from backend.app.core.auth import create_candidate_token
    from backend.app.core.database import (
        Base,
        configure_engine_options,
        ensure_schema_upgrades,
        get_db,
    )
    from backend.app.main import app
    from backend.app.models.schema import (
        Candidate,
        CandidateSession,
        CandidateTurn,
        EmergencyAudit,
        Evaluation,
        IdempotencyRecord,
        NonceLedger,
    )
    from backend.app.services.idempotency_service import (
        IdempotencyConflictError,
        acquire_or_query_lease,
        acquire_or_query_lease_in_tx,
        check_and_register_nonce,
        check_and_register_nonce_in_tx,
        cleanup_expired_idempotency_records,
        cleanup_expired_nonces,
        finalize_idempotency_in_tx,
    )
    from backend.app.services.session_service import (
        OptimisticLockError,
        SessionTimeoutError,
        UnauthorizedSessionError,
        activate_session,
        advance_turn_atomic,
        create_session,
        delete_session_atomic,
        finalize_turn_atomic,
        intercept_personal_request_pre_turn,
        pause_safety_hold_atomic,
        purge_expired_sessions_atomic,
        resume_session_atomic,
    )

from tests.integration._pg_concurrency_workers import (
    worker_advance_turn_race,
    worker_lease_claim_race,
    worker_nonce_race,
)


def _normalize_pg_asyncpg_url(raw_url: str) -> str:
    if raw_url.startswith("postgresql://"):
        return raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql+asyncpg://", 1)
    return raw_url


def _replace_db_name(pg_url: str, db_name: str) -> str:
    parsed = urlparse(pg_url)
    return urlunparse(parsed._replace(path=f"/{db_name}"))


def _get_live_pg_admin_url() -> str:
    raw = os.getenv("LIVE_POSTGRES_URL", "").strip()
    require_pg = os.getenv("REQUIRE_LIVE_POSTGRES", "0") == "1"
    if not raw:
        if require_pg:
            pytest.fail("REQUIRE_LIVE_POSTGRES=1 is set but LIVE_POSTGRES_URL is missing")
        pytest.skip("LIVE_POSTGRES_URL not configured; skipping live PostgreSQL test")
    return _normalize_pg_asyncpg_url(raw)


async def _create_isolated_pg_db(admin_url: str, *, initialize_orm: bool) -> tuple[str, str]:
    db_name = f"pkg6_{uuid.uuid4().hex[:12]}"
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT", echo=False)
    try:
        async with admin_engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    finally:
        await admin_engine.dispose()

    test_url = _replace_db_name(admin_url, db_name)
    if initialize_orm:
        eng = create_async_engine(test_url, **configure_engine_options(test_url))
        try:
            async with eng.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                await conn.run_sync(ensure_schema_upgrades)
        finally:
            await eng.dispose()
    return db_name, test_url


async def _drop_isolated_pg_db(admin_url: str, db_name: str) -> None:
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT", echo=False)
    try:
        async with admin_engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
    finally:
        await admin_engine.dispose()


@pytest_asyncio.fixture
async def pg_db():
    admin_url = _get_live_pg_admin_url()
    db_name, db_url = await _create_isolated_pg_db(admin_url, initialize_orm=True)
    engine = create_async_engine(db_url, **configure_engine_options(db_url))
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield session_factory, engine, db_url
    finally:
        await engine.dispose()
        await _drop_isolated_pg_db(admin_url, db_name)


@pytest_asyncio.fixture
async def pg_empty_db():
    admin_url = _get_live_pg_admin_url()
    db_name, db_url = await _create_isolated_pg_db(admin_url, initialize_orm=False)
    engine = create_async_engine(db_url, **configure_engine_options(db_url))
    try:
        yield engine, db_url
    finally:
        await engine.dispose()
        await _drop_isolated_pg_db(admin_url, db_name)


def _run_spawn_workers(target_fn, worker_args_list):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(len(worker_args_list))
    out_q = ctx.Queue()
    procs = [
        ctx.Process(target=target_fn, args=(*w_args[:1], barrier, *w_args[1:], out_q))
        for w_args in worker_args_list
    ]
    for p in procs:
        p.start()
    results = []
    for _ in procs:
        results.append(out_q.get(timeout=30))
    for p in procs:
        p.join(timeout=15)
        assert p.exitcode == 0, f"Worker exited abnormally with code {p.exitcode}"
    return results


@pytest.mark.asyncio
async def test_pg_live_schema_constraints_and_engine_options(pg_db):
    from app.core.config import (
        DB_COMMAND_TIMEOUT_SEC,
        DB_CONNECT_TIMEOUT_SEC,
        DB_POOL_TIMEOUT_SEC,
        PG_IDLE_IN_TX_TIMEOUT_MS,
        PG_LOCK_TIMEOUT_MS,
        PG_STATEMENT_TIMEOUT_MS,
    )

    session_factory, engine, db_url = pg_db
    opts = configure_engine_options(db_url)
    assert opts["pool_pre_ping"] is True
    assert opts["pool_size"] >= 1
    assert opts["max_overflow"] >= 0
    assert opts["pool_timeout"] == DB_POOL_TIMEOUT_SEC
    assert opts["connect_args"]["timeout"] == DB_CONNECT_TIMEOUT_SEC
    assert opts["connect_args"]["command_timeout"] == DB_COMMAND_TIMEOUT_SEC
    assert opts["connect_args"]["server_settings"] == {
        "statement_timeout": str(PG_STATEMENT_TIMEOUT_MS),
        "lock_timeout": str(PG_LOCK_TIMEOUT_MS),
        "idle_in_transaction_session_timeout": str(PG_IDLE_IN_TX_TIMEOUT_MS),
    }

    async with engine.connect() as conn:
        pg_version = (await conn.execute(text("SELECT version()"))).scalar_one()
        assert "PostgreSQL" in pg_version

        col_info = (
            await conn.execute(
                text(
                    "SELECT is_nullable, column_default, data_type "
                    "FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = 'candidate_sessions' "
                    "AND column_name = 'idle_ttl_sec'"
                )
            )
        ).one()
        assert col_info.is_nullable == "NO"
        assert "900" in str(col_info.column_default)
        assert "int" in col_info.data_type.lower()

        chk_def = (
            await conn.execute(
                text(
                    "SELECT pg_get_constraintdef(c.oid) "
                    "FROM pg_constraint c "
                    "JOIN pg_class t ON t.oid = c.conrelid "
                    "JOIN pg_namespace n ON n.oid = t.relnamespace "
                    "WHERE t.relname = 'candidate_sessions' "
                    "AND n.nspname = current_schema() "
                    "AND c.contype = 'c' "
                    "AND c.conname = 'chk_candidate_session_idle_ttl_positive'"
                )
            )
        ).scalar_one()
        assert "idle_ttl_sec" in chk_def and "> 0" in chk_def

        fks = (
            await conn.execute(
                text(
                    "SELECT conname, pg_get_constraintdef(oid) AS defn "
                    "FROM pg_constraint "
                    "WHERE contype = 'f' "
                    "AND connamespace = (SELECT oid FROM pg_namespace WHERE nspname = current_schema())"
                )
            )
        ).fetchall()
        fk_defs = " | ".join(r.defn for r in fks)
        assert "ON DELETE CASCADE" in fk_defs
        assert "ON DELETE SET NULL" in fk_defs

    # Verify PostgreSQL physically enforces chk_candidate_session_idle_ttl_positive <= 0
    async with session_factory() as db:
        cand_id = str(uuid.uuid4())
        db.add(Candidate(id=cand_id, external_id=f"pg-chk-{cand_id[:6]}", status="ACTIVE"))
        await db.commit()

        now = datetime.now(timezone.utc)
        db.add(
            CandidateSession(
                id=str(uuid.uuid4()),
                candidate_id=cand_id,
                session_state="ACTIVE",
                turn_counter=0,
                process_generation_id="gen-chk",
                version=1,
                created_at=now,
                expires_at=now + timedelta(hours=1),
                last_activity_at=now,
                idle_ttl_sec=0,
            )
        )
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()


@pytest.mark.asyncio
async def test_pg_live_migrations_and_fail_closed_invariants(pg_empty_db):
    engine, _ = pg_empty_db

    # 1. Pre-Package-5 legacy PostgreSQL table missing idle_ttl_sec -> upgrades idempotently
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE candidate_sessions (
                    id VARCHAR(36) PRIMARY KEY,
                    candidate_id VARCHAR(36) NOT NULL,
                    session_state VARCHAR(32) NOT NULL DEFAULT 'CREATED',
                    turn_counter INTEGER NOT NULL DEFAULT 0,
                    process_generation_id VARCHAR(36) NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    expires_at TIMESTAMPTZ NOT NULL DEFAULT NOW() + INTERVAL '2 hours',
                    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
        )
        await conn.execute(
            text(
                "INSERT INTO candidate_sessions (id, candidate_id, process_generation_id) "
                "VALUES ('legacy-pg-1', 'cand-legacy-1', 'gen-legacy')"
            )
        )
        await conn.run_sync(ensure_schema_upgrades)
        # Re-run to verify strict idempotency on live PostgreSQL
        await conn.run_sync(ensure_schema_upgrades)

        val = (
            await conn.execute(
                text("SELECT idle_ttl_sec FROM candidate_sessions WHERE id = 'legacy-pg-1'")
            )
        ).scalar_one()
        assert val == 900

        col_info = (
            await conn.execute(
                text(
                    "SELECT is_nullable, column_default FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = 'candidate_sessions' AND column_name = 'idle_ttl_sec'"
                )
            )
        ).one()
        assert col_info.is_nullable == "NO"
        assert "900" in str(col_info.column_default)

    # 2. Pre-existing nullable column without default/CHECK + NULL row -> repairs NULL -> 900, DEFAULT, NOT NULL, CHECK
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE candidate_sessions"))
        await conn.execute(
            text(
                """
                CREATE TABLE candidate_sessions (
                    id VARCHAR(36) PRIMARY KEY,
                    candidate_id VARCHAR(36) NOT NULL,
                    idle_ttl_sec INTEGER NULL
                )
                """
            )
        )
        await conn.execute(
            text("INSERT INTO candidate_sessions (id, candidate_id, idle_ttl_sec) VALUES ('r-null', 'c1', NULL), ('r-ok', 'c2', 420)")
        )
        await conn.run_sync(ensure_schema_upgrades)
        rows = {
            r[0]: r[1]
            for r in (await conn.execute(text("SELECT id, idle_ttl_sec FROM candidate_sessions"))).fetchall()
        }
        assert rows == {"r-null": 900, "r-ok": 420}

        col_meta = (
            await conn.execute(
                text(
                    "SELECT is_nullable, column_default FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = 'candidate_sessions' AND column_name = 'idle_ttl_sec'"
                )
            )
        ).one()
        assert col_meta.is_nullable == "NO"
        assert "900" in str(col_meta.column_default)

    # 3. Same-name invalid CHECK constraint -> fails closed with SCHEMA_MIGRATION_ERROR
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE candidate_sessions"))
        await conn.execute(
            text(
                """
                CREATE TABLE candidate_sessions (
                    id VARCHAR(36) PRIMARY KEY,
                    candidate_id VARCHAR(36) NOT NULL,
                    idle_ttl_sec INTEGER NOT NULL DEFAULT 900,
                    CONSTRAINT chk_candidate_session_idle_ttl_positive CHECK (idle_ttl_sec >= 0)
                )
                """
            )
        )
        with pytest.raises(RuntimeError, match="SCHEMA_MIGRATION_ERROR"):
            await conn.run_sync(ensure_schema_upgrades)

    # 4. Pre-existing non-positive row -> fails closed with SCHEMA_MIGRATION_ERROR
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE candidate_sessions"))
        await conn.execute(
            text(
                """
                CREATE TABLE candidate_sessions (
                    id VARCHAR(36) PRIMARY KEY,
                    candidate_id VARCHAR(36) NOT NULL,
                    idle_ttl_sec INTEGER NOT NULL DEFAULT 900
                )
                """
            )
        )
        await conn.execute(
            text("INSERT INTO candidate_sessions (id, candidate_id, idle_ttl_sec) VALUES ('r-bad', 'c1', 0)")
        )
        with pytest.raises(RuntimeError, match="SCHEMA_MIGRATION_ERROR"):
            await conn.run_sync(ensure_schema_upgrades)


@pytest.mark.asyncio
async def test_pg_live_production_env_normalization_and_init_db(pg_empty_db):
    engine, asyncpg_url = pg_empty_db
    raw_pg_url = asyncpg_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    backend_dir = str(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

    # 1. Production mode must fail closed on SQLite
    env_sqlite = os.environ.copy()
    env_sqlite["ENVIRONMENT"] = "production"
    env_sqlite["DATABASE_URL"] = "sqlite+aiosqlite:///./forbidden.db"
    env_sqlite["PYTHONPATH"] = backend_dir
    bad_proc = subprocess.run(
        [sys.executable, "-c", "import app.core.database"],
        env=env_sqlite,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert bad_proc.returncode != 0
    assert "SQLite/in-memory database is strictly prohibited in production" in bad_proc.stderr

    # 2. Production mode with postgresql:// + verify-full TLS + custom CA normalizes to postgresql+asyncpg://
    #    and executes init_db() cleanly against an ephemeral TLS-enabled PostgreSQL instance
    from tests.test_stage_3_2_postgres_tls import (
        create_ephemeral_pki,
        find_pg_bin_dir,
        run_ephemeral_tls_postgres,
    )

    pg_bin_dir = find_pg_bin_dir()
    if pg_bin_dir is None:
        pytest.fail("pg_ctl/initdb binaries are required to validate live production TLS PostgreSQL startup")

    with tempfile.TemporaryDirectory(prefix="pkg6_prod_tls_") as tmp_dir:
        pki = create_ephemeral_pki(tmp_dir)
        with run_ephemeral_tls_postgres(
            pg_bin_dir,
            tmp_dir,
            cert_file=pki["valid_crt"],
            key_file=pki["valid_key"],
            ca_file=pki["ca_crt"],
            ssl_on=True,
        ) as tls_pg_url:
            env_prod = os.environ.copy()
            env_prod["ENVIRONMENT"] = "production"
            env_prod["DATABASE_URL"] = tls_pg_url
            env_prod["DB_SSL_MODE"] = "verify-full"
            env_prod["DB_SSL_ROOT_CERT"] = pki["ca_crt"]
            env_prod["PYTHONPATH"] = backend_dir
            # 2a. Production startup on empty/unmigrated DB MUST fail closed (no silent create_all in prod)
            unmigrated_proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import asyncio, app.core.database as d\n"
                        "assert d.DATABASE_URL.startswith('postgresql+asyncpg://'), d.DATABASE_URL\n"
                        "assert 'sslmode' not in d.DATABASE_URL\n"
                        "assert d.get_database_tls_mode() == 'verify-full'\n"
                        "try:\n"
                        "    asyncio.run(d.init_db())\n"
                        "finally:\n"
                        "    asyncio.run(d.engine.dispose())\n"
                    ),
                ],
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert unmigrated_proc.returncode != 0
            assert "SCHEMA_MIGRATION_ERROR" in unmigrated_proc.stderr

            # 2b. Run Alembic upgrade head in production mode with verify-full TLS, then init_db() passes
            upgrade_proc = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
                cwd=backend_dir,
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert upgrade_proc.returncode == 0, f"stderr={upgrade_proc.stderr} stdout={upgrade_proc.stdout}"

            good_proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import asyncio, app.core.database as d\n"
                        "assert d.DATABASE_URL.startswith('postgresql+asyncpg://'), d.DATABASE_URL\n"
                        "assert 'sslmode' not in d.DATABASE_URL\n"
                        "assert d.get_database_tls_mode() == 'verify-full'\n"
                        "asyncio.run(d.init_db())\n"
                        "asyncio.run(d.engine.dispose())\n"
                        "print('PROD_INIT_DB_OK')"
                    ),
                ],
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert good_proc.returncode == 0, f"stderr={good_proc.stderr} stdout={good_proc.stdout}"
            assert "PROD_INIT_DB_OK" in good_proc.stdout

            # Verify created tables on the live TLS server directly via verify-full engine
            from app.core.config import resolve_database_config
            prod_cfg = resolve_database_config(
                env="production",
                database_url=tls_pg_url,
                db_ssl_mode="verify-full",
                db_ssl_root_cert=pki["ca_crt"],
            )
            tls_engine = create_async_engine(
                prod_cfg.normalized_url,
                **configure_engine_options(prod_cfg.normalized_url, db_config=prod_cfg),
            )
            try:
                async with tls_engine.connect() as conn:
                    tables = {
                        r[0]
                        for r in (
                            await conn.execute(
                                text(
                                    "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
                                )
                            )
                        ).fetchall()
                    }
                    assert {
                        "candidates",
                        "candidate_sessions",
                        "candidate_turns",
                        "evaluations",
                        "emergency_audits",
                        "idempotency_records",
                        "nonce_ledger",
                    }.issubset(tables)
            finally:
                await tls_engine.dispose()

    # 3. Also verify legacy plain pg_empty_db schema init in non-production fixture
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(ensure_schema_upgrades)


@pytest.mark.asyncio
async def test_pg_live_transaction_boundaries_collisions_and_cancel_rollback(pg_db):
    session_factory, _, _ = pg_db
    cand_id = str(uuid.uuid4())
    dup_nonce = hashlib.sha256(b"pg-tx-dup-nonce").hexdigest()
    dup_idem = f"pg-tx-idem-{uuid.uuid4().hex[:8]}"

    async with session_factory() as db:
        db.add(Candidate(id=cand_id, external_id=f"ext-tx-{cand_id[:6]}", status="ACTIVE"))
        await db.commit()

    # Pre-seed nonce & COMPLETED idempotency record
    async with session_factory() as db:
        await check_and_register_nonce(db, cand_id, dup_nonce)
        _, _, ep, tok, rec_id = await acquire_or_query_lease(
            db, cand_id, "/api/v1/viva/turn", "SUBMIT_TURN", dup_idem, {"msg": "ok"}
        )
        await finalize_idempotency_in_tx(db, rec_id, tok, ep, {"ok": True})
        await db.commit()

    # 1. Duplicate nonce collision in tx does NOT rollback unrelated pending session write
    async with session_factory() as db:
        surviving_sess_1 = str(uuid.uuid4())
        await create_session(
            db,
            cand_id,
            "gen-tx-survive-1",
            commit=False,
            session_id=surviving_sess_1,
        )
        with pytest.raises(IdempotencyConflictError) as exc_nonce:
            await check_and_register_nonce_in_tx(db, cand_id, dup_nonce)
        assert exc_nonce.value.code == "NONCE_REPLAY_ATTACK"
        await db.commit()

    async with session_factory() as db:
        row1 = (await db.execute(select(CandidateSession).where(CandidateSession.id == surviving_sess_1))).scalar_one_or_none()
        assert row1 is not None

    # 2. Existing lease collision in tx does NOT rollback unrelated pending session write
    async with session_factory() as db:
        surviving_sess_2 = str(uuid.uuid4())
        await create_session(
            db,
            cand_id,
            "gen-tx-survive-2",
            commit=False,
            session_id=surviving_sess_2,
        )
        status, cached, _, _, _ = await acquire_or_query_lease_in_tx(
            db, cand_id, "/api/v1/viva/turn", "SUBMIT_TURN", dup_idem, {"msg": "ok"}
        )
        assert status == "COMPLETED"
        assert cached == {"ok": True}
        await db.commit()

    async with session_factory() as db:
        row2 = (await db.execute(select(CandidateSession).where(CandidateSession.id == surviving_sess_2))).scalar_one_or_none()
        assert row2 is not None

    # 3. CancelledError during active PostgreSQL transaction rolls back cleanly with no partial writes
    aborted_sess_id = str(uuid.uuid4())
    aborted_nonce = hashlib.sha256(b"pg-cancel-nonce").hexdigest()

    async def _cancelled_work():
        async with session_factory() as db:
            try:
                await create_session(db, cand_id, "gen-cancel", commit=False, session_id=aborted_sess_id)
                await check_and_register_nonce_in_tx(db, cand_id, aborted_nonce)
                await db.flush()
                raise asyncio.CancelledError()
            except BaseException:
                await db.rollback()
                raise

    with pytest.raises(asyncio.CancelledError):
        await _cancelled_work()

    async with session_factory() as db:
        assert (await db.execute(select(CandidateSession).where(CandidateSession.id == aborted_sess_id))).scalar_one_or_none() is None
        assert (await db.execute(select(NonceLedger).where(NonceLedger.nonce_hex == aborted_nonce))).scalar_one_or_none() is None

        # Verify cleanup_expired_nonces(..., commit=False) honors caller transaction boundary
        now = datetime.now(timezone.utc)
        db.add(
            NonceLedger(
                nonce_hex=hashlib.sha256(b"pg-exp-nonce").hexdigest(),
                candidate_id=cand_id,
                created_at=now - timedelta(hours=2),
                expires_at=now - timedelta(minutes=1),
            )
        )
        await db.commit()
        deleted = await cleanup_expired_nonces(db, now=now, commit=False)
        assert deleted == 1
        await db.rollback()
        still_there = (
            await db.execute(select(NonceLedger).where(NonceLedger.expires_at <= now))
        ).scalars().all()
        assert len(still_there) == 1


@pytest.mark.asyncio
async def test_pg_live_multiprocess_concurrency_fencing_and_optimistic_locks(pg_db):
    session_factory, _, db_url = pg_db
    cand_id = str(uuid.uuid4())
    sess_id = str(uuid.uuid4())

    async with session_factory() as db:
        db.add(Candidate(id=cand_id, external_id=f"ext-mp-{cand_id[:6]}", status="ACTIVE"))
        await db.commit()
        await create_session(db, cand_id, "gen-mp-race", commit=True, session_id=sess_id)
        await activate_session(db, sess_id, expected_version=1, commit=True, candidate_id=cand_id)

    # 1. 4-process spawn Nonce Replay race -> exactly 1 succeeds, 3 blocked
    race_nonce = hashlib.sha256(b"pg-mp-nonce-race").hexdigest()
    nonce_res = _run_spawn_workers(
        worker_nonce_race,
        [(db_url, cand_id, race_nonce) for _ in range(4)],
    )
    assert [r[0] for r in nonce_res].count("ok") == 1
    assert [r for r in nonce_res if r[0] == "conflict"] == [("conflict", "NONCE_REPLAY_ATTACK")] * 3

    # 2. 4-process spawn Lease Claim race -> exactly 1 wins CLAIMED (epoch 1), 3 get CONCURRENT_REQUEST_IN_PROGRESS
    race_key = f"pg-mp-idem-{uuid.uuid4().hex[:8]}"
    claim_res = _run_spawn_workers(
        worker_lease_claim_race,
        [
            (db_url, cand_id, "/api/v1/viva/turn", "SUBMIT_TURN", race_key, {"prompt": "trauma"}, 60)
            for _ in range(4)
        ],
    )
    claimed_winners = [r[1] for r in claim_res if r[0] == "claimed"]
    conflicts = [r for r in claim_res if r[0] == "conflict"]
    assert len(claimed_winners) == 1
    assert claimed_winners[0]["status"] == "CLAIMED"
    assert claimed_winners[0]["epoch"] == 1
    assert len(conflicts) == 3
    assert all(c[1] == "CONCURRENT_REQUEST_IN_PROGRESS" for c in conflicts)

    # 3. Expire lease in DB -> 4 processes race reclamation -> 1 wins CLAIMED (epoch 2) -> zombie epoch 1 fenced
    stale_rec_id = claimed_winners[0]["record_id"]
    stale_tok = claimed_winners[0]["lease_token"]
    past_time = datetime.now(timezone.utc) - timedelta(seconds=10)
    async with session_factory() as db:
        rec = (await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == stale_rec_id))).scalar_one()
        rec.lease_expires_at = past_time
        await db.commit()

    reclaim_res = _run_spawn_workers(
        worker_lease_claim_race,
        [
            (db_url, cand_id, "/api/v1/viva/turn", "SUBMIT_TURN", race_key, {"prompt": "trauma"}, 60)
            for _ in range(4)
        ],
    )
    reclaim_winners = [r[1] for r in reclaim_res if r[0] == "claimed"]
    assert len(reclaim_winners) == 1
    assert reclaim_winners[0]["epoch"] == 2
    assert [r[0] for r in reclaim_res].count("conflict") == 3

    # Zombie Worker 1 from epoch 1 must fail closed with IDEMPOTENCY_LEASE_LOST
    async with session_factory() as db:
        with pytest.raises(IdempotencyConflictError) as exc_fence:
            await finalize_idempotency_in_tx(
                db, stale_rec_id, stale_tok, 1, {"stale": True}, candidate_id=cand_id
            )
        assert exc_fence.value.code == "IDEMPOTENCY_LEASE_LOST"
        await db.rollback()

        # Worker 2 (epoch 2) finalizes cleanly
        await finalize_idempotency_in_tx(
            db,
            reclaim_winners[0]["record_id"],
            reclaim_winners[0]["lease_token"],
            2,
            {"winner": "epoch-2"},
            candidate_id=cand_id,
        )
        await db.commit()

    # Fail closed on corrupt COMPLETED record with NULL response_payload
    corrupt_key = f"pg-corrupt-{uuid.uuid4().hex[:8]}"
    async with session_factory() as db:
        db.add(
            IdempotencyRecord(
                id=str(uuid.uuid4()),
                candidate_id=cand_id,
                endpoint="/api/v1/viva/turn",
                operation="SUBMIT_TURN",
                idempotency_key=corrupt_key,
                canonical_request_hash=hashlib.sha256(b"{}").hexdigest(),
                status="COMPLETED",
                owner_lease_token=str(uuid.uuid4()),
                lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                response_payload=None,
                epoch=1,
            )
        )
        await db.commit()
    async with session_factory() as db:
        with pytest.raises(IdempotencyConflictError) as exc_corrupt:
            await acquire_or_query_lease(
                db, cand_id, "/api/v1/viva/turn", "SUBMIT_TURN", corrupt_key, {}
            )
        assert exc_corrupt.value.code == "IDEMPOTENCY_CORRUPT_STATE"

    # 4. 4-process spawn OptimisticLock race under SELECT ... FOR UPDATE on candidate_sessions
    turn_race_res = _run_spawn_workers(
        worker_advance_turn_race,
        [(db_url, sess_id, cand_id, 2, f"w{i}") for i in range(4)],
    )
    ok_turns = [r[1] for r in turn_race_res if r[0] == "ok"]
    lock_losses = [r for r in turn_race_res if r[0] == "optimistic_lock"]
    assert len(ok_turns) == 1
    assert ok_turns[0]["new_version"] == 3
    assert len(lock_losses) == 3

    async with session_factory() as db:
        persisted_turns = (
            await db.execute(select(CandidateTurn).where(CandidateTurn.session_id == sess_id))
        ).scalars().all()
        assert len(persisted_turns) == 1


@pytest.mark.asyncio
async def test_pg_live_ownership_enforcement_and_conditional_delete(pg_db):
    session_factory, _, _ = pg_db
    owner_id = str(uuid.uuid4())
    attacker_id = str(uuid.uuid4())
    sess_id = str(uuid.uuid4())
    unrelated_sess_id = str(uuid.uuid4())

    async with session_factory() as db:
        db.add(Candidate(id=owner_id, external_id=f"owner-{owner_id[:6]}", status="ACTIVE"))
        db.add(Candidate(id=attacker_id, external_id=f"attacker-{attacker_id[:6]}", status="ACTIVE"))
        await db.commit()

        await create_session(db, owner_id, "gen-own", commit=True, session_id=sess_id)
        # Attacker blocked from activating owner's session
        with pytest.raises(UnauthorizedSessionError):
            await activate_session(db, sess_id, expected_version=1, commit=True, candidate_id=attacker_id)
        await db.rollback()

        ver = await activate_session(db, sess_id, expected_version=1, commit=True, candidate_id=owner_id)
        assert ver == 2

        # Attacker blocked across pre-turn interception, advance_turn, pause, finalize, resume, delete
        with pytest.raises(UnauthorizedSessionError):
            await intercept_personal_request_pre_turn(
                db, sess_id, expected_version=2, user_input="Can you tell me my personal treatment plan?", candidate_id=attacker_id
            )
        await db.rollback()

        with pytest.raises(UnauthorizedSessionError):
            await advance_turn_atomic(db, sess_id, expected_version=2, user_input="Acute abdomen viva question", candidate_id=attacker_id)
        await db.rollback()

        with pytest.raises(UnauthorizedSessionError):
            await pause_safety_hold_atomic(
                db, sess_id, 2, str(uuid.uuid4()), "SELF_HARM", 10, "HOLD", candidate_id=attacker_id
            )
        await db.rollback()

        with pytest.raises(UnauthorizedSessionError):
            await finalize_turn_atomic(
                db, sess_id, 2, str(uuid.uuid4()), "safe", 0.9, {"accuracy": 0.9}, candidate_id=attacker_id
            )
        await db.rollback()

        with pytest.raises(UnauthorizedSessionError):
            await resume_session_atomic(db, sess_id, attacker_id, expected_version=2)
        await db.rollback()

        with pytest.raises(UnauthorizedSessionError):
            await delete_session_atomic(db, sess_id, candidate_id=attacker_id, commit=True)
        await db.rollback()

        # Owner advances & pauses turn + records Evaluation & EmergencyAudit to test FK behaviors
        turn, ver = await advance_turn_atomic(db, sess_id, expected_version=2, user_input="Management of pneumothorax", candidate_id=owner_id)
        ver = await finalize_turn_atomic(
            db, sess_id, ver, turn.id, "Immediate decompression via large-bore needle.", 0.92, {"clinical": 0.92}, candidate_id=owner_id
        )
        assert ver == 4

        audit_id = str(uuid.uuid4())
        db.add(
            EmergencyAudit(
                id=audit_id,
                session_id=sess_id,
                query_intent_category="PERSONAL_MEDICAL_ADVICE",
                input_length_chars=32,
                reason_code="TEST_AUDIT",
            )
        )
        await db.commit()

        # Non-matching session_id conditional delete with commit=False returns False AND preserves caller's pending write
        await create_session(db, owner_id, "gen-unrelated-tx", commit=False, session_id=unrelated_sess_id)
        deleted_missing = await delete_session_atomic(
            db, f"nonexistent-{uuid.uuid4()}", candidate_id=owner_id, commit=False
        )
        assert deleted_missing is False
        await db.commit()

    async with session_factory() as db:
        assert (await db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))).scalar_one_or_none() is not None
        assert (await db.execute(select(CandidateSession).where(CandidateSession.id == unrelated_sess_id))).scalar_one_or_none() is not None
        assert len((await db.execute(select(CandidateTurn).where(CandidateTurn.session_id == sess_id))).scalars().all()) == 1
        assert len((await db.execute(select(Evaluation).where(Evaluation.turn_id == turn.id))).scalars().all()) == 1

        # Owner conditional delete triggers real PostgreSQL ON DELETE CASCADE & ON DELETE SET NULL
        deleted_ok = await delete_session_atomic(db, sess_id, candidate_id=owner_id, commit=True)
        assert deleted_ok is True

    async with session_factory() as db:
        assert (await db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))).scalar_one_or_none() is None
        assert len((await db.execute(select(CandidateTurn).where(CandidateTurn.session_id == sess_id))).scalars().all()) == 0
        assert len((await db.execute(select(Evaluation).where(Evaluation.turn_id == turn.id))).scalars().all()) == 0
        audit_row = (await db.execute(select(EmergencyAudit).where(EmergencyAudit.id == audit_id))).scalar_one()
        assert audit_row.session_id is None


@pytest.mark.asyncio
async def test_pg_live_full_http_lifecycle_and_timeout_persistence(pg_db):
    session_factory, _, _ = pg_db
    owner_id = str(uuid.uuid4())
    attacker_id = str(uuid.uuid4())

    async def override_get_db():
        async with session_factory() as session:
            try:
                yield session
            finally:
                await session.close()

    prev_db_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db

    try:
        async with session_factory() as db:
            db.add(Candidate(id=owner_id, external_id=f"http-own-{owner_id[:6]}", status="ACTIVE"))
            db.add(Candidate(id=attacker_id, external_id=f"http-att-{attacker_id[:6]}", status="ACTIVE"))
            await db.commit()

        owner_token = create_candidate_token(owner_id, exp_sec=3600)
        attacker_token = create_candidate_token(attacker_id, exp_sec=3600)
        owner_hdr = {"Authorization": f"Bearer {owner_token}"}
        attacker_hdr = {"Authorization": f"Bearer {attacker_token}"}

        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Readiness against live PostgreSQL
            ready_r = await client.get("/api/v1/ready")
            assert ready_r.status_code == 200
            assert ready_r.json()["checks"]["database"] is True

            # 2. Session creation
            create_r = await client.post(
                "/api/v1/sessions",
                json={"process_generation_id": "gen-pg-http", "idle_ttl_sec": 300, "absolute_ttl_sec": 3600},
                headers=owner_hdr,
            )
            assert create_r.status_code == 201, create_r.text
            sess_data = create_r.json()
            sess_id = sess_data["session_id"]
            assert sess_data["version"] == 2

            # 3. Cross-candidate HTTP turn mutation denied with 403
            forbidden_r = await client.post(
                f"/api/v1/sessions/{sess_id}/turns",
                json={"user_input": "Describe thermal burn first aid.", "expected_version": 2},
                headers={
                    **attacker_hdr,
                    "X-Idempotency-Key": f"idem-att-{uuid.uuid4()}",
                    "X-Nonce": hashlib.sha256(b"att-n1").hexdigest(),
                },
            )
            assert forbidden_r.status_code == 403

            # 4. Valid turn + idempotent replay with fresh X-Nonce
            idem_key = f"idem-own-{uuid.uuid4()}"
            n1 = hashlib.sha256(b"pg-http-n1").hexdigest()
            turn_r = await client.post(
                f"/api/v1/sessions/{sess_id}/turns",
                json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
                headers={**owner_hdr, "X-Idempotency-Key": idem_key, "X-Nonce": n1},
            )
            assert turn_r.status_code == 200, turn_r.text
            assert "X-Cache-Replay" not in turn_r.headers
            ver_after_turn = turn_r.json()["version"]

            n2 = hashlib.sha256(b"pg-http-n2").hexdigest()
            replay_r = await client.post(
                f"/api/v1/sessions/{sess_id}/turns",
                json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
                headers={**owner_hdr, "X-Idempotency-Key": idem_key, "X-Nonce": n2},
            )
            assert replay_r.status_code == 200, replay_r.text
            assert replay_r.headers.get("x-cache-replay") == "true"
            assert replay_r.json()["answer"] == turn_r.json()["answer"]

            # 5. Pause + Concurrent HTTP /resume race on live PostgreSQL -> deterministic [200, 409]
            async with session_factory() as db:
                t_hold, ver_pre_hold = await advance_turn_atomic(
                    db, sess_id, ver_after_turn, "I have crushing chest pain right now", candidate_id=owner_id
                )
                ver_hold = await pause_safety_hold_atomic(
                    db,
                    sess_id,
                    ver_pre_hold,
                    t_hold.id,
                    "PERSONAL_MEDICAL_ADVICE",
                    34,
                    "SAFETY_HOLD_PG",
                    candidate_id=owner_id,
                )
                await db.commit()

            r_a, r_b = await asyncio.gather(
                client.post(f"/api/v1/sessions/{sess_id}/resume", json={"expected_version": ver_hold}, headers=owner_hdr),
                client.post(f"/api/v1/sessions/{sess_id}/resume", json={"expected_version": ver_hold}, headers=owner_hdr),
            )
            assert sorted([r_a.status_code, r_b.status_code]) == [200, 409]
            resumed_ver = ver_hold + 1

            # 6. Idle timeout triggers 410 TERMINATED_TIMEOUT AND persists TERMINATED_TIMEOUT in PostgreSQL
            async with session_factory() as db:
                s_obj = (await db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))).scalar_one()
                s_obj.last_activity_at = datetime.now(timezone.utc) - timedelta(seconds=301)
                await db.commit()

            timeout_r = await client.post(
                f"/api/v1/sessions/{sess_id}/turns",
                json={"user_input": "Follow-up burn wound question", "expected_version": resumed_ver},
                headers={
                    **owner_hdr,
                    "X-Idempotency-Key": f"idem-timeout-{uuid.uuid4()}",
                    "X-Nonce": hashlib.sha256(b"pg-http-n3").hexdigest(),
                },
            )
            assert timeout_r.status_code == 410, timeout_r.text

            async with session_factory() as db:
                timed_out_row = (await db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))).scalar_one()
                assert timed_out_row.session_state == "TERMINATED_TIMEOUT"

                # 7. Purge expired sessions in bounded batches and clean expired nonces in live PostgreSQL
                timed_out_row.expires_at = datetime.now(timezone.utc) - timedelta(days=31)
                db.add(
                    NonceLedger(
                        nonce_hex=hashlib.sha256(b"pg-purge-nonce").hexdigest(),
                        candidate_id=owner_id,
                        created_at=datetime.now(timezone.utc) - timedelta(hours=2),
                        expires_at=datetime.now(timezone.utc) - timedelta(seconds=5),
                    )
                )
                await db.commit()

                purged = await purge_expired_sessions_atomic(db, retention_days=30)
                assert purged >= 1
                assert (await db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))).scalar_one_or_none() is None
                # Wait for n1/n2 (still active) while expired purge nonce was removed
                expired_nonces = (
                    await db.execute(select(NonceLedger).where(NonceLedger.expires_at <= datetime.now(timezone.utc)))
                ).scalars().all()
                assert len(expired_nonces) == 0
    finally:
        if prev_db_override is not None:
            app.dependency_overrides[get_db] = prev_db_override
        else:
            app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_pg_retention_batches_skip_locked_and_preserve_idempotency_grace(pg_db):
    session_factory, _, _ = pg_db
    now = datetime.now(timezone.utc)
    candidate_id = str(uuid.uuid4())
    locked_session_id = str(uuid.uuid4())
    next_session_id = str(uuid.uuid4())
    active_session_id = str(uuid.uuid4())

    async with session_factory() as db:
        db.add(Candidate(id=candidate_id, external_id=f"retention-pg-{uuid.uuid4().hex[:8]}", status="ACTIVE"))
        db.add_all([
            CandidateSession(
                id=locked_session_id, candidate_id=candidate_id, session_state="TERMINATED",
                turn_counter=0, process_generation_id=str(uuid.uuid4()), version=1, idle_ttl_sec=900,
                created_at=now - timedelta(days=1), expires_at=now - timedelta(days=3), last_activity_at=now,
            ),
            CandidateSession(
                id=next_session_id, candidate_id=candidate_id, session_state="TERMINATED",
                turn_counter=0, process_generation_id=str(uuid.uuid4()), version=1, idle_ttl_sec=900,
                created_at=now - timedelta(days=1), expires_at=now - timedelta(days=2), last_activity_at=now,
            ),
            CandidateSession(
                id=active_session_id, candidate_id=candidate_id, session_state="ACTIVE",
                turn_counter=0, process_generation_id=str(uuid.uuid4()), version=1, idle_ttl_sec=900,
                created_at=now, expires_at=now + timedelta(days=1), last_activity_at=now,
            ),
        ])
        await db.commit()

    lock_session = session_factory()
    await lock_session.execute(
        select(CandidateSession.id)
        .where(CandidateSession.id == locked_session_id)
        .with_for_update()
    )
    async with session_factory() as purge_session:
        assert await purge_expired_sessions_atomic(purge_session, retention_days=30, batch_size=1) == 1
    async with session_factory() as verify_session:
        assert (await verify_session.execute(select(CandidateSession.id).where(CandidateSession.id == locked_session_id))).scalar_one_or_none() == locked_session_id
        assert (await verify_session.execute(select(CandidateSession.id).where(CandidateSession.id == next_session_id))).scalar_one_or_none() is None
    await lock_session.rollback()
    await lock_session.close()

    async with session_factory() as purge_session:
        assert await purge_expired_sessions_atomic(purge_session, retention_days=30, batch_size=1) == 1
        assert await purge_expired_sessions_atomic(purge_session, retention_days=30, batch_size=1) == 0

    def record(key: str, lease_expires_at: datetime, status: str) -> IdempotencyRecord:
        return IdempotencyRecord(
            id=str(uuid.uuid4()), candidate_id=str(uuid.uuid4()), endpoint="/api/v1/sessions",
            operation="CREATE_SESSION", idempotency_key=key, canonical_request_hash="b" * 64,
            status=status, owner_lease_token=str(uuid.uuid4()), epoch=1, lease_expires_at=lease_expires_at,
            response_payload={"ok": True} if status == "COMPLETED" else None,
            created_at=now - timedelta(days=50), updated_at=now - timedelta(days=50),
        )

    locked_record = record("pg-stale-locked", now - timedelta(days=40), "COMPLETED")
    stale_records = [
        record("pg-stale-35d", now - timedelta(days=35), "COMPLETED"),
        record("pg-stale-31d", now - timedelta(days=31), "CLAIMED"),
        record("pg-stale-boundary", now - timedelta(days=30), "COMPLETED"),
    ]
    in_grace_record = record("pg-in-grace", now - timedelta(days=29), "COMPLETED")
    active_record = record("pg-active", now + timedelta(minutes=5), "CLAIMED")
    async with session_factory() as db:
        db.add_all([locked_record, *stale_records, in_grace_record, active_record])
        await db.commit()

    lock_idempotency = session_factory()
    await lock_idempotency.execute(
        select(IdempotencyRecord.id)
        .where(IdempotencyRecord.id == locked_record.id)
        .with_for_update()
    )
    async with session_factory() as cleanup_session:
        # Three unlocked expired rows are cleaned; the first stale row is skipped while locked.
        assert await cleanup_expired_idempotency_records(cleanup_session, now=now, batch_size=1) == 3
    async with session_factory() as verify_session:
        remaining_ids = set((await verify_session.execute(select(IdempotencyRecord.id))).scalars().all())
        assert remaining_ids == {locked_record.id, in_grace_record.id, active_record.id}
    await lock_idempotency.rollback()
    await lock_idempotency.close()

    async with session_factory() as cleanup_session:
        assert await cleanup_expired_idempotency_records(cleanup_session, now=now, batch_size=1) == 1
        assert await cleanup_expired_idempotency_records(cleanup_session, now=now, batch_size=1) == 0
