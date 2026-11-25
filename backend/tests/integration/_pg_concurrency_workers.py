"""
Top-level multiprocessing (spawn) worker entrypoints for live PostgreSQL
Package 6 concurrency, idempotency fencing, and row-lock verification.
Each worker creates an independent SQLAlchemy AsyncEngine against db_url so
there is zero shared Python in-memory state across competing transactions.
"""

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _sync_wait(barrier) -> None:
    try:
        barrier.wait(timeout=15)
    except Exception:
        pass


def worker_nonce_race(
    db_url: str,
    barrier: Any,
    candidate_id: str,
    nonce_hex: str,
    out_queue: Any,
) -> None:
    async def _run() -> None:
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
        from app.services.idempotency_service import check_and_register_nonce, IdempotencyConflictError

        engine = create_async_engine(db_url, echo=False, pool_pre_ping=True)
        factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        try:
            _sync_wait(barrier)
            async with factory() as session:
                try:
                    await check_and_register_nonce(session, candidate_id, nonce_hex)
                    out_queue.put(("ok", None))
                except IdempotencyConflictError as exc:
                    await session.rollback()
                    out_queue.put(("conflict", exc.code))
                except Exception as exc:
                    await session.rollback()
                    out_queue.put(("error", f"{type(exc).__name__}: {exc}"))
        finally:
            await engine.dispose()

    asyncio.run(_run())


def worker_lease_claim_race(
    db_url: str,
    barrier: Any,
    candidate_id: str,
    endpoint: str,
    operation: str,
    idempotency_key: str,
    payload: Dict[str, Any],
    lease_duration_sec: int,
    out_queue: Any,
) -> None:
    async def _run() -> None:
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
        from app.services.idempotency_service import acquire_or_query_lease, IdempotencyConflictError

        engine = create_async_engine(db_url, echo=False, pool_pre_ping=True)
        factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        try:
            _sync_wait(barrier)
            async with factory() as session:
                try:
                    status, cached, epoch, lease_tok, record_id = await acquire_or_query_lease(
                        session,
                        candidate_id=candidate_id,
                        endpoint=endpoint,
                        operation=operation,
                        idempotency_key=idempotency_key,
                        request_payload=payload,
                        lease_duration_sec=lease_duration_sec,
                    )
                    out_queue.put((
                        "claimed",
                        {
                            "status": status,
                            "epoch": epoch,
                            "lease_token": lease_tok,
                            "record_id": record_id,
                            "has_cached": cached is not None,
                        },
                    ))
                except IdempotencyConflictError as exc:
                    await session.rollback()
                    out_queue.put(("conflict", exc.code))
                except Exception as exc:
                    await session.rollback()
                    out_queue.put(("error", f"{type(exc).__name__}: {exc}"))
        finally:
            await engine.dispose()

    asyncio.run(_run())


def worker_advance_turn_race(
    db_url: str,
    barrier: Any,
    session_id: str,
    candidate_id: str,
    expected_version: int,
    prompt_tag: str,
    out_queue: Any,
) -> None:
    async def _run() -> None:
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
        from app.services.session_service import advance_turn_atomic, OptimisticLockError

        engine = create_async_engine(db_url, echo=False, pool_pre_ping=True)
        factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        try:
            _sync_wait(barrier)
            async with factory() as session:
                try:
                    turn, new_ver = await advance_turn_atomic(
                        session,
                        session_id=session_id,
                        expected_version=expected_version,
                        user_input=f"Surgical viva turn {prompt_tag}",
                        candidate_id=candidate_id,
                    )
                    await session.commit()
                    out_queue.put(("ok", {"turn_id": turn.id, "new_version": new_ver, "turn_index": turn.turn_index}))
                except Exception as exc:
                    await session.rollback()
                    if type(exc).__name__ in ("OptimisticLockError", "InvalidStateTransitionError"):
                        out_queue.put(("optimistic_lock", f"{type(exc).__name__}: {exc}"))
                    else:
                        out_queue.put(("error", f"{type(exc).__name__}: {exc}"))
        finally:
            await engine.dispose()

    asyncio.run(_run())
