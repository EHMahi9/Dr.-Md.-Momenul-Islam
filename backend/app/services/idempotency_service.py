import hashlib
import json
import uuid
from datetime import datetime, timezone, timedelta
from typing import Tuple, Optional, Any, Dict
from sqlalchemy import delete, select, update
from sqlalchemy.dialects import postgresql as postgresql_dialect, sqlite as sqlite_dialect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

try:
    from app.models.schema import IdempotencyRecord, NonceLedger
except ImportError:
    from backend.app.models.schema import IdempotencyRecord, NonceLedger

MAX_NONCE_LEN = 64
MAX_IDEMPOTENCY_KEY_LEN = 128
IDEMPOTENCY_RECORD_RETENTION_GRACE_DAYS = 30
IDEMPOTENCY_RECORD_PURGE_BATCH_SIZE = 100


def ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class IdempotencyConflictError(Exception):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.message = message
        self.code = code


def _validate_positive_int(val: Any, name: str, *, max_val: int = 86400 * 30) -> int:
    """Rejects booleans, non-integers, non-positive values, and overflow durations."""
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0 or val > max_val:
        raise ValueError(f"{name} must be an integer between 1 and {max_val}")
    return val


def validate_token_identifier(value: Any, *, field_name: str, max_len: int, error_code: str) -> str:
    """
    Validates header/service tokens (nonce_hex, idempotency_key) so empty, whitespace,
    control, non-ASCII, or DB-column-overflow strings fail closed deterministically across
    both SQLite and PostgreSQL.
    """
    if not isinstance(value, str) or not value or value != value.strip():
        raise IdempotencyConflictError(f"{field_name} must be a non-empty string without leading/trailing whitespace", error_code)
    if not value.isascii() or len(value) > max_len:
        raise IdempotencyConflictError(f"{field_name} must be ASCII and at most {max_len} characters", error_code)
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise IdempotencyConflictError(f"{field_name} contains disallowed whitespace or control characters", error_code)
    return value


def _get_dialect_name(session: AsyncSession) -> str:
    try:
        return session.get_bind().dialect.name
    except Exception:
        return ""


async def _insert_on_conflict_nothing(
    session: AsyncSession,
    model: Any,
    values: Dict[str, Any],
    index_elements: list[str],
) -> int:
    """
    Executes dialect-native INSERT ... ON CONFLICT DO NOTHING on SQLite and PostgreSQL
    without raising IntegrityError or calling session.rollback(), preserving all caller
    transaction boundaries and unrelated pending writes.
    """
    dialect_name = _get_dialect_name(session)
    if dialect_name == "sqlite":
        stmt = sqlite_dialect.insert(model).values(**values).on_conflict_do_nothing(
            index_elements=index_elements
        )
        res = await session.execute(stmt)
        return int(res.rowcount or 0)
    if dialect_name == "postgresql":
        stmt = postgresql_dialect.insert(model).values(**values).on_conflict_do_nothing(
            index_elements=index_elements
        )
        res = await session.execute(stmt)
        return int(res.rowcount or 0)

    obj = model(**values)
    try:
        async with session.begin_nested():
            session.add(obj)
            await session.flush()
        return 1
    except IntegrityError:
        return 0


async def check_and_register_nonce_in_tx(
    session: AsyncSession,
    candidate_id: str,
    nonce_hex: str,
    *,
    nonce_ttl_sec: int = 900,
) -> None:
    """
    Validates and registers request-level nonce WITHIN the active transaction (B41-P2-01).
    Uses atomic INSERT ... ON CONFLICT DO NOTHING (PostgreSQL & SQLite) so collisions never
    call session.rollback() or discard unrelated caller writes in the same transaction.
    Existing entries remain rejected regardless of expiry until swept by cleanup_expired_nonces().
    Does NOT commit on its own; caller manages the transaction atomicity.
    """
    if not isinstance(candidate_id, str) or not candidate_id.strip():
        raise IdempotencyConflictError("candidate_id is required for nonce registration", "INVALID_NONCE")
    clean_nonce = validate_token_identifier(
        nonce_hex, field_name="nonce_hex", max_len=MAX_NONCE_LEN, error_code="INVALID_NONCE"
    )
    ttl = _validate_positive_int(nonce_ttl_sec, "nonce_ttl_sec")

    now = datetime.now(timezone.utc)
    inserted = await _insert_on_conflict_nothing(
        session,
        NonceLedger,
        {
            "id": str(uuid.uuid4()),
            "candidate_id": candidate_id,
            "nonce_hex": clean_nonce,
            "expires_at": now + timedelta(seconds=ttl),
            "created_at": now,
        },
        ["candidate_id", "nonce_hex"],
    )
    if inserted != 1:
        raise IdempotencyConflictError("Nonce already used for this candidate", "NONCE_REPLAY_ATTACK")


async def check_and_register_nonce(
    session: AsyncSession,
    candidate_id: str,
    nonce_hex: str,
    *,
    nonce_ttl_sec: int = 900,
) -> None:
    """Standalone nonce registration with commit."""
    await check_and_register_nonce_in_tx(
        session, candidate_id, nonce_hex, nonce_ttl_sec=nonce_ttl_sec
    )
    try:
        await session.commit()
    except IntegrityError as e:
        await session.rollback()
        raise IdempotencyConflictError("Nonce registration conflict", "NONCE_REPLAY_ATTACK") from e
    except BaseException:
        await session.rollback()
        raise


async def cleanup_expired_nonces(
    session: AsyncSession,
    *,
    now: Optional[datetime] = None,
    commit: bool = True,
) -> int:
    """
    Deletes expired nonce ledger entries (expires_at <= cutoff) so replay storage
    remains bounded. Active nonces (expires_at > cutoff) are never removed.
    """
    cutoff = ensure_utc(now) if now is not None else datetime.now(timezone.utc)
    try:
        res = await session.execute(
            delete(NonceLedger).where(NonceLedger.expires_at <= cutoff)
        )
        if commit:
            await session.commit()
        else:
            await session.flush()
        return int(res.rowcount or 0)
    except BaseException:
        await session.rollback()
        raise


async def cleanup_expired_idempotency_records(
    session: AsyncSession,
    *,
    now: Optional[datetime] = None,
    batch_size: int = IDEMPOTENCY_RECORD_PURGE_BATCH_SIZE,
) -> int:
    """
    Deletes idempotency records only after a minimum 30-day grace period following
    lease_expires_at. Active and in-grace records are preserved. Each bounded batch
    commits independently; PostgreSQL workers use FOR UPDATE SKIP LOCKED to avoid
    contending for the same records. Repeated execution is safe.
    """
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 500:
        raise ValueError("batch_size must be an integer between 1 and 500")
    cutoff_now = ensure_utc(now) if now is not None else datetime.now(timezone.utc)
    cutoff = cutoff_now - timedelta(days=IDEMPOTENCY_RECORD_RETENTION_GRACE_DAYS)
    dialect_name = _get_dialect_name(session)
    total_deleted = 0

    try:
        while True:
            stmt = (
                select(IdempotencyRecord.id)
                .where(IdempotencyRecord.lease_expires_at <= cutoff)
                .order_by(IdempotencyRecord.lease_expires_at, IdempotencyRecord.id)
                .limit(batch_size)
            )
            if dialect_name == "postgresql":
                stmt = stmt.with_for_update(skip_locked=True)

            record_ids = [row[0] for row in (await session.execute(stmt)).all()]
            if not record_ids:
                break

            result = await session.execute(
                delete(IdempotencyRecord).where(
                    IdempotencyRecord.id.in_(record_ids),
                    IdempotencyRecord.lease_expires_at <= cutoff,
                )
            )
            await session.commit()
            total_deleted += int(result.rowcount or 0)

        await session.commit()
        return total_deleted
    except BaseException:
        await session.rollback()
        raise


def compute_canonical_request_hash(request_payload: Dict[str, Any]) -> str:
    """
    Computes deterministic SHA-256 canonical hash of the request payload (B49-P2.3-02).
    """
    return hashlib.sha256(json.dumps(request_payload, sort_keys=True).encode("utf-8")).hexdigest()


compute_request_fingerprint = compute_canonical_request_hash


async def _handle_existing_lease_in_tx(
    session: AsyncSession,
    record: IdempotencyRecord,
    *,
    candidate_id: str,
    canon_hash: str,
    new_lease_token: str,
    lease_expires: datetime,
    now: datetime,
) -> Tuple[str, Optional[Dict[str, Any]], int, str, str]:
    """Resolves replay, active contention, or fenced expired-lease takeover for an existing row."""
    if record.canonical_request_hash != canon_hash:
        raise IdempotencyConflictError(
            "Idempotency key reused with different request payload",
            "IDEMPOTENCY_PAYLOAD_MISMATCH",
        )

    if record.status == "COMPLETED":
        if record.response_payload is None:
            raise IdempotencyConflictError(
                "Completed idempotency record is missing cached response payload",
                "IDEMPOTENCY_CORRUPT_STATE",
            )
        return ("COMPLETED", record.response_payload, record.epoch, record.owner_lease_token, record.id)

    if record.status != "CLAIMED":
        raise IdempotencyConflictError(
            f"Unsupported idempotency record state '{record.status}'",
            "CONCURRENT_REQUEST_IN_PROGRESS",
        )

    lease_exp = ensure_utc(record.lease_expires_at)
    if lease_exp is not None and lease_exp > now:
        raise IdempotencyConflictError(
            "Concurrent request in progress for this idempotency key",
            "CONCURRENT_REQUEST_IN_PROGRESS",
        )

    # Expired/abandoned lease recovery with payload-hash, epoch, and expiry SQL predicates
    new_epoch = record.epoch + 1
    update_stmt = (
        update(IdempotencyRecord)
        .where(
            IdempotencyRecord.id == record.id,
            IdempotencyRecord.candidate_id == candidate_id,
            IdempotencyRecord.status == "CLAIMED",
            IdempotencyRecord.epoch == record.epoch,
            IdempotencyRecord.canonical_request_hash == canon_hash,
            IdempotencyRecord.lease_expires_at <= now,
        )
        .values(
            owner_lease_token=new_lease_token,
            epoch=new_epoch,
            lease_expires_at=lease_expires,
            updated_at=now,
        )
    )
    res = await session.execute(update_stmt)
    if res.rowcount != 1:
        raise IdempotencyConflictError(
            "Lost race to acquire expired idempotency lease",
            "IDEMPOTENCY_LEASE_RACE_LOST",
        )
    await session.flush()
    return ("CLAIMED", None, new_epoch, new_lease_token, record.id)


async def acquire_or_query_lease_in_tx(
    session: AsyncSession,
    candidate_id: str,
    endpoint: str,
    operation: str,
    idempotency_key: str,
    request_payload: Dict[str, Any],
    lease_duration_sec: int = 30
) -> Tuple[str, Optional[Dict[str, Any]], int, str, str]:
    """
    In-transaction lease acquisition and replay query (B41-P2-01, B41-P2-03).
    Uses row locking (FOR UPDATE on PostgreSQL) and atomic INSERT ... ON CONFLICT DO NOTHING
    so insert collisions preserve caller-owned transaction boundaries and unrelated writes.
    Does NOT commit on its own, enabling single atomic commit across business state and idempotency.
    Returns: (status, cached_response, epoch, owner_lease_token, record_id)
    """
    if not isinstance(candidate_id, str) or not candidate_id.strip():
        raise IdempotencyConflictError("candidate_id is required", "INVALID_IDEMPOTENCY_KEY")
    clean_key = validate_token_identifier(
        idempotency_key,
        field_name="idempotency_key",
        max_len=MAX_IDEMPOTENCY_KEY_LEN,
        error_code="INVALID_IDEMPOTENCY_KEY",
    )
    duration = _validate_positive_int(lease_duration_sec, "lease_duration_sec")
    canon_hash = compute_canonical_request_hash(request_payload)
    now = datetime.now(timezone.utc)
    new_lease_token = str(uuid.uuid4())
    lease_expires = now + timedelta(seconds=duration)

    lookup_stmt = (
        select(IdempotencyRecord)
        .with_for_update()
        .execution_options(populate_existing=True)
        .where(
            IdempotencyRecord.candidate_id == candidate_id,
            IdempotencyRecord.endpoint == endpoint,
            IdempotencyRecord.operation == operation,
            IdempotencyRecord.idempotency_key == clean_key,
        )
    )
    result = await session.execute(lookup_stmt)
    record = result.scalar_one_or_none()

    if record is not None:
        return await _handle_existing_lease_in_tx(
            session,
            record,
            candidate_id=candidate_id,
            canon_hash=canon_hash,
            new_lease_token=new_lease_token,
            lease_expires=lease_expires,
            now=now,
        )

    new_record_id = str(uuid.uuid4())
    inserted = await _insert_on_conflict_nothing(
        session,
        IdempotencyRecord,
        {
            "id": new_record_id,
            "candidate_id": candidate_id,
            "endpoint": endpoint,
            "operation": operation,
            "idempotency_key": clean_key,
            "canonical_request_hash": canon_hash,
            "status": "CLAIMED",
            "owner_lease_token": new_lease_token,
            "epoch": 1,
            "lease_expires_at": lease_expires,
            "created_at": now,
            "updated_at": now,
        },
        ["candidate_id", "endpoint", "operation", "idempotency_key"],
    )
    if inserted == 1:
        return ("CLAIMED", None, 1, new_lease_token, new_record_id)

    # Concurrent worker won initial insert race inside same or parallel tx: re-query winning row
    retry_res = await session.execute(lookup_stmt)
    rec_retry = retry_res.scalar_one_or_none()
    if rec_retry is not None:
        return await _handle_existing_lease_in_tx(
            session,
            rec_retry,
            candidate_id=candidate_id,
            canon_hash=canon_hash,
            new_lease_token=new_lease_token,
            lease_expires=lease_expires,
            now=now,
        )
    raise IdempotencyConflictError(
        "Concurrent request in progress for this idempotency key",
        "CONCURRENT_REQUEST_IN_PROGRESS",
    )


async def acquire_or_query_lease(
    session: AsyncSession,
    candidate_id: str,
    endpoint: str,
    operation: str,
    idempotency_key: str,
    request_payload: Dict[str, Any],
    lease_duration_sec: int = 30
) -> Tuple[str, Optional[Dict[str, Any]], int, str, str]:
    """
    Standalone lease acquisition that commits fresh claim or takeover.
    Handles concurrent insert races cleanly.
    """
    clean_key = validate_token_identifier(
        idempotency_key,
        field_name="idempotency_key",
        max_len=MAX_IDEMPOTENCY_KEY_LEN,
        error_code="INVALID_IDEMPOTENCY_KEY",
    )
    canon_hash = compute_canonical_request_hash(request_payload)
    try:
        res = await acquire_or_query_lease_in_tx(
            session, candidate_id, endpoint, operation, clean_key, request_payload, lease_duration_sec
        )
        await session.commit()
        return res
    except IntegrityError:
        await session.rollback()
        stmt = (
            select(IdempotencyRecord)
            .execution_options(populate_existing=True)
            .where(
                IdempotencyRecord.candidate_id == candidate_id,
                IdempotencyRecord.endpoint == endpoint,
                IdempotencyRecord.operation == operation,
                IdempotencyRecord.idempotency_key == clean_key,
            )
        )
        res_retry = await session.execute(stmt)
        rec_retry = res_retry.scalar_one_or_none()
        if rec_retry and rec_retry.canonical_request_hash != canon_hash:
            raise IdempotencyConflictError("Idempotency key reused with different request payload", "IDEMPOTENCY_PAYLOAD_MISMATCH")
        if rec_retry and rec_retry.status == "COMPLETED":
            if rec_retry.response_payload is None:
                raise IdempotencyConflictError(
                    "Completed idempotency record is missing cached response payload",
                    "IDEMPOTENCY_CORRUPT_STATE",
                )
            return ("COMPLETED", rec_retry.response_payload, rec_retry.epoch, rec_retry.owner_lease_token, rec_retry.id)
        raise IdempotencyConflictError("Concurrent request in progress for this idempotency key", "CONCURRENT_REQUEST_IN_PROGRESS")
    except BaseException:
        await session.rollback()
        raise


async def finalize_idempotency_in_tx(
    session: AsyncSession,
    record_id: str,
    owner_lease_token: str,
    epoch: int,
    response_payload: Dict[str, Any],
    *,
    candidate_id: Optional[str] = None,
) -> None:
    """
    Atomically marks idempotency record COMPLETED within the current active transaction.
    Enforces strict fencing: rejects None payloads, stale lease tokens, superseded epochs,
    and expired leases (lease_expires_at <= now) even if no new worker has reclaimed yet.
    """
    if response_payload is None:
        raise ValueError("response_payload cannot be None when finalizing COMPLETED idempotency record")
    now = datetime.now(timezone.utc)
    where_clauses = [
        IdempotencyRecord.id == record_id,
        IdempotencyRecord.owner_lease_token == owner_lease_token,
        IdempotencyRecord.epoch == epoch,
        IdempotencyRecord.status == "CLAIMED",
        IdempotencyRecord.lease_expires_at > now,
    ]
    if candidate_id is not None:
        where_clauses.append(IdempotencyRecord.candidate_id == candidate_id)

    stmt = (
        update(IdempotencyRecord)
        .where(*where_clauses)
        .values(
            status="COMPLETED",
            response_payload=response_payload,
            updated_at=now
        )
    )
    res = await session.execute(stmt)
    if res.rowcount != 1:
        raise IdempotencyConflictError(
            f"Idempotency finalization failed: lease ownership lost or expired for record {record_id}",
            "IDEMPOTENCY_LEASE_LOST",
        )


