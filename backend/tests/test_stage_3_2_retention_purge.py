"""Stage 3.2-B.4.20 #1E-D retention batching and grace-period tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import asyncio
import sys
from pathlib import Path
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.database import attach_sqlite_foreign_key_listener
from app.models.schema import Base, Candidate, CandidateSession, IdempotencyRecord, NonceLedger
from app.services import session_service
from app.services.idempotency_service import cleanup_expired_idempotency_records
from app.services.session_service import create_session, purge_expired_sessions_atomic


@pytest_asyncio.fixture
async def sqlite_db_context():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    attach_sqlite_foreign_key_listener(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def _session(candidate_id: str, now: datetime, *, expires_at: datetime, created_at: datetime) -> CandidateSession:
    return CandidateSession(
        id=str(uuid.uuid4()),
        candidate_id=candidate_id,
        session_state="TERMINATED",
        turn_counter=0,
        process_generation_id=str(uuid.uuid4()),
        version=1,
        idle_ttl_sec=900,
        created_at=created_at,
        expires_at=expires_at,
        last_activity_at=now,
    )


def _idempotency_record(now: datetime, *, key: str, lease_expires_at: datetime, status: str) -> IdempotencyRecord:
    return IdempotencyRecord(
        id=str(uuid.uuid4()),
        candidate_id=str(uuid.uuid4()),
        endpoint="/api/v1/sessions",
        operation="CREATE_SESSION",
        idempotency_key=key,
        canonical_request_hash="a" * 64,
        status=status,
        owner_lease_token=str(uuid.uuid4()),
        epoch=1,
        lease_expires_at=lease_expires_at,
        response_payload={"ok": True} if status == "COMPLETED" else None,
        created_at=now - timedelta(days=40),
        updated_at=now - timedelta(days=40),
    )


@pytest.mark.asyncio
async def test_session_purge_commits_bounded_batches_and_is_repeat_safe(sqlite_db_context):
    factory = sqlite_db_context
    now = datetime.now(timezone.utc)
    candidate_id = str(uuid.uuid4())
    async with factory() as db:
        db.add(Candidate(id=candidate_id, external_id="retention-batch-candidate", status="ACTIVE"))
        expired = [
            _session(candidate_id, now, expires_at=now - timedelta(hours=hours), created_at=now - timedelta(days=1))
            for hours in (3, 2, 1)
        ]
        active = _session(candidate_id, now, expires_at=now + timedelta(days=1), created_at=now)
        db.add_all([*expired, active])
        await db.commit()

        purged = await purge_expired_sessions_atomic(db, retention_days=30, batch_size=2)
        assert purged == 3
        assert await purge_expired_sessions_atomic(db, retention_days=30, batch_size=2) == 0

        remaining = set((await db.execute(select(CandidateSession.id))).scalars().all())
        assert remaining == {active.id}


@pytest.mark.asyncio
async def test_session_purge_failure_keeps_prior_committed_batch(sqlite_db_context, monkeypatch):
    factory = sqlite_db_context
    now = datetime.now(timezone.utc)
    candidate_id = str(uuid.uuid4())
    async with factory() as db:
        db.add(Candidate(id=candidate_id, external_id="retention-partial-commit", status="ACTIVE"))
        expired = [
            _session(candidate_id, now, expires_at=now - timedelta(hours=hours), created_at=now - timedelta(days=1))
            for hours in (3, 2, 1)
        ]
        expired_ids = [row.id for row in expired]
        db.add_all(expired)
        await db.commit()

        original_delete = session_service.delete_session_atomic
        calls = 0

        async def fail_second_batch(session, session_id, *, candidate_id=None, commit=True):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("injected second-batch failure")
            return await original_delete(
                session,
                session_id,
                candidate_id=candidate_id,
                commit=commit,
            )

        monkeypatch.setattr(session_service, "delete_session_atomic", fail_second_batch)
        with pytest.raises(RuntimeError, match="injected second-batch failure"):
            await purge_expired_sessions_atomic(db, batch_size=1)

        # First batch committed. The failed second batch rolled back, and the third was not touched.
        remaining = set((await db.execute(select(CandidateSession.id))).scalars().all())
        assert remaining == {expired_ids[1], expired_ids[2]}


@pytest.mark.asyncio
async def test_session_purge_cancellation_keeps_prior_committed_batch(sqlite_db_context, monkeypatch):
    factory = sqlite_db_context
    now = datetime.now(timezone.utc)
    candidate_id = str(uuid.uuid4())
    async with factory() as db:
        db.add(Candidate(id=candidate_id, external_id="retention-cancel-candidate", status="ACTIVE"))
        expired = _session(
            candidate_id,
            now,
            expires_at=now - timedelta(hours=1),
            created_at=now - timedelta(days=1),
        )
        nonce_id = str(uuid.uuid4())
        db.add(expired)
        db.add(
            NonceLedger(
                id=nonce_id,
                candidate_id=candidate_id,
                nonce_hex="c" * 64,
                expires_at=now - timedelta(minutes=5),
            )
        )
        await db.commit()

        async def cancel_cleanup(*_args, **_kwargs):
            raise asyncio.CancelledError("cancelled during nonce cleanup")

        monkeypatch.setattr(
            "app.services.idempotency_service.cleanup_expired_nonces",
            cancel_cleanup,
        )
        with pytest.raises(asyncio.CancelledError):
            await purge_expired_sessions_atomic(db, batch_size=1)

        # The session batch committed before the final transaction was cancelled.
        assert (
            await db.execute(select(CandidateSession.id).where(CandidateSession.id == expired.id))
        ).scalar_one_or_none() is None
        # The final nonce transaction rolled back, so the expired nonce is still present.
        assert (
            await db.execute(select(NonceLedger.id).where(NonceLedger.id == nonce_id))
        ).scalar_one_or_none() == nonce_id


@pytest.mark.asyncio
async def test_idempotency_cleanup_observes_30_day_grace_and_is_repeat_safe(sqlite_db_context):
    factory = sqlite_db_context
    now = datetime.now(timezone.utc)
    stale_old = _idempotency_record(
        now, key="stale-old", lease_expires_at=now - timedelta(days=31), status="COMPLETED"
    )
    stale_boundary = _idempotency_record(
        now, key="stale-boundary", lease_expires_at=now - timedelta(days=30), status="COMPLETED"
    )
    in_grace = _idempotency_record(
        now, key="in-grace", lease_expires_at=now - timedelta(days=29, seconds=59), status="COMPLETED"
    )
    active = _idempotency_record(
        now, key="active-lease", lease_expires_at=now + timedelta(minutes=5), status="CLAIMED"
    )

    async with factory() as db:
        db.add_all([stale_old, stale_boundary, in_grace, active])
        await db.commit()

        removed = await cleanup_expired_idempotency_records(db, now=now, batch_size=1)
        assert removed == 2
        assert await cleanup_expired_idempotency_records(db, now=now, batch_size=1) == 0
        remaining = set((await db.execute(select(IdempotencyRecord.id))).scalars().all())
        assert remaining == {in_grace.id, active.id}
