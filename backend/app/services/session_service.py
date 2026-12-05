import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any, Tuple
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

try:
    from app.models.schema import (
        CandidateSession, CandidateTurn, Evaluation, EmergencyAudit,
        IdempotencyRecord, NonceLedger,
    )
    from app.services.safety_guard import evaluate_request_intent, RequestIntent, SAFE_REFUSAL_MESSAGE
except ImportError:
    from backend.app.models.schema import (
        CandidateSession, CandidateTurn, Evaluation, EmergencyAudit,
        IdempotencyRecord, NonceLedger,
    )
    from backend.app.services.safety_guard import evaluate_request_intent, RequestIntent, SAFE_REFUSAL_MESSAGE

def ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt

class OptimisticLockError(Exception):
    pass

class SessionTimeoutError(Exception):
    def __init__(
        self,
        message: str = "Session expired due to idle timeout",
        *,
        persisted_version: Optional[int] = None,
        session_state: str = "TERMINATED_TIMEOUT",
    ):
        super().__init__(message)
        self.persisted_version = persisted_version
        self.session_state = session_state

class InvalidStateTransitionError(Exception):
    pass

class UnauthorizedSessionError(Exception):
    pass

def _validate_positive_ttl(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0 or value > 86400 * 30:
        raise ValueError(f"{name} must be a positive integer <= {86400 * 30}")
    return value

def _assert_session_owner(
    cand_sess: Optional[CandidateSession],
    session_id: str,
    candidate_id: Optional[str],
) -> CandidateSession:
    if cand_sess is None:
        raise ValueError(f"Session {session_id} not found")
    if candidate_id is not None and cand_sess.candidate_id != candidate_id:
        raise UnauthorizedSessionError(
            f"Candidate {candidate_id} is unauthorized for session {session_id}"
        )
    return cand_sess

async def create_session(
    session: AsyncSession,
    candidate_id: str,
    process_generation_id: str,
    idle_ttl_sec: int = 900,
    absolute_ttl_sec: int = 7200,
    commit: bool = True,
    *,
    session_id: Optional[str] = None,
) -> CandidateSession:
    """
    Creates an INITIALIZED session enforcing configured TTL boundaries:
    - idle_ttl_sec: sliding inactivity window persisted on CandidateSession.idle_ttl_sec
    - absolute_ttl_sec: fixed lifetime ceiling from created_at persisted in CandidateSession.expires_at
    """
    if not isinstance(candidate_id, str) or not candidate_id.strip():
        raise ValueError("candidate_id must be a non-empty string")
    if not isinstance(process_generation_id, str) or not process_generation_id.strip():
        raise ValueError("process_generation_id must be a non-empty string")
    idle_ttl = _validate_positive_ttl(idle_ttl_sec, "idle_ttl_sec")
    abs_ttl = _validate_positive_ttl(absolute_ttl_sec, "absolute_ttl_sec")
    if idle_ttl > abs_ttl:
        raise ValueError("idle_ttl_sec cannot exceed absolute_ttl_sec")
    now = datetime.now(timezone.utc)
    sess_id = session_id or str(uuid.uuid4())
    cand_sess = CandidateSession(
        id=sess_id,
        candidate_id=candidate_id,
        session_state="INITIALIZED",
        turn_counter=0,
        process_generation_id=process_generation_id,
        version=1,
        idle_ttl_sec=idle_ttl,
        created_at=now,
        expires_at=now + timedelta(seconds=abs_ttl),
        last_activity_at=now
    )
    session.add(cand_sess)
    if commit:
        await session.commit()
    else:
        await session.flush()
    return cand_sess

async def activate_session(
    session: AsyncSession,
    session_id: str,
    expected_version: int,
    commit: bool = True,
    *,
    candidate_id: Optional[str] = None,
) -> int:
    now = datetime.now(timezone.utc)
    if candidate_id is not None:
        owner_res = await session.execute(
            select(CandidateSession)
            .with_for_update()
            .execution_options(populate_existing=True)
            .where(CandidateSession.id == session_id)
        )
        _assert_session_owner(owner_res.scalar_one_or_none(), session_id, candidate_id)

    where_clauses = [
        CandidateSession.id == session_id,
        CandidateSession.version == expected_version,
        CandidateSession.session_state == "INITIALIZED",
    ]
    if candidate_id is not None:
        where_clauses.append(CandidateSession.candidate_id == candidate_id)

    stmt = (
        update(CandidateSession)
        .where(*where_clauses)
        .values(
            session_state="ACTIVE",
            version=expected_version + 1,
            last_activity_at=now
        )
    )
    res = await session.execute(stmt)
    if res.rowcount != 1:
        raise OptimisticLockError(f"Failed to activate session {session_id} with version {expected_version}")
    if commit:
        await session.commit()
    else:
        await session.flush()
    return expected_version + 1

async def cleanup_candidate_partial_sessions_in_tx(
    session: AsyncSession,
    candidate_id: str,
    target_session_id: Optional[str] = None,
    target_idempotency_key: Optional[str] = None,
    target_endpoint: Optional[str] = None,
    target_operation: Optional[str] = None,
    target_nonce_hex: Optional[str] = None
) -> None:
    """
    Request-scoped, candidate-scoped compensating cleanup for aborted session creation flows
    (ARCH-P3-02, B42-P5-03). Uses typed SQLAlchemy Core DML bound directly to ORM schema models.
    - Session & child records: ONLY mutates/deletes records matching BOTH candidate_id and target_session_id.
    - Idempotency & Nonce records: ONLY deletes matching CLAIMED idempotency record and exact nonce.
    """
    if target_session_id:
        scoped_session_ids = select(CandidateSession.id).where(
            CandidateSession.id == target_session_id,
            CandidateSession.candidate_id == candidate_id,
        )
        scoped_turn_ids = select(CandidateTurn.id).where(
            CandidateTurn.session_id.in_(scoped_session_ids)
        )
        await session.execute(
            delete(Evaluation).where(Evaluation.turn_id.in_(scoped_turn_ids))
        )
        await session.execute(
            update(EmergencyAudit)
            .where(EmergencyAudit.session_id.in_(scoped_session_ids))
            .values(session_id=None)
        )
        await session.execute(
            delete(CandidateTurn).where(CandidateTurn.session_id.in_(scoped_session_ids))
        )
        await session.execute(
            delete(CandidateSession).where(
                CandidateSession.id == target_session_id,
                CandidateSession.candidate_id == candidate_id,
            )
        )

    if target_idempotency_key:
        idem_clauses = [
            IdempotencyRecord.candidate_id == candidate_id,
            IdempotencyRecord.idempotency_key == target_idempotency_key,
            IdempotencyRecord.status == "CLAIMED",
        ]
        if target_endpoint:
            idem_clauses.append(IdempotencyRecord.endpoint == target_endpoint)
        if target_operation:
            idem_clauses.append(IdempotencyRecord.operation == target_operation)
        await session.execute(delete(IdempotencyRecord).where(*idem_clauses))

    if target_nonce_hex:
        await session.execute(
            delete(NonceLedger).where(
                NonceLedger.candidate_id == candidate_id,
                NonceLedger.nonce_hex == target_nonce_hex,
            )
        )

async def _check_active_and_expire_in_tx(
    session: AsyncSession,
    cand_sess: CandidateSession,
    expected_version: int,
    now: datetime,
) -> None:
    """
    Enforces session absolute lifetime (expires_at <= now) and configured sliding
    idle window (now - last_activity_at >= idle_ttl_sec) atomically inside the active transaction.
    Uses cand_sess.version from the locked row so timeout responses reflect the real persisted version.
    """
    exp_at = ensure_utc(cand_sess.expires_at)
    last_act = ensure_utc(cand_sess.last_activity_at)
    raw_idle = getattr(cand_sess, "idle_ttl_sec", 900)
    idle_limit = raw_idle if isinstance(raw_idle, int) and not isinstance(raw_idle, bool) and raw_idle > 0 else 900
    is_abs_expired = exp_at is not None and exp_at <= now
    is_idle_expired = last_act is not None and (now - last_act).total_seconds() >= idle_limit
    if is_abs_expired or is_idle_expired:
        persisted_ver = int(cand_sess.version) + 1
        res_t = await session.execute(
            update(CandidateSession)
            .where(
                CandidateSession.id == cand_sess.id,
                CandidateSession.candidate_id == cand_sess.candidate_id,
                CandidateSession.version == cand_sess.version,
                CandidateSession.session_state == cand_sess.session_state,
            )
            .values(
                session_state="TERMINATED_TIMEOUT",
                version=persisted_ver,
                last_activity_at=now,
            )
        )
        if res_t.rowcount != 1:
            raise OptimisticLockError("Concurrent modification during timeout transition")
        await session.flush()
        raise SessionTimeoutError(
            "Session expired due to idle timeout",
            persisted_version=persisted_ver,
            session_state="TERMINATED_TIMEOUT",
        )


async def intercept_personal_request_pre_turn(
    session: AsyncSession,
    session_id: str,
    expected_version: int,
    user_input: str,
    *,
    candidate_id: Optional[str] = None,
) -> Tuple[bool, str, int]:
    """
    Path 1: Pre-routing personal clinical request interception.
    Verifies candidate ownership, ACTIVE state, expected_version, and expiry BEFORE
    routing ambiguous or personal requests (ARCH-P3-05, Package 5).
    """
    now = datetime.now(timezone.utc)
    sess_res = await session.execute(
        select(CandidateSession)
        .with_for_update()
        .execution_options(populate_existing=True)
        .where(CandidateSession.id == session_id)
    )
    cand_sess = _assert_session_owner(sess_res.scalar_one_or_none(), session_id, candidate_id)
    if cand_sess.session_state != "ACTIVE":
        raise InvalidStateTransitionError(
            f"Cannot execute pre-turn check in session state {cand_sess.session_state}"
        )
    await _check_active_and_expire_in_tx(session, cand_sess, expected_version, now)
    if cand_sess.version != expected_version:
        raise OptimisticLockError(
            f"Version mismatch during pre-turn interception for session {session_id}"
        )

    decision = evaluate_request_intent(user_input)
    if decision.intent_category == RequestIntent.AMBIGUOUS_NON_EDUCATIONAL:
        return True, decision.safe_refusal_text or "Please clarify your educational viva inquiry.", expected_version

    if decision.intent_category != RequestIntent.PERSONAL_CLINICAL_REQUEST:
        return False, "", expected_version

    new_version = expected_version + 1

    # Atomic state transition to PAUSED_SAFETY_HOLD (turn_counter UNCHANGED, owner-scoped)
    stmt = (
        update(CandidateSession)
        .where(
            CandidateSession.id == session_id,
            CandidateSession.candidate_id == cand_sess.candidate_id,
            CandidateSession.version == expected_version,
            CandidateSession.session_state == "ACTIVE"
        )
        .values(
            session_state="PAUSED_SAFETY_HOLD",
            version=new_version,
            last_activity_at=now
        )
    )
    res = await session.execute(stmt)
    if res.rowcount != 1:
        raise OptimisticLockError(f"Pre-turn safety hold failed for session {session_id}")

    # Insert audit record (Category only, NO raw personal symptom text!)
    audit = EmergencyAudit(
        id=str(uuid.uuid4()),
        session_id=session_id,
        query_intent_category=decision.intent_category,
        input_length_chars=len(user_input.strip()),
        reason_code=decision.reason_code,
        timestamp=now
    )
    session.add(audit)
    await session.flush()
    return True, decision.safe_refusal_text or SAFE_REFUSAL_MESSAGE, new_version

async def advance_turn_atomic(
    session: AsyncSession,
    session_id: str,
    expected_version: int,
    user_input: str,
    *,
    candidate_id: Optional[str] = None,
) -> Tuple[CandidateTurn, int]:
    now = datetime.now(timezone.utc)

    # Verify session ownership, active state, and expiry with row lock
    sess_res = await session.execute(
        select(CandidateSession)
        .with_for_update()
        .execution_options(populate_existing=True)
        .where(CandidateSession.id == session_id)
    )
    cand_sess = _assert_session_owner(sess_res.scalar_one_or_none(), session_id, candidate_id)

    if cand_sess.session_state != "ACTIVE":
        raise InvalidStateTransitionError(f"Cannot advance turn in session state {cand_sess.session_state}")

    await _check_active_and_expire_in_tx(session, cand_sess, expected_version, now)

    new_turn_idx = cand_sess.turn_counter + 1
    new_version = expected_version + 1

    # Atomic turn counter increment and state transition to EVALUATING (owner-scoped)
    stmt = (
        update(CandidateSession)
        .where(
            CandidateSession.id == session_id,
            CandidateSession.candidate_id == cand_sess.candidate_id,
            CandidateSession.version == expected_version,
            CandidateSession.session_state == "ACTIVE"
        )
        .values(
            turn_counter=new_turn_idx,
            version=new_version,
            session_state="EVALUATING",
            last_activity_at=now
        )
    )
    res = await session.execute(stmt)
    if res.rowcount != 1:
        raise OptimisticLockError(f"Concurrent modification on session {session_id}")

    turn = CandidateTurn(
        id=str(uuid.uuid4()),
        session_id=session_id,
        turn_index=new_turn_idx,
        turn_state="RECEIVED",
        retrieval_state="PENDING",
        eval_state="PENDING_EVAL",
        user_input=user_input,
        safe_response=None, # Nullable while turn is pending
        version=1,
        created_at=now
    )
    session.add(turn)
    await session.flush()
    return turn, new_version

async def pause_safety_hold_atomic(
    session: AsyncSession,
    session_id: str,
    expected_version: int,
    turn_id: str,
    intent_category: str,
    input_chars: int,
    reason_code: str,
    *,
    candidate_id: Optional[str] = None,
) -> int:
    now = datetime.now(timezone.utc)
    new_version = expected_version + 1

    if candidate_id is not None:
        owner_res = await session.execute(
            select(CandidateSession)
            .with_for_update()
            .execution_options(populate_existing=True)
            .where(CandidateSession.id == session_id)
        )
        _assert_session_owner(owner_res.scalar_one_or_none(), session_id, candidate_id)

    # State transition: ACTIVE/EVALUATING -> PAUSED_SAFETY_HOLD (turn_counter UNCHANGED)
    where_clauses = [
        CandidateSession.id == session_id,
        CandidateSession.version == expected_version,
        CandidateSession.session_state.in_(["ACTIVE", "EVALUATING"]),
    ]
    if candidate_id is not None:
        where_clauses.append(CandidateSession.candidate_id == candidate_id)

    stmt = (
        update(CandidateSession)
        .where(*where_clauses)
        .values(
            session_state="PAUSED_SAFETY_HOLD",
            version=new_version,
            last_activity_at=now
        )
    )
    res = await session.execute(stmt)
    if res.rowcount != 1:
        raise OptimisticLockError(f"Failed to pause session {session_id}")

    # Suspend turn with strict session ownership check (B41-P1-04)
    refusal_msg = "This system is designed for educational surgical viva preparation and cannot assess personal symptoms or provide clinical advice. If you believe someone may be in immediate danger, contact local emergency services."
    turn_stmt = (
        update(CandidateTurn)
        .where(
            CandidateTurn.id == turn_id,
            CandidateTurn.session_id == session_id,
            CandidateTurn.turn_state.in_(["RECEIVED", "RETRIEVING", "GENERATING", "VALIDATING"])
        )
        .values(
            turn_state="SUSPENDED",
            safe_response=refusal_msg,
            eval_state="ABSTAINED"
        )
    )
    turn_res = await session.execute(turn_stmt)
    if turn_res.rowcount != 1:
        raise OptimisticLockError(f"Turn ownership or state mismatch for turn {turn_id}")

    # Insert audit record (Category only, NO raw personal symptom text!)
    audit = EmergencyAudit(
        id=str(uuid.uuid4()),
        session_id=session_id,
        query_intent_category=intent_category,
        input_length_chars=input_chars,
        reason_code=reason_code,
        timestamp=now
    )
    session.add(audit)
    await session.flush()
    return new_version

async def resume_session_atomic(
    session: AsyncSession,
    session_id: str,
    candidate_id: str,
    expected_version: int,
    auth_token: Optional[str] = None
) -> int:
    """
    Authenticated resume of a session in PAUSED_SAFETY_HOLD (B41-P1-09, B41-P3-06).
    Verifies candidate ownership, authorization, expiry, and optimistic lock with row lock.
    Restores session state to ACTIVE and resolves any suspended turn.
    """
    now = datetime.now(timezone.utc)
    new_version = expected_version + 1

    # Verify session ownership by candidate with FOR UPDATE row lock
    sess_res = await session.execute(
        select(CandidateSession)
        .with_for_update()
        .execution_options(populate_existing=True)
        .where(CandidateSession.id == session_id)
    )
    cand_sess = _assert_session_owner(sess_res.scalar_one_or_none(), session_id, candidate_id)

    if cand_sess.session_state == "PAUSED_SAFETY_HOLD" and cand_sess.version == expected_version:
        await _check_active_and_expire_in_tx(session, cand_sess, expected_version, now)

    stmt = (
        update(CandidateSession)
        .where(
            CandidateSession.id == session_id,
            CandidateSession.candidate_id == candidate_id,
            CandidateSession.version == expected_version,
            CandidateSession.session_state == "PAUSED_SAFETY_HOLD"
        )
        .values(
            session_state="ACTIVE",
            version=new_version,
            last_activity_at=now
        )
    )
    res = await session.execute(stmt)
    if res.rowcount != 1:
        raise OptimisticLockError(f"Failed to resume session {session_id} from PAUSED_SAFETY_HOLD (version conflict or state mismatch)")

    # Resolve any suspended turn associated with this session
    await session.execute(
        update(CandidateTurn)
        .where(
            CandidateTurn.session_id == session_id,
            CandidateTurn.turn_state == "SUSPENDED"
        )
        .values(
            turn_state="RESOLVED_SAFETY_HOLD"
        )
    )
    await session.flush()
    return new_version

async def finalize_turn_atomic(
    session: AsyncSession,
    session_id: str,
    expected_version: int,
    turn_id: str,
    safe_response: str,
    score: float,
    rubric_scores: Dict[str, Any],
    unsafe_drain_flag: bool = False,
    *,
    candidate_id: Optional[str] = None,
) -> int:
    now = datetime.now(timezone.utc)
    new_version = expected_version + 1
    new_sess_state = "DISQUALIFIED_UNSAFE" if unsafe_drain_flag else "ACTIVE"
    eval_state = "OVERRIDDEN_UNSAFE" if unsafe_drain_flag else "SCORED_PASS"
    effective_score = 0.0 if unsafe_drain_flag else score

    if candidate_id is not None:
        owner_res = await session.execute(
            select(CandidateSession)
            .with_for_update()
            .execution_options(populate_existing=True)
            .where(CandidateSession.id == session_id)
        )
        _assert_session_owner(owner_res.scalar_one_or_none(), session_id, candidate_id)

    # Update session (owner-scoped when candidate_id provided)
    where_clauses = [
        CandidateSession.id == session_id,
        CandidateSession.version == expected_version,
        CandidateSession.session_state == "EVALUATING",
    ]
    if candidate_id is not None:
        where_clauses.append(CandidateSession.candidate_id == candidate_id)

    sess_stmt = (
        update(CandidateSession)
        .where(*where_clauses)
        .values(
            session_state=new_sess_state,
            version=new_version,
            last_activity_at=now
        )
    )
    res = await session.execute(sess_stmt)
    if res.rowcount != 1:
        raise OptimisticLockError(f"Session {session_id} state conflict on finalize")

    # Update turn with strict session ownership check (B41-P1-05)
    turn_stmt = (
        update(CandidateTurn)
        .where(
            CandidateTurn.id == turn_id,
            CandidateTurn.session_id == session_id,
            CandidateTurn.turn_state.in_(["RECEIVED", "RETRIEVING", "GENERATING", "VALIDATING"])
        )
        .values(
            safe_response=safe_response,
            turn_state="RESPONDED_ANSWER",
            retrieval_state="EXECUTED_SUCCESS",
            eval_state=eval_state
        )
    )
    turn_res = await session.execute(turn_stmt)
    if turn_res.rowcount != 1:
        raise OptimisticLockError(f"Turn ownership or state conflict on finalize for turn {turn_id}")

    # Insert evaluation
    ev = Evaluation(
        id=str(uuid.uuid4()),
        turn_id=turn_id,
        score=effective_score,
        rubric_version="VIVA_RUBRIC_2026_V1",
        rubric_scores=rubric_scores,
        unsafe_drain_flag=unsafe_drain_flag,
        eval_outcome=eval_state,
        created_at=now
    )
    session.add(ev)
    await session.flush()
    return new_version

async def delete_session_atomic(
    session: AsyncSession,
    session_id: str,
    *,
    candidate_id: Optional[str] = None,
    commit: bool = True,
) -> bool:
    """
    Explicitly deletes a session with SQL-level candidate-scoped conditional DELETE
    (rowcount == 1 verification) executed BEFORE any child/audit mutations.
    - If no-match occurs (rowcount != 1), returns False immediately with ZERO partial
      mutations to turns, evaluations, or EmergencyAudits (safe even when commit=False).
    - When rowcount == 1, DB FKs (SQLite PRAGMA foreign_keys=ON / PostgreSQL) cascade
      turns/evaluations and SET NULL on EmergencyAudits atomically; defensive child
      DML cleans up any remaining orphans if FKs were disabled in a test engine.
    """
    stmt = (
        select(CandidateSession)
        .with_for_update()
        .execution_options(populate_existing=True)
        .where(CandidateSession.id == session_id)
    )
    res = await session.execute(stmt)
    sess_obj = res.scalar_one_or_none()
    if sess_obj is None:
        return False
    if candidate_id is not None and sess_obj.candidate_id != candidate_id:
        raise UnauthorizedSessionError(
            f"Candidate {candidate_id} is unauthorized for session {session_id}"
        )

    target_cid = candidate_id if candidate_id is not None else sess_obj.candidate_id
    del_res = await session.execute(
        delete(CandidateSession).where(
            CandidateSession.id == session_id,
            CandidateSession.candidate_id == target_cid,
        )
    )
    if (del_res.rowcount or 0) != 1:
        if commit:
            await session.rollback()
        return False

    # Defensive cleanup when foreign_keys pragma is disabled; no-op when FK cascades ran
    scoped_turn_ids = select(CandidateTurn.id).where(CandidateTurn.session_id == session_id)
    await session.execute(
        update(EmergencyAudit)
        .where(EmergencyAudit.session_id == session_id)
        .values(session_id=None)
    )
    await session.execute(
        delete(Evaluation).where(Evaluation.turn_id.in_(scoped_turn_ids))
    )
    await session.execute(
        delete(CandidateTurn).where(CandidateTurn.session_id == session_id)
    )
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True

async def purge_expired_sessions_atomic(
    session: AsyncSession,
    retention_days: int = 30,
    *,
    batch_size: int = 100,
) -> int:
    """
    Purges sessions using bounded, independently committed batches while preserving
    the existing expires_at OR 30-day created_at rule and audit SET NULL behavior.
    PostgreSQL workers claim rows with FOR UPDATE SKIP LOCKED so concurrent workers
    do not block on the same batch. A failed batch is rolled back without undoing
    batches already committed. Expired nonce cleanup remains in the final transaction.
    """
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or retention_days < 0:
        raise ValueError("retention_days must be a non-negative integer")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 500:
        raise ValueError("batch_size must be an integer between 1 and 500")
    try:
        from app.services.idempotency_service import cleanup_expired_nonces
    except ImportError:
        from backend.app.services.idempotency_service import cleanup_expired_nonces

    now = datetime.now(timezone.utc)
    threshold = now - timedelta(days=retention_days)
    dialect_name = session.get_bind().dialect.name
    count = 0
    try:
        while True:
            expired_stmt = (
                select(CandidateSession.id, CandidateSession.candidate_id)
                .where(CandidateSession.expires_at <= now)
                .order_by(CandidateSession.expires_at, CandidateSession.id)
                .limit(batch_size)
            )
            if dialect_name == "postgresql":
                expired_stmt = expired_stmt.with_for_update(skip_locked=True)
            expired_rows = (await session.execute(expired_stmt)).all()

            remaining = batch_size - len(expired_rows)
            aged_rows = []
            if remaining > 0:
                aged_stmt = select(CandidateSession.id, CandidateSession.candidate_id).where(
                    CandidateSession.created_at <= threshold
                )
                expired_ids = [row[0] for row in expired_rows]
                if expired_ids:
                    aged_stmt = aged_stmt.where(CandidateSession.id.not_in(expired_ids))
                aged_stmt = aged_stmt.order_by(
                    CandidateSession.created_at,
                    CandidateSession.id,
                ).limit(remaining)
                if dialect_name == "postgresql":
                    aged_stmt = aged_stmt.with_for_update(skip_locked=True)
                aged_rows = (await session.execute(aged_stmt)).all()

            rows = [*expired_rows, *aged_rows]
            if not rows:
                break

            batch_deleted = 0
            for session_id, candidate_id in rows:
                if await delete_session_atomic(
                    session,
                    session_id,
                    candidate_id=candidate_id,
                    commit=False,
                ):
                    batch_deleted += 1
            await session.commit()
            count += batch_deleted
            if batch_deleted == 0:
                raise RuntimeError(
                    "Retention purge selected candidate sessions but deleted none; "
                    "refusing to loop over the same batch"
                )

        await cleanup_expired_nonces(session, now=now, commit=False)
        await session.commit()
        return count
    except BaseException:
        await session.rollback()
        raise

