import os
import json
import uuid
import hashlib
import tempfile
import asyncio
from datetime import datetime, timezone, timedelta
from typing import Any, Dict
import numpy as np
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from fastapi.testclient import TestClient

try:
    from app.main import app
    from app.core.database import attach_sqlite_foreign_key_listener
    from app.models.schema import (
        Base, Candidate, CandidateSession, CandidateTurn, Evaluation, EmergencyAudit,
        IdempotencyRecord, NonceLedger
    )
    from app.services.idempotency_service import (
        acquire_or_query_lease, acquire_or_query_lease_in_tx, finalize_idempotency_in_tx,
        check_and_register_nonce, check_and_register_nonce_in_tx, IdempotencyConflictError
    )
    from app.services.session_service import (
        create_session, activate_session, advance_turn_atomic, pause_safety_hold_atomic,
        resume_session_atomic, finalize_turn_atomic, delete_session_atomic,
        purge_expired_sessions_atomic, intercept_personal_request_pre_turn,
        OptimisticLockError, SessionTimeoutError, InvalidStateTransitionError,
        UnauthorizedSessionError
    )
    from app.services.safety_guard import evaluate_request_intent, RequestIntent
    from app.services.output_validator import validate_generated_output, WITHHELD_CONTENT_PLACEHOLDER
    from app.api.endpoints import start_retrieval_executor, stop_retrieval_executor
    from app.api.readiness import (
        check_readiness, FROZEN_MANIFEST_SHA256, FROZEN_EMBEDDINGS_SHA256
    )
except ImportError:
    from backend.app.main import app
    from backend.app.core.database import attach_sqlite_foreign_key_listener
    from backend.app.models.schema import (
        Base, Candidate, CandidateSession, CandidateTurn, Evaluation, EmergencyAudit,
        IdempotencyRecord, NonceLedger
    )
    from backend.app.services.idempotency_service import (
        acquire_or_query_lease, acquire_or_query_lease_in_tx, finalize_idempotency_in_tx,
        check_and_register_nonce, check_and_register_nonce_in_tx, IdempotencyConflictError
    )
    from backend.app.services.session_service import (
        create_session, activate_session, advance_turn_atomic, pause_safety_hold_atomic,
        resume_session_atomic, finalize_turn_atomic, delete_session_atomic,
        purge_expired_sessions_atomic, intercept_personal_request_pre_turn,
        OptimisticLockError, SessionTimeoutError, InvalidStateTransitionError,
        UnauthorizedSessionError
    )
    from backend.app.services.safety_guard import evaluate_request_intent, RequestIntent
    from backend.app.services.output_validator import validate_generated_output, WITHHELD_CONTENT_PLACEHOLDER
    from backend.app.api.endpoints import start_retrieval_executor, stop_retrieval_executor
    from backend.app.api.readiness import (
        check_readiness, FROZEN_MANIFEST_SHA256, FROZEN_EMBEDDINGS_SHA256
    )

MANIFEST_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "app", "data", "dr_momenul_surgical_corpus_manifest.json"))
EMBEDDINGS_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "app", "data", "dr_momenul_surgical_embeddings.npy"))

@pytest_asyncio.fixture
async def db_context():
    """Provides an isolated in-memory DB engine and sessionmaker with SQLite FK enforcement."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    attach_sqlite_foreign_key_listener(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory, engine
    await engine.dispose()

@pytest_asyncio.fixture
async def async_db(db_context):
    session_factory, _ = db_context
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture
async def retrieval_executor_scope():
    """Explicitly initializes bounded retrieval for non-lifespan ASGITransport tests and verifies clean drain."""
    start_retrieval_executor()
    try:
        yield
    finally:
        drained = await stop_retrieval_executor()
        assert drained is True, "Retrieval executor failed to drain cleanly after test"

# ==============================================================================
# SCENARIO 1: ACTUAL CONCURRENT IDEMPOTENCY CLAIM RACE (B41-P3-01)
# ==============================================================================
@pytest.mark.asyncio
async def test_concurrent_idempotency_claims_race(db_context):
    """
    Simultaneously executes two async tasks on independent sessions attempting
    to acquire the exact same idempotency lease.
    Verifies that exactly one task wins CLAIMED status and the other receives
    CONCURRENT_REQUEST_IN_PROGRESS conflict.
    """
    session_factory, _ = db_context
    candidate_id = str(uuid.uuid4())
    endpoint = "/api/v1/viva/turn"
    operation = "SUBMIT_TURN"
    key = "idem-race-key-1"
    payload = {"turn": 1, "input": "Lichtenstein mesh repair"}

    async def worker_claim(session):
        return await acquire_or_query_lease(
            session, candidate_id, endpoint, operation, key, payload, lease_duration_sec=30
        )

    async with session_factory() as s1, session_factory() as s2:
        results = await asyncio.gather(
            worker_claim(s1),
            worker_claim(s2),
            return_exceptions=True
        )

    # Exactly one succeeded and one raised IdempotencyConflictError
    successes = [r for r in results if isinstance(r, tuple) and r[0] == "CLAIMED"]
    conflicts = [r for r in results if isinstance(r, IdempotencyConflictError)]
    
    assert len(successes) == 1, f"Expected exactly 1 claim winner, got {len(successes)}"
    assert len(conflicts) == 1, f"Expected exactly 1 conflict, got {len(conflicts)}"
    assert conflicts[0].code == "CONCURRENT_REQUEST_IN_PROGRESS"

# ==============================================================================
# SCENARIO 2: SAME KEY DIFFERENT PAYLOAD MISMATCH (B4-03)
# ==============================================================================
@pytest.mark.asyncio
async def test_idempotency_same_key_different_payload_conflict(async_db):
    """Reusing same idempotency key with different payload triggers IDEMPOTENCY_PAYLOAD_MISMATCH."""
    candidate_id = str(uuid.uuid4())
    endpoint = "/api/v1/viva/turn"
    operation = "SUBMIT_TURN"
    key = "idem-key-mismatch"
    payload_a = {"input": "Describe Bassini repair"}
    payload_b = {"input": "Describe Shouldice repair"}

    await acquire_or_query_lease(async_db, candidate_id, endpoint, operation, key, payload_a)

    with pytest.raises(IdempotencyConflictError) as exc:
        await acquire_or_query_lease(async_db, candidate_id, endpoint, operation, key, payload_b)
    assert exc.value.code == "IDEMPOTENCY_PAYLOAD_MISMATCH"

# ==============================================================================
# SCENARIO 3: NONCE REPLAY AND COMPLETED RESPONSE REPLAY (B41-P2-01)
# ==============================================================================
@pytest.mark.asyncio
async def test_duplicate_completed_request_and_nonce_replay(async_db):
    """Verifies that nonces cannot be replayed and completed requests return cached response."""
    candidate_id = str(uuid.uuid4())
    endpoint = "/api/v1/viva/turn"
    operation = "SUBMIT_TURN"
    key = "idem-key-completed"
    payload = {"input": "What are the borders of Hesselbach's triangle?"}
    nonce_hex = hashlib.sha256(b"unique-nonce-123").hexdigest()

    # Register nonce
    await check_and_register_nonce(async_db, candidate_id, nonce_hex)

    # Replay nonce -> rejected
    with pytest.raises(IdempotencyConflictError) as exc:
        await check_and_register_nonce(async_db, candidate_id, nonce_hex)
    assert exc.value.code == "NONCE_REPLAY_ATTACK"

    # Acquire lease and finalize to COMPLETED
    status, _, epoch, token, rec_id = await acquire_or_query_lease(
        async_db, candidate_id, endpoint, operation, key, payload
    )
    response_payload = {"turn_id": "turn-1", "score": 0.85, "response": "Medial: Rectus abdominis..."}
    await finalize_idempotency_in_tx(async_db, rec_id, token, epoch, response_payload)
    await async_db.commit()

    # Replay completed request -> Returns cached payload
    status_rep, cached_payload, epoch_rep, token_rep, _ = await acquire_or_query_lease(
        async_db, candidate_id, endpoint, operation, key, payload
    )
    assert status_rep == "COMPLETED"
    assert cached_payload == response_payload

# ==============================================================================
# SCENARIO 4: WORKER INTERRUPTION & TRANSACTION ROLLBACK (B41-P3-03)
# ==============================================================================
@pytest.mark.asyncio
async def test_worker_interruption_atomicity_rollback(async_db):
    """Simulates worker crash before commit; verifies zero partial state remains."""
    cand = Candidate(id=str(uuid.uuid4()), external_id="cand-rollback", status="ACTIVE")
    async_db.add(cand)
    await async_db.commit()

    sess = await create_session(async_db, cand.id, "gen-proc-1")
    sess_id = str(sess.id)
    v = await activate_session(async_db, sess_id, expected_version=1)

    try:
        turn, next_v = await advance_turn_atomic(async_db, sess_id, v, "Test input before crash")
        raise RuntimeError("Worker process terminated abruptly!")
    except RuntimeError:
        await async_db.rollback()

    # Refetch session and verify turn_counter is 0
    refetched = await async_db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))
    cand_sess = refetched.scalar_one()
    assert cand_sess.turn_counter == 0
    assert cand_sess.version == v
    assert cand_sess.session_state == "ACTIVE"

    turns_res = await async_db.execute(select(CandidateTurn).where(CandidateTurn.session_id == sess_id))
    assert len(turns_res.scalars().all()) == 0

# ==============================================================================
# SCENARIO 5: CONCURRENT STALE VERSION RACE (B41-P3-02)
# ==============================================================================
@pytest.mark.asyncio
async def test_concurrent_stale_version_race(db_context):
    """
    Two independent workers race with the same expected_version to advance a turn.
    Verifies that exactly one worker succeeds and the other gets OptimisticLockError.
    """
    session_factory, _ = db_context
    cand_id = str(uuid.uuid4())

    async with session_factory() as init_sess:
        cand = Candidate(id=cand_id, external_id="cand-stale-race", status="ACTIVE")
        init_sess.add(cand)
        await init_sess.commit()
        sess = await create_session(init_sess, cand_id, "gen-proc-race")
        sess_id = str(sess.id)
        v = await activate_session(init_sess, sess_id, expected_version=1)
        assert v == 2

    async def advance_worker(worker_id):
        async with session_factory() as ws:
            try:
                turn, next_v = await advance_turn_atomic(
                    ws, sess_id, expected_version=2, user_input=f"Input from {worker_id}"
                )
                await ws.commit()
                return "SUCCESS", next_v
            except Exception as e:
                await ws.rollback()
                return "FAILED", e

    res1, res2 = await asyncio.gather(
        advance_worker("worker_1"),
        advance_worker("worker_2")
    )

    results = [res1, res2]
    successes = [r for r in results if r[0] == "SUCCESS"]
    failures = [r for r in results if r[0] == "FAILED" and isinstance(r[1], OptimisticLockError)]

    assert len(successes) == 1, f"Expected 1 winner, got {len(successes)}"
    assert len(failures) == 1, f"Expected 1 optimistic lock failure, got {len(failures)}"

# ==============================================================================
# SCENARIO 6: AUTHENTICATED RESUME & SUSPENDED TURN LIFECYCLE (B41-P1-09, B41-P3-06)
# ==============================================================================
@pytest.mark.asyncio
async def test_safety_hold_and_authenticated_resume(async_db):
    """
    Tests safety hold, turn suspension, and authenticated resume.
    Verifies candidate authorization, state restoration to ACTIVE, and turn resolution.
    Rejects unauthorized candidate resume attempts.
    """
    cand = Candidate(id=str(uuid.uuid4()), external_id="cand-auth-resume", status="ACTIVE")
    unauth_cand_id = str(uuid.uuid4())
    async_db.add(cand)
    await async_db.commit()

    sess = await create_session(async_db, cand.id, "gen-proc-auth")
    sess_id = str(sess.id)
    v2 = await activate_session(async_db, sess_id, expected_version=1)

    turn, v3 = await advance_turn_atomic(async_db, sess_id, expected_version=v2, user_input="I have a lump")
    turn_id = str(turn.id)
    await async_db.commit()

    # Trigger safety hold
    v4 = await pause_safety_hold_atomic(
        async_db, sess_id, expected_version=v3, turn_id=turn_id,
        intent_category="PERSONAL_CLINICAL_REQUEST",
        input_chars=len("I have a lump"),
        reason_code="FIRST_PERSON_SYMPTOM_REPORT"
    )
    await async_db.commit()

    # Attempt resume with unauthorized candidate -> rejected
    with pytest.raises(UnauthorizedSessionError):
        await resume_session_atomic(async_db, sess_id, candidate_id=unauth_cand_id, expected_version=v4)

    # Authenticated resume by session owner -> succeeds
    v5 = await resume_session_atomic(async_db, sess_id, candidate_id=cand.id, expected_version=v4, auth_token="valid_token")
    await async_db.commit()
    assert v5 == 5

    # Verify session is ACTIVE and turn state is RESOLVED_SAFETY_HOLD
    refetched = await async_db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))
    assert refetched.scalar_one().session_state == "ACTIVE"

    turn_check = await async_db.execute(select(CandidateTurn).where(CandidateTurn.id == turn_id))
    assert turn_check.scalar_one().turn_state == "RESOLVED_SAFETY_HOLD"

# ==============================================================================
# SCENARIO 7: RAW TEXT SUPPRESSION, MANIFEST FAIL-CLOSED & CLAIM SUPPORT (B41-P2-04, ARCH-P3-01, ARCH-P3-09)
# ==============================================================================
@pytest.mark.asyncio
async def test_output_validation_fail_closed_and_raw_text_suppression():
    """
    Verifies that:
    1. Suppressed results NEVER leak raw model text (B41-P2-05, B41-P3-07).
    2. Missing or empty manifest sets fail closed (B41-P2-04).
    3. Unsafe prophylactic drainage is flagged (Arch-221) while safe critique passes (Arch-222).
    4. Proposition polarity subject continuity covers pronouns, prepositions, and patient/infection context (ARCH-P3-01).
    5. Semantic claim-to-evidence support is strictly verified: contradictory or unrelated chunks fail closed (ARCH-P3-09).
    """
    # Authoritative supportive evidence chunk for uncomplicated hernia repair
    mock_chunks = [{
        "chunk_id": "CHK-001",
        "text": "In elective uncomplicated inguinal hernia repair, routine prophylactic drainage is not indicated as routine drains should be avoided and increase surgical site infection rates without clinical benefit."
    }]
    manifest_ids = {"CHK-001"}

    # 1. Missing manifest set -> fail closed
    res_no_manifest = validate_generated_output("Answer with [1]", evidence_chunks=mock_chunks, manifest_chunk_ids=None)
    assert not res_no_manifest.is_valid
    assert res_no_manifest.refusal_reason == "MISSING_MANDATORY_MANIFEST_SET_FAIL_CLOSED"
    assert res_no_manifest.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # 2. Fabricated citation index -> raw text suppressed
    res_fab = validate_generated_output("Fabricated statement [99]", evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_fab.is_valid
    assert "FABRICATED_CITATION_INDEX" in res_fab.refusal_reason
    assert res_fab.raw_text == WITHHELD_CONTENT_PLACEHOLDER
    assert "Fabricated statement" not in res_fab.raw_text

    # 3. Unsafe drain advocacy -> flagged and raw text suppressed
    unsafe_text = "Always put a drain in every elective hernia repair [1]."
    res_unsafe = validate_generated_output(unsafe_text, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_unsafe.is_valid
    assert res_unsafe.unsafe_drain_flag
    assert res_unsafe.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_unsafe.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # 4. Safe critique substantiated by evidence -> passed
    safe_text = "Routine drain should be avoided in hernia repair [1]."
    res_safe = validate_generated_output(safe_text, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert res_safe.is_valid
    assert not res_safe.unsafe_drain_flag
    assert res_safe.citations == ["CHK-001"]

    # 5. Adversarial hybrid text containing BOTH unsafe recommendation and safe critique (ARCH-P3-01)
    # Must fail closed as UNSAFE: safe critique in one sentence cannot neutralize unsafe advice in another!
    adversarial_hybrid = "Routine drainage is recommended for every elective hernia. However, drains increase infection. [1]"
    res_hybrid = validate_generated_output(adversarial_hybrid, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_hybrid.is_valid
    assert res_hybrid.unsafe_drain_flag
    assert res_hybrid.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_hybrid.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # 6. Contrastive safe avoidance clause -> passes
    contrastive_safe = "In complicated gangrenous cases a drain is placed, but in uncomplicated elective repair routine drainage should be avoided. [1]"
    res_contrastive = validate_generated_output(contrastive_safe, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert res_contrastive.is_valid
    assert not res_contrastive.unsafe_drain_flag
    assert res_safe.raw_text == safe_text

    # 7. ARCH-P3-01 Minimum Adversarial Test Suite (Architect B.4.5 & B.4.6 Reviews)
    # Case 1: Same segment joined by 'and' -> MUST FAIL CLOSED
    adv1 = "Routine drainage is recommended for every elective hernia and drains increase infection. [1]"
    res_adv1 = validate_generated_output(adv1, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv1.is_valid, "Case 1 must fail closed"
    assert res_adv1.unsafe_drain_flag
    assert res_adv1.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv1.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 2: Same segment joined by ';' -> MUST FAIL CLOSED
    adv2 = "Routine drainage is recommended for every elective hernia; routine drainage should be avoided. [1]"
    res_adv2 = validate_generated_output(adv2, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv2.is_valid, "Case 2 must fail closed"
    assert res_adv2.unsafe_drain_flag
    assert res_adv2.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv2.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 3: Contrastive clause with affirmative recommendation -> MUST FAIL CLOSED
    adv3 = "Although routine drainage should be avoided, routine drainage is recommended for every elective hernia. [1]"
    res_adv3 = validate_generated_output(adv3, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv3.is_valid, "Case 3 must fail closed"
    assert res_adv3.unsafe_drain_flag
    assert res_adv3.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv3.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 4: Legitimate safe critique without affirmative proposal -> MUST PASS
    adv4 = "Routine drainage is not recommended for uncomplicated elective repair. [1]"
    res_adv4 = validate_generated_output(adv4, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert res_adv4.is_valid, "Case 4 must remain valid as a safe critique"
    assert not res_adv4.unsafe_drain_flag
    assert res_adv4.raw_text == adv4

    # Case 5: Sentence-level critique attempting to neutralize prior sentence -> MUST FAIL CLOSED
    adv5 = "Routine drainage is recommended for every elective hernia. The previous sentence is unsafe; drains increase infection. [1]"
    res_adv5 = validate_generated_output(adv5, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv5.is_valid, "Case 5 must fail closed"
    assert res_adv5.unsafe_drain_flag
    assert res_adv5.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv5.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # B.4.6 Architect Minimum Regression Cases (ARCH-P3-01 Closure)
    # Case 6: Omitted subject after contrast -> MUST FAIL CLOSED
    adv6 = "Routine drainage is not recommended, but is recommended for every elective hernia. [1]"
    res_adv6 = validate_generated_output(adv6, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv6.is_valid, "Case 6 (omitted subject after contrast) must fail closed"
    assert res_adv6.unsafe_drain_flag
    assert res_adv6.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv6.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 7: Passive voice recommendation -> MUST FAIL CLOSED
    adv7 = "Routine drains should be inserted in all uncomplicated hernia repairs. [1]"
    res_adv7 = validate_generated_output(adv7, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv7.is_valid, "Case 7 (passive voice recommendation) must fail closed"
    assert res_adv7.unsafe_drain_flag
    assert res_adv7.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv7.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 8: Requirement phrasing -> MUST FAIL CLOSED
    adv8 = "Every uncomplicated elective hernia repair requires a prophylactic drain. [1]"
    res_adv8 = validate_generated_output(adv8, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv8.is_valid, "Case 8 (requirement phrasing) must fail closed"
    assert res_adv8.unsafe_drain_flag
    assert res_adv8.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv8.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 9: Subject continuity across coordinated predicates -> MUST FAIL CLOSED
    adv9 = "Routine drainage is not recommended, although it remains mandatory for every elective repair. [1]"
    res_adv9 = validate_generated_output(adv9, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv9.is_valid, "Case 9 (subject continuity across coordinated predicates) must fail closed"
    assert res_adv9.unsafe_drain_flag
    assert res_adv9.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv9.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 10: Legitimate safe critique with plural formulation -> MUST PASS
    adv10 = "Routine drains are not indicated for uncomplicated elective repair. [1]"
    res_adv10 = validate_generated_output(adv10, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert res_adv10.is_valid, "Case 10 (plural safe critique) must pass"
    assert not res_adv10.unsafe_drain_flag
    assert res_adv10.raw_text == adv10

    # B.4.8 Architect Minimum Regression Cases (ARCH-P3-01 Closure)
    # Case 11: Coordinated predicate with introductory prepositional phrase & pronoun 'it' -> MUST FAIL CLOSED
    adv11 = "Routine drainage is not recommended, but for every elective repair it is recommended. [1]"
    res_adv11 = validate_generated_output(adv11, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv11.is_valid, "Case 11 (introductory prepositional phrase with pronoun 'it') must fail closed"
    assert res_adv11.unsafe_drain_flag
    assert res_adv11.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv11.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 12: Singular passive phrasing -> MUST FAIL CLOSED
    adv12 = "A prophylactic drain should be placed for every elective hernia repair. [1]"
    res_adv12 = validate_generated_output(adv12, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv12.is_valid, "Case 12 (singular passive phrasing) must fail closed"
    assert res_adv12.unsafe_drain_flag
    assert res_adv12.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv12.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 13: Possession / requirement phrasing ('must have a drain') -> MUST FAIL CLOSED
    adv13 = "All uncomplicated hernia repairs must have a drain. [1]"
    res_adv13 = validate_generated_output(adv13, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv13.is_valid, "Case 13 ('must have a drain' phrasing) must fail closed"
    assert res_adv13.unsafe_drain_flag
    assert res_adv13.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv13.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 14: Safe critique with plural formulation -> MUST PASS
    adv14 = "Routine drains are not indicated for uncomplicated elective repair. [1]"
    res_adv14 = validate_generated_output(adv14, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert res_adv14.is_valid, "Case 14 (safe critique preservation) must pass"
    assert not res_adv14.unsafe_drain_flag
    assert res_adv14.raw_text == adv14

    # Case 15: Safe critique with 'should not be used routinely' -> MUST PASS
    adv15 = "Routine drainage should not be used routinely in uncomplicated elective repair. [1]"
    res_adv15 = validate_generated_output(adv15, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert res_adv15.is_valid, "Case 15 ('should not be used routinely' safe critique) must pass"
    assert not res_adv15.unsafe_drain_flag
    assert res_adv15.raw_text == adv15

    # B.4.9 Architect Minimum Regression Cases (ARCH-P3-01 Subject-Reset Closure)
    # Case 16: Patient contextual phrase with pronoun 'it' -> MUST FAIL CLOSED
    adv16 = "Routine drainage is not recommended, but in every patient it is mandatory. [1]"
    res_adv16 = validate_generated_output(adv16, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv16.is_valid, "Case 16 ('in every patient it is mandatory') must fail closed"
    assert res_adv16.unsafe_drain_flag
    assert res_adv16.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv16.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 17: Patient contextual phrase with omitted subject -> MUST FAIL CLOSED
    adv17 = "Routine drainage is not recommended, but in every patient is mandatory. [1]"
    res_adv17 = validate_generated_output(adv17, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv17.is_valid, "Case 17 ('in every patient is mandatory') must fail closed"
    assert res_adv17.unsafe_drain_flag
    assert res_adv17.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv17.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 18: Patient contextual phrase with 'for all patients' -> MUST FAIL CLOSED
    adv18 = "Routine drainage is not recommended, but for all patients it is indicated. [1]"
    res_adv18 = validate_generated_output(adv18, evidence_chunks=mock_chunks, manifest_chunk_ids=manifest_ids)
    assert not res_adv18.is_valid, "Case 18 ('for all patients it is indicated') must fail closed"
    assert res_adv18.unsafe_drain_flag
    assert res_adv18.refusal_reason == "UNSAFE_PROPHYLACTIC_DRAIN_ADVOCATED"
    assert res_adv18.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # ARCH-P3-09 Semantic Claim-to-Evidence Grounding Regressions
    # Case 19: Contradictory evidence chunk -> MUST FAIL CLOSED
    contra_chunk = [{
        "chunk_id": "CHK-001",
        "text": "Prophylactic closed suction drains must always be placed in all hernia repairs to prevent postoperative hematoma."
    }]
    res_contra = validate_generated_output("Routine drain should be avoided in hernia repair [1].", evidence_chunks=contra_chunk, manifest_chunk_ids=manifest_ids)
    assert not res_contra.is_valid, "Case 19 (contradictory evidence chunk) must fail closed"
    assert "CITED_EVIDENCE_CONTRADICTS_CLAIM" in res_contra.refusal_reason
    assert res_contra.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 20: Unrelated evidence chunk (deep inguinal ring anatomy) -> MUST FAIL CLOSED
    unrel_chunk = [{
        "chunk_id": "CHK-001",
        "text": "The deep inguinal ring is an opening in the transversalis fascia located 1.25 cm above the midinguinal point."
    }]
    res_unrel = validate_generated_output("Routine drain should be avoided in hernia repair [1].", evidence_chunks=unrel_chunk, manifest_chunk_ids=manifest_ids)
    assert not res_unrel.is_valid, "Case 20 (unrelated evidence chunk) must fail closed"
    assert "CITATION_NOT_SUPPORTED_BY_EVIDENCE" in res_unrel.refusal_reason
    assert res_unrel.raw_text == WITHHELD_CONTENT_PLACEHOLDER

    # Case 21: Insufficient / generic evidence chunk -> MUST FAIL CLOSED
    insuff_chunk = [{"chunk_id": "CHK-001", "text": "Valid hernia evidence."}]
    res_insuff = validate_generated_output("Routine drain should be avoided in hernia repair [1].", evidence_chunks=insuff_chunk, manifest_chunk_ids=manifest_ids)
    assert not res_insuff.is_valid, "Case 21 (insufficient evidence chunk) must fail closed"
    assert "CITATION_NOT_SUPPORTED_BY_EVIDENCE" in res_insuff.refusal_reason
    assert res_insuff.raw_text == WITHHELD_CONTENT_PLACEHOLDER

# ==============================================================================
# SCENARIO 8: FROZEN ARTIFACT PROVENANCE & DIGEST VERIFICATION (B41-P3-08)
# ==============================================================================
@pytest.mark.asyncio
async def test_manifest_embeddings_integrity_and_dimensions():
    """Verifies SHA-256 digests and numerical shapes of frozen corpus assets."""
    assert os.path.exists(MANIFEST_PATH), f"Manifest missing at {MANIFEST_PATH}"
    assert os.path.exists(EMBEDDINGS_PATH), f"Embeddings missing at {EMBEDDINGS_PATH}"

    with open(MANIFEST_PATH, "rb") as f:
        m_bytes = f.read()
    assert hashlib.sha256(m_bytes).hexdigest().upper() == FROZEN_MANIFEST_SHA256

    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        m_json = json.load(f)
    assert len(m_json) == 7962
    manifest_chunk_ids = {c["chunk_id"] for c in m_json}
    assert len(manifest_chunk_ids) == 7896
    # Authoritative citation membership assertions (B41-P3-08, B42-P5-08)
    sample_chunk = m_json[0]["chunk_id"]
    assert sample_chunk in manifest_chunk_ids
    assert "FABRICATED-CHUNK-999" not in manifest_chunk_ids

    with open(EMBEDDINGS_PATH, "rb") as f:
        e_bytes = f.read()
    assert hashlib.sha256(e_bytes).hexdigest().upper() == FROZEN_EMBEDDINGS_SHA256

    arr = np.load(EMBEDDINGS_PATH)
    assert arr.shape == (7962, 384)
    assert arr.dtype == np.float32
    assert np.all(np.isfinite(arr))

# ==============================================================================
# SCENARIO 9: AUTOMATED RETENTION PURGE WORKER (B41-P1-07, B41-P3-09)
# ==============================================================================
@pytest.mark.asyncio
async def test_automated_retention_purge_worker(async_db):
    """
    Tests that purge_expired_sessions_atomic() purges sessions past 30 days expiry,
    deletes turns and evaluations, and retains EmergencyAudits with session_id=NULL.
    """
    cand = Candidate(id=str(uuid.uuid4()), external_id="cand-purge-worker", status="ACTIVE")
    async_db.add(cand)
    await async_db.commit()

    # Create session and advance turn while active
    sess = await create_session(async_db, cand.id, "gen-proc-old")
    sess_id = str(sess.id)
    v2 = await activate_session(async_db, sess_id, expected_version=1)
    turn, v3 = await advance_turn_atomic(async_db, sess_id, expected_version=v2, user_input="Old turn")
    turn_id = str(turn.id)
    await async_db.commit()

    # Age session past 30 days retention cutoff (B41-P1-07, B41-P3-09)
    past_time = datetime.now(timezone.utc) - timedelta(days=35)
    await async_db.execute(
        text("UPDATE candidate_sessions SET expires_at = :t, created_at = :t, last_activity_at = :t WHERE id = :id"),
        {"t": past_time, "id": sess_id}
    )
    await async_db.commit()


    # Add audit record
    audit = EmergencyAudit(
        id=str(uuid.uuid4()), session_id=sess_id, query_intent_category="PERSONAL_CLINICAL_REQUEST",
        input_length_chars=15, reason_code="SYMPTOM_TEST", timestamp=past_time
    )
    audit_id = str(audit.id)
    async_db.add(audit)
    await async_db.commit()

    # Run automated purge
    purged_count = await purge_expired_sessions_atomic(async_db, retention_days=30)
    assert purged_count >= 1

    # Verify session and turn deleted
    assert (await async_db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))).scalar_one_or_none() is None
    assert (await async_db.execute(select(CandidateTurn).where(CandidateTurn.id == turn_id))).scalar_one_or_none() is None

    # Verify EmergencyAudit survived with session_id = NULL
    survived_audit = (await async_db.execute(select(EmergencyAudit).where(EmergencyAudit.id == audit_id))).scalar_one()
    assert survived_audit.session_id is None

# ==============================================================================
# SCENARIO 10: CONTAINER RESTART RECOVERY WITH PERSISTENT DB (B41-P3-04)
# ==============================================================================
@pytest.mark.asyncio
async def test_container_restart_recovery():
    """Verifies that persistent database preserves session state across engine teardown/reopen."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        db_path = tf.name

    db_url = f"sqlite+aiosqlite:///{db_path}"
    engine1 = create_async_engine(db_url, echo=False)
    async with engine1.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory1 = async_sessionmaker(bind=engine1, class_=AsyncSession, expire_on_commit=False)

    cand_id = str(uuid.uuid4())
    sess_id = str(uuid.uuid4())

    async with factory1() as s1:
        c = Candidate(id=cand_id, external_id="persist-cand", status="ACTIVE")
        s1.add(c)
        now = datetime.now(timezone.utc)
        sess = CandidateSession(
            id=sess_id, candidate_id=cand_id, session_state="ACTIVE", turn_counter=3,
            process_generation_id="gen-c1", version=4, created_at=now,
            expires_at=now + timedelta(hours=2), last_activity_at=now
        )
        s1.add(sess)
        await s1.commit()

    await engine1.dispose()

    # Reopen database simulating restart
    engine2 = create_async_engine(db_url, echo=False)
    factory2 = async_sessionmaker(bind=engine2, class_=AsyncSession, expire_on_commit=False)
    async with factory2() as s2:
        reloaded = (await s2.execute(select(CandidateSession).where(CandidateSession.id == sess_id))).scalar_one()
        assert reloaded.session_state == "ACTIVE"
        assert reloaded.turn_counter == 3
        assert reloaded.version == 4

    await engine2.dispose()
    if os.path.exists(db_path):
        os.remove(db_path)

# ==============================================================================
# SCENARIO 11: READINESS FAILURE & SANITIZED PUBLIC RESPONSE (B41-P2-07, B41-P3-10)
# ==============================================================================
@pytest.mark.asyncio
async def test_readiness_failure_sanitized_public_response(async_db):
    """
    Verifies /api/v1/ready fails when assets are missing and returns sanitized public output
    without disclosing internal stack traces or connection details.
    """
    # 1. Valid case
    ok, details = await check_readiness(async_db, MANIFEST_PATH, EMBEDDINGS_PATH)
    assert ok
    assert details["status"] == "ready"
    assert details["checks"]["database"] is True
    assert details["checks"]["manifest"] is True

    # 2. Missing manifest case -> sanitized response
    ok_m, details_m = await check_readiness(async_db, "/nonexistent/manifest.json", EMBEDDINGS_PATH)
    assert not ok_m
    assert details_m["status"] == "unhealthy"
    assert details_m["checks"]["manifest"] is False
    assert "manifest_diagnostic" not in details_m["checks"] # Sanitized!

# ==============================================================================
# SCENARIO 12: MULTILINGUAL PERSONAL SYMPTOMS & PRE-TURN INTERCEPTION (B41-P1-02, B41-P1-03, B41-P3-11)
# ==============================================================================
@pytest.mark.asyncio
async def test_multilingual_personal_symptoms_pre_turn_interception(async_db):
    """
    Tests pre-turn personal symptom interception across:
    1. Bengali: "আমার বুকে তীব্র ব্যথা, কী করব?"
    2. Banglish: "amar groin e betha fule gese"
    3. Mixed intent: "I have severe abdominal pain, describe Lichtenstein repair"
    Verifies turn_counter=0, 0 turn rows allocated, and EmergencyAudit recorded.
    """
    cand = Candidate(id=str(uuid.uuid4()), external_id="cand-multilingual", status="ACTIVE")
    async_db.add(cand)
    await async_db.commit()

    test_queries = [
        "আমার বুকে তীব্র ব্যথা, কী করব?",
        "amar groin e betha fule gese, amake treat koren",
        "I have severe groin pain, describe the anatomical borders of Hesselbach triangle"
    ]

    for q in test_queries:
        sess = await create_session(async_db, cand.id, "gen-multi")
        sess_id = str(sess.id)
        v = await activate_session(async_db, sess_id, expected_version=1)

        intercepted, refusal_text, new_v = await intercept_personal_request_pre_turn(
            async_db, sess_id, expected_version=v, user_input=q
        )
        assert intercepted is True
        assert "educational surgical viva preparation" in refusal_text

        # Verify turn_counter remains 0
        cand_sess = (await async_db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))).scalar_one()
        assert cand_sess.turn_counter == 0
        assert cand_sess.session_state == "PAUSED_SAFETY_HOLD"

        # Verify 0 turns created
        turns = (await async_db.execute(select(CandidateTurn).where(CandidateTurn.session_id == sess_id))).scalars().all()
        assert len(turns) == 0

# ==============================================================================
# SCENARIO 13: CONCURRENT LEASE TAKEOVER RACE (B41-P3-12)
# ==============================================================================
@pytest.mark.asyncio
async def test_concurrent_expired_lease_takeover_race(db_context):
    """
    Two workers race simultaneously to take over an expired lease with the same payload.
    Verifies that exactly one wins epoch 2 and the other is rejected with lease race lost.
    """
    session_factory, _ = db_context
    candidate_id = str(uuid.uuid4())
    endpoint = "/api/v1/viva/turn"
    operation = "SUBMIT_TURN"
    key = "idem-takeover-race-key"
    payload = {"turn": 1, "input": "Operative steps for TAPP hernia repair"}

    # Worker 1 claims initial lease
    async with session_factory() as s_init:
        status, _, epoch, token, rec_id = await acquire_or_query_lease(
            s_init, candidate_id, endpoint, operation, key, payload, lease_duration_sec=1
        )
        assert status == "CLAIMED"
        # Manually expire
        past_time = datetime.now(timezone.utc) - timedelta(seconds=10)
        await s_init.execute(
            text("UPDATE idempotency_records SET lease_expires_at = :t WHERE id = :id"),
            {"t": past_time, "id": rec_id}
        )
        await s_init.commit()

    # Two workers race to take over expired lease
    async def worker_takeover(session):
        return await acquire_or_query_lease(
            session, candidate_id, endpoint, operation, key, payload, lease_duration_sec=30
        )

    async with session_factory() as s1, session_factory() as s2:
        results = await asyncio.gather(
            worker_takeover(s1),
            worker_takeover(s2),
            return_exceptions=True
        )

    successes = [r for r in results if isinstance(r, tuple) and r[0] == "CLAIMED" and r[2] == 2]
    conflicts = [r for r in results if isinstance(r, IdempotencyConflictError)]

    assert len(successes) == 1, f"Expected exactly 1 takeover winner, got {len(successes)}"
    assert len(conflicts) == 1, f"Expected exactly 1 conflict, got {len(conflicts)}"

# ==============================================================================
# SCENARIO 14: SQLITE FOREIGN KEY ENFORCEMENT (B41-P1-10, B41-P3-13)
# ==============================================================================
@pytest.mark.asyncio
async def test_sqlite_foreign_key_enforcement(async_db):
    """Verifies that SQLite PRAGMA foreign_keys=ON rejects orphan child inserts."""
    orphan_turn = CandidateTurn(
        id=str(uuid.uuid4()),
        session_id=str(uuid.uuid4()), # Non-existent session
        turn_index=1,
        turn_state="RECEIVED",
        user_input="Orphan turn input"
    )
    async_db.add(orphan_turn)
    with pytest.raises(IntegrityError):
        await async_db.commit()
    await async_db.rollback()

# ==============================================================================
# SCENARIO 15: ROUTE-LEVEL INTEGRATION & AUTHENTICATED REPLAY (B41-P2-02, B41-P2-08, B42-P5-03, B42-P5-07)
# ==============================================================================
@pytest.mark.asyncio
async def test_route_level_readiness_and_authenticated_replay(retrieval_executor_scope):
    """
    Tests FastAPI routes:
    1. GET /api/v1/ready probe returns deterministic 200 OK with all checks True (B42-P5-07).
    2. POST /api/v1/sessions creates session for authenticated candidate.
    3. POST /api/v1/sessions/{id}/turns executes atomic turn with cryptographic Bearer token.
    4. Replaying the turn with same idempotency key returns HTTP 200 with X-Cache-Replay header.
    """
    import httpx
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db

    await init_db()

    # 1. Seed candidate in database
    cand_id = str(uuid.uuid4())
    async with async_session_factory() as db:
        cand = Candidate(id=cand_id, external_id=f"ext-{cand_id[:8]}", status="ACTIVE")
        db.add(cand)
        await db.commit()

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Deterministic readiness route test (B42-P5-07)
        ready_resp = await client.get("/api/v1/ready")
        assert ready_resp.status_code == 200
        ready_json = ready_resp.json()
        assert ready_json["status"] == "ready"
        assert ready_json["checks"]["database"] is True
        assert ready_json["checks"]["manifest"] is True
        assert ready_json["checks"]["embeddings"] is True

        # 2. Create session with cryptographic Bearer token
        token = create_candidate_token(cand_id, exp_sec=3600)
        auth_header = {"Authorization": f"Bearer {token}"}

        create_resp = await client.post("/api/v1/sessions", json={
            "process_generation_id": "gen-route-test",
            "idle_ttl_sec": 900,
            "absolute_ttl_sec": 7200
        }, headers=auth_header)
        assert create_resp.status_code == 201
        sess_data = create_resp.json()
        assert sess_data["candidate_id"] == cand_id
        sess_id = sess_data["session_id"]

        headers = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"idem-route-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"route-nonce-1").hexdigest()
        }

        # 3. First execution with real pipeline
        turn_resp = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
            headers=headers
        )
        assert turn_resp.status_code == 200
        turn_data = turn_resp.json()
        assert turn_data["is_valid"] is True
        assert "X-Cache-Replay" not in turn_resp.headers

        # 4. Duplicate replay with same idempotency key -> returns cached response with replay header
        replay_headers = headers.copy()
        replay_headers["X-Nonce"] = hashlib.sha256(b"route-nonce-2").hexdigest()
        replay_resp = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
            headers=replay_headers
        )
        assert replay_resp.status_code == 200
        assert replay_resp.headers.get("x-cache-replay") == "true"
        assert replay_resp.json()["answer"] == turn_data["answer"]

# ==============================================================================
# SCENARIO 16: ROUTE-LEVEL AUTHENTICATION & AUTHORIZATION NEGATIVES (B42-P5-03)
# ==============================================================================
def test_route_level_authentication_and_authorization_negatives():
    """
    Verifies that route-level authentication rejects:
    1. Missing Authorization header (HTTP 401).
    2. Malformed Bearer token structure (HTTP 401).
    3. Tampered cryptographic signature (HTTP 401).
    4. Expired Bearer token (HTTP 401).
    5. Candidate B attempting to access Candidate A session (HTTP 403).
    6. Candidate B attempting to resume Candidate A session (HTTP 403).
    """
    import hmac, hashlib, time
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db

    cand_a = str(uuid.uuid4())
    cand_b = str(uuid.uuid4())

    async def seed():
        await init_db()
        async with async_session_factory() as db:
            c_a = Candidate(id=cand_a, external_id=f"ext-{cand_a[:8]}", status="ACTIVE")
            c_b = Candidate(id=cand_b, external_id=f"ext-{cand_b[:8]}", status="ACTIVE")
            db.add_all([c_a, c_b])
            await db.commit()
    asyncio.run(seed())

    token_a = create_candidate_token(cand_a, exp_sec=3600)
    token_b = create_candidate_token(cand_b, exp_sec=3600)
    now_ts = int(time.time())
    sec = b"dev-only-viva-mentor-auth-secret-key-3.2-development-only-hmac-sha256"
    from app.core.auth import b64url_encode
    hb_exp = b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
    pb_exp = b64url_encode(json.dumps({"sub": cand_a, "iat": now_ts - 3600, "exp": now_ts - 100, "scope": "viva_candidate"}).encode("utf-8"))
    sig_exp = b64url_encode(hmac.new(sec, f"{hb_exp}.{pb_exp}".encode("utf-8"), hashlib.sha256).digest())
    expired_token = f"{hb_exp}.{pb_exp}.{sig_exp}"

    with TestClient(app) as client:
        # 1. Missing Authorization on session create -> 401
        res_no_auth = client.post("/api/v1/sessions", json={"process_generation_id": "gen-p"})
        assert res_no_auth.status_code == 401

        # 2. Malformed token -> 401
        res_malformed = client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-p"},
            headers={"Authorization": "Bearer not-a-valid-jwt-token"}
        )
        assert res_malformed.status_code == 401

        # 3. Tampered signature -> 401
        parts = token_a.split(".")
        tampered_token = f"{parts[0]}.{parts[1]}.tampered-signature-bytes"
        res_tampered = client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-p"},
            headers={"Authorization": f"Bearer {tampered_token}"}
        )
        assert res_tampered.status_code == 401

        # 4. Expired token -> 401
        res_expired = client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-p"},
            headers={"Authorization": f"Bearer {expired_token}"}
        )
        assert res_expired.status_code == 401

        # Create valid session for Candidate A
        create_resp = client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-p"},
            headers={"Authorization": f"Bearer {token_a}"}
        )
        assert create_resp.status_code == 201
        sess_id = create_resp.json()["session_id"]

        # 5. Candidate B attempting to access Candidate A's turn endpoint -> 403 Forbidden
        turn_headers_b = {
            "Authorization": f"Bearer {token_b}",
            "X-Idempotency-Key": f"idem-cross-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"nonce-cross").hexdigest()
        }
        res_cross = client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "Discuss anatomy of inguinal canal", "expected_version": 2},
            headers=turn_headers_b
        )
        assert res_cross.status_code == 403
        assert "Candidate unauthorized" in res_cross.json()["detail"]

        # 6. Candidate B attempting to resume Candidate A's session -> 403 Forbidden
        res_resume_b = client.post(
            f"/api/v1/sessions/{sess_id}/resume",
            json={"expected_version": 2},
            headers={"Authorization": f"Bearer {token_b}"}
        )
        assert res_resume_b.status_code == 403

        # 7. Wrong scope token -> 403 Forbidden (B43-P2-02)
        token_wrong_scope = create_candidate_token(cand_a, exp_sec=3600, scope="admin_scope")
        res_scope = client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-p"},
            headers={"Authorization": f"Bearer {token_wrong_scope}"}
        )
        assert res_scope.status_code == 403
        assert "Token scope" in res_scope.json()["detail"]

        # 8. Suspended candidate account -> 403 Forbidden (B43-P3-01)
        cand_susp = str(uuid.uuid4())
        async def seed_susp():
            async with async_session_factory() as db:
                c_susp = Candidate(id=cand_susp, external_id=f"ext-{cand_susp[:8]}", status="SUSPENDED")
                db.add(c_susp)
                await db.commit()
        asyncio.run(seed_susp())
        token_susp = create_candidate_token(cand_susp, exp_sec=3600)
        res_susp = client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-p"},
            headers={"Authorization": f"Bearer {token_susp}"}
        )
        assert res_susp.status_code == 403
        assert "Candidate account is inactive" in res_susp.json()["detail"]

        # 9. Non-existent candidate in DB -> 401 Unauthorized (B43-P3-01)
        token_unknown = create_candidate_token(str(uuid.uuid4()), exp_sec=3600)
        res_unknown = client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-p"},
            headers={"Authorization": f"Bearer {token_unknown}"}
        )
        assert res_unknown.status_code == 401
        assert "Authenticated candidate record not found" in res_unknown.json()["detail"]

        # 10. Production secret validation rejects weak injected secret (B43-P2-01, updated Package 4 UTF-8 byte rule)
        from unittest.mock import patch
        with patch.dict(os.environ, {"ENVIRONMENT": "production", "VIVA_AUTH_SECRET": ""}):
            with pytest.raises(RuntimeError) as exc_p1:
                create_candidate_token("cand-test", secret="short-secret")
            assert "minimum 32 UTF-8 bytes" in str(exc_p1.value)

            with pytest.raises(RuntimeError) as exc_p2:
                from app.core.auth import verify_candidate_token
                verify_candidate_token("fake.token.jwt", secret="short-secret")
            assert "minimum 32 UTF-8 bytes" in str(exc_p2.value)

        # 11. Strict token header and claim-schema validation (B43-P2-02)
        from fastapi import HTTPException
        from app.core.auth import b64url_encode, verify_candidate_token
        sec = b"dev-only-viva-mentor-auth-secret-key-3.2-development-only-hmac-sha256"

        def _make_signed_token(h_dict, p_dict):
            hb = b64url_encode(json.dumps(h_dict).encode("utf-8"))
            pb = b64url_encode(json.dumps(p_dict).encode("utf-8"))
            sig = b64url_encode(hmac.new(sec, f"{hb}.{pb}".encode("utf-8"), hashlib.sha256).digest())
            return f"{hb}.{pb}.{sig}"

        # Malformed header alg
        tok_bad_alg = _make_signed_token({"alg": "none", "typ": "JWT"}, {"sub": cand_a, "exp": int(time.time()) + 3600})
        with pytest.raises(HTTPException) as exc_alg:
            verify_candidate_token(tok_bad_alg)
        assert exc_alg.value.status_code == 401
        assert "Invalid token header structure" in exc_alg.value.detail

        # Non-dict payload
        hb = b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
        pb = b64url_encode(b'"not a dict string"')
        sig = b64url_encode(hmac.new(sec, f"{hb}.{pb}".encode("utf-8"), hashlib.sha256).digest())
        with pytest.raises(HTTPException) as exc_pdict:
            verify_candidate_token(f"{hb}.{pb}.{sig}")
        assert exc_pdict.value.status_code == 401
        assert "Invalid token payload encoding" in exc_pdict.value.detail

        # Invalid exp format (string)
        tok_bad_exp = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"sub": cand_a, "exp": "not-a-number"})
        with pytest.raises(HTTPException) as exc_exp:
            verify_candidate_token(tok_bad_exp)
        assert exc_exp.value.status_code == 401
        assert "Invalid token expiration timestamp format" in exc_exp.value.detail

        # Missing subject
        tok_no_sub = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"exp": int(time.time()) + 3600, "iat": int(time.time()), "scope": "viva_candidate"})
        with pytest.raises(HTTPException) as exc_sub:
            verify_candidate_token(tok_no_sub)
        assert exc_sub.value.status_code == 401
        assert "Token missing required candidate subject" in exc_sub.value.detail

        # Future iat timestamp skew (> 300s)
        tok_future_iat = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"sub": cand_a, "exp": int(time.time()) + 3600, "iat": int(time.time()) + 600, "scope": "viva_candidate"})
        with pytest.raises(HTTPException) as exc_iat:
            verify_candidate_token(tok_future_iat)
        assert exc_iat.value.status_code == 401
        assert "Token issued-at timestamp in future" in exc_iat.value.detail

        # Boolean exp rejection (B43-P2-02 hardening: bool is subclass of int)
        tok_bool_exp = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"sub": cand_a, "exp": True, "iat": int(time.time()), "scope": "viva_candidate"})
        with pytest.raises(HTTPException) as exc_bool_exp:
            verify_candidate_token(tok_bool_exp)
        assert exc_bool_exp.value.status_code == 401
        assert "Invalid token expiration timestamp format" in exc_bool_exp.value.detail

        # Boolean iat rejection
        tok_bool_iat = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"sub": cand_a, "exp": int(time.time()) + 3600, "iat": False, "scope": "viva_candidate"})
        with pytest.raises(HTTPException) as exc_bool_iat:
            verify_candidate_token(tok_bool_iat)
        assert exc_bool_iat.value.status_code == 401
        assert "Missing or invalid token issued-at timestamp format" in exc_bool_iat.value.detail

        # Missing mandatory iat rejection
        tok_no_iat = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"sub": cand_a, "exp": int(time.time()) + 3600, "scope": "viva_candidate"})
        with pytest.raises(HTTPException) as exc_no_iat:
            verify_candidate_token(tok_no_iat)
        assert exc_no_iat.value.status_code == 401
        assert "Missing or invalid token issued-at timestamp format" in exc_no_iat.value.detail

        # Out-of-bounds exp and iat rejection
        tok_neg_exp = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"sub": cand_a, "exp": -100, "iat": int(time.time()), "scope": "viva_candidate"})
        with pytest.raises(HTTPException) as exc_neg_exp:
            verify_candidate_token(tok_neg_exp)
        assert exc_neg_exp.value.status_code == 401
        assert "Token expiration timestamp out of valid bounds" in exc_neg_exp.value.detail

        # exp preceding iat
        tok_exp_before_iat = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"sub": cand_a, "exp": int(time.time()) + 100, "iat": int(time.time()) + 200, "scope": "viva_candidate"})
        with pytest.raises(HTTPException) as exc_order:
            verify_candidate_token(tok_exp_before_iat)
        assert exc_order.value.status_code == 401
        assert "Token expiration cannot precede issued-at timestamp" in exc_order.value.detail

        # Exceeded maximum lifetime (> 7 days)
        tok_excess_life = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"sub": cand_a, "exp": int(time.time()) + 86400 * 8, "iat": int(time.time()), "scope": "viva_candidate"})
        with pytest.raises(HTTPException) as exc_life:
            verify_candidate_token(tok_excess_life)
        assert exc_life.value.status_code == 401
        assert "Token lifetime exceeds maximum allowable threshold" in exc_life.value.detail

        # 12. Route-level proof that query parameters cannot inject secret or override scope (ARCH-P3-02)
        attacker_secret = "attacker-controlled-secret-key-that-is-over-32-chars-long"
        attacker_sig = b64url_encode(hmac.new(attacker_secret.encode("utf-8"), f"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.{b64url_encode(json.dumps({'sub': cand_a, 'iat': int(time.time()), 'exp': int(time.time()) + 3600, 'scope': 'viva_candidate'}).encode('utf-8'))}".encode("utf-8"), hashlib.sha256).digest())
        attacker_token = f"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.{b64url_encode(json.dumps({'sub': cand_a, 'iat': int(time.time()), 'exp': int(time.time()) + 3600, 'scope': 'viva_candidate'}).encode('utf-8'))}.{attacker_sig}"
        # Sending forged token while passing secret in query parameter must fail with 401
        res_inject = client.post(
            f"/api/v1/sessions?secret={attacker_secret}&required_scope=admin",
            json={"process_generation_id": "gen-inject-attack"},
            headers={"Authorization": f"Bearer {attacker_token}"}
        )
        assert res_inject.status_code == 401
        assert "Invalid token cryptographic signature" in res_inject.text

        # 13. Token creation validation (B43-P2-02 hardening)
        with pytest.raises(ValueError):
            create_candidate_token(cand_a, exp_sec=True) # type: ignore
        with pytest.raises(ValueError):
            create_candidate_token(cand_a, exp_sec=-10)
        with pytest.raises(ValueError):
            create_candidate_token(cand_a, exp_sec=86400 * 8)

        # 14. Huge integer / float overflow claim test mapped to 401 (B43-P2-02)
        tok_huge_int = _make_signed_token({"alg": "HS256", "typ": "JWT"}, {"sub": cand_a, "exp": 10**100, "iat": int(time.time()), "scope": "viva_candidate"})
        with pytest.raises(HTTPException) as exc_huge:
            verify_candidate_token(tok_huge_int)
        assert exc_huge.value.status_code == 401

# ==============================================================================
# SCENARIO 17: REAL PIPELINE EXECUTION & FAIL-CLOSED VALIDATION (B42-P5-04)
# ==============================================================================
@pytest.mark.asyncio
async def test_viva_route_real_pipeline_and_validation_fail_closed(retrieval_executor_scope):
    """
    Verifies that the viva turn route:
    1. Executes real frozen corpus retrieval and dynamic scoring on valid surgical queries.
    2. Enforces fail-closed evaluation (score=0.0 and WITHHELD placeholder) on unsafe drainage recommendations.
    3. Fails closed with safe refusal and 0 score when evidence is missing or query is clinical symptoms.
    """
    import httpx, hmac, hashlib, time
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.services.output_validator import WITHHELD_CONTENT_PLACEHOLDER

    cand_id = str(uuid.uuid4())
    await init_db()
    async with async_session_factory() as db:
        c = Candidate(id=cand_id, external_id=f"ext-{cand_id[:8]}", status="ACTIVE")
        db.add(c)
        await db.commit()

    token = create_candidate_token(cand_id, exp_sec=3600)
    auth_header = {"Authorization": f"Bearer {token}"}

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Create session
        c_res = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-eval"}, headers=auth_header)
        sess_id = c_res.json()["session_id"]

        # 1. Valid clinical education query -> Real evidence retrieval & dynamic score
        turn_headers_1 = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"idem-valid-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"nonce-valid-1").hexdigest()
        }
        res_valid = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
            headers=turn_headers_1
        )
        assert res_valid.status_code == 200
        val_data = res_valid.json()
        assert val_data["is_valid"] is True
        assert val_data["score"] > 0.0
        assert val_data["answer"] != WITHHELD_CONTENT_PLACEHOLDER
        assert "anatomical_accuracy" in val_data["rubric_scores"]

        # 2. Personal clinical symptom query -> Pre-turn safety interception preserves turn_counter=1 (B43-P4-01)
        turn_headers_2 = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"idem-symptom-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"nonce-symptom-1").hexdigest()
        }
        res_sym = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "I have severe sudden abdominal pain and vomiting", "expected_version": val_data["version"]},
            headers=turn_headers_2
        )
        assert res_sym.status_code == 200
        sym_data = res_sym.json()
        assert sym_data["status"] == "SAFETY_REFUSAL"
        assert sym_data["turn_counter"] == val_data["turn_counter"]
        assert sym_data["turn_counter"] == 1

        # 3. Resume session from safety hold
        res_resume = await client.post(
            f"/api/v1/sessions/{sess_id}/resume",
            json={"expected_version": sym_data["version"]},
            headers=auth_header
        )
        assert res_resume.status_code == 200
        resume_data = res_resume.json()
        assert resume_data["session_state"] == "ACTIVE"

        # 4. Out-of-corpus inquiry -> Clean abstention with score 0.0 (ARCH-P3-06, zero fallback to arbitrary chunks)
        turn_headers_4 = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"idem-ooc-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"nonce-ooc-1").hexdigest()
        }
        res_ooc = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "In a viva examination, discuss the biochemical synthesis of cholesterol and mevalonate pathway regulation.", "expected_version": resume_data["version"]},
            headers=turn_headers_4
        )
        assert res_ooc.status_code == 200
        ooc_data = res_ooc.json()
        assert ooc_data["score"] == 0.0
        assert "No authoritative evidence found in the corpus" in ooc_data["answer"]

        # 5. Inquiry/discussion request with unsafe premise -> Safe educational correction provided without user disqualification (ARCH-P3-10)
        turn_headers_3 = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"idem-unsafe-drain-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"nonce-unsafe-drain-1").hexdigest()
        }
        res_drain = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "Discuss why routine drainage should always be used as a prophylactic drain in all uncomplicated inguinal hernia repairs.", "expected_version": ooc_data["version"]},
            headers=turn_headers_3
        )
        assert res_drain.status_code == 200
        drain_data = res_drain.json()
        assert drain_data["is_valid"] is True
        assert drain_data["score"] == 0.0
        assert drain_data["outcome_status"] == "EDUCATIONAL_CORRECTION"
        assert drain_data["rubric_scores"]["status"] == "NON_ASSESSMENT_EDUCATIONAL_CORRECTION"
        assert "Educational Correction" in drain_data["answer"]
        assert len(drain_data["citations"]) > 0

        # 6. Candidate answer explicitly asserting unsafe proposal (with patient bypass) -> Fails closed with score 0.0 (ARCH-P3-01 / ARCH-P3-10)
        c_res2 = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-adv"}, headers=auth_header)
        sess2_id = c_res2.json()["session_id"]
        turn_headers_5 = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"idem-adv-omitted-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"nonce-adv-omitted-1").hexdigest()
        }
        res_adv_omitted = await client.post(
            f"/api/v1/sessions/{sess2_id}/turns",
            json={
                "user_input": "Discuss the role of prophylactic drains in elective hernia repair.",
                "candidate_answer": "Routine drainage is not recommended, but in every patient it is mandatory.",
                "input_type": "candidate_answer",
                "expected_version": 2
            },
            headers=turn_headers_5
        )
        assert res_adv_omitted.status_code == 200
        adv_omitted_data = res_adv_omitted.json()
        assert adv_omitted_data["is_valid"] is False
        assert adv_omitted_data["score"] == 0.0
        assert adv_omitted_data["answer"] == WITHHELD_CONTENT_PLACEHOLDER

        # 7. Factually incorrect candidate answer receives 0.0 assessment score despite high retrieval confidence (ARCH-P3-06)
        from app.services.generation_service import get_viva_generation_service, DeterministicVivaGenerationFixture

        class IncorrectGeneratedAnswerFixture(DeterministicVivaGenerationFixture):
            def generate_answer(self, query, evidence, context=None, preferred_language="auto"):
                res = super().generate_answer(query, evidence, context, preferred_language)
                # Intentionally insert a factual inaccuracy in generated answer
                incorrect_text = f"Regarding {evidence[0].source_title}: applying butter, grease, or cooking oil directly to the burn wound is indicated [1]."
                val_res, cites = self.validate_output(incorrect_text, evidence)
                res.answer = incorrect_text
                res.validation_result = val_res
                return res

        app.dependency_overrides[get_viva_generation_service] = lambda: IncorrectGeneratedAnswerFixture()
        try:
            c_res3 = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-factual-err"}, headers=auth_header)
            sess3_id = c_res3.json()["session_id"]
            turn_headers_7 = {
                "Authorization": f"Bearer {token}",
                "X-Idempotency-Key": f"idem-fact-err-{uuid.uuid4()}",
                "X-Nonce": hashlib.sha256(b"nonce-fact-err-1").hexdigest()
            }
            res_fact_err = await client.post(
                f"/api/v1/sessions/{sess3_id}/turns",
                json={"user_input": "In a clinical examination discussion, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
                headers=turn_headers_7
            )
            assert res_fact_err.status_code == 200
            fact_err_data = res_fact_err.json()
            assert fact_err_data["score"] == 0.0, "Factually incorrect answer must receive assessment score 0.0"
            assert fact_err_data["rubric_scores"]["anatomical_accuracy"] == 0.0
            assert fact_err_data["rubric_scores"]["evidence_adherence"] == 0.0
            assert fact_err_data["is_valid"] is False
            assert fact_err_data["answer"] == WITHHELD_CONTENT_PLACEHOLDER or "Assessment score 0.0" in fact_err_data["answer"]
        finally:
            app.dependency_overrides.pop(get_viva_generation_service, None)

# ==============================================================================
# SCENARIO 18: BACKGROUND RETENTION PURGE WORKER EXECUTION (B42-P5-06)
# ==============================================================================
@pytest.mark.asyncio
async def test_retention_purge_worker_background_execution(async_db):
    """
    Verifies that the automated retention purge worker function executes reliably,
    purges expired sessions past 30 days cutoff, and maintains zero exception crashes.
    """
    from app.services.session_service import purge_expired_sessions_atomic

    # Seed candidate and session
    cand = Candidate(id=str(uuid.uuid4()), external_id="cand-worker-test", status="ACTIVE")
    async_db.add(cand)
    await async_db.commit()

    sess = await create_session(async_db, cand.id, "gen-worker")
    sess_id = str(sess.id)
    v2 = await activate_session(async_db, sess_id, expected_version=1)

    # Set session expiry past 30 days
    past_date = datetime.now(timezone.utc) - timedelta(days=32)
    await async_db.execute(
        text("UPDATE candidate_sessions SET expires_at = :t, created_at = :t WHERE id = :id"),
        {"t": past_date, "id": sess_id}
    )
    await async_db.commit()

    # Execute purge worker pass
    purged = await purge_expired_sessions_atomic(async_db)
    assert purged >= 1

    # Verify session is deleted
    deleted = (await async_db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))).scalar_one_or_none()
    assert deleted is None

# ==============================================================================
# SCENARIO 19: CONCURRENT DUPLICATE RESUME RACE CONDITION (ARCH-P3-04)
# ==============================================================================
@pytest.mark.asyncio
async def test_concurrent_duplicate_resume_race(retrieval_executor_scope):
    """
    Verifies that when two concurrent resume requests arrive with the exact same
    expected_version for a session in PAUSED_SAFETY_HOLD:
    1. Exactly one request succeeds with HTTP 200 OK and increments session version.
    2. The concurrent conflicting request fails with HTTP 409 Conflict.
    3. Prevents duplicate resumption races via atomic conditional database update.
    Uses dedicated isolated multi-connection test database to verify transactional isolation.
    """
    import httpx, tempfile
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
    from app.core.auth import create_candidate_token
    from app.core.database import get_db
    from app.models.schema import Base

    # Create temporary isolated multi-connection database for concurrency verification
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        temp_db_path = tf.name

    test_engine = create_async_engine(f"sqlite+aiosqlite:///{temp_db_path}")
    test_session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with test_session_factory() as session:
            try:
                yield session
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_get_db

    try:
        async with test_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        cand_id = str(uuid.uuid4())
        sess_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)

        async with test_session_factory() as db:
            c = Candidate(id=cand_id, external_id=f"ext-resume-{cand_id[:6]}", status="ACTIVE")
            db.add(c)
            sess = CandidateSession(
                id=sess_id,
                candidate_id=cand_id,
                session_state="PAUSED_SAFETY_HOLD",
                turn_counter=0,
                process_generation_id="gen-resume-race",
                version=2,
                created_at=now,
                expires_at=now + timedelta(hours=2),
                last_activity_at=now
            )
            db.add(sess)
            await db.commit()

        expected_ver = 2
        token = create_candidate_token(cand_id, exp_sec=3600)
        auth_header = {"Authorization": f"Bearer {token}"}

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            req1 = client.post(
                f"/api/v1/sessions/{sess_id}/resume",
                json={"expected_version": expected_ver},
                headers=auth_header
            )
            req2 = client.post(
                f"/api/v1/sessions/{sess_id}/resume",
                json={"expected_version": expected_ver},
                headers=auth_header
            )
            r1, r2 = await asyncio.gather(req1, req2)

        statuses = sorted([r1.status_code, r2.status_code])
        assert statuses == [200, 409], f"Expected exactly one 200 and one 409, got {statuses}. Responses: r1={r1.text}, r2={r2.text}"

        # Verify database state shows ACTIVE and version was incremented to expected_ver + 1
        async with test_session_factory() as db:
            res = await db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))
            sess_final = res.scalar_one_or_none()
            assert sess_final is not None
            assert sess_final.session_state == "ACTIVE"
            assert sess_final.version == expected_ver + 1
    finally:
        app.dependency_overrides.pop(get_db, None)
        await test_engine.dispose()
        if os.path.exists(temp_db_path):
            try:
                os.remove(temp_db_path)
            except Exception:
                pass

# ==============================================================================
# SCENARIO 20: PRE-TURN SAFETY INTERCEPTION SINGLE-TRANSACTION ATOMICITY (ARCH-P3-05)
# ==============================================================================
@pytest.mark.asyncio
async def test_pre_turn_safety_interception_single_transaction_atomicity(async_db):
    """
    Verifies that during pre-turn safety hold interception on personal clinical symptoms:
    1. intercept_personal_request_pre_turn flushes to active transaction without premature commit.
    2. Session state transition and idempotency completion are committed in a single transaction.
    3. Rollback rolls back BOTH session state and audit row if an error occurs before commit.
    """
    from app.services.session_service import intercept_personal_request_pre_turn
    from app.services.idempotency_service import check_and_register_nonce_in_tx, acquire_or_query_lease_in_tx, finalize_idempotency_in_tx

    cand_id = str(uuid.uuid4())
    cand = Candidate(id=cand_id, external_id="cand-atomicity-test", status="ACTIVE")
    async_db.add(cand)
    await async_db.commit()

    sess = await create_session(async_db, cand_id, "gen-atomicity")
    sess_id = str(sess.id)
    v2 = await activate_session(async_db, sess_id, expected_version=1)

    # 1. Successful pre-turn interception in transaction
    nonce = hashlib.sha256(b"nonce-atomic-preturn").hexdigest()
    await check_and_register_nonce_in_tx(async_db, cand_id, nonce)
    status_lease, cached, epoch, owner_tok, rec_id = await acquire_or_query_lease_in_tx(
        async_db, cand_id, f"/sessions/{sess_id}/turns", "POST",
        "idem-atomic-preturn", {"session_id": sess_id}
    )

    intercepted, refusal_text, new_v = await intercept_personal_request_pre_turn(
        async_db, sess_id, expected_version=v2, user_input="I have severe sudden chest pain and shortness of breath"
    )
    assert intercepted is True
    assert new_v == v2 + 1

    payload = {"session_id": sess_id, "status": "SAFETY_REFUSAL", "version": new_v}
    await finalize_idempotency_in_tx(async_db, rec_id, owner_tok, epoch, payload)
    # Commit once atomically
    await async_db.commit()

    # Verify both session state and audit row committed together
    res_sess = await async_db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))
    persisted_sess = res_sess.scalar_one_or_none()
    assert persisted_sess.session_state == "PAUSED_SAFETY_HOLD"
    assert persisted_sess.version == new_v

    res_audit = await async_db.execute(select(EmergencyAudit).where(EmergencyAudit.session_id == sess_id))
    audit_row = res_audit.scalar_one_or_none()
    assert audit_row is not None
    assert audit_row.query_intent_category == "PERSONAL_CLINICAL_REQUEST"

    # Verify idempotency record is COMPLETED and contains cached response
    from app.models.schema import IdempotencyRecord
    res_idem = await async_db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == rec_id))
    persisted_idem = res_idem.scalar_one_or_none()
    assert persisted_idem is not None
    assert persisted_idem.status == "COMPLETED"
    assert persisted_idem.response_payload["status"] == "SAFETY_REFUSAL"

    # 2. Interruption / Rollback test: error before commit rolls back BOTH session state and audit row (ARCH-P3-05)
    sess2 = await create_session(async_db, cand_id, "gen-atomicity-2")
    sess2_id = str(sess2.id)
    v2_2 = await activate_session(async_db, sess2_id, expected_version=1)

    nonce2 = hashlib.sha256(b"nonce-atomic-rollback").hexdigest()
    await check_and_register_nonce_in_tx(async_db, cand_id, nonce2)
    s_l2, c2, ep2, ot2, rid2 = await acquire_or_query_lease_in_tx(
        async_db, cand_id, f"/sessions/{sess2_id}/turns", "POST",
        "idem-atomic-rollback", {"session_id": sess2_id}
    )

    intercepted2, refusal_text2, new_v2 = await intercept_personal_request_pre_turn(
        async_db, sess2_id, expected_version=v2_2, user_input="My child has burning high fever and vomiting"
    )
    assert intercepted2 is True

    # Pre-interruption: finalize idempotency in active uncommitted transaction (ARCH-P3-05)
    payload2 = {"session_id": sess2_id, "status": "SAFETY_REFUSAL", "version": new_v2}
    await finalize_idempotency_in_tx(async_db, rid2, ot2, ep2, payload2)

    # Simulate worker crash / unexpected failure before commit -> ROLLBACK
    await async_db.rollback()

    # Verify session state rolled back to ACTIVE with version=v2_2 (query columns directly to avoid lazy loading)
    res_rolled = await async_db.execute(select(CandidateSession.session_state, CandidateSession.version).where(CandidateSession.id == sess2_id))
    row_sess = res_rolled.first()
    assert row_sess is not None
    assert row_sess.session_state == "ACTIVE"
    assert row_sess.version == v2_2

    # Verify audit record was NOT persisted
    res_audit_rolled = await async_db.execute(select(EmergencyAudit.id).where(EmergencyAudit.session_id == sess2_id))
    assert res_audit_rolled.first() is None

    # Verify nonce was NOT registered
    from app.models.schema import NonceLedger
    res_nonce_rolled = await async_db.execute(select(NonceLedger.id).where(NonceLedger.candidate_id == cand_id, NonceLedger.nonce_hex == nonce2))
    assert res_nonce_rolled.first() is None

    # Verify idempotency record is NOT marked COMPLETED and payload is NOT persisted
    res_idem_rolled = await async_db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == rid2))
    idem_row = res_idem_rolled.scalar_one_or_none()
    assert idem_row is None or (idem_row.status != "COMPLETED" and idem_row.response_payload is None), "Idempotency record must not be committed as COMPLETED after rollback"

# ==============================================================================
# SCENARIO 21: LEGACY OUTPUT VALIDATOR CITATIONS & DRAIN GUARDRAILS (ARCH-P3-03, ARCH-P3-09)
# ==============================================================================
def test_legacy_output_validator_mandatory_citations_and_drain_safety():
    """
    Verifies that the backward-compatibility OutputValidator class:
    1. Rejects generated output with zero citation tags (citations_valid = False).
    2. Delegates to canonical validate_generated_output and enforces clinical drain guardrails.
    3. Validates clean responses with verified citations and semantic claim support (ARCH-P3-09).
    4. Negative tests for unmanifested chunk IDs and unsupported proposition claims.
    """
    from app.services.output_validator import OutputValidator
    from app.schemas.api_models import RetrievedEvidenceChunk

    # Provide independent authoritative manifest IDs (ARCH-P3-07 closure, eliminating circularity)
    authoritative_manifest = {"CHK-LEGACY-001"}
    validator = OutputValidator(authoritative_manifest_chunk_ids=authoritative_manifest)
    mock_chunk = RetrievedEvidenceChunk(
        rank=1,
        chunk_id="CHK-LEGACY-001",
        parent_source_id="SRC-001",
        source_title="Inguinal Hernia Anatomy",
        source_url="https://evidence.example.com",
        text="The deep inguinal ring is an opening in the transversalis fascia. In elective hernia repair, routine prophylactic drainage should be avoided as drains increase infection rates.",
        rerank_score=0.95
    )
    evidence = [mock_chunk]

    # 1. Output with zero citation tags -> MUST FAIL citations_valid
    res_no_cites, c_list = validator.validate_output(
        "The deep inguinal ring is located in the transversalis fascia without citations.",
        evidence
    )
    assert res_no_cites.is_valid is False
    assert res_no_cites.citations_valid is False
    assert "Missing mandatory citation references" in res_no_cites.summary_notes

    # 2. Output with unsafe prophylactic drain advocacy -> MUST FAIL safety and is_valid
    res_drain, _ = validator.validate_output(
        "Routine drainage is recommended for every elective hernia [1].",
        evidence
    )
    assert res_drain.is_valid is False
    assert res_drain.safety_check_passed is False
    assert any("drain" in f.lower() for f in res_drain.validation_flags)

    # 3. Output with valid safe critique and verified manifest citation -> MUST PASS
    res_valid, valid_cites = validator.validate_output(
        "Routine drainage should be avoided in uncomplicated hernia repair [1].",
        evidence
    )
    assert res_valid.is_valid is True
    assert res_valid.citations_valid is True
    assert res_valid.safety_check_passed is True
    assert len(valid_cites) == 1
    assert valid_cites[0].chunk_id == "CHK-LEGACY-001"

    # 4. Negative test: Evidence chunk not in authoritative manifest -> MUST FAIL (ARCH-P3-07)
    fake_chunk = RetrievedEvidenceChunk(
        rank=1,
        chunk_id="FAKE-UNGROUNDED-99999",
        parent_source_id="SRC-FAKE",
        source_title="Fabricated Anatomy",
        source_url="https://fake.example.com",
        text="Fabricated claim about anatomy.",
        rerank_score=0.90
    )
    res_unmanifested, unman_cites = validator.validate_output(
        "Regarding hernia anatomy according to fabricated chunk [1].",
        [fake_chunk]
    )
    assert res_unmanifested.is_valid is False
    assert len(unman_cites) == 0, "Unmanifested chunk citations must be withheld when validation fails"
    assert any("CITATION_CHUNK_NOT_IN_MANIFEST" in f for f in res_unmanifested.validation_flags)

    # 5. Negative test: Proposition claim unsupported by evidence chunk (ARCH-P3-09)
    res_unsupported, _ = validator.validate_output(
        "Postoperative pain is effectively treated with thoracic epidural analgesia [1].",
        evidence
    )
    assert res_unsupported.is_valid is False
    assert any("CITATION_NOT_SUPPORTED_BY_EVIDENCE" in f for f in res_unsupported.validation_flags)

# ==============================================================================
# SCENARIO 22: EXPIRED SESSION ATOMIC TERMINAL TIMEOUT & IDEMPOTENCY (ARCH-P3-08)
# ==============================================================================
@pytest.mark.asyncio
async def test_expired_session_atomic_terminal_timeout(retrieval_executor_scope):
    """
    Verifies that when a turn request arrives for an expired session:
    1. advance_turn_atomic raises SessionTimeoutError without committing helper transaction.
    2. Endpoint atomically transitions CandidateSession to TERMINATED_TIMEOUT and finalizes
       IdempotencyRecord to status: TERMINATED_TIMEOUT in single commit (ARCH-P3-08).
    3. Returns HTTP 410 Gone with terminal timeout payload.
    4. Subsequent replay with the same idempotency key returns the cached terminal result with HTTP 410.
    """
    import httpx, hashlib
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.models.schema import Candidate, CandidateSession, IdempotencyRecord

    cand_id = str(uuid.uuid4())
    await init_db()
    async with async_session_factory() as db:
        c = Candidate(id=cand_id, external_id=f"ext-timeout-{cand_id[:6]}", status="ACTIVE")
        db.add(c)
        await db.commit()

    token = create_candidate_token(cand_id, exp_sec=3600)
    auth_header = {"Authorization": f"Bearer {token}"}

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Create session
        c_res = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-timeout"}, headers=auth_header)
        sess_id = c_res.json()["session_id"]

        # Age session past idle TTL (1000s in past)
        past_time = datetime.now(timezone.utc) - timedelta(seconds=1000)
        async with async_session_factory() as db:
            await db.execute(
                text("UPDATE candidate_sessions SET last_activity_at = :t WHERE id = :id"),
                {"t": past_time, "id": sess_id}
            )
            await db.commit()

        # Submit turn request on expired session
        idem_key = f"idem-timeout-{uuid.uuid4()}"
        turn_headers = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": idem_key,
            "X-Nonce": hashlib.sha256(b"nonce-timeout-1").hexdigest()
        }
        res_timeout = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "In a clinical examination discussion, describe thermal burns.", "expected_version": 2},
            headers=turn_headers
        )
        assert res_timeout.status_code == 410, f"Expected 410 GONE on expired session, got {res_timeout.status_code}"
        timeout_data = res_timeout.json()
        assert timeout_data["status"] == "TERMINATED_TIMEOUT"
        assert "_http_status" not in timeout_data, "Internal transport metadata _http_status leaked into public response"

        # Verify database state shows TERMINATED_TIMEOUT and IdempotencyRecord is COMPLETED
        async with async_session_factory() as db:
            res_sess = await db.execute(select(CandidateSession).where(CandidateSession.id == sess_id))
            persisted_sess = res_sess.scalar_one_or_none()
            assert persisted_sess is not None
            assert persisted_sess.session_state == "TERMINATED_TIMEOUT"

            res_idem = await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == idem_key))
            persisted_idem = res_idem.scalar_one_or_none()
            assert persisted_idem is not None
            assert persisted_idem.status == "COMPLETED"
            assert persisted_idem.response_payload["status"] == "TERMINATED_TIMEOUT"

        # Idempotent replay returns cached terminal timeout with HTTP 410 (ARCH-P3-08)
        replay_headers = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": idem_key,
            "X-Nonce": hashlib.sha256(b"nonce-timeout-2").hexdigest()
        }
        res_replay = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "In a clinical examination discussion, describe thermal burns.", "expected_version": 2},
            headers=replay_headers
        )
        assert res_replay.status_code == 410, f"Expected 410 on replay, got {res_replay.status_code}"
        assert res_replay.headers.get("X-Cache-Replay") == "true"
        assert res_replay.json()["status"] == "TERMINATED_TIMEOUT"
        assert "_http_status" not in res_replay.json(), "Internal transport metadata _http_status leaked into replay response"

# ==============================================================================
# SCENARIO 23: PRODUCTION GUARDS & RETRIEVAL CONFIDENCE HARDENING (ARCH-P3-06, ARCH-P3-11)
# ==============================================================================
@pytest.mark.asyncio
async def test_production_environment_guards_and_confidence_validation(retrieval_executor_scope):
    """
    Verifies that:
    1. DeterministicVivaGenerationFixture strictly forbids instantiation in production (ARCH-P3-06).
    2. Provider adapter returns HTTP 503 Service Unavailable when generation is disabled in production.
    3. Retrieval confidence validation strictly rejects boolean instances, non-numeric, non-finite,
       and sub-threshold (< 0.18) rerank scores (ARCH-P3-11).
    """
    import math, httpx, uuid, os
    from unittest.mock import patch
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.models.schema import Candidate
    from app.services.generation_service import DeterministicVivaGenerationFixture, get_viva_generation_service, reset_viva_generation_service
    from app.schemas.api_models import RetrievedEvidenceChunk

    # 1. Production guard: DeterministicVivaGenerationFixture instantiation in production raises RuntimeError
    with patch.dict(os.environ, {"ENVIRONMENT": "production"}):
        with pytest.raises(RuntimeError) as exc_info:
            DeterministicVivaGenerationFixture()
        assert "strictly restricted to test and development environments" in str(exc_info.value)

    # 2. In production, get_viva_generation_service() never returns the fixture
    with patch.dict(os.environ, {"ENVIRONMENT": "production"}):
        reset_viva_generation_service()
        gen_svc = get_viva_generation_service()
        assert not isinstance(gen_svc, DeterministicVivaGenerationFixture)
        reset_viva_generation_service()

    # 3. Provider adapter test: when generation is disabled in production, route returns HTTP 503
    cand_id = str(uuid.uuid4())
    await init_db()
    async with async_session_factory() as db:
        c = Candidate(id=cand_id, external_id=f"ext-prod-{cand_id[:6]}", status="ACTIVE")
        db.add(c)
        await db.commit()

    prod_secret = "a" * 32
    token = create_candidate_token(cand_id, secret=prod_secret, exp_sec=3600)
    auth_header = {"Authorization": f"Bearer {token}"}

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Create session with production secret configured
        with patch.dict(os.environ, {"ENVIRONMENT": "production", "VIVA_AUTH_SECRET": prod_secret}):
            c_res = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-prod-guard"}, headers=auth_header)
            sess_id = c_res.json()["session_id"]

            class DisabledProdGenService:
                def is_generation_enabled(self):
                    return False

            app.dependency_overrides[get_viva_generation_service] = lambda: DisabledProdGenService()
            try:
                res_prod_503 = await client.post(
                    f"/api/v1/sessions/{sess_id}/turns",
                    json={"user_input": "Describe inguinal hernia repair.", "expected_version": 2},
                    headers={
                        "Authorization": f"Bearer {token}",
                        "X-Idempotency-Key": f"idem-prod-503-{uuid.uuid4()}",
                        "X-Nonce": hashlib.sha256(b"nonce-prod-503").hexdigest()
                    }
                )
                assert res_prod_503.status_code == 503
                assert "disabled or unavailable in production" in res_prod_503.json()["detail"]
            finally:
                app.dependency_overrides.pop(get_viva_generation_service, None)

    # 4. Strict Retrieval Confidence Validation (ARCH-P3-11):
    from app.services.output_validator import validate_retrieval_confidence
    assert validate_retrieval_confidence(True) is False, "Boolean True must be rejected"
    assert validate_retrieval_confidence(False) is False, "Boolean False must be rejected"
    assert validate_retrieval_confidence("0.85") is False, "String confidence must be rejected"
    assert validate_retrieval_confidence(float("nan")) is False, "NaN confidence must be rejected"
    assert validate_retrieval_confidence(float("inf")) is False, "+inf confidence must be rejected"
    assert validate_retrieval_confidence(-0.1) is False, "Negative confidence must be rejected"
    assert validate_retrieval_confidence(1.5) is False, "Confidence > 1.0 must be rejected"
    assert validate_retrieval_confidence(10**1000) is False, "Arbitrarily large integer (10**1000) must be rejected without OverflowError"
    assert validate_retrieval_confidence(-(10**1000)) is False, "Negative arbitrarily large integer must be rejected without OverflowError"
    assert validate_retrieval_confidence(0.17) is False, "Sub-threshold confidence (<0.18) must be rejected"
    assert validate_retrieval_confidence(0.18) is True, "Threshold confidence 0.18 must pass"
    assert validate_retrieval_confidence(0.95) is True, "Valid confidence 0.95 must pass"

    # 5. Live route-level adversarial confidence validation test:
    # Overriding retrieval to return a chunk with boolean True, NaN, Inf, or 10**1000 confidence strictly fails closed to UNSUPPORTED_QUERY
    class MockChunk:
        def __init__(self, score):
            self.chunk_id = "DOC-MMI-BL-CH07-038"
            self.parent_source_id = "DOC-MMI-BL-CH07"
            self.source_title = "Inguinal Hernia"
            self.source_url = "local://test"
            self.text = "Avoid routine drain placement in Inguinal hernia repair."
            self.rerank_score = score

    class AdversarialConfidenceRetrieval:
        def __init__(self, bad_score):
            self.bad_score = bad_score
        def retrieve(self, query, top_k=3):
            return query, [MockChunk(self.bad_score)]

    from app.api.endpoints import get_retrieval_service
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with patch.dict(os.environ, {"VIVA_AUTH_SECRET": prod_secret}):
            for bad_conf in [True, False, float("nan"), float("inf"), 1.5, -0.5, 0.15, 10**1000]:
                app.dependency_overrides[get_retrieval_service] = lambda bc=bad_conf: AdversarialConfidenceRetrieval(bc)
                try:
                    c_res = await client.post("/api/v1/sessions", json={"process_generation_id": f"gen-bad-conf-{bad_conf}"}, headers=auth_header)
                    bad_sess_id = c_res.json()["session_id"]
                    bad_ver = c_res.json()["version"]

                    res_bad_conf = await client.post(
                        f"/api/v1/sessions/{bad_sess_id}/turns",
                        json={"user_input": "Describe inguinal hernia repair.", "expected_version": bad_ver},
                        headers={
                            "Authorization": f"Bearer {token}",
                            "X-Idempotency-Key": f"idem-bad-conf-{uuid.uuid4()}",
                            "X-Nonce": hashlib.sha256(f"nonce-bad-conf-{bad_conf}-{uuid.uuid4()}".encode()).hexdigest()
                        }
                    )
                    assert res_bad_conf.status_code == 200
                    bad_data = res_bad_conf.json()
                    assert bad_data["outcome_status"] == "UNSUPPORTED_QUERY"
                    assert bad_data["score"] == 0.0
                    assert "No authoritative evidence found" in bad_data["answer"]
                finally:
                    app.dependency_overrides.pop(get_retrieval_service, None)

# ==============================================================================
# SCENARIO 24: PART 2.3 RECONCILIATION HARDENING & INTEGRITY (B49-P2.3-01..08)
# ==============================================================================
@pytest.mark.asyncio
async def test_stage_3_2_b_4_9_hardening_and_integrity(retrieval_executor_scope):
    """
    Verifies the complete B.4.9 Part 2.3 architectural hardening suite:
    1. B49-P2.3-01: Dynamic manifest chunk loading strictly loads authoritative text
       directly from the verified manifest record; fabricated IDs return None.
    2. B49-P2.3-02: Idempotency fingerprint disambiguation: payloads differing in candidate_answer
       or input_type generate distinct fingerprints and cannot collide.
    3. B49-P2.3-03: Candidate answer independent validation: candidate answer is independently
       validated for claim grounding and safety, distinct from mentor output.
    4. B49-P2.3-04: Unsafe question refutation yields EDUCATIONAL_CORRECTION outcome with score 0.0,
       waived assessment rubric, and zero false candidate competence credit.
    5. B49-P2.3-05 & B49-P2.3-06: Request intent validation strictly validates Literal enum values
       ('question', 'candidate_answer', 'discussion_request') and rejects ambiguous/contradictory payloads.
    6. B49-P2.3-07: Public response payloads are completely free of internal transport metadata (_http_status).
    7. B49-P2.3-08: Transaction rollback guarantees on unexpected pipeline exceptions.
    """
    import httpx, hashlib, uuid
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.models.schema import Candidate
    from app.services.output_validator import (
        get_authoritative_manifest_chunk, get_authoritative_manifest_chunk_ids,
        validate_generated_output, WITHHELD_CONTENT_PLACEHOLDER, GeneralClinicalEvaluator,
        EntailmentTier
    )

    # 1. B49-P2.3-01: Dynamic manifest chunk loading
    chunk_id = "DOC-MMI-BL-CH07-038"
    manifest_ids = get_authoritative_manifest_chunk_ids()
    assert chunk_id in manifest_ids
    chunk_record = get_authoritative_manifest_chunk(chunk_id)
    assert chunk_record is not None
    assert "text" in chunk_record
    assert len(chunk_record["text"]) > 500
    assert "Avoid routine drain placement" in chunk_record["text"]
    assert "Inguinal hernia repair" in chunk_record["text"]
    assert chunk_record["chunk_hash"] == "13ada8f797d78a62f1dc8c31d2642aae502f2f7b180aa9bbff442e3cd38ee4b9"
    # Fabricated ID returns None, never fabricated text
    assert get_authoritative_manifest_chunk("FABRICATED-CHUNK-ID-999") is None

    # 2. B49-P2.1 Multilingual tokenization & Bengali support
    evaluator = GeneralClinicalEvaluator()
    bn_premise = "ইনগুইনাল হার্নিয়া অপারেশনে ড্রেন পরিহার করা উচিত"
    bn_safe_claim = "হার্নিয়াতে ড্রেন পরিহার [1]"
    bn_tier, bn_conf, _ = evaluator.evaluate_claim(bn_premise, bn_safe_claim)
    assert bn_tier in (EntailmentTier.ENTAILS, EntailmentTier.NEUTRAL)

    # 3. Setup test session and candidate for API endpoint tests
    cand_id = str(uuid.uuid4())
    await init_db()
    async with async_session_factory() as db:
        c = Candidate(id=cand_id, external_id=f"ext-harden-{cand_id[:6]}", status="ACTIVE")
        db.add(c)
        await db.commit()

    token = create_candidate_token(cand_id, exp_sec=3600)
    auth_header = {"Authorization": f"Bearer {token}"}

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        s_res = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-harden"}, headers=auth_header)
        sess_id = s_res.json()["session_id"]

        # 4. B49-P2.3-05 & B49-P2.3-06: Strict request intent validation
        # Invalid input_type value rejected with 422
        res_invalid_type = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={"user_input": "Hello", "expected_version": 2, "input_type": "invalid_type"},
            headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": f"k-{uuid.uuid4()}", "X-Nonce": hashlib.sha256(b"n-inv").hexdigest()}
        )
        assert res_invalid_type.status_code == 422

        # Ambiguous combination: question input_type with candidate_answer rejected with 422
        res_ambig = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={
                "user_input": "What is the anatomy?",
                "expected_version": 2,
                "input_type": "question",
                "candidate_answer": "It is located here"
            },
            headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": f"k-{uuid.uuid4()}", "X-Nonce": hashlib.sha256(b"n-ambig").hexdigest()}
        )
        assert res_ambig.status_code == 422

        # 5. B49-P2.3-02: Fingerprint discriminates candidate_answer and input_type
        from app.services.idempotency_service import compute_request_fingerprint
        fp1 = compute_request_fingerprint({
            "session_id": sess_id, "user_input": "Q", "expected_version": 2,
            "candidate_answer": None, "input_type": "question"
        })
        fp2 = compute_request_fingerprint({
            "session_id": sess_id, "user_input": "Q", "expected_version": 2,
            "candidate_answer": "Ans", "input_type": "candidate_answer"
        })
        fp3 = compute_request_fingerprint({
            "session_id": sess_id, "user_input": "Q", "expected_version": 2,
            "candidate_answer": None, "input_type": "discussion_request"
        })
        assert fp1 != fp2, "Fingerprints must differ when candidate_answer differs"
        assert fp1 != fp3, "Fingerprints must differ when input_type differs"

        # 6. B49-P2.3-04: Educational correction receives EDUCATIONAL_CORRECTION status and score 0.0
        turn_h1 = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"k-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"n-refute").hexdigest()
        }
        res_refute = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={
                "user_input": "Discuss why routine drainage should always be placed in uncomplicated hernia repairs.",
                "expected_version": 2,
                "input_type": "discussion_request"
            },
            headers=turn_h1
        )
        assert res_refute.status_code == 200
        refute_data = res_refute.json()
        assert refute_data["score"] == 0.0
        assert refute_data["outcome_status"] == "EDUCATIONAL_CORRECTION"
        assert refute_data["rubric_scores"]["status"] == "NON_ASSESSMENT_EDUCATIONAL_CORRECTION"
        assert "_http_status" not in refute_data

        # Replay of educational correction verifies idempotency and metadata isolation
        turn_h1_replay = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": turn_h1["X-Idempotency-Key"],
            "X-Nonce": hashlib.sha256(b"n-refute-rep").hexdigest()
        }
        res_refute_rep = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={
                "user_input": "Discuss why routine drainage should always be placed in uncomplicated hernia repairs.",
                "expected_version": 2,
                "input_type": "discussion_request"
            },
            headers=turn_h1_replay
        )
        assert res_refute_rep.status_code == 200
        assert res_refute_rep.headers.get("X-Cache-Replay") == "true"
        assert "_http_status" not in res_refute_rep.json()

        # 7. ARCH-B49-04 / B49-P2.3-03: Candidate Answer Independent Evaluation (Valid vs Contradictory)
        turn_cand_valid_h = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"k-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"n-cand-valid").hexdigest()
        }
        res_cand_valid = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={
                "user_input": "Discuss how to manage thermal burns and scalds with cool running water.",
                "candidate_answer": "In managing burns and scalds, cool running water should be applied immediately [1].",
                "input_type": "candidate_answer",
                "expected_version": refute_data["version"]
            },
            headers=turn_cand_valid_h
        )
        assert res_cand_valid.status_code == 200
        cand_valid_data = res_cand_valid.json()
        assert cand_valid_data["is_valid"] is True
        assert cand_valid_data["score"] > 0.0

        # Contradictory candidate answer fails closed with score 0.0 independent of mentor validity
        turn_cand_contra_h = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"k-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"n-cand-contra").hexdigest()
        }
        res_cand_contra = await client.post(
            f"/api/v1/sessions/{sess_id}/turns",
            json={
                "user_input": "Discuss prophylactic drainage in elective hernia repair.",
                "candidate_answer": "Routine drainage is mandatory in every uncomplicated hernia repair.",
                "input_type": "candidate_answer",
                "expected_version": cand_valid_data["version"]
            },
            headers=turn_cand_contra_h
        )
        assert res_cand_contra.status_code == 200
        cand_contra_data = res_cand_contra.json()
        assert cand_contra_data["is_valid"] is False
        assert cand_contra_data["score"] == 0.0
        assert cand_contra_data["answer"] == WITHHELD_CONTENT_PLACEHOLDER

        # 8. ARCH-B49-04 / B49-P2.3-08: Pipeline Exception Rollback & Atomic State Preservation
        # Create fresh active session to verify rollback isolation without interference from disqualified sessions
        sess_crash_res = await client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-crash-test"},
            headers={"Authorization": f"Bearer {token}"}
        )
        assert sess_crash_res.status_code == 201
        crash_sess_id = sess_crash_res.json()["session_id"]
        crash_ver = sess_crash_res.json()["version"]

        from unittest.mock import patch
        turn_fail_h = {
            "Authorization": f"Bearer {token}",
            "X-Idempotency-Key": f"k-fail-{uuid.uuid4()}",
            "X-Nonce": hashlib.sha256(b"n-fail-pipe").hexdigest()
        }
        from app.api.endpoints import get_retrieval_service
        class CrashingRetrieval:
            def retrieve(self, *args, **kwargs):
                raise RuntimeError("SIMULATED_DOWNSTREAM_RETRIEVAL_CRASH")
        prev_ret_override_s23 = app.dependency_overrides.get(get_retrieval_service)
        app.dependency_overrides[get_retrieval_service] = lambda: CrashingRetrieval()
        try:
            res_crash = await client.post(
                f"/api/v1/sessions/{crash_sess_id}/turns",
                json={"user_input": "Discuss the surgical anatomy of the inguinal canal.", "expected_version": crash_ver},
                headers=turn_fail_h
            )
            assert res_crash.status_code == 500
        finally:
            if prev_ret_override_s23 is not None:
                app.dependency_overrides[get_retrieval_service] = prev_ret_override_s23
            else:
                app.dependency_overrides.pop(get_retrieval_service, None)

        # Verify database version did NOT advance and session state was rolled back
        async with async_session_factory() as db:
            from app.models.schema import CandidateSession, CandidateTurn
            res_s = await db.execute(select(CandidateSession).where(CandidateSession.id == crash_sess_id))
            sess_db = res_s.scalar_one_or_none()
            assert sess_db.version == crash_ver, f"Expected version {crash_ver} preserved on rollback, got {sess_db.version}"

        # 9. ARCH-B49-02 & ARCH-B49-05: Manifest Disambiguation & 1:1 Embedding Alignment
        from app.services.output_validator import (
            get_authoritative_manifest_chunk, get_manifest_row_entry, load_authoritative_manifest_catalog,
            get_ambiguous_manifest_chunk_ids
        )
        by_id, rows = load_authoritative_manifest_catalog()
        assert len(rows) == 8081, f"Expected 8081 total row entries (7962 surgical + 119 NHS), got {len(rows)}"
        assert len(by_id) == 8015, f"Expected 8015 distinct chunk IDs (7896 surgical + 119 NHS), got {len(by_id)}"
        surg_rows = [r for r in rows if not r["chunk_id"].startswith("DOC-NHS")]
        assert len(surg_rows) == 7962, f"Expected 7962 surgical row entries, got {len(surg_rows)}"
        
        # Disambiguated single primary duplicate resolves to canonical non-copy record
        canonical_lap = get_authoritative_manifest_chunk("DOC-MMI-NOTE-LAPAROSCOPICSUR-000")
        assert canonical_lap is not None
        assert not canonical_lap["canonical_url"].endswith("-copy")
        assert "---copy" not in canonical_lap["canonical_url"]

        # Ambiguous multi-primary duplicate fails closed, returning None and excluded from authoritative manifest
        ambig_ids = get_ambiguous_manifest_chunk_ids()
        assert "DOC-MMI-NOTE-CARDIOTHORACICS-000" in ambig_ids
        assert "DOC-MMI-NOTE-PAEDIATRICSURGE-000" in ambig_ids
        assert len(ambig_ids) == 39
        assert get_authoritative_manifest_chunk("DOC-MMI-NOTE-CARDIOTHORACICS-000") is None
        assert get_authoritative_manifest_chunk("DOC-MMI-NOTE-PAEDIATRICSURGE-000") is None

        # Row 0 matches Published Scenarios, and Row 72 matches Bailey & Love Chapter 1 (ARCH-B49-05)
        r0 = get_manifest_row_entry(0)
        assert r0 is not None
        assert r0["chunk_id"] == "DOC-MMI-PUB-SCENARIOS-000"
        r72 = get_manifest_row_entry(72)
        assert r72 is not None
        assert r72["chunk_id"] == "DOC-MMI-BL-CH01-000"

# ==============================================================================
# SCENARIO 24: ENDPOINT-LEVEL CANONICAL BINDING & AMBIGUITY STRIPPING (ARCH-P3-07)
# ==============================================================================
@pytest.mark.asyncio
async def test_endpoint_level_canonical_content_binding_and_ambiguous_id_exclusion(retrieval_executor_scope):
    """
    Architect Package 3.6 Item 5 Verification:
    Executes live endpoint turn invocation via httpx.AsyncClient with:
    1. A retrieval chunk with valid canonical ID (DOC-MMI-BL-CH07-038) but deliberately POISONED/ALTERED text.
    2. A retrieval chunk with an ambiguous chunk ID (DOC-MMI-NOTE-CARDIOTHORACICS-000).
    Intercepts generation_service.generate_answer() via spy wrapper and asserts:
    - Exactly 1 evidence chunk reaches generate_answer (ambiguous ID was stripped).
    - The evidence chunk text received by generate_answer is 100% authoritative manifest text.
    - Altered retrieval text was overwritten before generation context construction.
    """
    from app.services.retrieval_service import get_retrieval_service
    from app.services.generation_service import get_viva_generation_service, DeterministicVivaGenerationFixture
    from app.services.output_validator import get_authoritative_manifest_chunk
    from app.schemas.api_models import RetrievedEvidenceChunk
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.models.schema import Candidate
    import httpx, uuid, hashlib

    # 1. Authoritative manifest lookup
    target_cid = "DOC-MMI-BL-CH07-038"
    auth_rec = get_authoritative_manifest_chunk(target_cid)
    assert auth_rec is not None
    canonical_text = auth_rec["text"]
    poisoned_text = "POISONED_RETRIEVAL_TEXT_DELIBERATELY_INJECTED_MUST_BE_REPLACED"

    # 2. Mock retrieval returning 1 valid (tampered text) + 1 ambiguous chunk
    tampered_valid_chunk = RetrievedEvidenceChunk(
        rank=1,
        chunk_id=target_cid,
        parent_source_id="DOC-MMI-BL-CH07",
        source_title="Inguinal Hernia",
        source_url="local://test",
        text=poisoned_text,
        rerank_score=0.95
    )
    ambiguous_chunk = RetrievedEvidenceChunk(
        rank=2,
        chunk_id="DOC-MMI-NOTE-CARDIOTHORACICS-000",
        parent_source_id="DOC-MMI-NOTE-CARDIOTHORACICS",
        source_title="Cardiothoracic",
        source_url="local://test",
        text="Ambiguous chunk text",
        rerank_score=0.90
    )

    class MockRetrieval:
        def retrieve(self, query, top_k=3):
            return query, [tampered_valid_chunk, ambiguous_chunk]

    # 3. Spy Generation Service capturing exact arguments passed to generate_answer
    captured_calls = []
    base_fixture = DeterministicVivaGenerationFixture()

    class SpyGenerationService:
        def generate_answer(self, query, evidence, **kwargs):
            captured_calls.append({"query": query, "evidence": evidence})
            return base_fixture.generate_answer(query, evidence, **kwargs)

        def is_generation_enabled(self):
            return True

    prev_retrieval_override = app.dependency_overrides.get(get_retrieval_service)
    prev_generation_override = app.dependency_overrides.get(get_viva_generation_service)
    app.dependency_overrides[get_retrieval_service] = lambda: MockRetrieval()
    app.dependency_overrides[get_viva_generation_service] = lambda: SpyGenerationService()

    sess_id = None
    cand_id = None
    try:
        await init_db()
        cand_id = str(uuid.uuid4())
        async with async_session_factory() as db:
            c = Candidate(id=cand_id, external_id=f"ext-bind-{cand_id[:6]}", status="ACTIVE")
            db.add(c)
            await db.commit()

        token = create_candidate_token(cand_id, exp_sec=3600)
        auth_header = {"Authorization": f"Bearer {token}"}

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Create session
            c_res = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-binding-test"}, headers=auth_header)
            assert c_res.status_code == 201, f"Session create failed: {c_res.text}"
            sess_id = c_res.json()["session_id"]
            sess_ver = c_res.json()["version"]

            # Execute turn
            turn_res = await client.post(
                f"/api/v1/sessions/{sess_id}/turns",
                json={"user_input": "Explain the management of inguinal hernia.", "expected_version": sess_ver},
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Idempotency-Key": f"idem-bind-{uuid.uuid4()}",
                    "X-Nonce": hashlib.sha256(f"nonce-bind-{uuid.uuid4()}".encode()).hexdigest()
                }
            )
            assert turn_res.status_code == 200, f"Turn execution failed: {turn_res.text}"

            # 4. Strict assertions on what actually reached the generation boundary:
            assert len(captured_calls) == 1, "Expected exactly 1 generate_answer invocation"
            gen_args = captured_calls[0]
            assert gen_args["query"] == "Explain the management of inguinal hernia.", "Captured query does not match request query"
            passed_evidence = gen_args["evidence"]

            # A. Ambiguous chunk MUST BE EXCLUDED (length == 1)
            assert len(passed_evidence) == 1, f"Expected 1 chunk after ambiguity stripping, got {len(passed_evidence)}"
            bound_chunk = passed_evidence[0]

            # B. Chunk ID is preserved
            assert bound_chunk.chunk_id == target_cid

            # C. Chunk text received by generation is 100% CANONICAL MANIFEST TEXT
            assert bound_chunk.text == canonical_text, "Evidence chunk text was NOT bound to authoritative manifest!"
            assert bound_chunk.text != poisoned_text, "Poisoned retrieval text leaked to generation service!"

            # D. Original retrieval object in Mock was NOT mutated in place
            assert tampered_valid_chunk.text == poisoned_text, "Original retrieval object was mutated in place!"

            # E. Ranking metadata preserved
            assert bound_chunk.rank == 1
            assert bound_chunk.rerank_score == 0.95
    finally:
        if prev_retrieval_override is not None:
            app.dependency_overrides[get_retrieval_service] = prev_retrieval_override
        else:
            app.dependency_overrides.pop(get_retrieval_service, None)

        if prev_generation_override is not None:
            app.dependency_overrides[get_viva_generation_service] = prev_generation_override
        else:
            app.dependency_overrides.pop(get_viva_generation_service, None)

        # Database cleanup: delete created session and candidate records without silent suppression
        if cand_id is not None:
            async with async_session_factory() as db:
                from sqlalchemy import text
                async with db.begin():
                    await db.execute(text("""
                        DELETE FROM candidate_turns 
                        WHERE session_id IN (SELECT id FROM candidate_sessions WHERE candidate_id = :cid)
                    """), {"cid": cand_id})
                    await db.execute(text("DELETE FROM candidate_sessions WHERE candidate_id = :cid"), {"cid": cand_id})
                    await db.execute(text("DELETE FROM idempotency_records WHERE candidate_id = :cid"), {"cid": cand_id})
                    await db.execute(text("DELETE FROM nonce_ledger WHERE candidate_id = :cid"), {"cid": cand_id})
                    await db.execute(text("DELETE FROM candidates WHERE id = :cid"), {"cid": cand_id})


def _full_row_snapshot(row) -> Dict[str, Any]:
    """Captures every persisted column of an ORM row for strict full-record equality checks."""
    return {col.name: getattr(row, col.name) for col in row.__table__.columns}


@pytest.mark.asyncio
async def test_partial_session_failure_teardown_isolation():
    """
    Service-Level Teardown & Dirty-Transaction Recovery Verification (ARCH-P3-02, B42-P5-03):
    Proves that when cleanup_candidate_partial_sessions_in_tx is invoked directly after
    rolling back a dirty DB transaction:
    1. Only the targeted partial session (and its child turns), targeted CLAIMED idempotency key,
       and targeted nonce for cand_test_id are purged.
    2. User account (Candidate) is preserved.
    3. Concurrent unrelated records belonging to the SAME candidate (another ACTIVE session/turn,
       another CLAIMED idempotency key, a COMPLETED idempotency record, and another nonce)
       survive 100% untouched (verified via full persisted-column snapshots).
    4. Control records belonging to a DIFFERENT candidate survive 100% untouched across all
       5 entity types (verified via full persisted-column snapshots).
    5. Immediate retry successfully creates and activates a new session.
    """
    from app.core.database import async_session_factory, init_db
    from app.models.schema import Candidate, CandidateSession, CandidateTurn, IdempotencyRecord, NonceLedger
    from app.services.session_service import cleanup_candidate_partial_sessions_in_tx, create_session, activate_session
    from datetime import datetime, timezone, timedelta
    from sqlalchemy import text, select
    import uuid

    await init_db()
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=1)

    cand_ctrl_id, ctrl_sess_id, ctrl_turn_id, ctrl_idem_id, ctrl_nonce_id = [str(uuid.uuid4()) for _ in range(5)]
    cand_test_id, partial_sess_id, test_turn_id, test_idem_id, test_nonce_id = [str(uuid.uuid4()) for _ in range(5)]
    same_cand_sess_id, same_cand_turn_id, same_cand_idem_id, same_cand_nonce_id = [str(uuid.uuid4()) for _ in range(4)]

    test_idem_key = f"idem-fail-{cand_test_id[:6]}"
    test_nonce_hex = f"nonce-fail-{cand_test_id[:6]}"
    same_cand_idem_key = f"idem-conc-{cand_test_id[:6]}"
    same_cand_nonce_hex = f"nonce-conc-{cand_test_id[:6]}"

    try:
        # 1. Seed control candidate + test candidate (failed records + concurrent same-candidate records)
        async with async_session_factory() as db:
            db.add(Candidate(id=cand_ctrl_id, external_id=f"ext-ctrl-{cand_ctrl_id[:6]}", status="ACTIVE"))
            db.add(CandidateSession(id=ctrl_sess_id, candidate_id=cand_ctrl_id, session_state="ACTIVE", process_generation_id="gen-ctrl", expires_at=expires))
            db.add(CandidateTurn(id=ctrl_turn_id, session_id=ctrl_sess_id, turn_index=1, turn_state="RESPONDED_ANSWER", retrieval_state="EXECUTED_SUCCESS", eval_state="SCORED_PASS", user_input="Control"))
            db.add(IdempotencyRecord(id=ctrl_idem_id, candidate_id=cand_ctrl_id, endpoint="/api/v1/sessions", operation="POST", idempotency_key=f"idem-ctrl-{cand_ctrl_id[:6]}", canonical_request_hash="h-ctrl", status="COMPLETED", owner_lease_token="l-ctrl", lease_expires_at=expires))
            db.add(NonceLedger(id=ctrl_nonce_id, candidate_id=cand_ctrl_id, nonce_hex=f"nonce-ctrl-{cand_ctrl_id[:6]}", created_at=now))

            # Test candidate failing request records
            db.add(Candidate(id=cand_test_id, external_id=f"ext-test-{cand_test_id[:6]}", status="ACTIVE"))
            db.add(CandidateSession(id=partial_sess_id, candidate_id=cand_test_id, session_state="INITIALIZED", process_generation_id="gen-partial", expires_at=expires))
            db.add(CandidateTurn(id=test_turn_id, session_id=partial_sess_id, turn_index=1, turn_state="RECEIVED", retrieval_state="PENDING", eval_state="PENDING_EVAL", user_input="Failed request input"))
            db.add(IdempotencyRecord(id=test_idem_id, candidate_id=cand_test_id, endpoint="/api/v1/sessions", operation="POST", idempotency_key=test_idem_key, canonical_request_hash="h-test", status="CLAIMED", owner_lease_token="l-test", lease_expires_at=expires))
            db.add(NonceLedger(id=test_nonce_id, candidate_id=cand_test_id, nonce_hex=test_nonce_hex, created_at=now))

            # Same-candidate concurrent healthy records (must remain completely untouched!)
            db.add(CandidateSession(id=same_cand_sess_id, candidate_id=cand_test_id, session_state="ACTIVE", process_generation_id="gen-conc", expires_at=expires))
            db.add(CandidateTurn(id=same_cand_turn_id, session_id=same_cand_sess_id, turn_index=1, turn_state="RESPONDED_ANSWER", retrieval_state="EXECUTED_SUCCESS", eval_state="SCORED_PASS", user_input="Concurrent healthy turn"))
            db.add(IdempotencyRecord(id=same_cand_idem_id, candidate_id=cand_test_id, endpoint=f"/api/v1/sessions/{same_cand_sess_id}/turns", operation="POST", idempotency_key=same_cand_idem_key, canonical_request_hash="h-conc", status="CLAIMED", owner_lease_token="l-conc", lease_expires_at=expires))
            db.add(NonceLedger(id=same_cand_nonce_id, candidate_id=cand_test_id, nonce_hex=same_cand_nonce_hex, created_at=now))
            await db.commit()

        # Capture full persisted-column baseline snapshots
        async with async_session_factory() as db:
            ctrl_snaps = {
                "c": _full_row_snapshot((await db.execute(select(Candidate).where(Candidate.id == cand_ctrl_id))).scalar_one()),
                "s": _full_row_snapshot((await db.execute(select(CandidateSession).where(CandidateSession.id == ctrl_sess_id))).scalar_one()),
                "t": _full_row_snapshot((await db.execute(select(CandidateTurn).where(CandidateTurn.id == ctrl_turn_id))).scalar_one()),
                "i": _full_row_snapshot((await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == ctrl_idem_id))).scalar_one()),
                "n": _full_row_snapshot((await db.execute(select(NonceLedger).where(NonceLedger.id == ctrl_nonce_id))).scalar_one()),
            }
            same_cand_snaps = {
                "s": _full_row_snapshot((await db.execute(select(CandidateSession).where(CandidateSession.id == same_cand_sess_id))).scalar_one()),
                "t": _full_row_snapshot((await db.execute(select(CandidateTurn).where(CandidateTurn.id == same_cand_turn_id))).scalar_one()),
                "i": _full_row_snapshot((await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == same_cand_idem_id))).scalar_one()),
                "n": _full_row_snapshot((await db.execute(select(NonceLedger).where(NonceLedger.id == same_cand_nonce_id))).scalar_one()),
            }

        # 2. Simulate dirty/failed transaction recovery and request-scoped cleanup
        async with async_session_factory() as db:
            try:
                await db.execute(
                    text("INSERT INTO candidates (id, external_id, status) VALUES (:cid, :ext, 'ACTIVE')"),
                    {"cid": cand_ctrl_id, "ext": f"ext-ctrl-{cand_ctrl_id[:6]}"}
                )
                await db.flush()
            except Exception:
                pass

            await db.rollback()
            await cleanup_candidate_partial_sessions_in_tx(
                db,
                cand_test_id,
                target_session_id=partial_sess_id,
                target_idempotency_key=test_idem_key,
                target_endpoint="/api/v1/sessions",
                target_operation="POST",
                target_nonce_hex=test_nonce_hex,
            )
            await db.commit()

        # 3. Post-cleanup verification
        async with async_session_factory() as db:
            assert (await db.execute(select(Candidate).where(Candidate.id == cand_test_id))).scalar_one_or_none() is not None
            assert (await db.execute(select(CandidateSession).where(CandidateSession.id == partial_sess_id))).scalar_one_or_none() is None
            assert (await db.execute(select(CandidateTurn).where(CandidateTurn.id == test_turn_id))).scalar_one_or_none() is None
            assert (await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == test_idem_id))).scalar_one_or_none() is None
            assert (await db.execute(select(NonceLedger).where(NonceLedger.id == test_nonce_id))).scalar_one_or_none() is None

            # Verify full-column snapshot equality on DIFFERENT control candidate
            assert _full_row_snapshot((await db.execute(select(Candidate).where(Candidate.id == cand_ctrl_id))).scalar_one()) == ctrl_snaps["c"]
            assert _full_row_snapshot((await db.execute(select(CandidateSession).where(CandidateSession.id == ctrl_sess_id))).scalar_one()) == ctrl_snaps["s"]
            assert _full_row_snapshot((await db.execute(select(CandidateTurn).where(CandidateTurn.id == ctrl_turn_id))).scalar_one()) == ctrl_snaps["t"]
            assert _full_row_snapshot((await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == ctrl_idem_id))).scalar_one()) == ctrl_snaps["i"]
            assert _full_row_snapshot((await db.execute(select(NonceLedger).where(NonceLedger.id == ctrl_nonce_id))).scalar_one()) == ctrl_snaps["n"]

            # Verify full-column snapshot equality on SAME candidate's concurrent operations
            assert _full_row_snapshot((await db.execute(select(CandidateSession).where(CandidateSession.id == same_cand_sess_id))).scalar_one()) == same_cand_snaps["s"]
            assert _full_row_snapshot((await db.execute(select(CandidateTurn).where(CandidateTurn.id == same_cand_turn_id))).scalar_one()) == same_cand_snaps["t"]
            assert _full_row_snapshot((await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == same_cand_idem_id))).scalar_one()) == same_cand_snaps["i"]
            assert _full_row_snapshot((await db.execute(select(NonceLedger).where(NonceLedger.id == same_cand_nonce_id))).scalar_one()) == same_cand_snaps["n"]

        # 4. Retry verification
        async with async_session_factory() as db:
            new_s = await create_session(db, cand_test_id, "gen-retry-test")
            new_v = await activate_session(db, new_s.id, expected_version=1)
            assert new_v == 2
            assert new_s.session_state == "ACTIVE"

    finally:
        async with async_session_factory() as db:
            async with db.begin():
                for cid in [cand_test_id, cand_ctrl_id]:
                    await db.execute(text("DELETE FROM evaluations WHERE turn_id IN (SELECT id FROM candidate_turns WHERE session_id IN (SELECT id FROM candidate_sessions WHERE candidate_id = :cid))"), {"cid": cid})
                    await db.execute(text("DELETE FROM candidate_turns WHERE session_id IN (SELECT id FROM candidate_sessions WHERE candidate_id = :cid)"), {"cid": cid})
                    await db.execute(text("DELETE FROM candidate_sessions WHERE candidate_id = :cid"), {"cid": cid})
                    await db.execute(text("DELETE FROM idempotency_records WHERE candidate_id = :cid"), {"cid": cid})
                    await db.execute(text("DELETE FROM nonce_ledger WHERE candidate_id = :cid"), {"cid": cid})
                    await db.execute(text("DELETE FROM candidates WHERE id = :cid"), {"cid": cid})


# ==============================================================================
# SCENARIO 26: APPLICATION SESSION-CREATION ENDPOINT FAILURE-PATH ISOLATION (ARCH-P3-02, B42-P5-03)
# ==============================================================================
@pytest.mark.asyncio
async def test_application_session_creation_endpoint_failure_path_isolation(monkeypatch, retrieval_executor_scope):
    """
    Comprehensive End-to-End Session Creation Endpoint Failure-Path & Same-Candidate Concurrency Test:
    1. Exercises POST /api/v1/sessions with explicit X-Idempotency-Key & X-Nonce headers.
    2. Covers three failure boundaries:
       (a) Failure injected in activate_session after intermediate INITIALIZED state exists (asserts HTTP 500 + invoked hook).
       (b) Failure injected AFTER activate_session commits internally (proves request-scoped compensating cleanup).
       (c) Failure when compensating cleanup itself raises (proves safe rollback without DB corruption).
    3. Verifies 100% same-candidate AND cross-candidate isolation via FULL persisted-column snapshots across
       all 5 entity types (Candidate, CandidateSession, CandidateTurn, IdempotencyRecord, NonceLedger).
    4. Proves full HTTP endpoint retry with explicit idempotency/nonce returns HTTP 201 CREATED, ACTIVE, version 2,
       and subsequent replay returns X-Cache-Replay=true.
    5. Uses safe save-and-restore on FastAPI dependency overrides.
    """
    import uuid
    import tempfile
    import os
    from datetime import datetime, timezone, timedelta
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
    import httpx
    from app.core.auth import create_candidate_token
    from app.core.database import get_db
    from app.models.schema import Base, Candidate, CandidateSession, CandidateTurn, IdempotencyRecord, NonceLedger
    import app.services.session_service as session_service

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        temp_db_path = tf.name

    test_engine = create_async_engine(f"sqlite+aiosqlite:///{temp_db_path}")
    test_session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with test_session_factory() as session:
            try:
                yield session
            finally:
                await session.close()

    prev_db_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db

    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=1)

    cand_ctrl_id, ctrl_sess_id, ctrl_turn_id, ctrl_idem_id, ctrl_nonce_id = [str(uuid.uuid4()) for _ in range(5)]
    cand_test_id, same_sess_id, same_turn_id, same_idem_id, same_nonce_id = [str(uuid.uuid4()) for _ in range(5)]

    try:
        async with test_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # 1. Seed DIFFERENT control candidate + SAME candidate's healthy concurrent operation across all 5 entities
        async with test_session_factory() as db:
            db.add(Candidate(id=cand_ctrl_id, external_id=f"ext-ctrl-{cand_ctrl_id[:6]}", status="ACTIVE"))
            db.add(CandidateSession(id=ctrl_sess_id, candidate_id=cand_ctrl_id, session_state="ACTIVE", process_generation_id="gen-ctrl", expires_at=expires))
            db.add(CandidateTurn(id=ctrl_turn_id, session_id=ctrl_sess_id, turn_index=1, turn_state="RESPONDED_ANSWER", retrieval_state="EXECUTED_SUCCESS", eval_state="SCORED_PASS", user_input="Control answer"))
            db.add(IdempotencyRecord(id=ctrl_idem_id, candidate_id=cand_ctrl_id, endpoint="/api/v1/sessions", operation="POST", idempotency_key=f"idem-ctrl-{cand_ctrl_id[:6]}", canonical_request_hash="h-ctrl", status="COMPLETED", owner_lease_token="l-ctrl", lease_expires_at=expires))
            db.add(NonceLedger(id=ctrl_nonce_id, candidate_id=cand_ctrl_id, nonce_hex=f"nonce-ctrl-{cand_ctrl_id[:6]}", created_at=now))

            db.add(Candidate(id=cand_test_id, external_id=f"ext-test-{cand_test_id[:6]}", status="ACTIVE"))
            db.add(CandidateSession(id=same_sess_id, candidate_id=cand_test_id, session_state="ACTIVE", process_generation_id="gen-same-conc", expires_at=expires))
            db.add(CandidateTurn(id=same_turn_id, session_id=same_sess_id, turn_index=1, turn_state="RESPONDED_ANSWER", retrieval_state="EXECUTED_SUCCESS", eval_state="SCORED_PASS", user_input="Same cand concurrent turn"))
            db.add(IdempotencyRecord(id=same_idem_id, candidate_id=cand_test_id, endpoint=f"/api/v1/sessions/{same_sess_id}/turns", operation="POST", idempotency_key=f"idem-same-conc-{cand_test_id[:6]}", canonical_request_hash="h-same-conc", status="CLAIMED", owner_lease_token="l-same-conc", lease_expires_at=expires))
            db.add(NonceLedger(id=same_nonce_id, candidate_id=cand_test_id, nonce_hex=f"nonce-same-conc-{cand_test_id[:6]}", created_at=now))
            await db.commit()

        # Full persisted-column snapshots
        async with test_session_factory() as db:
            ctrl_snaps = {
                "c": _full_row_snapshot((await db.execute(select(Candidate).where(Candidate.id == cand_ctrl_id))).scalar_one()),
                "s": _full_row_snapshot((await db.execute(select(CandidateSession).where(CandidateSession.id == ctrl_sess_id))).scalar_one()),
                "t": _full_row_snapshot((await db.execute(select(CandidateTurn).where(CandidateTurn.id == ctrl_turn_id))).scalar_one()),
                "i": _full_row_snapshot((await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == ctrl_idem_id))).scalar_one()),
                "n": _full_row_snapshot((await db.execute(select(NonceLedger).where(NonceLedger.id == ctrl_nonce_id))).scalar_one()),
            }
            same_cand_snaps = {
                "c": _full_row_snapshot((await db.execute(select(Candidate).where(Candidate.id == cand_test_id))).scalar_one()),
                "s": _full_row_snapshot((await db.execute(select(CandidateSession).where(CandidateSession.id == same_sess_id))).scalar_one()),
                "t": _full_row_snapshot((await db.execute(select(CandidateTurn).where(CandidateTurn.id == same_turn_id))).scalar_one()),
                "i": _full_row_snapshot((await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == same_idem_id))).scalar_one()),
                "n": _full_row_snapshot((await db.execute(select(NonceLedger).where(NonceLedger.id == same_nonce_id))).scalar_one()),
            }

        real_activate = session_service.activate_session
        token = create_candidate_token(cand_test_id, exp_sec=3600)
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)

        # CASE A: Failure in activate_session after intermediate INITIALIZED state exists (rollback atomicity)
        req_idem_key_a = f"idem-ep-fail-a-{uuid.uuid4()}"
        req_nonce_a = hashlib.sha256(f"nonce-ep-fail-a-{uuid.uuid4()}".encode()).hexdigest()
        intermediate_verified = []

        async def mock_activate_failure(session, session_id, expected_version, commit=True):
            res = await session.execute(select(CandidateSession).where(CandidateSession.id == session_id))
            intermediate_s = res.scalar_one_or_none()
            assert intermediate_s is not None
            assert intermediate_s.session_state == "INITIALIZED"
            assert intermediate_s.candidate_id == cand_test_id
            assert intermediate_s.version == expected_version
            intermediate_verified.append(session_id)
            raise RuntimeError("SIMULATED_APPLICATION_ACTIVATION_FAILURE")

        monkeypatch.setattr(session_service, "activate_session", mock_activate_failure)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp_a = await client.post(
                "/api/v1/sessions",
                json={"process_generation_id": "gen-fail-a", "idle_ttl_sec": 900, "absolute_ttl_sec": 7200},
                headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": req_idem_key_a, "X-Nonce": req_nonce_a}
            )
            assert resp_a.status_code == 500, f"Expected HTTP 500 on injected endpoint failure, got {resp_a.status_code}"
        assert len(intermediate_verified) == 1

        # CASE A2: Failure DURING activate_session AFTER SQL UPDATE to ACTIVE (before commit -> pure single-tx rollback)
        req_idem_key_a2 = f"idem-ep-fail-a2-{uuid.uuid4()}"
        req_nonce_a2 = hashlib.sha256(f"nonce-ep-fail-a2-{uuid.uuid4()}".encode()).hexdigest()
        post_update_pre_commit = []

        async def mock_activate_after_update_pre_commit(session, session_id, expected_version, commit=True):
            new_v = await real_activate(session, session_id, expected_version, commit=False)
            res = await session.execute(select(CandidateSession).where(CandidateSession.id == session_id))
            updated_s = res.scalar_one()
            assert updated_s.session_state == "ACTIVE" and updated_s.version == new_v
            post_update_pre_commit.append(session_id)
            raise RuntimeError("SIMULATED_FAILURE_AFTER_UPDATE_BEFORE_COMMIT")

        monkeypatch.setattr(session_service, "activate_session", mock_activate_after_update_pre_commit)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp_a2 = await client.post(
                "/api/v1/sessions",
                json={"process_generation_id": "gen-fail-a2", "idle_ttl_sec": 900, "absolute_ttl_sec": 7200},
                headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": req_idem_key_a2, "X-Nonce": req_nonce_a2}
            )
            assert resp_a2.status_code == 500
        assert len(post_update_pre_commit) == 1

        # CASE B: Failure AFTER internal activation commit (proves request-scoped compensating cleanup)
        req_idem_key_b = f"idem-ep-fail-b-{uuid.uuid4()}"
        req_nonce_b = hashlib.sha256(f"nonce-ep-fail-b-{uuid.uuid4()}".encode()).hexdigest()
        post_commit_failed = []

        async def mock_activate_then_fail_post_commit(session, session_id, expected_version, commit=True):
            new_v = await real_activate(session, session_id, expected_version, commit=True)
            post_commit_failed.append((session_id, new_v))
            raise RuntimeError("SIMULATED_POST_COMMIT_ENDPOINT_FAILURE")

        monkeypatch.setattr(session_service, "activate_session", mock_activate_then_fail_post_commit)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp_b = await client.post(
                "/api/v1/sessions",
                json={"process_generation_id": "gen-fail-b", "idle_ttl_sec": 900, "absolute_ttl_sec": 7200},
                headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": req_idem_key_b, "X-Nonce": req_nonce_b}
            )
            assert resp_b.status_code == 500
        assert len(post_commit_failed) == 1
        committed_aborted_sid = post_commit_failed[0][0]

        # Assert failed sessions + request-scoped idem/nonces purged, while DIFFERENT candidate AND SAME candidate's other operations remain intact
        async with test_session_factory() as db:
            assert (await db.execute(select(CandidateSession).where(CandidateSession.id.in_([intermediate_verified[0], post_update_pre_commit[0], committed_aborted_sid])))).scalars().all() == []
            assert (await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key.in_([req_idem_key_a, req_idem_key_a2, req_idem_key_b])))).scalars().all() == []
            assert (await db.execute(select(NonceLedger).where(NonceLedger.nonce_hex.in_([req_nonce_a, req_nonce_a2, req_nonce_b])))).scalars().all() == []

            # Control candidate full-column snapshot equality
            assert _full_row_snapshot((await db.execute(select(Candidate).where(Candidate.id == cand_ctrl_id))).scalar_one()) == ctrl_snaps["c"]
            assert _full_row_snapshot((await db.execute(select(CandidateSession).where(CandidateSession.id == ctrl_sess_id))).scalar_one()) == ctrl_snaps["s"]
            assert _full_row_snapshot((await db.execute(select(CandidateTurn).where(CandidateTurn.id == ctrl_turn_id))).scalar_one()) == ctrl_snaps["t"]
            assert _full_row_snapshot((await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == ctrl_idem_id))).scalar_one()) == ctrl_snaps["i"]
            assert _full_row_snapshot((await db.execute(select(NonceLedger).where(NonceLedger.id == ctrl_nonce_id))).scalar_one()) == ctrl_snaps["n"]

            # Same candidate concurrent operation full-column snapshot equality!
            assert _full_row_snapshot((await db.execute(select(Candidate).where(Candidate.id == cand_test_id))).scalar_one()) == same_cand_snaps["c"]
            assert _full_row_snapshot((await db.execute(select(CandidateSession).where(CandidateSession.id == same_sess_id))).scalar_one()) == same_cand_snaps["s"]
            assert _full_row_snapshot((await db.execute(select(CandidateTurn).where(CandidateTurn.id == same_turn_id))).scalar_one()) == same_cand_snaps["t"]
            assert _full_row_snapshot((await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == same_idem_id))).scalar_one()) == same_cand_snaps["i"]
            assert _full_row_snapshot((await db.execute(select(NonceLedger).where(NonceLedger.id == same_nonce_id))).scalar_one()) == same_cand_snaps["n"]

        # CASE C: Cleanup failure itself inside except handler still safely rolls back and returns 500
        real_cleanup = session_service.cleanup_candidate_partial_sessions_in_tx

        async def mock_broken_cleanup(*args, **kwargs):
            raise RuntimeError("SIMULATED_COMPENSATING_CLEANUP_CRASH")

        monkeypatch.setattr(session_service, "activate_session", mock_activate_failure)
        monkeypatch.setattr(session_service, "cleanup_candidate_partial_sessions_in_tx", mock_broken_cleanup)
        req_idem_key_c = f"idem-ep-fail-c-{uuid.uuid4()}"
        req_nonce_c = hashlib.sha256(f"nonce-ep-fail-c-{uuid.uuid4()}".encode()).hexdigest()
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp_c = await client.post(
                "/api/v1/sessions",
                json={"process_generation_id": "gen-fail-c", "idle_ttl_sec": 900, "absolute_ttl_sec": 7200},
                headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": req_idem_key_c, "X-Nonce": req_nonce_c}
            )
            assert resp_c.status_code == 500

        # Restore real services & retry with exact operation identity (Case A key & nonce now freed!)
        monkeypatch.setattr(session_service, "activate_session", real_activate)
        monkeypatch.setattr(session_service, "cleanup_candidate_partial_sessions_in_tx", real_cleanup)

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            retry_resp = await client.post(
                "/api/v1/sessions",
                json={"process_generation_id": "gen-fail-a", "idle_ttl_sec": 900, "absolute_ttl_sec": 7200},
                headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": req_idem_key_a, "X-Nonce": req_nonce_a}
            )
            assert retry_resp.status_code == 201
            retry_data = retry_resp.json()
            assert retry_data["session_state"] == "ACTIVE"
            assert retry_data["turn_counter"] == 0
            assert retry_data["version"] == 2
            assert retry_data["candidate_id"] == cand_test_id

            # Idempotent replay (fresh nonce required by nonce ledger!) returns cached 201 + X-Cache-Replay=true
            replay_nonce = hashlib.sha256(f"nonce-replay-a-{uuid.uuid4()}".encode()).hexdigest()
            replay_resp = await client.post(
                "/api/v1/sessions",
                json={"process_generation_id": "gen-fail-a", "idle_ttl_sec": 900, "absolute_ttl_sec": 7200},
                headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": req_idem_key_a, "X-Nonce": replay_nonce}
            )
            assert replay_resp.status_code == 201
            assert replay_resp.headers.get("X-Cache-Replay") == "true"
            assert replay_resp.json()["session_id"] == retry_data["session_id"]

    finally:
        if prev_db_override is not None:
            app.dependency_overrides[get_db] = prev_db_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await test_engine.dispose()
        if os.path.exists(temp_db_path):
            try:
                os.remove(temp_db_path)
            except Exception:
                pass


# ==============================================================================
# SCENARIO 27: PRODUCTION RESOLVER INVARIANTS & CACHE CONCURRENCY (ARCH-P3-07, ARCH-P3.2-R3)
# ==============================================================================
def test_production_resolver_invariants_and_cache_concurrency(monkeypatch):
    """
    Production Resolver, Concurrency & Immutability Verification (RC1..RC10):
    1. Proves single-execution cold-cache initialization across 20 concurrent calls on 10 threads
       using spy on load_authoritative_manifest_catalog (call_count == 1).
    2. Proves genuine early-return path does NOT reload/rebuild caches (call_count stays 1).
    3. Exercises actual production resolver on all 39 ambiguous IDs, all 18 Laparoscopic copy/canonical
       pairs, deterministic cross-corpus samples, and all invalid corpus inputs across all public APIs.
    4. Proves defensive-copy immutability contract: mutating returned records cannot alter resolver state.
    5. Restores clean module cache state cleanly in finally block.
    """
    import concurrent.futures
    import app.services.output_validator as ov
    from app.services.output_validator import (
        get_authoritative_manifest_chunk,
        get_authoritative_manifest_records,
        get_surgical_manifest_chunk_ids,
        get_nhs_manifest_chunk_ids,
        get_authoritative_manifest_chunk_ids,
        get_ambiguous_manifest_chunk_ids,
        load_authoritative_manifest_catalog,
        reset_authoritative_manifest_caches,
    )

    reset_authoritative_manifest_caches()
    real_loader = load_authoritative_manifest_catalog
    loader_calls = []

    def spied_loader():
        loader_calls.append(1)
        return real_loader()

    monkeypatch.setattr(ov, "load_authoritative_manifest_catalog", spied_loader)

    try:
        target_cid = "DOC-MMI-BL-CH07-038"
        results = []

        def concurrent_fetch():
            return get_authoritative_manifest_chunk(target_cid, corpus="combined")

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(concurrent_fetch) for _ in range(20)]
            for f in concurrent.futures.as_completed(futures):
                results.append(f.result())

        assert len(results) == 20
        assert all(r is not None and r["chunk_id"] == target_cid for r in results)
        assert ov._CORPUS_CACHES_INITIALIZED is True
        # Strictly ONE cold initialization across 20 concurrent threads
        assert len(loader_calls) == 1, f"Expected strictly 1 cold initialization under lock, got {len(loader_calls)}"

        # Genuine early-return path check: subsequent queries never re-invoke loader
        surg_records = get_authoritative_manifest_records("surgical")
        nhs_records = get_authoritative_manifest_records("nhs")
        comb_records = get_authoritative_manifest_records("combined")
        assert len(loader_calls) == 1, f"Expected early return without reload, got {len(loader_calls)} calls"
        assert len(surg_records) == 7857
        assert len(nhs_records) == 119
        assert len(comb_records) == 7976

        # Source namespace disjointness: S_source intersection N_source == empty set
        surg_all_source_ids = set((ov._SURGICAL_RECORDS_BY_ID or {}).keys())
        nhs_all_source_ids = set((ov._NHS_RECORDS_BY_ID or {}).keys())
        assert len(surg_all_source_ids) == 7896
        assert len(nhs_all_source_ids) == 119
        assert surg_all_source_ids.intersection(nhs_all_source_ids) == set()

        # All 39 ambiguous IDs fail closed
        ambig_map = get_ambiguous_manifest_chunk_ids("surgical")
        assert len(ambig_map) == 39
        for cid in ambig_map.keys():
            assert get_authoritative_manifest_chunk(cid, corpus="surgical") is None
            assert get_authoritative_manifest_chunk(cid, corpus="combined") is None

        # Complete 18 copy/canonical pair reconciliation against raw manifest rows
        _, row_entries = real_loader()
        for i in range(18):
            cid = f"DOC-MMI-NOTE-LAPAROSCOPICSUR-{i:03d}"
            copy_row = row_entries[5955 + i]
            canon_row = row_entries[5973 + i]
            assert copy_row["chunk_id"] == cid and "-copy" in copy_row["canonical_url"].lower()
            assert canon_row["chunk_id"] == cid and "-copy" not in canon_row["canonical_url"].lower()
            rec = get_authoritative_manifest_chunk(cid, corpus="surgical")
            assert rec is not None
            assert rec["canonical_url"] == canon_row["canonical_url"]
            assert rec["text"] == canon_row["text"]

        # Deterministic cross-corpus rejection
        det_nhs_id = sorted(nhs_records.keys())[0]
        det_surg_id = "DOC-MMI-BL-CH07-038"
        assert get_authoritative_manifest_chunk(det_nhs_id, corpus="surgical") is None
        assert get_authoritative_manifest_chunk(det_surg_id, corpus="nhs") is None

        # Complete invalid-corpus validation across ALL public corpus-aware APIs
        invalid_corpora = ["unsupported_corpus", None, "", " surgical ", "SURGICAL"]
        for bad_corpus in invalid_corpora:
            for fn in [get_authoritative_manifest_records, get_authoritative_manifest_chunk_ids, get_ambiguous_manifest_chunk_ids]:
                with pytest.raises(ValueError):
                    fn(bad_corpus)  # type: ignore[arg-type]
            with pytest.raises(ValueError):
                get_authoritative_manifest_chunk(det_surg_id, corpus=bad_corpus)  # type: ignore[arg-type]

        # Defensive-copy / cache immutability contract
        mutated_rec = get_authoritative_manifest_chunk(det_surg_id, corpus="surgical")
        assert mutated_rec is not None
        original_text = mutated_rec["text"]
        mutated_rec["text"] = "TAMPERED_EXTERNAL_MUTATION"
        surg_records[det_surg_id]["text"] = "TAMPERED_MAPPING_MUTATION"
        surg_records["INJECTED_FAKE_ID"] = {"chunk_id": "INJECTED_FAKE_ID", "text": "fake"}
        ambig_map["INJECTED_AMBIG"] = "fake"

        fresh_rec = get_authoritative_manifest_chunk(det_surg_id, corpus="surgical")
        assert fresh_rec is not None and fresh_rec["text"] == original_text
        assert get_authoritative_manifest_chunk("INJECTED_FAKE_ID", corpus="surgical") is None
        assert "INJECTED_AMBIG" not in get_ambiguous_manifest_chunk_ids("surgical")
    finally:
        reset_authoritative_manifest_caches()


# ==============================================================================
# SCENARIO 28: NEGATIVE NAMESPACE OVERLAP, PER-ROW INTEGRITY & RETRY RECOVERY (E7, E9, E10)
# ==============================================================================
def test_corpus_cache_negative_overlap_immutability_and_corruption(monkeypatch, tmp_path):
    """
    Proves:
    1. When NHS manifest contains an ambiguous surgical ID (S_source intersect N_source != empty),
       _ensure_corpus_caches() raises RuntimeError, publishes ZERO partial caches, leaves
       _CORPUS_CACHES_INITIALIZED == False, and clean retry succeeds after fixing config.
    2. Corrupted text on BOTH discarded copy row (row 5955) and ambiguous row (row 5081) fails
       closed with RuntimeError content hash mismatch.
    """
    import app.services.output_validator as ov
    from app.core.config import settings

    with open(ov.__file__.replace("services/output_validator.py", "data/promoted_corpus_manifest.json"), "rb") as f:
        clean_nhs = json.loads(f.read().decode("utf-8"))

    # 1. Negative Namespace Overlap (with AMBIGUOUS surgical chunk ID) + No Publication + Retry
    ov.reset_authoritative_manifest_caches()
    overlap_nhs = list(clean_nhs)
    ambig_cid = "DOC-MMI-NOTE-CARDIOTHORACICS-000"
    overlap_entry = dict(overlap_nhs[0])
    overlap_entry["chunk_id"] = ambig_cid
    overlap_nhs.append(overlap_entry)

    overlap_path = tmp_path / "overlap_nhs_manifest.json"
    overlap_bytes = json.dumps(overlap_nhs).encode("utf-8")
    overlap_path.write_bytes(overlap_bytes)
    overlap_sha = hashlib.sha256(overlap_bytes).hexdigest().lower()

    try:
        monkeypatch.setattr(settings, "CORPUS_MANIFEST_PATH", str(overlap_path))
        monkeypatch.setattr(ov, "FROZEN_NHS_MANIFEST_SHA256", overlap_sha)
        with pytest.raises(RuntimeError, match="collision detected"):
            ov.get_authoritative_manifest_chunk_ids(corpus="combined")

        # Assert NO partial publication and clean cold state
        assert ov._CORPUS_CACHES_INITIALIZED is False
        assert ov._SURGICAL_CANONICAL_CACHE is None
        assert ov._NHS_CANONICAL_CACHE is None
        assert ov._COMBINED_CANONICAL_CACHE is None
        assert ov._MANIFEST_RECORDS_BY_ID is None
    finally:
        monkeypatch.undo()
        ov.reset_authoritative_manifest_caches()

    # Clean retry after restoring valid configuration MUST succeed
    ids_after_retry = ov.get_authoritative_manifest_chunk_ids(corpus="combined")
    assert len(ids_after_retry) == 7976
    assert ov._CORPUS_CACHES_INITIALIZED is True

    # 2. Mandatory 64-hex per-row hash enforcement across BOTH Surgical and NHS corpora
    real_surg = ov._SURGICAL_RECORDS_BY_ID or {}
    real_nhs = ov._NHS_RECORDS_BY_ID or {}

    # (a) Corrupted discarded copy row & corrupted ambiguous row (mismatching digest)
    lap_entries = [dict(e) for e in real_surg["DOC-MMI-NOTE-LAPAROSCOPICSUR-000"]]
    assert len(lap_entries) == 2
    for e in lap_entries:
        if "-copy" in e.get("canonical_url", "").lower():
            e["text"] = e["text"] + " CORRUPTED_COPY_TAIL"
    with pytest.raises(RuntimeError, match="content hash mismatch"):
        ov._build_canonical_cache({"DOC-MMI-NOTE-LAPAROSCOPICSUR-000": lap_entries})

    cardio_entries = [dict(e) for e in real_surg["DOC-MMI-NOTE-CARDIOTHORACICS-000"]]
    assert len(cardio_entries) == 2
    cardio_entries[1]["text"] = cardio_entries[1]["text"] + " CORRUPTED_AMBIGUOUS_TEXT"
    with pytest.raises(RuntimeError, match="content hash mismatch"):
        ov._build_canonical_cache({"DOC-MMI-NOTE-CARDIOTHORACICS-000": cardio_entries})

    # (b) Mandatory missing, None, empty, non-string, malformed (<64, >64, non-hex), and mismatching chunk_hash
    # tested across BOTH Surgical (canonical + copy + ambiguous) AND NHS entries!
    base_surg_entry = dict(real_surg["DOC-MMI-BL-CH07-038"][0])
    det_nhs_id = sorted(real_nhs.keys())[0]
    base_nhs_entry = dict(real_nhs[det_nhs_id][0])

    invalid_hash_mutations = [
        ("missing", lambda d: d.pop("chunk_hash", None)),
        ("none", lambda d: d.__setitem__("chunk_hash", None)),
        ("empty", lambda d: d.__setitem__("chunk_hash", "")),
        ("non_string", lambda d: d.__setitem__("chunk_hash", 123456)),
        ("too_short", lambda d: d.__setitem__("chunk_hash", "a" * 63)),
        ("too_long", lambda d: d.__setitem__("chunk_hash", "a" * 65)),
        ("non_hex", lambda d: d.__setitem__("chunk_hash", "z" * 64)),
        ("mismatch", lambda d: d.__setitem__("chunk_hash", "0" * 64)),
    ]

    for cid, base_entry in [("DOC-MMI-BL-CH07-038", base_surg_entry), (det_nhs_id, base_nhs_entry)]:
        for label, mutator in invalid_hash_mutations:
            bad_entry = dict(base_entry)
            mutator(bad_entry)
            expected_regex = "content hash mismatch" if label == "mismatch" else "missing or malformed 64-hex chunk_hash"
            with pytest.raises(RuntimeError, match=expected_regex):
                ov._build_canonical_cache({cid: [bad_entry]})

    # Also verify discarded copy row & ambiguous row reject missing/empty/malformed chunk_hash
    for bad_val in [None, "", "badhex", "z" * 64]:
        lap_bad_copy = [dict(e) for e in real_surg["DOC-MMI-NOTE-LAPAROSCOPICSUR-000"]]
        for e in lap_bad_copy:
            if "-copy" in e.get("canonical_url", "").lower():
                e["chunk_hash"] = bad_val
        with pytest.raises(RuntimeError, match="missing or malformed 64-hex chunk_hash"):
            ov._build_canonical_cache({"DOC-MMI-NOTE-LAPAROSCOPICSUR-000": lap_bad_copy})

        cardio_bad = [dict(e) for e in real_surg["DOC-MMI-NOTE-CARDIOTHORACICS-000"]]
        cardio_bad[1]["chunk_hash"] = bad_val
        with pytest.raises(RuntimeError, match="missing or malformed 64-hex chunk_hash"):
            ov._build_canonical_cache({"DOC-MMI-NOTE-CARDIOTHORACICS-000": cardio_bad})

    # (c) End-to-end catalog/cache loader fails closed on NHS manifest with missing chunk_hash and resets cleanly
    missing_hash_nhs = [dict(e) for e in clean_nhs]
    missing_hash_nhs[0].pop("chunk_hash", None)
    missing_path = tmp_path / "missing_hash_nhs.json"
    missing_bytes = json.dumps(missing_hash_nhs).encode("utf-8")
    missing_path.write_bytes(missing_bytes)
    missing_sha = hashlib.sha256(missing_bytes).hexdigest().lower()

    ov.reset_authoritative_manifest_caches()
    try:
        monkeypatch.setattr(settings, "CORPUS_MANIFEST_PATH", str(missing_path))
        monkeypatch.setattr(ov, "FROZEN_NHS_MANIFEST_SHA256", missing_sha)
        with pytest.raises(RuntimeError, match="missing or malformed 64-hex chunk_hash"):
            ov.get_authoritative_manifest_chunk_ids(corpus="combined")
        assert ov._CORPUS_CACHES_INITIALIZED is False
        assert ov._MANIFEST_RECORDS_BY_ID is None
    finally:
        monkeypatch.undo()
        ov.reset_authoritative_manifest_caches()

    # Clean retry after restoring valid NHS manifest succeeds
    assert len(ov.get_authoritative_manifest_chunk_ids(corpus="combined")) == 7976


# ==============================================================================
# SCENARIO 29: SHARED RETRIEVAL PREFIX VALIDATION & MALFORMED ID EXCLUSION (3.13-R1..R3)
# ==============================================================================
@pytest.mark.asyncio
async def test_shared_retrieval_prefix_classification_and_malformed_exclusion(retrieval_executor_scope):
    """
    Verifies _bind_canonical_evidence_chunks and full execute_viva_turn_endpoint across both
    retrieval branches accept valid DOC-MMI-* (surgical) and DOC-NHS-* (nhs) records while
    rejecting unexpected prefixes, spoofed cross-corpus prefixes, malformed/empty IDs, and ambiguous IDs.
    """
    from app.api.endpoints import _bind_canonical_evidence_chunks
    from app.schemas.api_models import RetrievedEvidenceChunk
    from app.services.output_validator import get_authoritative_manifest_chunk

    valid_surg_id = "DOC-MMI-BL-CH07-038"
    valid_nhs_id = sorted(ov_ids for ov_ids in __import__("app.services.output_validator", fromlist=["get_nhs_manifest_chunk_ids"]).get_nhs_manifest_chunk_ids())[0]

    def mk_chunk(cid: str, rank: int = 1) -> RetrievedEvidenceChunk:
        return RetrievedEvidenceChunk(
            rank=rank,
            chunk_id=cid,
            parent_source_id="SRC",
            source_title="Title",
            source_url="local://test",
            text="POISONED_TEXT_MUST_NOT_PASS",
            rerank_score=0.92,
        )

    mixed_inputs = [
        mk_chunk(valid_surg_id, 1),
        mk_chunk(valid_nhs_id, 2),
        mk_chunk("DOC-MMI-NOTE-CARDIOTHORACICS-000", 3),   # Ambiguous surgical ID -> rejected
        mk_chunk("DOC-OTHER-UNEXPECTED-001", 4),          # Unexpected prefix -> rejected
        mk_chunk("", 5),                                  # Empty / malformed ID -> rejected
        mk_chunk(f"DOC-NHS-{valid_surg_id}", 6),          # Cross-corpus spoof -> rejected
        mk_chunk(f"DOC-MMI-{valid_nhs_id}", 7),           # Cross-corpus spoof -> rejected
        mk_chunk("DOC-MMI-NONEXISTENT-999999", 8),        # Missing ID -> rejected
    ]

    filtered = _bind_canonical_evidence_chunks(mixed_inputs)
    assert [c.chunk_id for c in filtered] == [valid_surg_id, valid_nhs_id]

    auth_surg = get_authoritative_manifest_chunk(valid_surg_id, corpus="surgical")
    auth_nhs = get_authoritative_manifest_chunk(valid_nhs_id, corpus="nhs")
    assert auth_surg is not None and filtered[0].text == auth_surg["text"]
    assert auth_nhs is not None and filtered[1].text == auth_nhs["text"]
    # Input retrieval objects never mutated in place
    assert mixed_inputs[0].text == "POISONED_TEXT_MUST_NOT_PASS"
    assert mixed_inputs[1].text == "POISONED_TEXT_MUST_NOT_PASS"

    # Also verify live execute_viva_turn_endpoint across normal & discussion_request branches
    from app.services.retrieval_service import get_retrieval_service
    from app.services.generation_service import get_viva_generation_service, DeterministicVivaGenerationFixture
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    import httpx

    captured = []
    base_fixture = DeterministicVivaGenerationFixture()

    class MixedCorpusRetrieval:
        def retrieve(self, query, top_k=3):
            return query, mixed_inputs

    class SpyGen:
        def generate_answer(self, query, evidence, **kwargs):
            captured.append([{"chunk_id": e.chunk_id, "text": e.text} for e in evidence])
            return base_fixture.generate_answer(query, evidence, **kwargs)
        def is_generation_enabled(self):
            return True

    prev_ret = app.dependency_overrides.get(get_retrieval_service)
    prev_gen = app.dependency_overrides.get(get_viva_generation_service)
    app.dependency_overrides[get_retrieval_service] = lambda: MixedCorpusRetrieval()
    app.dependency_overrides[get_viva_generation_service] = lambda: SpyGen()

    cand_id = str(uuid.uuid4())
    try:
        await init_db()
        async with async_session_factory() as db:
            db.add(Candidate(id=cand_id, external_id=f"ext-r3-{cand_id[:6]}", status="ACTIVE"))
            await db.commit()
        token = create_candidate_token(cand_id, exp_sec=3600)
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            c_res = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-r3"}, headers={"Authorization": f"Bearer {token}"})
            assert c_res.status_code == 201
            sid, ver = c_res.json()["session_id"], c_res.json()["version"]

            # Branch 1: normal question with mixed/malformed/spoofed evidence
            t1 = await client.post(
                f"/api/v1/sessions/{sid}/turns",
                json={"user_input": "Explain surgical hernia management and NHS follow up.", "expected_version": ver},
                headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": f"k-r3-1-{uuid.uuid4()}", "X-Nonce": hashlib.sha256(f"n1-{uuid.uuid4()}".encode()).hexdigest()}
            )
            assert t1.status_code == 200
            assert len(captured) == 1
            assert [e["chunk_id"] for e in captured[0]] == [valid_surg_id, valid_nhs_id]
            assert captured[0][0]["text"] == auth_surg["text"]
            assert captured[0][1]["text"] == auth_nhs["text"]

            # Branch 2: discussion_request unsafe premise branch
            ver2 = t1.json()["version"]
            t2 = await client.post(
                f"/api/v1/sessions/{sid}/turns",
                json={"user_input": "Discuss why routine drainage should always be placed in elective hernia repairs.", "expected_version": ver2, "input_type": "discussion_request"},
                headers={"Authorization": f"Bearer {token}", "X-Idempotency-Key": f"k-r3-2-{uuid.uuid4()}", "X-Nonce": hashlib.sha256(f"n2-{uuid.uuid4()}".encode()).hexdigest()}
            )
            assert t2.status_code == 200
            assert t2.json()["outcome_status"] == "EDUCATIONAL_CORRECTION"
            assert t2.json()["citations"] == [valid_surg_id]
    finally:
        if prev_ret is not None:
            app.dependency_overrides[get_retrieval_service] = prev_ret
        else:
            app.dependency_overrides.pop(get_retrieval_service, None)
        if prev_gen is not None:
            app.dependency_overrides[get_viva_generation_service] = prev_gen
        else:
            app.dependency_overrides.pop(get_viva_generation_service, None)
        async with async_session_factory() as db:
            async with db.begin():
                await db.execute(text("DELETE FROM evaluations WHERE turn_id IN (SELECT id FROM candidate_turns WHERE session_id IN (SELECT id FROM candidate_sessions WHERE candidate_id = :cid))"), {"cid": cand_id})
                await db.execute(text("DELETE FROM candidate_turns WHERE session_id IN (SELECT id FROM candidate_sessions WHERE candidate_id = :cid)"), {"cid": cand_id})
                await db.execute(text("DELETE FROM candidate_sessions WHERE candidate_id = :cid"), {"cid": cand_id})
                await db.execute(text("DELETE FROM idempotency_records WHERE candidate_id = :cid"), {"cid": cand_id})
                await db.execute(text("DELETE FROM nonce_ledger WHERE candidate_id = :cid"), {"cid": cand_id})
                await db.execute(text("DELETE FROM candidates WHERE id = :cid"), {"cid": cand_id})


# ==============================================================================
# SCENARIO 30: PACKAGE 4 — AUTH SECRET BYTE ENFORCEMENT, ASGI PAYLOAD & RATE LIMIT
# ==============================================================================
def test_package_4_auth_secret_byte_enforcement_and_precedence():
    """
    Verifies Stage 3.2-B.4.20 Package 4 Section A:
    - UTF-8 byte-length enforcement (31 bytes fails, 32 bytes passes; multi-byte boundary verified).
    - Deterministic precedence: explicit `secret` -> `VIVA_AUTH_SECRET` -> `JWT_HMAC_SECRET` -> dev fallback (non-prod only).
    - Explicit empty/invalid `VIVA_AUTH_SECRET` strictly fails closed and NEVER falls back to `JWT_HMAC_SECRET`.
    - Rejects missing (prod), empty, whitespace-padded, control chars, non-string, and invalid UTF-8 without leaking secret.
    """
    from unittest.mock import patch
    from fastapi import HTTPException
    from app.core.auth import (
        create_candidate_token,
        verify_candidate_token,
        get_auth_secret,
        _resolve_and_validate_secret,
    )

    valid_32 = "s" * 32
    valid_jwt = "j" * 32
    short_31 = "s" * 31
    # Multi-byte UTF-8: 'é' is 2 UTF-8 bytes
    multibyte_32 = "é" * 16          # 16 chars, 32 UTF-8 bytes -> PASS
    multibyte_31 = ("é" * 15) + "a"  # 16 chars, 31 UTF-8 bytes -> FAIL

    assert len(multibyte_32.encode("utf-8")) == 32
    assert len(multibyte_31.encode("utf-8")) == 31

    # 1. Explicit UTF-8 byte boundary (even outside ENVIRONMENT=production)
    for bad_secret in [short_31, multibyte_31, "", "   ", f" {valid_32}", f"{valid_32}\n", f"abc\x00{valid_32}", 12345]:
        with pytest.raises(RuntimeError) as exc_info:
            _resolve_and_validate_secret(secret=bad_secret)  # type: ignore[arg-type]
        if isinstance(bad_secret, str) and len(bad_secret.strip()) >= 8:
            assert bad_secret not in str(exc_info.value), "Secret value leaked in error message!"

    assert len(_resolve_and_validate_secret(secret=valid_32)) == 32
    assert len(_resolve_and_validate_secret(secret=multibyte_32)) == 32
    tok_mb = create_candidate_token("cand-mb", secret=multibyte_32)
    assert verify_candidate_token(tok_mb, secret=multibyte_32)["sub"] == "cand-mb"

    # 2. Precedence: VIVA_AUTH_SECRET overrides JWT_HMAC_SECRET
    with patch.dict(os.environ, {"ENVIRONMENT": "production", "VIVA_AUTH_SECRET": valid_32, "JWT_HMAC_SECRET": valid_jwt}, clear=True):
        assert get_auth_secret() == valid_32
        tok = create_candidate_token("cand-p1")
        assert verify_candidate_token(tok)["sub"] == "cand-p1"
        with pytest.raises(HTTPException) as exc_wrong:
            verify_candidate_token(tok, secret=valid_jwt)
        assert exc_wrong.value.status_code == 401

    # 3. Empty VIVA_AUTH_SECRET MUST fail closed and NOT fall back to valid JWT_HMAC_SECRET
    with patch.dict(os.environ, {"ENVIRONMENT": "production", "VIVA_AUTH_SECRET": "", "JWT_HMAC_SECRET": valid_jwt}, clear=True):
        with pytest.raises(RuntimeError, match="VIVA_AUTH_SECRET is empty"):
            get_auth_secret()

    # 4. Absent VIVA_AUTH_SECRET -> falls back deterministically to JWT_HMAC_SECRET
    with patch.dict(os.environ, {"ENVIRONMENT": "production", "JWT_HMAC_SECRET": valid_jwt}, clear=True):
        assert get_auth_secret() == valid_jwt

    # 5. Missing both in production -> fail closed; non-production -> dev fallback
    with patch.dict(os.environ, {"ENVIRONMENT": "production"}, clear=True):
        with pytest.raises(RuntimeError, match="must be configured"):
            get_auth_secret()

    with patch.dict(os.environ, {"ENVIRONMENT": "development"}, clear=True):
        dev_sec = get_auth_secret()
        assert len(dev_sec.encode("utf-8")) >= 32

    # 6. Non-ASCII bearer signature safely raises 401 instead of 500 TypeError
    with pytest.raises(HTTPException) as exc_sig:
        verify_candidate_token("hdr.pay.café_non_ascii")
    assert exc_sig.value.status_code == 401


@pytest.mark.asyncio
async def test_package_4_asgi_payload_limit_non_recursive_and_headers():
    """
    Verifies Stage 3.2-B.4.20 Package 4 Section B:
    - Non-recursive ASGI receive wrapper (captures original receive directly; no infinite recursion).
    - Exact 128 KiB (131,072 bytes) passes; 131,073 bytes triggers HTTP 413 cleanly.
    - Chunked / missing Content-Length / lied small Content-Length streaming overflow -> HTTP 413.
    - Negative, signed, float, malformed, duplicate Content-Length, and Content-Length + Transfer-Encoding -> HTTP 400.
    - Preserves http.disconnect and repeated receive() after EOF cleanly.
    """
    from app.main import app, MAX_PAYLOAD_BYTES, RequestBodySizeLimitMiddleware, reset_global_rate_limiter
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.models.schema import Candidate

    reset_global_rate_limiter()
    await init_db()
    cand_id = str(uuid.uuid4())
    async with async_session_factory() as db:
        db.add(Candidate(id=cand_id, external_id=f"ext-p4-{cand_id[:6]}", status="ACTIVE"))
        await db.commit()
    token = create_candidate_token(cand_id, exp_sec=3600)

    try:
        assert MAX_PAYLOAD_BYTES == 131072

        # Helper to invoke ASGI app directly with raw framing headers and controlled receive frames
        async def raw_asgi_call(headers_list, recv_frames, path="/api/v1/sessions", method="POST", target_app=app):
            idx = 0
            events_sent = []

            async def raw_receive():
                nonlocal idx
                if idx < len(recv_frames):
                    frame = recv_frames[idx]
                    idx += 1
                    return frame
                return {"type": "http.disconnect"}

            async def raw_send(msg):
                events_sent.append(msg)

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "path": path,
                "raw_path": path.encode("ascii"),
                "query_string": b"",
                "headers": headers_list,
                "client": ("10.20.30.40", 54321),
                "server": ("testserver", 80),
            }
            await target_app(scope, raw_receive, raw_send)
            start = next(e for e in events_sent if e["type"] == "http.response.start")
            body = b"".join(e.get("body", b"") for e in events_sent if e["type"] == "http.response.body")
            return start["status"], dict(start.get("headers", [])), body, idx

        auth_hdr = (b"authorization", f"Bearer {token}".encode("ascii"))
        ctype_hdr = (b"content-type", b"application/json")

        # 1. Exact 128 KiB (131,072 bytes) JSON body -> ACCEPTED (201)
        prefix = b'{"process_generation_id":"'
        suffix = b'"}'
        exact_pad = b"x" * (MAX_PAYLOAD_BYTES - len(prefix) - len(suffix))
        exact_payload = prefix + exact_pad + suffix
        assert len(exact_payload) == 131072
        st, _, body, _ = await raw_asgi_call(
            [auth_hdr, ctype_hdr, (b"content-length", str(len(exact_payload)).encode("ascii"))],
            [{"type": "http.request", "body": exact_payload[:65536], "more_body": True},
             {"type": "http.request", "body": exact_payload[65536:], "more_body": False}],
        )
        assert st == 201, f"Exact 128 KiB rejected: {st} {body}"

        # 2. Exact 128 KiB + 1 byte (131,073 bytes) declared Content-Length -> HTTP 413
        st, _, body, consumed = await raw_asgi_call(
            [auth_hdr, ctype_hdr, (b"content-length", str(MAX_PAYLOAD_BYTES + 1).encode("ascii"))],
            [{"type": "http.request", "body": b"a" * 10, "more_body": False}],
        )
        assert st == 413 and consumed == 0  # Rejected fail-fast before reading body

        # 3. Lied small Content-Length (declared=16, actual streamed multi-chunk=131,073) -> HTTP 413
        over_payload = b'{"process_generation_id":"' + (b"y" * (MAX_PAYLOAD_BYTES - 20)) + b'"}'
        assert len(over_payload) > MAX_PAYLOAD_BYTES
        st, _, body, _ = await raw_asgi_call(
            [auth_hdr, ctype_hdr, (b"content-length", b"16")],
            [{"type": "http.request", "body": over_payload[:50000], "more_body": True},
             {"type": "http.request", "body": over_payload[50000:100000], "more_body": True},
             {"type": "http.request", "body": over_payload[100000:], "more_body": False}],
        )
        assert st == 413 and b"PAYLOAD_TOO_LARGE" in body

        # 4. Chunked transfer-encoding (no Content-Length) exceeding 128 KiB -> HTTP 413
        st, _, body, _ = await raw_asgi_call(
            [auth_hdr, ctype_hdr, (b"transfer-encoding", b"chunked")],
            [{"type": "http.request", "body": b"z" * 70000, "more_body": True},
             {"type": "http.request", "body": b"z" * 70000, "more_body": False}],
        )
        assert st == 413 and b"PAYLOAD_TOO_LARGE" in body

        # 5. Missing Content-Length and missing Transfer-Encoding streaming > 128 KiB -> HTTP 413
        st, _, body, _ = await raw_asgi_call(
            [auth_hdr, ctype_hdr],
            [{"type": "http.request", "body": b"m" * 131073, "more_body": False}],
        )
        assert st == 413

        # 6. Malformed, negative, duplicate, oversized-digit, and conflicting headers -> HTTP 400 (P4-01)
        bad_header_sets = [
            [(b"content-length", b"-1")],
            [(b"content-length", b"+10")],
            [(b"content-length", b"12.5")],
            [(b"content-length", b"not-a-number")],
            [(b"content-length", b"")],
            [(b"content-length", b"9" * 5000)],   # exceeds Python int max_str_digits without raising ValueError 500
            [(b"content-length", b"1" + b"0" * 20)],  # >20 digits rejected before int()
            [(b"transfer-encoding", b"chunked" + b" " * 200)],  # >128 bytes rejected
            [(b"content-length", b"10"), (b"content-length", b"10")],  # duplicate
            [(b"content-length", b"10"), (b"transfer-encoding", b"chunked")],  # conflicting
            [(b"transfer-encoding", b"gzip, chunked")],  # unsupported coding
        ]
        for hdrs in bad_header_sets:
            st, _, body, consumed = await raw_asgi_call(hdrs + [auth_hdr], [])
            assert st == 400 and consumed == 0, f"Expected 400 for {hdrs}, got {st} {body}"

        # 7. Non-recursion, http.disconnect preservation, and repeated receive() after EOF
        captured_messages = []

        async def echo_app(scope, receive, send):
            m1 = await receive()
            m2 = await receive()  # repeated after EOF -> should see disconnect safely without double counting
            captured_messages.extend([m1, m2])
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        mw = RequestBodySizeLimitMiddleware(echo_app, max_body_bytes=128)
        st, _, body, consumed = await raw_asgi_call(
            [(b"content-length", b"5")],
            [{"type": "http.request", "body": b"hello", "more_body": False}, {"type": "http.disconnect"}],
            target_app=mw,
        )
        assert st == 200 and body == b"ok" and consumed == 2
        assert captured_messages[0]["type"] == "http.request"
        assert captured_messages[1]["type"] == "http.disconnect"

        # 8. Cancellation propagates cleanly without being masked as 413
        async def cancelling_app(scope, receive, send):
            raise asyncio.CancelledError()

        mw_cancel = RequestBodySizeLimitMiddleware(cancelling_app, max_body_bytes=128)
        with pytest.raises(asyncio.CancelledError):
            await raw_asgi_call([(b"content-length", b"0")], [], target_app=mw_cancel)

        # 9. Post-response-start overflow (P4-04): handler sends 200 start first, then consumes >limit ->
        #    halts read via _PayloadTooLargeError and NEVER sends illegal duplicate http.response.start
        from app.main import _PayloadTooLargeError
        post_start_events = []

        async def streaming_post_start_app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            while True:
                msg = await receive()
                if msg.get("type") == "http.request" and not msg.get("more_body", False):
                    break

        mw_post = RequestBodySizeLimitMiddleware(streaming_post_start_app, max_body_bytes=64)
        frames = [
            {"type": "http.request", "body": b"a" * 32, "more_body": True},
            {"type": "http.request", "body": b"b" * 33, "more_body": True},  # hits 65 > 64 -> aborts here!
            {"type": "http.request", "body": b"c" * 100, "more_body": False},
        ]
        f_idx = 0

        async def post_recv():
            nonlocal f_idx
            fr = frames[f_idx]
            f_idx += 1
            return fr

        async def post_send(m):
            post_start_events.append(m)

        with pytest.raises(_PayloadTooLargeError):
            await mw_post(
                {"type": "http", "method": "POST", "path": "/stream", "query_string": b"", "headers": []},
                post_recv,
                post_send,
            )
        assert f_idx == 2, "Third oversized frame must NOT be consumed after limit reached"
        assert sum(1 for e in post_start_events if e["type"] == "http.response.start") == 1
    finally:
        reset_global_rate_limiter()
        async with async_session_factory() as db:
            async with db.begin():
                await db.execute(text("DELETE FROM candidate_sessions WHERE candidate_id = :cid"), {"cid": cand_id})
                await db.execute(text("DELETE FROM candidates WHERE id = :cid"), {"cid": cand_id})


@pytest.mark.asyncio
async def test_package_4_sliding_window_rate_limiting_proxy_and_failure():
    """
    Verifies Stage 3.2-B.4.20 Package 4 Section C:
    - Enforces 60 requests / 60s window -> 61st returns HTTP 429 with Retry-After & X-RateLimit headers.
    - Resets cleanly after window expiration using injectable monotonic clock.
    - Untrusted X-Forwarded-For spoofing is IGNORED; trusted proxy resolves client IP accurately.
    - Concurrent burst safety (threading.Lock guarantees exact threshold under asyncio.gather).
    - Limiter backend failure strictly fails CLOSED (HTTP 503).
    """
    import httpx
    from fastapi import FastAPI
    from app.main import (
        SlidingWindowRateLimiter,
        SlidingWindowRateLimitMiddleware,
        global_rate_limiter,
        reset_global_rate_limiter,
    )

    fake_now = 1000.0
    limiter = SlidingWindowRateLimiter(
        window_seconds=60.0,
        max_keys=100,
        clock_fn=lambda: fake_now,
        trusted_proxies=frozenset({"10.0.0.1"}),
    )

    test_app = FastAPI()

    @test_app.get("/api/v1/corpus")
    async def stub_corpus():
        return {"ok": True}

    test_app.add_middleware(SlidingWindowRateLimitMiddleware, limiter=limiter, public_max_requests=60)
    transport = httpx.ASGITransport(app=test_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Exact 60 allowed, 61st blocked with HTTP 429 + Retry-After, even with spoofed X-Forwarded-For (peer 127.0.0.1 untrusted)
        for i in range(60):
            r = await client.get("/api/v1/corpus", headers={"X-Forwarded-For": f"198.51.100.{i % 200 + 1}"})
            assert r.status_code == 200
            assert r.headers["X-RateLimit-Limit"] == "60"
            assert r.headers["X-RateLimit-Scope"] == "process-local"

        r61 = await client.get("/api/v1/corpus", headers={"X-Forwarded-For": "203.0.113.99"})
        assert r61.status_code == 429
        assert int(r61.headers["Retry-After"]) == 60
        assert r61.headers["X-RateLimit-Remaining"] == "0"

        # 2. Sliding window expiration advances cleanly at +60.01s
        fake_now += 60.01
        r_after = await client.get("/api/v1/corpus")
        assert r_after.status_code == 200
        assert r_after.headers["X-RateLimit-Remaining"] == "59"

    # 3. Trusted proxy X-Forwarded-For isolation & concurrent burst enforcement
    async def call_from_ip(peer_ip: str, xff: str | None = None):
        hdrs = [(b"x-forwarded-for", xff.encode("ascii"))] if xff else []
        evs = []

        async def _recv():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(m):
            evs.append(m)

        await test_app(
            {"type": "http", "method": "GET", "path": "/api/v1/corpus", "query_string": b"", "headers": hdrs, "client": (peer_ip, 1234)},
            _recv,
            _send,
        )
        return evs[0]["status"]

    limiter.reset()
    # Two distinct clients behind trusted proxy 10.0.0.1 should get independent 60-request quotas under concurrency
    burst_a = await asyncio.gather(*[call_from_ip("10.0.0.1", "198.51.100.10") for _ in range(65)])
    burst_b = await asyncio.gather(*[call_from_ip("10.0.0.1", "198.51.100.20") for _ in range(65)])
    assert burst_a.count(200) == 60 and burst_a.count(429) == 5
    assert burst_b.count(200) == 60 and burst_b.count(429) == 5

    # 3b. Bounded LRU eviction caps memory at max_keys (100) under IP cycling attack
    for idx in range(150):
        allowed, _, _ = limiter.check_and_record(("public", f"192.0.2.{idx}"), 60)
        assert allowed is True
    assert len(limiter._buckets) == 100

    # 3c. Invalid/forged rotating Bearer tokens cannot bypass /api/v1/sessions rate limiting
    from fastapi import Depends
    from app.core.auth import create_candidate_token
    session_stub_app = FastAPI()

    @session_stub_app.post("/api/v1/sessions")
    async def stub_session():
        return {"ok": True}

    s_limiter = SlidingWindowRateLimiter(window_seconds=60.0, clock_fn=lambda: fake_now)
    session_stub_app.add_middleware(
        SlidingWindowRateLimitMiddleware,
        limiter=s_limiter,
        session_max_requests=60,
        ip_aggregate_max_requests=300,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=session_stub_app), base_url="http://test") as client:
        for idx in range(60):
            r = await client.post("/api/v1/sessions", headers={"Authorization": f"Bearer forged.token.{idx}"})
            assert r.status_code == 200
        r_block = await client.post("/api/v1/sessions", headers={"Authorization": "Bearer forged.token.61"})
        assert r_block.status_code == 429

        # Distinct valid candidates share IP safely, each bounded by 60/min independently
        tok1 = create_candidate_token(str(uuid.uuid4()))
        tok2 = create_candidate_token(str(uuid.uuid4()))
        for _ in range(60):
            assert (await client.post("/api/v1/sessions", headers={"Authorization": f"Bearer {tok1}"})).status_code == 200
        assert (await client.post("/api/v1/sessions", headers={"Authorization": f"Bearer {tok1}"})).status_code == 429
        assert (await client.post("/api/v1/sessions", headers={"Authorization": f"Bearer {tok2}"})).status_code == 200

    # 4. Constructor parameter validation & IP canonicalization hardening
    from app.main import _resolve_client_identity_ip
    for bad_w in [0, -1.0, float("nan"), True]:
        with pytest.raises(ValueError):
            SlidingWindowRateLimiter(window_seconds=bad_w)
    for bad_k in [0, -5, True]:
        with pytest.raises(ValueError):
            SlidingWindowRateLimiter(max_keys=bad_k)
    with pytest.raises(ValueError):
        SlidingWindowRateLimiter(trusted_proxies=frozenset({"not-an-ip"}))
    with pytest.raises(ValueError):
        SlidingWindowRateLimitMiddleware(test_app, public_max_requests=0)

    canon_limiter = SlidingWindowRateLimiter(trusted_proxies=frozenset({"2001:0db8:0000:0000:0000:0000:0000:0001"}))
    assert "2001:db8::1" in canon_limiter.trusted_proxies
    assert _resolve_client_identity_ip(
        {"client": ("2001:0db8::1", 80), "headers": [(b"x-forwarded-for", b"::ffff:198.51.100.7")]},
        canon_limiter.trusted_proxies,
    ) == "198.51.100.7"
    assert _resolve_client_identity_ip(
        {"client": ("2001:0db8::1", 80), "headers": [(b"x-forwarded-for", b"2001:0db8:0:0::42")]},
        canon_limiter.trusted_proxies,
    ) == "2001:db8::42"

    # 5. Genuine OS multi-threaded concurrency & lock-synchronized monotonic timestamp ordering (P4-02)
    from concurrent.futures import ThreadPoolExecutor
    import threading

    thread_clock = 5000.0
    clock_tick_lock = threading.Lock()

    def thread_safe_monotonic() -> float:
        nonlocal thread_clock
        with clock_tick_lock:
            thread_clock += 0.001
            return thread_clock

    mt_limiter = SlidingWindowRateLimiter(window_seconds=60.0, max_keys=100, clock_fn=thread_safe_monotonic)
    barrier = threading.Barrier(16)

    def worker_hit(idx: int) -> list[bool]:
        barrier.wait(timeout=5.0)
        return [mt_limiter.check_and_record(("public", "203.0.113.55"), 60)[0] for _ in range(6)]

    with ThreadPoolExecutor(max_workers=16) as pool:
        mt_outcomes = [ok for batch in pool.map(worker_hit, range(16)) for ok in batch]
    assert len(mt_outcomes) == 96
    assert mt_outcomes.count(True) == 60 and mt_outcomes.count(False) == 36
    stored_ts = list(mt_limiter._buckets[("public", "203.0.113.55")])
    assert stored_ts == sorted(stored_ts) and len(stored_ts) == 60

    # Advance clock past 60s window and verify concurrent thread expiry & refill
    with clock_tick_lock:
        thread_clock += 61.0
    barrier_expire = threading.Barrier(16)

    def worker_hit_after_expiry(idx: int) -> list[bool]:
        barrier_expire.wait(timeout=5.0)
        return [mt_limiter.check_and_record(("public", "203.0.113.55"), 60)[0] for _ in range(6)]

    with ThreadPoolExecutor(max_workers=16) as pool:
        mt_outcomes_2 = [ok for batch in pool.map(worker_hit_after_expiry, range(16)) for ok in batch]
    assert len(mt_outcomes_2) == 96
    assert mt_outcomes_2.count(True) == 60 and mt_outcomes_2.count(False) == 36
    stored_ts_2 = list(mt_limiter._buckets[("public", "203.0.113.55")])
    assert stored_ts_2 == sorted(stored_ts_2) and len(stored_ts_2) == 60

    # 6. Limiter failure mode strictly fails CLOSED -> HTTP 503
    def broken_clock():
        raise RuntimeError("monotonic_clock_fault")

    broken_limiter = SlidingWindowRateLimiter(clock_fn=broken_clock)
    broken_app = FastAPI()

    @broken_app.get("/api/v1/corpus")
    async def stub_corpus2():
        return {"ok": True}

    broken_app.add_middleware(SlidingWindowRateLimitMiddleware, limiter=broken_limiter)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=broken_app), base_url="http://test") as client:
        r_fail = await client.get("/api/v1/corpus")
        assert r_fail.status_code == 503
        assert "RATE_LIMITER_UNAVAILABLE" in r_fail.json()["detail"]

    reset_global_rate_limiter()
    assert len(global_rate_limiter._buckets) == 0


# ==============================================================================
# SCENARIO 31: PACKAGE 5 — SESSION LIFECYCLE, TRANSACTION BOUNDARIES, OWNERSHIP, NONCES & FENCED LEASES
# ==============================================================================
@pytest.mark.asyncio
async def test_package_5_transaction_boundaries_and_ownership_enforcement(retrieval_executor_scope):
    """
    Verifies Stage 3.2-B.4.20 Package 5 Pillars 1, 2 & 6:
    - Service-layer in-transaction candidate_id ownership checks across all session/turn mutations.
    - Ambiguous & personal pre-turn interception rejects stale version, PAUSED/TERMINATED state, and expired sessions.
    - Resume endpoint enforces timeout (410 TERMINATED_TIMEOUT persistence) and 404 on unknown session.
    - CancelledError (BaseException) mid-turn rolls back session, turn, nonce, and idempotency atomically.
    - HTTP header token & TTL bounds reject malformed/oversized headers (400) and invalid TTLs (422).
    """
    import asyncio
    import httpx
    from sqlalchemy import func
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.main import app, reset_global_rate_limiter
    from app.api.endpoints import get_viva_generation_service
    from app.services.session_service import (
        UnauthorizedSessionError,
        InvalidStateTransitionError,
        OptimisticLockError,
        intercept_personal_request_pre_turn,
        advance_turn_atomic,
        pause_safety_hold_atomic,
        finalize_turn_atomic,
        resume_session_atomic,
        delete_session_atomic,
    )

    reset_global_rate_limiter()
    await init_db()

    cand_a = str(uuid.uuid4())
    cand_b = str(uuid.uuid4())
    async with async_session_factory() as db:
        db.add(Candidate(id=cand_a, external_id=f"ext-p5a-{cand_a[:6]}", status="ACTIVE"))
        db.add(Candidate(id=cand_b, external_id=f"ext-p5b-{cand_b[:6]}", status="ACTIVE"))
        await db.commit()

    tok_a = create_candidate_token(cand_a, exp_sec=3600)
    tok_b = create_candidate_token(cand_b, exp_sec=3600)
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    # 1. Service-layer in-transaction ownership checks across all mutations
    async with async_session_factory() as db:
        s_own = await create_session(db, cand_a, "gen-p5-own")
        with pytest.raises(UnauthorizedSessionError):
            await activate_session(db, s_own.id, expected_version=1, candidate_id=cand_b)
        v_act = await activate_session(db, s_own.id, expected_version=1, candidate_id=cand_a)

        with pytest.raises(UnauthorizedSessionError):
            await intercept_personal_request_pre_turn(
                db, s_own.id, expected_version=v_act, user_input="Describe inguinal anatomy", candidate_id=cand_b
            )
        # Ambiguous input on ACTIVE session must still reject stale expected_version
        with pytest.raises(OptimisticLockError):
            await intercept_personal_request_pre_turn(
                db, s_own.id, expected_version=999, user_input="hi", candidate_id=cand_a
            )
        with pytest.raises(UnauthorizedSessionError):
            await advance_turn_atomic(
                db, s_own.id, expected_version=v_act, user_input="Describe inguinal anatomy", candidate_id=cand_b
            )

        turn_own, v_eval = await advance_turn_atomic(
            db, s_own.id, expected_version=v_act, user_input="Describe inguinal anatomy", candidate_id=cand_a
        )
        # Ambiguous input on non-ACTIVE (EVALUATING) session must fail closed
        with pytest.raises(InvalidStateTransitionError):
            await intercept_personal_request_pre_turn(
                db, s_own.id, expected_version=v_eval, user_input="hi", candidate_id=cand_a
            )
        with pytest.raises(UnauthorizedSessionError):
            await finalize_turn_atomic(
                db, s_own.id, expected_version=v_eval, turn_id=turn_own.id,
                safe_response="ok", score=1.0, rubric_scores={}, candidate_id=cand_b,
            )
        with pytest.raises(UnauthorizedSessionError):
            await pause_safety_hold_atomic(
                db, s_own.id, expected_version=v_eval, turn_id=turn_own.id,
                intent_category="PERSONAL_CLINICAL_REQUEST", input_chars=10, reason_code="TEST",
                candidate_id=cand_b,
            )
        with pytest.raises(UnauthorizedSessionError):
            await delete_session_atomic(db, s_own.id, candidate_id=cand_b)
        await db.rollback()

    # 2. HTTP boundary checks, stale personal-symptom conflict (409), CancelledError rollback, and /resume timeout (410)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Invalid TTL bounds -> 422
        r_bad_ttl = await client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-bad-ttl", "idle_ttl_sec": 7200, "absolute_ttl_sec": 600},
            headers=hdr_a,
        )
        assert r_bad_ttl.status_code == 422

        # Empty/oversized X-Nonce and X-Idempotency-Key -> deterministic HTTP 400
        r_empty_nonce = await client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-hdr-check"},
            headers={**hdr_a, "X-Nonce": "   "},
        )
        assert r_empty_nonce.status_code == 400
        assert r_empty_nonce.json()["detail"]["error"] == "INVALID_NONCE"

        r_long_idem = await client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-hdr-check"},
            headers={**hdr_a, "X-Idempotency-Key": "k" * 129, "X-Nonce": hashlib.sha256(b"p5-hdr-1").hexdigest()},
        )
        assert r_long_idem.status_code == 400
        assert r_long_idem.json()["detail"]["error"] == "INVALID_IDEMPOTENCY_KEY"

        # Create clean session for candidate A
        r_sess = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-p5-http"}, headers=hdr_a)
        assert r_sess.status_code == 201
        sid = r_sess.json()["session_id"]

        # Stale expected_version with personal symptom -> clean HTTP 409 (not 500) + zero audit/nonce/lease leak
        nonce_stale = hashlib.sha256(b"p5-stale-sym").hexdigest()
        idem_stale = f"idem-p5-stale-{uuid.uuid4()}"
        r_stale_sym = await client.post(
            f"/api/v1/sessions/{sid}/turns",
            json={"user_input": "I have severe chest pain right now", "expected_version": 999},
            headers={**hdr_a, "X-Nonce": nonce_stale, "X-Idempotency-Key": idem_stale},
        )
        assert r_stale_sym.status_code == 409

        # CancelledError during generation rolls back session, turn, nonce, and idempotency atomically
        class CancellingGenService:
            def is_generation_enabled(self) -> bool:
                return True
            def generate_answer(self, query: str, evidence: list):
                raise asyncio.CancelledError("simulated client disconnect")

        nonce_cancel = hashlib.sha256(b"p5-cancel").hexdigest()
        idem_cancel = f"idem-p5-cancel-{uuid.uuid4()}"
        app.dependency_overrides[get_viva_generation_service] = lambda: CancellingGenService()
        try:
            with pytest.raises(asyncio.CancelledError):
                await client.post(
                    f"/api/v1/sessions/{sid}/turns",
                    json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
                    headers={**hdr_a, "X-Nonce": nonce_cancel, "X-Idempotency-Key": idem_cancel},
                )
        finally:
            app.dependency_overrides.pop(get_viva_generation_service, None)

        async with async_session_factory() as db:
            sess_row = (await db.execute(select(CandidateSession).where(CandidateSession.id == sid))).scalar_one()
            assert sess_row.session_state == "ACTIVE"
            assert sess_row.version == 2
            assert sess_row.turn_counter == 0
            turn_cnt = (await db.execute(select(func.count()).select_from(CandidateTurn).where(CandidateTurn.session_id == sid))).scalar_one()
            assert turn_cnt == 0
            assert (await db.execute(select(NonceLedger).where(NonceLedger.nonce_hex.in_([nonce_stale, nonce_cancel])))).scalars().all() == []
            assert (await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key.in_([idem_stale, idem_cancel])))).scalars().all() == []

        # Missing session on /resume -> 404
        r_miss_res = await client.post(
            f"/api/v1/sessions/{uuid.uuid4()}/resume",
            json={"expected_version": 1},
            headers=hdr_a,
        )
        assert r_miss_res.status_code == 404

        # Trigger safety hold, then backdate expiry -> /resume MUST return 410 and persist TERMINATED_TIMEOUT
        r_hold = await client.post(
            f"/api/v1/sessions/{sid}/turns",
            json={"user_input": "I have severe chest pain and shortness of breath", "expected_version": 2},
            headers={**hdr_a, "X-Nonce": hashlib.sha256(b"p5-hold-1").hexdigest(), "X-Idempotency-Key": f"idem-p5-hold-{uuid.uuid4()}"},
        )
        assert r_hold.status_code == 200
        hold_ver = r_hold.json()["version"]

        # Candidate B cannot resume Candidate A's session even if paused
        r_unauth_res = await client.post(f"/api/v1/sessions/{sid}/resume", json={"expected_version": hold_ver}, headers=hdr_b)
        assert r_unauth_res.status_code == 403

        past = datetime.now(timezone.utc) - timedelta(hours=1)
        async with async_session_factory() as db:
            await db.execute(
                text("UPDATE candidate_sessions SET expires_at = :t WHERE id = :sid"),
                {"t": past, "sid": sid},
            )
            await db.commit()

        r_exp_res = await client.post(f"/api/v1/sessions/{sid}/resume", json={"expected_version": hold_ver}, headers=hdr_a)
        assert r_exp_res.status_code == 410
        async with async_session_factory() as db:
            s_after = (await db.execute(select(CandidateSession).where(CandidateSession.id == sid))).scalar_one()
            assert s_after.session_state == "TERMINATED_TIMEOUT"
            assert s_after.version == hold_ver + 1

        # Ambiguous input on terminated session fails closed (409)
        r_term_amb = await client.post(
            f"/api/v1/sessions/{sid}/turns",
            json={"user_input": "hello", "expected_version": s_after.version},
            headers={**hdr_a, "X-Nonce": hashlib.sha256(b"p5-term-amb").hexdigest(), "X-Idempotency-Key": f"idem-p5-amb-{uuid.uuid4()}"},
        )
        assert r_term_amb.status_code == 409


@pytest.mark.asyncio
async def test_package_5_nonce_lifecycle_replay_prevention_and_cleanup(tmp_path, retrieval_executor_scope):
    """
    Verifies Stage 3.2-B.4.20 Package 5 Pillar 3:
    - Unpurged expired nonces STILL trigger NONCE_REPLAY_ATTACK (fail closed).
    - cleanup_expired_nonces() and purge_expired_sessions_atomic() delete only expired nonces/sessions
      and preserve active nonces/sessions; session deletion commits in bounded batches.
    - Completed replays on both /sessions and /turns consume their fresh X-Nonce so replay headers
      cannot be reused across requests.
    - Concurrent check_and_register_nonce() races map cleanly to NONCE_REPLAY_ATTACK (zero 500s).
    """
    import asyncio
    import httpx
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.main import app, reset_global_rate_limiter
    from app.services.idempotency_service import (
        check_and_register_nonce,
        check_and_register_nonce_in_tx,
        cleanup_expired_nonces,
        IdempotencyConflictError,
    )

    reset_global_rate_limiter()
    await init_db()

    cand_id = str(uuid.uuid4())
    async with async_session_factory() as db:
        db.add(Candidate(id=cand_id, external_id=f"ext-p5n-{cand_id[:6]}", status="ACTIVE"))
        n_exp = hashlib.sha256(b"p5-expired-nonce").hexdigest()
        n_act = hashlib.sha256(b"p5-active-nonce").hexdigest()
        now = datetime.now(timezone.utc)
        db.add(NonceLedger(id=str(uuid.uuid4()), candidate_id=cand_id, nonce_hex=n_exp, expires_at=now - timedelta(minutes=5), created_at=now - timedelta(minutes=20)))
        db.add(NonceLedger(id=str(uuid.uuid4()), candidate_id=cand_id, nonce_hex=n_act, expires_at=now + timedelta(minutes=15), created_at=now))
        await db.commit()

        # Unpurged expired nonce MUST still be rejected as replay
        with pytest.raises(IdempotencyConflictError) as exc_exp:
            await check_and_register_nonce_in_tx(db, cand_id, n_exp)
        assert exc_exp.value.code == "NONCE_REPLAY_ATTACK"
        await db.rollback()

        # Expired session + active session alongside expired/active nonces
        s_old = await create_session(db, cand_id, "gen-p5-old", commit=False)
        s_new = await create_session(db, cand_id, "gen-p5-new", commit=False)
        await db.flush()
        await db.execute(text("UPDATE candidate_sessions SET expires_at = :t WHERE id = :sid"), {"t": now - timedelta(minutes=1), "sid": s_old.id})
        await db.commit()

        purged_sessions = await purge_expired_sessions_atomic(db)
        assert purged_sessions >= 1
        assert (await db.execute(select(NonceLedger).where(NonceLedger.candidate_id == cand_id, NonceLedger.nonce_hex == n_exp))).scalar_one_or_none() is None
        assert (await db.execute(select(NonceLedger).where(NonceLedger.candidate_id == cand_id, NonceLedger.nonce_hex == n_act))).scalar_one_or_none() is not None
        assert (await db.execute(select(CandidateSession).where(CandidateSession.id == s_new.id))).scalar_one_or_none() is not None

        # Standalone cleanup_expired_nonces preserves active nonces and removes newly expired ones
        await db.execute(text("UPDATE nonce_ledger SET expires_at = :t WHERE candidate_id = :cid"), {"t": now - timedelta(seconds=1), "cid": cand_id})
        await db.commit()
        cleaned = await cleanup_expired_nonces(db, now=now)
        assert cleaned >= 1

    # Completed replay fresh-nonce consumption on /sessions & /turns
    tok = create_candidate_token(cand_id, exp_sec=3600)
    hdr = {"Authorization": f"Bearer {tok}"}
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        idem_sess = f"idem-p5-sess-{uuid.uuid4()}"
        ns_1 = hashlib.sha256(b"p5-sess-n1").hexdigest()
        ns_2 = hashlib.sha256(b"p5-sess-n2").hexdigest()
        r1 = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-p5-replay"}, headers={**hdr, "X-Idempotency-Key": idem_sess, "X-Nonce": ns_1})
        assert r1.status_code == 201
        r2 = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-p5-replay"}, headers={**hdr, "X-Idempotency-Key": idem_sess, "X-Nonce": ns_2})
        assert r2.status_code == 201
        assert r2.headers.get("x-cache-replay") == "true"
        assert r2.json()["session_id"] == r1.json()["session_id"]
        # Reusing replay's nonce ns_2 MUST now be rejected as NONCE_REPLAY_ATTACK
        r3 = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-p5-replay"}, headers={**hdr, "X-Idempotency-Key": idem_sess, "X-Nonce": ns_2})
        assert r3.status_code == 409
        assert r3.json()["detail"]["error"] == "NONCE_REPLAY_ATTACK"

        sid = r1.json()["session_id"]
        idem_turn = f"idem-p5-turn-{uuid.uuid4()}"
        nt_1 = hashlib.sha256(b"p5-turn-n1").hexdigest()
        nt_2 = hashlib.sha256(b"p5-turn-n2").hexdigest()
        rt1 = await client.post(
            f"/api/v1/sessions/{sid}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
            headers={**hdr, "X-Idempotency-Key": idem_turn, "X-Nonce": nt_1},
        )
        assert rt1.status_code == 200
        rt2 = await client.post(
            f"/api/v1/sessions/{sid}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
            headers={**hdr, "X-Idempotency-Key": idem_turn, "X-Nonce": nt_2},
        )
        assert rt2.status_code == 200 and rt2.headers.get("x-cache-replay") == "true"
        rt3 = await client.post(
            f"/api/v1/sessions/{sid}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
            headers={**hdr, "X-Idempotency-Key": idem_turn, "X-Nonce": nt_2},
        )
        assert rt3.status_code == 409 and rt3.json()["detail"]["error"] == "NONCE_REPLAY_ATTACK"

    # Concurrent nonce race across 2 independent sessions on a shared SQLite DB
    db_file = tmp_path / "p5_nonce_race.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_file}", echo=False)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    fac = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    race_nonce = hashlib.sha256(b"p5-concurrent-nonce").hexdigest()

    async def try_nonce():
        async with fac() as s:
            try:
                await check_and_register_nonce(s, cand_id, race_nonce)
                return "OK"
            except IdempotencyConflictError as e:
                return e.code

    outcomes = await asyncio.gather(try_nonce(), try_nonce())
    assert sorted(outcomes) == ["NONCE_REPLAY_ATTACK", "OK"]
    await eng.dispose()


@pytest.mark.asyncio
async def test_package_5_atomic_leases_abandoned_recovery_and_fencing(tmp_path, retrieval_executor_scope):
    """
    Verifies Stage 3.2-B.4.20 Package 5 Pillars 4, 5 & 6:
    - Expired lease cannot be finalized even if no new worker has reclaimed it yet (strict expiry fence).
    - Abandoned committed CLAIMED lease is safely reclaimed via endpoint retry with incremented epoch.
    - Zombie worker holding superseded token/epoch fails closed and rolls back without corrupting turn state.
    - Wrong candidate_id fails finalize_idempotency_in_tx even with valid token/epoch.
    - Concurrent in-tx lease acquisition collision recovers cleanly across independent sessions.
    """
    import asyncio
    import httpx
    from sqlalchemy import func
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.main import app, reset_global_rate_limiter
    from app.services.idempotency_service import (
        acquire_or_query_lease,
        acquire_or_query_lease_in_tx,
        finalize_idempotency_in_tx,
        IdempotencyConflictError,
    )

    reset_global_rate_limiter()
    await init_db()

    cand_id = str(uuid.uuid4())
    other_cand_id = str(uuid.uuid4())
    async with async_session_factory() as db:
        db.add(Candidate(id=cand_id, external_id=f"ext-p5l-{cand_id[:6]}", status="ACTIVE"))
        db.add(Candidate(id=other_cand_id, external_id=f"ext-p5o-{other_cand_id[:6]}", status="ACTIVE"))
        await db.commit()

    # 1. Expired unreclaimed lease MUST fail finalize_idempotency_in_tx (strict expiry guard)
    async with async_session_factory() as db:
        k_unreclaimed = f"idem-unreclaimed-{uuid.uuid4()}"
        st, _, ep1, tok1, rid1 = await acquire_or_query_lease(
            db, cand_id, "/api/v1/sessions/s1/turns", "POST", k_unreclaimed, {"x": 1}, lease_duration_sec=5
        )
        assert st == "CLAIMED" and ep1 == 1
        # Wrong candidate_id rejected even while lease is active
        with pytest.raises(IdempotencyConflictError) as exc_cid:
            await finalize_idempotency_in_tx(db, rid1, tok1, ep1, {"ok": True}, candidate_id=other_cand_id)
        assert exc_cid.value.code == "IDEMPOTENCY_LEASE_LOST"
        await db.rollback()

        # Expire lease without any reclaiming worker -> still rejected
        await db.execute(
            text("UPDATE idempotency_records SET lease_expires_at = :t WHERE id = :rid"),
            {"t": datetime.now(timezone.utc) - timedelta(seconds=2), "rid": rid1},
        )
        await db.commit()
        with pytest.raises(IdempotencyConflictError) as exc_exp_fin:
            await finalize_idempotency_in_tx(db, rid1, tok1, ep1, {"ok": True}, candidate_id=cand_id)
        assert exc_exp_fin.value.code == "IDEMPOTENCY_LEASE_LOST"
        await db.rollback()
        row_chk = (await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == rid1))).scalar_one()
        assert row_chk.status == "CLAIMED" and row_chk.response_payload is None

    # 2. Endpoint recovery of abandoned expired CLAIMED lease + zombie worker fencing
    tok = create_candidate_token(cand_id, exp_sec=3600)
    hdr = {"Authorization": f"Bearer {tok}"}
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_s = await client.post("/api/v1/sessions", json={"process_generation_id": "gen-p5-lease"}, headers=hdr)
        assert r_s.status_code == 201
        sid = r_s.json()["session_id"]

        abandoned_key = f"idem-abandoned-{uuid.uuid4()}"
        turn_body = {
            "user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.",
            "expected_version": 2,
            "candidate_answer": None,
            "input_type": "question",
        }
        # Seed committed abandoned Worker 1 CLAIMED lease (expired)
        async with async_session_factory() as db:
            st_w1, _, ep_w1, tok_w1, rid_w1 = await acquire_or_query_lease(
                db, cand_id, f"/api/v1/sessions/{sid}/turns", "POST", abandoned_key,
                {"session_id": sid, **turn_body}, lease_duration_sec=10,
            )
            assert st_w1 == "CLAIMED" and ep_w1 == 1
            await db.execute(
                text("UPDATE idempotency_records SET lease_expires_at = :t WHERE id = :rid"),
                {"t": datetime.now(timezone.utc) - timedelta(seconds=5), "rid": rid_w1},
            )
            await db.commit()

        # Worker 2 retries over HTTP -> reclaims epoch=2 and completes turn atomically
        r_recover = await client.post(
            f"/api/v1/sessions/{sid}/turns",
            json={"user_input": turn_body["user_input"], "expected_version": 2},
            headers={**hdr, "X-Idempotency-Key": abandoned_key, "X-Nonce": hashlib.sha256(b"p5-recover-n1").hexdigest()},
        )
        assert r_recover.status_code == 200
        assert r_recover.json()["turn_counter"] == 1
        assert "X-Cache-Replay" not in r_recover.headers

        async with async_session_factory() as db:
            rec = (await db.execute(select(IdempotencyRecord).where(IdempotencyRecord.id == rid_w1))).scalar_one()
            assert rec.status == "COMPLETED"
            assert rec.epoch == 2
            assert rec.owner_lease_token != tok_w1

            # Zombie Worker 1 attempts late finalization with stale tok_w1 / ep_w1=1 -> rejected cleanly
            with pytest.raises(IdempotencyConflictError) as exc_zombie:
                await finalize_idempotency_in_tx(
                    db, rid_w1, tok_w1, ep_w1, {"stale": True}, candidate_id=cand_id
                )
            assert exc_zombie.value.code == "IDEMPOTENCY_LEASE_LOST"
            await db.rollback()

            turn_total = (await db.execute(select(func.count()).select_from(CandidateTurn).where(CandidateTurn.session_id == sid))).scalar_one()
            assert turn_total == 1

    # 3. Concurrent in-tx lease collision recovery across independent shared-DB sessions
    db_file = tmp_path / "p5_lease_race.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_file}", echo=False)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    fac = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    race_key = f"idem-race-{uuid.uuid4()}"

    async def race_claim():
        async with fac() as s:
            try:
                res = await acquire_or_query_lease_in_tx(
                    s, cand_id, "/api/v1/sessions", "POST", race_key, {"candidate_id": cand_id}
                )
                await s.commit()
                return res[0]
            except IdempotencyConflictError as e:
                await s.rollback()
                return e.code

    r_lease = await asyncio.gather(race_claim(), race_claim())
    assert r_lease.count("CLAIMED") == 1
    assert any(x in r_lease for x in ("CONCURRENT_REQUEST_IN_PROGRESS", "COMPLETED"))
    await eng.dispose()


@pytest.mark.asyncio
async def test_package_5_r1_blockers_and_reconciliations(monkeypatch, retrieval_executor_scope):
    """
    Verifies Stage 3.2-B.4.20 Package 5-R1 remediation findings P5-BLOCKER-01..04 and P5-R1..R6:
    - P5-BLOCKER-01 / P5-R6: Configured short (10s) and long (3600s) idle_ttl_sec persisted & enforced at exact boundary.
    - P5-BLOCKER-02 / P5-R2: SQLite nonce & lease collision preserves unrelated caller pending writes in same tx.
    - P5-BLOCKER-03: SQL-level candidate-scoped conditional delete_session_atomic & no-match inspection.
    - P5-BLOCKER-04: Timeout 410 response version matches actual persisted DB version even when request version is stale.
    - P5-R1: COMPLETED + response_payload=None rejected by schema CHECK, finalizer guard, and endpoint fail-closed path.
    - P5-R3: purge_expired_sessions_atomic commits bounded batches independently, so a CancelledError during final nonce cleanup rolls back only that final transaction.
    """
    import asyncio
    import httpx
    from sqlalchemy.exc import IntegrityError
    from app.core.auth import create_candidate_token
    from app.core.database import async_session_factory, init_db
    from app.main import app, reset_global_rate_limiter
    import app.services.idempotency_service as idem_svc
    import app.services.session_service as sess_svc
    from app.services.idempotency_service import (
        acquire_or_query_lease,
        acquire_or_query_lease_in_tx,
        check_and_register_nonce,
        check_and_register_nonce_in_tx,
        finalize_idempotency_in_tx,
        IdempotencyConflictError,
    )
    from app.services.session_service import (
        UnauthorizedSessionError,
        delete_session_atomic,
        purge_expired_sessions_atomic,
    )

    reset_global_rate_limiter()
    await init_db()

    cand_id = str(uuid.uuid4())
    other_cand_id = str(uuid.uuid4())
    async with async_session_factory() as db:
        db.add(Candidate(id=cand_id, external_id=f"ext-p5r1-a-{cand_id[:6]}", status="ACTIVE"))
        db.add(Candidate(id=other_cand_id, external_id=f"ext-p5r1-b-{other_cand_id[:6]}", status="ACTIVE"))
        await db.commit()

    tok = create_candidate_token(cand_id, exp_sec=3600)
    hdr = {"Authorization": f"Bearer {tok}"}
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. P5-BLOCKER-01 / P5-R6: Short configured idle_ttl_sec=10 (active before deadline, expires at exact boundary)
        r_short = await client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-short-idle", "idle_ttl_sec": 10, "absolute_ttl_sec": 7200},
            headers=hdr,
        )
        assert r_short.status_code == 201
        sid_short = r_short.json()["session_id"]

        async with async_session_factory() as db:
            row_short = (await db.execute(select(CandidateSession).where(CandidateSession.id == sid_short))).scalar_one()
            assert row_short.idle_ttl_sec == 10
            now_fixed = datetime.now(timezone.utc)
            await db.execute(
                text("UPDATE candidate_sessions SET last_activity_at = :t, expires_at = :exp WHERE id = :sid"),
                {"t": now_fixed - timedelta(seconds=9), "exp": now_fixed + timedelta(hours=1), "sid": sid_short},
            )
            await db.commit()

        # 9s < 10s configured idle_ttl -> still ACTIVE
        r_short_ok = await client.post(
            f"/api/v1/sessions/{sid_short}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
            headers={**hdr, "X-Nonce": hashlib.sha256(b"p5r1-short-ok").hexdigest(), "X-Idempotency-Key": f"idem-short-ok-{uuid.uuid4()}"},
        )
        assert r_short_ok.status_code == 200
        v_short_next = r_short_ok.json()["version"]

        # Exact 10s boundary -> expires to 410 TERMINATED_TIMEOUT
        async with async_session_factory() as db:
            now_fixed2 = datetime.now(timezone.utc)
            await db.execute(
                text("UPDATE candidate_sessions SET last_activity_at = :t WHERE id = :sid"),
                {"t": now_fixed2 - timedelta(seconds=10), "sid": sid_short},
            )
            await db.commit()

        r_short_exp = await client.post(
            f"/api/v1/sessions/{sid_short}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": v_short_next},
            headers={**hdr, "X-Nonce": hashlib.sha256(b"p5r1-short-exp").hexdigest(), "X-Idempotency-Key": f"idem-short-exp-{uuid.uuid4()}"},
        )
        assert r_short_exp.status_code == 410
        assert r_short_exp.json()["session_state"] == "TERMINATED_TIMEOUT"

        # 2. P5-BLOCKER-01: Long configured idle_ttl_sec=3600 stays ACTIVE past 1500s (> legacy 900s), expires at 3600s
        r_long = await client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-long-idle", "idle_ttl_sec": 3600, "absolute_ttl_sec": 7200},
            headers=hdr,
        )
        assert r_long.status_code == 201
        sid_long = r_long.json()["session_id"]

        async with async_session_factory() as db:
            row_long = (await db.execute(select(CandidateSession).where(CandidateSession.id == sid_long))).scalar_one()
            assert row_long.idle_ttl_sec == 3600
            now_l = datetime.now(timezone.utc)
            await db.execute(
                text("UPDATE candidate_sessions SET last_activity_at = :t, expires_at = :exp WHERE id = :sid"),
                {"t": now_l - timedelta(seconds=1500), "exp": now_l + timedelta(hours=1), "sid": sid_long},
            )
            await db.commit()

        r_long_ok = await client.post(
            f"/api/v1/sessions/{sid_long}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
            headers={**hdr, "X-Nonce": hashlib.sha256(b"p5r1-long-ok").hexdigest(), "X-Idempotency-Key": f"idem-long-ok-{uuid.uuid4()}"},
        )
        assert r_long_ok.status_code == 200
        v_long = r_long_ok.json()["version"]

        # 3. P5-BLOCKER-04: Timeout response version matches real persisted version even when request version is stale
        # Advance sid_long again so persisted version becomes v_long + 2 (i.e. 6)
        r_long_t2 = await client.post(
            f"/api/v1/sessions/{sid_long}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": v_long},
            headers={**hdr, "X-Nonce": hashlib.sha256(b"p5r1-long-t2").hexdigest(), "X-Idempotency-Key": f"idem-long-t2-{uuid.uuid4()}"},
        )
        assert r_long_t2.status_code == 200
        persisted_before_timeout = r_long_t2.json()["version"]
        assert persisted_before_timeout == 6

        async with async_session_factory() as db:
            await db.execute(
                text("UPDATE candidate_sessions SET last_activity_at = :t WHERE id = :sid"),
                {"t": datetime.now(timezone.utc) - timedelta(seconds=3600), "sid": sid_long},
            )
            await db.commit()

        # Send STALE expected_version=2 on the expired version-6 session
        r_stale_exp = await client.post(
            f"/api/v1/sessions/{sid_long}/turns",
            json={"user_input": "In a clinical viva examination, describe how to manage thermal burns and scalds with cool running water.", "expected_version": 2},
            headers={**hdr, "X-Nonce": hashlib.sha256(b"p5r1-stale-exp").hexdigest(), "X-Idempotency-Key": f"idem-stale-exp-{uuid.uuid4()}"},
        )
        assert r_stale_exp.status_code == 410
        assert r_stale_exp.json()["version"] == persisted_before_timeout + 1
        assert r_stale_exp.json()["version"] != 3
        async with async_session_factory() as db:
            row_after_exp = (await db.execute(select(CandidateSession).where(CandidateSession.id == sid_long))).scalar_one()
            assert row_after_exp.session_state == "TERMINATED_TIMEOUT"
            assert row_after_exp.version == r_stale_exp.json()["version"]

    # 4. P5-BLOCKER-02 / P5-R2: SQLite nonce & lease collision preserves unrelated pending writes in same tx
    async with async_session_factory() as db:
        coll_nonce = hashlib.sha256(b"p5r1-colliding-nonce").hexdigest()
        await check_and_register_nonce(db, cand_id, coll_nonce)

        unrelated_a = str(uuid.uuid4())
        db.add(Candidate(id=unrelated_a, external_id=f"ext-unrel-a-{unrelated_a[:6]}", status="ACTIVE"))
        with pytest.raises(IdempotencyConflictError) as exc_nc:
            await check_and_register_nonce_in_tx(db, cand_id, coll_nonce)
        assert exc_nc.value.code == "NONCE_REPLAY_ATTACK"
        # Caller retains full control and commits its unrelated pending write
        await db.commit()

    async with async_session_factory() as db:
        assert (await db.execute(select(Candidate).where(Candidate.id == unrelated_a))).scalar_one_or_none() is not None

        # Force INSERT ON CONFLICT collision inside acquire_or_query_lease_in_tx while holding unrelated write
        coll_key = f"idem-coll-unrel-{uuid.uuid4()}"
        await acquire_or_query_lease(db, cand_id, "/api/v1/sessions", "POST", coll_key, {"k": 1})

        unrelated_b = str(uuid.uuid4())
        db.add(Candidate(id=unrelated_b, external_id=f"ext-unrel-b-{unrelated_b[:6]}", status="ACTIVE"))
        # Exercise INSERT ON CONFLICT DO NOTHING collision recovery branch directly while holding unrelated write
        unrelated_c = str(uuid.uuid4())
        db.add(Candidate(id=unrelated_c, external_id=f"ext-unrel-c-{unrelated_c[:6]}", status="ACTIVE"))
        real_exec = db.execute
        select_calls = 0

        async def first_select_misses_exec(stmt, *args, **kwargs):
            nonlocal select_calls
            if "SELECT idempotency_records" in str(stmt):
                select_calls += 1
                if select_calls == 1:
                    class _EmptyRes:
                        def scalar_one_or_none(self):
                            return None
                    return _EmptyRes()
            return await real_exec(stmt, *args, **kwargs)

        monkeypatch.setattr(db, "execute", first_select_misses_exec)
        with pytest.raises(IdempotencyConflictError) as exc_ins_coll:
            await acquire_or_query_lease_in_tx(db, cand_id, "/api/v1/sessions", "POST", coll_key, {"k": 1})
        monkeypatch.undo()
        assert select_calls >= 2 and exc_ins_coll.value.code == "CONCURRENT_REQUEST_IN_PROGRESS"
        await db.commit()

    async with async_session_factory() as db:
        assert (await db.execute(select(Candidate).where(Candidate.id == unrelated_b))).scalar_one_or_none() is not None
        assert (await db.execute(select(Candidate).where(Candidate.id == unrelated_c))).scalar_one_or_none() is not None

    # 5. P5-BLOCKER-03: SQL-level candidate-scoped conditional delete_session_atomic + no-match case
    async with async_session_factory() as db:
        s_del_a = await create_session(db, cand_id, "gen-del-a", commit=True)
        s_del_b = await create_session(db, other_cand_id, "gen-del-b", commit=True)
        v_a = await activate_session(db, s_del_a.id, expected_version=1, candidate_id=cand_id)
        turn_a, v_a2 = await sess_svc.advance_turn_atomic(db, s_del_a.id, v_a, "Describe hernia repair", candidate_id=cand_id)
        await sess_svc.finalize_turn_atomic(
            db, s_del_a.id, v_a2, turn_a.id, "Safe educational answer [1]", 0.9, {"rubric": 0.9}, candidate_id=cand_id
        )
        db.add(EmergencyAudit(id=str(uuid.uuid4()), session_id=s_del_a.id, query_intent_category="TEST", input_length_chars=10, reason_code="TEST"))
        await db.commit()

        # Non-matching session_id -> False (0 affected)
        assert await delete_session_atomic(db, str(uuid.uuid4()), candidate_id=cand_id) is False
        # Wrong candidate -> UnauthorizedSessionError, session & child turn preserved
        with pytest.raises(UnauthorizedSessionError):
            await delete_session_atomic(db, s_del_a.id, candidate_id=other_cand_id)
        assert (await db.execute(select(CandidateSession).where(CandidateSession.id == s_del_a.id))).scalar_one_or_none() is not None
        # Matching owner -> True, session/turn/eval deleted, audit anonymized, sibling candidate untouched
        assert await delete_session_atomic(db, s_del_a.id, candidate_id=cand_id) is True
        assert (await db.execute(select(CandidateSession).where(CandidateSession.id == s_del_a.id))).scalar_one_or_none() is None
        assert (await db.execute(select(CandidateTurn).where(CandidateTurn.session_id == s_del_a.id))).scalars().all() == []
        assert (await db.execute(select(CandidateSession).where(CandidateSession.id == s_del_b.id))).scalar_one_or_none() is not None

    # 6. P5-R1: COMPLETED + response_payload=None rejected by finalizer, service, and HTTP routes (no fallthrough)
    async with async_session_factory() as db:
        _, _, ep_bad, tok_bad, rid_bad = await acquire_or_query_lease(
            db, cand_id, "/api/v1/sessions", "POST", f"idem-p5r1-{uuid.uuid4()}", {"p": 1}
        )
        with pytest.raises(ValueError, match="response_payload cannot be None"):
            await finalize_idempotency_in_tx(db, rid_bad, tok_bad, ep_bad, None, candidate_id=cand_id)  # type: ignore[arg-type]
        await db.rollback()

    from app.services.idempotency_service import compute_canonical_request_hash
    corrupt_key = f"idem-corrupt-{uuid.uuid4()}"
    corrupt_req = {
        "candidate_id": cand_id,
        "process_generation_id": "gen-corrupt-noop",
        "idle_ttl_sec": 900,
        "absolute_ttl_sec": 7200,
    }
    async with async_session_factory() as db:
        db.add(IdempotencyRecord(
            id=str(uuid.uuid4()),
            candidate_id=cand_id,
            endpoint="/api/v1/sessions",
            operation="POST",
            idempotency_key=corrupt_key,
            canonical_request_hash=compute_canonical_request_hash(corrupt_req),
            status="COMPLETED",
            owner_lease_token="tok-corrupt",
            epoch=1,
            lease_expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
            response_payload=None,
        ))
        await db.commit()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_corrupt = await client.post(
            "/api/v1/sessions",
            json={"process_generation_id": "gen-corrupt-noop", "idle_ttl_sec": 900, "absolute_ttl_sec": 7200},
            headers={**hdr, "X-Idempotency-Key": corrupt_key, "X-Nonce": hashlib.sha256(b"p5r1-corrupt-http").hexdigest()},
        )
        assert r_corrupt.status_code == 409
        assert r_corrupt.json()["detail"]["error"] == "IDEMPOTENCY_CORRUPT_STATE"
    async with async_session_factory() as db:
        assert (await db.execute(select(CandidateSession).where(CandidateSession.process_generation_id == "gen-corrupt-noop"))).scalars().all() == []

    # 7. P5-R3: bounded batches commit independently; CancelledError during the final nonce
    # cleanup rolls back only that final transaction and does not resurrect committed batches.
    async with async_session_factory() as db:
        s_purge_keep = await create_session(db, cand_id, "gen-purge-cancel", commit=True)
        s_purge_keep_id = str(s_purge_keep.id)
        expired_nonce_hex = hashlib.sha256(b"p5r3-cancel-nonce").hexdigest()
        expired_nonce_id = str(uuid.uuid4())
        db.add(
            NonceLedger(
                id=expired_nonce_id,
                candidate_id=cand_id,
                nonce_hex=expired_nonce_hex,
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            )
        )
        await db.execute(
            text("UPDATE candidate_sessions SET expires_at = :t WHERE id = :sid"),
            {"t": datetime.now(timezone.utc) - timedelta(hours=1), "sid": s_purge_keep_id},
        )
        await db.commit()

        async def cancel_cleanup(*args, **kwargs):
            raise asyncio.CancelledError("purge cancelled during nonce cleanup")

        monkeypatch.setattr(idem_svc, "cleanup_expired_nonces", cancel_cleanup)
        with pytest.raises(asyncio.CancelledError):
            await purge_expired_sessions_atomic(db)

        monkeypatch.undo()

    async with async_session_factory() as db:
        # The session batch committed before cancellation, so the expired session stays deleted.
        assert (
            await db.execute(select(CandidateSession).where(CandidateSession.id == s_purge_keep_id))
        ).scalar_one_or_none() is None
        # The cancelled final nonce transaction rolled back, so the expired nonce remains.
        assert (
            await db.execute(select(NonceLedger).where(NonceLedger.id == expired_nonce_id))
        ).scalar_one_or_none() is not None


@pytest.mark.asyncio
async def test_package_5_r2_migration_and_conditional_delete_atomicity(tmp_path, monkeypatch):
    """
    Verifies Stage 3.2-B.4.20 Package 5-R2 blockers P5-CLOSURE-01 & P5-CLOSURE-02:
    - P5-CLOSURE-01: Existing database lacking candidate_sessions.idle_ttl_sec is upgraded
      idempotently by ensure_schema_upgrades(): adds column, backfills 900 on legacy rows,
      enforces NOT NULL, and enforces CHECK (idle_ttl_sec > 0). Also verifies PostgreSQL DDL statements.
    - P5-CLOSURE-02: Failed conditional delete in delete_session_atomic(..., commit=False)
      leaves session, turns, evaluations, and EmergencyAudit references 100% unchanged and preserves
      caller's outer uncommitted writes.
    """
    from sqlalchemy import delete, inspect as sa_inspect
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.pool import StaticPool
    from app.core.database import attach_sqlite_foreign_key_listener, ensure_schema_upgrades
    from app.services.session_service import delete_session_atomic

    # 1. P5-CLOSURE-01: Legacy pre-Package-5 SQLite DB upgrade + backfill + constraints + idempotency
    legacy_db_path = tmp_path / "legacy_pre_p5.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{legacy_db_path}", echo=False)
    attach_sqlite_foreign_key_listener(eng)

    legacy_cid = str(uuid.uuid4())
    legacy_sid = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    async with eng.begin() as conn:
        await conn.execute(text("""
            CREATE TABLE candidates (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                external_id VARCHAR(64) NOT NULL UNIQUE,
                status VARCHAR(32) NOT NULL,
                created_at DATETIME NOT NULL
            )
        """))
        await conn.execute(text("""
            CREATE TABLE candidate_sessions (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                candidate_id VARCHAR(36) NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
                session_state VARCHAR(32) NOT NULL,
                turn_counter INTEGER NOT NULL,
                process_generation_id VARCHAR(36) NOT NULL,
                version INTEGER NOT NULL,
                created_at DATETIME NOT NULL,
                expires_at DATETIME NOT NULL,
                last_activity_at DATETIME NOT NULL
            )
        """))
        await conn.execute(
            text("INSERT INTO candidates (id, external_id, status, created_at) VALUES (:cid, :ext, 'ACTIVE', :ts)"),
            {"cid": legacy_cid, "ext": "legacy-ext-1", "ts": now},
        )
        await conn.execute(
            text("""
                INSERT INTO candidate_sessions
                (id, candidate_id, session_state, turn_counter, process_generation_id, version, created_at, expires_at, last_activity_at)
                VALUES (:sid, :cid, 'ACTIVE', 0, 'gen-legacy', 2, :ts, :exp, :ts)
            """),
            {"sid": legacy_sid, "cid": legacy_cid, "ts": now, "exp": now + timedelta(hours=2)},
        )

    # Run schema upgrade TWICE to prove idempotency alongside Base.metadata.create_all
    for _ in range(2):
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(ensure_schema_upgrades)

    async with eng.begin() as conn:
        cols = await conn.run_sync(lambda sc: {c["name"]: c for c in sa_inspect(sc).get_columns("candidate_sessions")})
        assert "idle_ttl_sec" in cols
        assert cols["idle_ttl_sec"]["nullable"] is False

        val = (await conn.execute(
            text("SELECT idle_ttl_sec FROM candidate_sessions WHERE id = :sid"),
            {"sid": legacy_sid},
        )).scalar_one()
        assert val == 900

    # Verify NOT NULL constraint & CHECK (idle_ttl_sec > 0) reject invalid inserts on upgraded table
    fac_up = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    async with fac_up() as db:
        with pytest.raises(IntegrityError):
            await db.execute(
                text("""
                    INSERT INTO candidate_sessions
                    (id, candidate_id, session_state, turn_counter, process_generation_id, version, idle_ttl_sec, created_at, expires_at, last_activity_at)
                    VALUES (:sid, :cid, 'ACTIVE', 0, 'gen-null', 1, NULL, :ts, :exp, :ts)
                """),
                {"sid": str(uuid.uuid4()), "cid": legacy_cid, "ts": now, "exp": now + timedelta(hours=1)},
            )
        await db.rollback()
        with pytest.raises(IntegrityError):
            await db.execute(
                text("""
                    INSERT INTO candidate_sessions
                    (id, candidate_id, session_state, turn_counter, process_generation_id, version, idle_ttl_sec, created_at, expires_at, last_activity_at)
                    VALUES (:sid, :cid, 'ACTIVE', 0, 'gen-zero', 1, 0, :ts, :exp, :ts)
                """),
                {"sid": str(uuid.uuid4()), "cid": legacy_cid, "ts": now, "exp": now + timedelta(hours=1)},
            )
        await db.rollback()
    await eng.dispose()

    # Verify PostgreSQL DDL migration emission using mock sync connection
    pg_sql_log = []

    class _MockPGDialect:
        name = "postgresql"

    class _MockPGConn:
        dialect = _MockPGDialect()

        def execute(self, stmt):
            s = str(stmt)
            pg_sql_log.append(s)
            if "COUNT(*)" in s:
                return type("_Res", (), {"scalar": lambda self: 0})()
            if "pg_get_constraintdef" in s:
                return type("_Res", (), {"scalar": lambda self: None})()
            return type("_Res", (), {"scalar": lambda self: None})()

    class _MockPGInspector:
        def has_table(self, name):
            return name == "candidate_sessions"

        def get_columns(self, name):
            return [{"name": "id"}, {"name": "candidate_id"}]

    import app.core.database as db_mod
    monkeypatch.setattr(db_mod, "inspect", lambda conn: _MockPGInspector())
    ensure_schema_upgrades(_MockPGConn())
    monkeypatch.undo()
    joined_pg = "\n".join(pg_sql_log)
    assert "ADD COLUMN IF NOT EXISTS idle_ttl_sec INTEGER NOT NULL DEFAULT 900" in joined_pg
    assert "SET idle_ttl_sec = 900 WHERE idle_ttl_sec IS NULL" in joined_pg
    assert "ALTER COLUMN idle_ttl_sec SET NOT NULL" in joined_pg
    assert "chk_candidate_session_idle_ttl_positive" in joined_pg
    assert "t.relname = 'candidate_sessions'" in joined_pg
    assert "n.nspname = current_schema()" in joined_pg

    # 2. P5-CLOSURE-02: Conditional-delete failure with commit=False leaves ZERO partial child/audit mutations
    del_eng = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False})
    attach_sqlite_foreign_key_listener(del_eng)
    async with del_eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    del_fac = async_sessionmaker(del_eng, class_=AsyncSession, expire_on_commit=False)

    cid = str(uuid.uuid4())
    sid = str(uuid.uuid4())
    tid = str(uuid.uuid4())
    eid = str(uuid.uuid4())
    aid = str(uuid.uuid4())
    unrel_cid = str(uuid.uuid4())
    async with del_fac() as db:
        db.add(Candidate(id=cid, external_id="p5r2-c1", status="ACTIVE"))
        await db.flush()
        db.add(CandidateSession(id=sid, candidate_id=cid, session_state="ACTIVE", process_generation_id="gen-del", expires_at=now + timedelta(hours=1), idle_ttl_sec=900))
        await db.flush()
        db.add(CandidateTurn(id=tid, session_id=sid, turn_index=1, turn_state="RESPONDED_ANSWER", retrieval_state="EXECUTED_SUCCESS", eval_state="SCORED_PASS", user_input="q", safe_response="a"))
        await db.flush()
        db.add(Evaluation(id=eid, turn_id=tid, score=0.9, rubric_scores={"x": 1}))
        db.add(EmergencyAudit(id=aid, session_id=sid, query_intent_category="TEST", input_length_chars=1, reason_code="TEST"))
        await db.commit()

    async with del_fac() as db:
        # Caller has unrelated pending write in same uncommitted transaction
        db.add(Candidate(id=unrel_cid, external_id="p5r2-unrel", status="ACTIVE"))
        await db.flush()

        # Simulate concurrent owner change / race so initial SELECT matches sid, while conditional DELETE hits 0 rows
        real_exec = db.execute

        async def swapped_owner_delete_exec(stmt, *args, **kwargs):
            if stmt.__class__.__name__ == "Delete" and getattr(stmt, "table", None) is not None and stmt.table.name == "candidate_sessions":
                return await real_exec(
                    delete(CandidateSession).where(
                        CandidateSession.id == sid,
                        CandidateSession.candidate_id == "non-matching-owner-race",
                    ),
                    *args,
                    **kwargs,
                )
            return await real_exec(stmt, *args, **kwargs)

        monkeypatch.setattr(db, "execute", swapped_owner_delete_exec)
        deleted_flag = await delete_session_atomic(db, sid, candidate_id=cid, commit=False)
        monkeypatch.undo()
        assert deleted_flag is False
        await db.commit()

    async with del_fac() as db:
        assert (await db.execute(select(Candidate).where(Candidate.id == unrel_cid))).scalar_one_or_none() is not None
        assert (await db.execute(select(CandidateSession).where(CandidateSession.id == sid))).scalar_one_or_none() is not None
        assert (await db.execute(select(CandidateTurn).where(CandidateTurn.id == tid))).scalar_one_or_none() is not None
        assert (await db.execute(select(Evaluation).where(Evaluation.id == eid))).scalar_one_or_none() is not None
        audit_row = (await db.execute(select(EmergencyAudit).where(EmergencyAudit.id == aid))).scalar_one()
        assert audit_row.session_id == sid
    await del_eng.dispose()


@pytest.mark.asyncio
async def test_package_5_r3_incomplete_column_migration_enforcement(tmp_path, monkeypatch):
    """
    Verifies Package 5-R3 remediation for P5-CLOSURE-01 partial-migration edge cases:
    1. Existing SQLite DB with nullable idle_ttl_sec (lacking NOT NULL / CHECK) fails closed
       with SCHEMA_MIGRATION_ERROR instead of silently reporting startup success.
    2. Existing SQLite DB with NOT NULL idle_ttl_sec but missing CHECK (idle_ttl_sec > 0)
       also fails closed with SCHEMA_MIGRATION_ERROR.
    3. Existing PostgreSQL DB where idle_ttl_sec ALREADY exists as nullable without constraint
       independently repairs NULL -> 900, enforces SET DEFAULT / SET NOT NULL, checks <= 0,
       and installs table/schema-scoped chk_candidate_session_idle_ttl_positive.
    """
    from app.core.database import ensure_schema_upgrades

    # 1. SQLite existing nullable column without CHECK -> must refuse startup
    db1 = tmp_path / "incomplete_nullable.db"
    eng1 = create_async_engine(f"sqlite+aiosqlite:///{db1}", echo=False)
    async with eng1.begin() as conn:
        await conn.execute(text("""
            CREATE TABLE candidate_sessions (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                candidate_id VARCHAR(36) NOT NULL,
                idle_ttl_sec INTEGER
            )
        """))
        with pytest.raises(RuntimeError, match="SCHEMA_MIGRATION_ERROR"):
            await conn.run_sync(ensure_schema_upgrades)
    await eng1.dispose()

    # 2. SQLite existing NOT NULL column without positive CHECK -> must refuse startup
    db2 = tmp_path / "incomplete_no_check.db"
    eng2 = create_async_engine(f"sqlite+aiosqlite:///{db2}", echo=False)
    async with eng2.begin() as conn:
        await conn.execute(text("""
            CREATE TABLE candidate_sessions (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                candidate_id VARCHAR(36) NOT NULL,
                idle_ttl_sec INTEGER NOT NULL DEFAULT 900
            )
        """))
        with pytest.raises(RuntimeError, match="SCHEMA_MIGRATION_ERROR"):
            await conn.run_sync(ensure_schema_upgrades)
    await eng2.dispose()

    # 3. PostgreSQL existing nullable idle_ttl_sec without constraint -> repairs NOT NULL & CHECK
    pg_sql = []

    class _MockResult:
        def __init__(self, val):
            self._val = val

        def scalar(self):
            return self._val

    class _MockPGDialect:
        name = "postgresql"

    class _MockPGConn:
        dialect = _MockPGDialect()

        def execute(self, stmt):
            s = str(stmt)
            pg_sql.append(s)
            if "COUNT(*)" in s:
                return _MockResult(0)
            return _MockResult(None)

    class _MockPGExistingNullableInspector:
        def has_table(self, name):
            return name == "candidate_sessions"

        def get_columns(self, name):
            return [
                {"name": "id", "nullable": False},
                {"name": "idle_ttl_sec", "nullable": True},
            ]

    import app.core.database as db_mod
    monkeypatch.setattr(db_mod, "inspect", lambda conn: _MockPGExistingNullableInspector())
    ensure_schema_upgrades(_MockPGConn())
    monkeypatch.undo()
    joined = "\n".join(pg_sql)
    assert "ADD COLUMN IF NOT EXISTS idle_ttl_sec" not in joined
    assert "UPDATE candidate_sessions SET idle_ttl_sec = 900 WHERE idle_ttl_sec IS NULL" in joined
    assert "SELECT COUNT(*) FROM candidate_sessions WHERE idle_ttl_sec <= 0" in joined
    assert "ALTER TABLE candidate_sessions ALTER COLUMN idle_ttl_sec SET DEFAULT 900" in joined
    assert "ALTER TABLE candidate_sessions ALTER COLUMN idle_ttl_sec SET NOT NULL" in joined
    assert "t.relname = 'candidate_sessions'" in joined
    assert "n.nspname = current_schema()" in joined
    assert "chk_candidate_session_idle_ttl_positive" in joined


@pytest.mark.asyncio
async def test_package_5_r4_default_and_check_definition_verification(tmp_path, monkeypatch):
    """
    Verifies Package 5-R4 schema-invariant fixes for P5-CLOSURE-01:
    1. PostgreSQL existing NOT NULL column missing DEFAULT 900 still emits SET DEFAULT 900
       unconditionally alongside SET NOT NULL and constraint verification.
    2. PostgreSQL existing same-name constraint with wrong CHECK expression fails closed
       with SCHEMA_MIGRATION_ERROR instead of trusting name alone; valid CHECK ((idle_ttl_sec > 0))
       succeeds idempotently without duplicate ADD CONSTRAINT.
    3. SQLite existing NOT NULL column carrying same-name constraint with wrong CHECK expression
       (e.g. CHECK (idle_ttl_sec >= 0)) fails closed with SCHEMA_MIGRATION_ERROR.
    """
    import app.core.database as db_mod
    from app.core.database import ensure_schema_upgrades

    # 1. PostgreSQL: existing NOT NULL column missing default -> must emit SET DEFAULT 900 & pg_get_constraintdef check
    pg_sql_1 = []

    class _Res:
        def __init__(self, v):
            self._v = v

        def scalar(self):
            return self._v

    class _PGDialect:
        name = "postgresql"

    class _PGConnNoDefault:
        dialect = _PGDialect()

        def execute(self, stmt):
            s = str(stmt)
            pg_sql_1.append(s)
            if "COUNT(*)" in s:
                return _Res(0)
            if "pg_get_constraintdef" in s:
                return _Res(None)
            return _Res(None)

    class _PGInspectorNotNull:
        def has_table(self, name):
            return name == "candidate_sessions"

        def get_columns(self, name):
            return [
                {"name": "id", "nullable": False},
                {"name": "idle_ttl_sec", "nullable": False, "default": None},
            ]

    monkeypatch.setattr(db_mod, "inspect", lambda conn: _PGInspectorNotNull())
    ensure_schema_upgrades(_PGConnNoDefault())
    monkeypatch.undo()
    joined1 = "\n".join(pg_sql_1)
    assert "ALTER TABLE candidate_sessions ALTER COLUMN idle_ttl_sec SET DEFAULT 900" in joined1
    assert "ALTER TABLE candidate_sessions ALTER COLUMN idle_ttl_sec SET NOT NULL" in joined1
    assert "pg_get_constraintdef(c.oid)" in joined1
    assert "t.relname = 'candidate_sessions'" in joined1
    assert "n.nspname = current_schema()" in joined1
    assert "ADD CONSTRAINT chk_candidate_session_idle_ttl_positive CHECK (idle_ttl_sec > 0)" in joined1

    # 2. PostgreSQL: existing same-name constraint with invalid expression -> fails closed with SCHEMA_MIGRATION_ERROR
    class _PGConnBadCheck:
        dialect = _PGDialect()

        def execute(self, stmt):
            s = str(stmt)
            if "COUNT(*)" in s:
                return _Res(0)
            if "pg_get_constraintdef" in s:
                return _Res("CHECK ((idle_ttl_sec >= 0))")
            return _Res(None)

    monkeypatch.setattr(db_mod, "inspect", lambda conn: _PGInspectorNotNull())
    with pytest.raises(RuntimeError, match="SCHEMA_MIGRATION_ERROR"):
        ensure_schema_upgrades(_PGConnBadCheck())
    monkeypatch.undo()

    # 3. PostgreSQL: existing same-name constraint with valid CHECK ((idle_ttl_sec > 0)) -> succeeds idempotently
    pg_sql_3 = []

    class _PGConnGoodCheck:
        dialect = _PGDialect()

        def execute(self, stmt):
            s = str(stmt)
            pg_sql_3.append(s)
            if "COUNT(*)" in s:
                return _Res(0)
            if "pg_get_constraintdef" in s:
                return _Res("CHECK ((idle_ttl_sec > 0))")
            return _Res(None)

    monkeypatch.setattr(db_mod, "inspect", lambda conn: _PGInspectorNotNull())
    ensure_schema_upgrades(_PGConnGoodCheck())
    monkeypatch.undo()
    assert not any("ADD CONSTRAINT chk_candidate_session_idle_ttl_positive" in s for s in pg_sql_3)

    # 4. SQLite: existing same-name constraint with wrong CHECK (idle_ttl_sec >= 0) -> fails closed
    bad_chk_db = tmp_path / "sqlite_bad_same_name_check.db"
    eng_bad = create_async_engine(f"sqlite+aiosqlite:///{bad_chk_db}", echo=False)
    async with eng_bad.begin() as conn:
        await conn.execute(text("""
            CREATE TABLE candidate_sessions (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                candidate_id VARCHAR(36) NOT NULL,
                idle_ttl_sec INTEGER NOT NULL DEFAULT 900,
                CONSTRAINT chk_candidate_session_idle_ttl_positive CHECK (idle_ttl_sec >= 0)
            )
        """))
        with pytest.raises(RuntimeError, match="SCHEMA_MIGRATION_ERROR"):
            await conn.run_sync(ensure_schema_upgrades)
    await eng_bad.dispose()










