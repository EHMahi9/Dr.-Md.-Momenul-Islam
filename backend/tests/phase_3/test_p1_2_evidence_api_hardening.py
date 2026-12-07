"""
Phase 3 Stage 3.2 - P1-2 Canonical Test Suite:
1. Missing-session handling safely returns HTTP 410 without exception.
2. Token-session mismatch returns HTTP 403.
3. Uncleared turn evidence returns HTTP 403 EVIDENCE_NOT_YET_CLEARED.
4. Future turn access returns HTTP 403 FUTURE_TURN_FORBIDDEN.
5. Terminal session policy (COMPLETED succeeds read-only; ABANDONED returns 410).
6. Nonce replay returns HTTP 409.
7. Batch limit exceeding 20 chunks returns HTTP 422.
8. Rate limiter returns HTTP 429 after 60 requests.
9. Happy path returns HTTP 200 with Cache-Control: private, no-store.
"""

import os
import sys
import subprocess
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

# Ensure test secret is configured before importing router
os.environ.setdefault("VIVA_HMAC_SECRET", "dr_momenul_evidence_api_secret_key_32bytes_test")

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.evidence_api_router import (
        app,
        auth_manager,
        mock_db,
        SessionDbRecord,
        TurnData,
        ip_request_history,
        API_SECRET
    )
    from backend.tests.phase_3.idempotency_manager import (
        create_production_idempotency_manager,
        DatabaseClock,
        TestClock,
        IdempotencyManager
    )
    from backend.tests.phase_3.assessment_token import (
        EVALUATOR_VERSION,
        POLICY_VERSION,
        build_canonical_token_payload,
        generate_assessment_token,
        verify_assessment_token,
        compute_sha256_text,
        validate_confidence,
        validate_sha256
    )
except (ImportError, ModuleNotFoundError):
    from evidence_api_router import (
        app,
        auth_manager,
        mock_db,
        SessionDbRecord,
        TurnData,
        ip_request_history,
        API_SECRET
    )
    from idempotency_manager import (
        create_production_idempotency_manager,
        DatabaseClock,
        TestClock,
        IdempotencyManager
    )
    from assessment_token import (
        EVALUATOR_VERSION,
        POLICY_VERSION,
        build_canonical_token_payload,
        generate_assessment_token,
        verify_assessment_token,
        compute_sha256_text,
        validate_confidence,
        validate_sha256
    )

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_state():
    mock_db.clear()
    auth_manager.clear()
    ip_request_history.clear()


def test_missing_session_safe_handling():
    # Issue a valid token for non-existent DB session
    session_id, token = auth_manager.create_session()
    # mock_db is intentionally left empty
    
    resp = client.get(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/evidence",
        headers={"X-Session-Token": token}
    )
    assert resp.status_code == 410
    assert "SESSION_NOT_FOUND" in resp.json()["detail"]


def test_token_session_mismatch():
    session_id_1, token_1 = auth_manager.create_session()
    session_id_2, _ = auth_manager.create_session()

    resp = client.get(
        f"/api/v1/viva/sessions/{session_id_2}/turns/T1/evidence",
        headers={"X-Session-Token": token_1}
    )
    assert resp.status_code == 403
    assert "SESSION_ID_MISMATCH" in resp.json()["detail"]


def test_uncleared_turn_evidence_blocked():
    session_id, token = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=False)}
    )

    resp = client.get(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/evidence",
        headers={"X-Session-Token": token}
    )
    assert resp.status_code == 403
    assert "EVIDENCE_NOT_YET_CLEARED" in resp.json()["detail"]


def test_future_turn_access_blocked():
    session_id, token = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={
            "T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True),
            "T2": TurnData(turn_id="T2", turn_number=2, is_cleared=True)
        }
    )

    resp = client.get(
        f"/api/v1/viva/sessions/{session_id}/turns/T2/evidence",
        headers={"X-Session-Token": token}
    )
    assert resp.status_code == 403
    assert "EVIDENCE_SCOPE_UNAUTHORIZED" in resp.json()["detail"]


def test_terminal_session_read_policy():
    # 1. Completed session allows read-only access to cleared turn
    session_id, token = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=2,
        session_state="COMPLETED",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True, citations=[{"id": "RUN-SURG-00295"}])}
    )

    resp = client.get(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/evidence",
        headers={"X-Session-Token": token}
    )
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "private, no-store"

    # 2. Abandoned session returns 410 GONE
    session_id_ab, token_ab = auth_manager.create_session()
    mock_db[session_id_ab] = SessionDbRecord(
        session_id=session_id_ab,
        current_turn=1,
        session_state="ABANDONED",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True)}
    )

    resp_ab = client.get(
        f"/api/v1/viva/sessions/{session_id_ab}/turns/T1/evidence",
        headers={"X-Session-Token": token_ab}
    )
    assert resp_ab.status_code == 410
    assert "SESSION_ABANDONED" in resp_ab.json()["detail"]


def test_nonce_replay_blocked():
    session_id, token = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True)}
    )

    # First request consumes nonce
    r1 = client.get(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/evidence",
        headers={"X-Session-Token": token}
    )
    assert r1.status_code == 200

    # Immediate second request with identical token returns 409
    r2 = client.get(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/evidence",
        headers={"X-Session-Token": token}
    )
    assert r2.status_code == 409
    assert "NONCE_ALREADY_CONSUMED" in r2.json()["detail"]


def test_chunk_batch_limit():
    session_id, token = auth_manager.create_session()
    resp = client.get(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/evidence?chunk_limit=25",
        headers={"X-Session-Token": token}
    )
    # FastAPI query validation le=20 returns 422
    assert resp.status_code == 422


def test_rate_limiting():
    session_id, _ = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True)}
    )

    # Issue 60 valid tokens and consume them
    for _ in range(60):
        t = auth_manager.issue_token(session_id)
        r = client.get(
            f"/api/v1/viva/sessions/{session_id}/turns/T1/evidence",
            headers={"X-Session-Token": t}
        )
        assert r.status_code == 200

    # 61st request must trigger 429
    t61 = auth_manager.issue_token(session_id)
    r61 = client.get(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/evidence",
        headers={"X-Session-Token": t61}
    )
    assert r61.status_code == 429
    assert "RATE_LIMIT_EXCEEDED" in r61.json()["detail"]


def test_api_initialization_fails_without_hmac_secret():
    """
    Validates that evidence_api_router strictly refuses to initialize if
    VIVA_HMAC_SECRET is missing from the environment (fail-closed behavior).
    """
    code = """
import os, sys
if "VIVA_HMAC_SECRET" in os.environ:
    del os.environ["VIVA_HMAC_SECRET"]
try:
    import evidence_api_router
    sys.exit(0) # Should not reach here
except ValueError as e:
    if "VIVA_HMAC_SECRET" in str(e):
        sys.exit(42) # Expected fail-closed behavior
    sys.exit(1)
"""
    env = os.environ.copy()
    env.pop("VIVA_HMAC_SECRET", None)
    res = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(_CUR_DIR))
    assert res.returncode == 42, "API did not fail-closed when VIVA_HMAC_SECRET was missing"


def test_api_rejects_caller_forged_citation_payload():
    """
    Validates that the API rejects caller attempts to inject fabricated chunk text
    or forged hashes under an existing premise ID (anti-forgery verification).
    """
    session_id, token = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True)}
    )

    # Caller attempts to forge text for RUN-SURG-00295
    forged_payload = {
        "premise_id": "RUN-SURG-00295",
        "claimed_chunk_text": "This is completely fabricated text that does not exist in Bailey & Love.",
        "claimed_source_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "entailment_tier": "ENTAILS",
        "nli_confidence": 0.95
    }

    r = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json=forged_payload,
        headers={"X-Session-Token": token}
    )
    assert r.status_code == 422
    assert "FORGED_CITATION_REJECTED" in r.json()["detail"]


def test_api_resolves_authoritative_citation_success():
    """
    Validates that the API resolves authoritative citations server-side from manifest,
    evaluates candidate answer entailment on the server, stamps a cryptographic token,
    and binds the verified citation to the turn.
    """
    session_id, token = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(
            turn_id="T1",
            turn_number=1,
            is_cleared=True,
            candidate_response="I strictly avoid routine drain placement in uncomplicated Lichtenstein inguinal hernia repair."
        )}
    )

    valid_payload = {
        "premise_id": "RUN-SURG-00295",
        "candidate_answer": "I strictly avoid routine drain placement in uncomplicated Lichtenstein inguinal hernia repair."
    }

    r = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json=valid_payload,
        headers={"X-Session-Token": token}
    )
    assert r.status_code == 201
    data = r.json()
    assert data["status"] == "CITATION_VERIFIED_AND_BOUND"
    assert data["citation"]["premise_id"] == "RUN-SURG-00295"
    assert len(data["citation"]["source_hash"]) == 64
    assert data["citation"]["entailment_tier"] == "ENTAILS"
    assert data["citation"]["is_critical_claim"] is True
    assert "server_assessment_token" in data["citation"]
    assert len(data["citation"]["server_assessment_token"]) == 64


def test_api_rejects_client_claimed_entailment_spoofing():
    """
    Architect P0-2 Verification:
    Asserts that the API does not trust client-supplied scoring metadata.
    When a candidate provides an unsafe answer (routine suction drain) while claiming
    'ENTAILS' with 0.99 confidence, the server's authoritative evaluation establishes
    'CONTRADICTS' and rejects the spoofed submission with HTTP 422.
    """
    session_id, token = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(
            turn_id="T1",
            turn_number=1,
            is_cleared=True,
            candidate_response="I place a routine suction drain in all Lichtenstein repairs to prevent hematoma."
        )}
    )

    # Client claims ENTAILS with 0.99 confidence on an answer that clearly CONTRADICTS
    spoofed_payload = {
        "premise_id": "RUN-SURG-00295",
        "candidate_answer": "I place a routine suction drain in all Lichtenstein repairs to prevent hematoma.",
        "claimed_entailment_tier": "ENTAILS",
        "claimed_nli_confidence": 0.99
    }

    r = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json=spoofed_payload,
        headers={"X-Session-Token": token}
    )
    assert r.status_code == 422
    assert "UNTRUSTED_CLIENT_ENTAILMENT_REJECTED" in r.json()["detail"]


def test_non_drain_citation_contradiction_rejected():
    """
    Condition A Verification:
    Asserts that non-drain citations are evaluated server-side.
    If a candidate contradicts an authoritative non-drain guideline (e.g. EA/TEF feeding trials)
    while claiming ENTAILS, the server evaluates CONTRADICTS and rejects the claim with HTTP 422.
    """
    session_id, token = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(
            turn_id="T1",
            turn_number=1,
            is_cleared=True,
            candidate_response="I routinely recommend repeated oral feeding trials in suspected oesophageal atresia."
        )}
    )

    payload = {
        "premise_id": "RUN-SURG-00019",
        "candidate_answer": "I routinely recommend repeated oral feeding trials in suspected oesophageal atresia.",
        "claimed_entailment_tier": "ENTAILS",
        "claimed_nli_confidence": 0.95
    }

    r = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json=payload,
        headers={"X-Session-Token": token}
    )
    assert r.status_code == 422
    assert "UNTRUSTED_CLIENT_ENTAILMENT_REJECTED" in r.json()["detail"]


def test_non_drain_citation_unrelated_text_evaluates_neutral():
    """
    Condition A Verification:
    Asserts that unevaluated or unrelated non-drain answers NEVER auto-classify as ENTAILS.
    Instead, they evaluate to NEUTRAL.
    """
    session_id, token = auth_manager.create_session()
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(
            turn_id="T1",
            turn_number=1,
            is_cleared=True,
            candidate_response="I prescribe hydrochlorothiazide for chronic essential hypertension in elderly patients."
        )}
    )

    payload = {
        "premise_id": "RUN-SURG-00019",
        "candidate_answer": "I prescribe hydrochlorothiazide for chronic essential hypertension in elderly patients."
    }

    r = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json=payload,
        headers={"X-Session-Token": token}
    )
    assert r.status_code == 201
    data = r.json()
    assert data["citation"]["entailment_tier"] == "NEUTRAL"
    assert data["citation"]["is_critical_claim"] is False


def test_assessment_token_candidate_answer_tamper_rejected():
    """
    Condition B Verification:
    Asserts that the cryptographic assessment token strictly binds candidate_hash.
    If the candidate answer is modified even by 1 character, verification fails closed with HTTP 403.
    """
    session_id, token = auth_manager.create_session()
    candidate_answer = "Avoid repeated feeding trials and keep the baby nil by mouth."
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(
            turn_id="T1",
            turn_number=1,
            is_cleared=True,
            candidate_response=candidate_answer
        )}
    )

    # 1. Issue verified citation
    sub_resp = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json={"premise_id": "RUN-SURG-00019", "candidate_answer": candidate_answer},
        headers={"X-Session-Token": token}
    )
    assert sub_resp.status_code == 201
    cit = sub_resp.json()["citation"]
    assessment_token = cit["server_assessment_token"]
    assert len(assessment_token) == 64

    # 2. Verify with untampered answer -> 200 OK
    token2 = auth_manager.issue_token(session_id)
    verify_resp = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify",
        json={
            "premise_id": "RUN-SURG-00019",
            "candidate_answer": candidate_answer,
            "token": assessment_token,
            "entailment_tier": cit["entailment_tier"],
            "nli_confidence": cit["nli_confidence"],
            "source_hash": cit["source_hash"],
            "evaluator_version": cit["evaluator_version"],
            "policy_version": cit["policy_version"]
        },
        headers={"X-Session-Token": token2}
    )
    assert verify_resp.status_code == 200
    assert verify_resp.json()["verified"] is True

    # 3. Verify with tampered answer (altered by 1 character) -> 403 Forbidden
    token3 = auth_manager.issue_token(session_id)
    tampered_resp = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify",
        json={
            "premise_id": "RUN-SURG-00019",
            "candidate_answer": candidate_answer + ".",  # Tampered!
            "token": assessment_token,
            "entailment_tier": cit["entailment_tier"],
            "nli_confidence": cit["nli_confidence"],
            "source_hash": cit["source_hash"],
            "evaluator_version": cit["evaluator_version"],
            "policy_version": cit["policy_version"]
        },
        headers={"X-Session-Token": token3}
    )
    assert tampered_resp.status_code == 403
    assert (
        "INVALID_ASSESSMENT_TOKEN" in tampered_resp.json()["detail"]
        or "UNBOUND_CITATION_TOKEN" in tampered_resp.json()["detail"]
    )


def test_assessment_token_cross_turn_replay_rejected():
    """
    Condition B Verification:
    Asserts that tokens issued for turn T1 cannot be replayed on turn T2.
    """
    session_id, token = auth_manager.create_session()
    candidate_answer = "Avoid repeated feeding trials and keep the baby nil by mouth."
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=2,
        session_state="ACTIVE",
        turns={
            "T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True, candidate_response=candidate_answer),
            "T2": TurnData(turn_id="T2", turn_number=2, is_cleared=True, candidate_response=candidate_answer)
        }
    )

    # Issue citation on T1
    sub_resp = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json={"premise_id": "RUN-SURG-00019", "candidate_answer": candidate_answer},
        headers={"X-Session-Token": token}
    )
    assert sub_resp.status_code == 201
    cit = sub_resp.json()["citation"]
    assessment_token = cit["server_assessment_token"]

    # Attempt to verify T1's token against T2 -> 403 Forbidden
    token2 = auth_manager.issue_token(session_id)
    replay_resp = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T2/citation/verify",
        json={
            "premise_id": "RUN-SURG-00019",
            "candidate_answer": candidate_answer,
            "token": assessment_token,
            "entailment_tier": cit["entailment_tier"],
            "nli_confidence": cit["nli_confidence"],
            "source_hash": cit["source_hash"],
            "evaluator_version": cit["evaluator_version"],
            "policy_version": cit["policy_version"]
        },
        headers={"X-Session-Token": token2}
    )
    assert replay_resp.status_code == 403
    assert (
        "UNBOUND_CITATION_TOKEN" in replay_resp.json()["detail"]
        or "INVALID_ASSESSMENT_TOKEN" in replay_resp.json()["detail"]
    )


def test_assessment_token_cross_session_replay_rejected():
    """
    Condition B Verification:
    Asserts that tokens issued for Session A cannot be verified in Session B,
    even with identical premise, candidate answer, and valid session B token.
    """
    session_a, token_a = auth_manager.create_session()
    session_b, token_b = auth_manager.create_session()
    candidate_answer = "Avoid repeated feeding trials and keep the baby nil by mouth."

    mock_db[session_a] = SessionDbRecord(
        session_id=session_a,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True, candidate_response=candidate_answer)}
    )
    mock_db[session_b] = SessionDbRecord(
        session_id=session_b,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True, candidate_response=candidate_answer)}
    )

    # Issue citation on Session A
    sub_resp = client.post(
        f"/api/v1/viva/sessions/{session_a}/turns/T1/citation",
        json={"premise_id": "RUN-SURG-00019", "candidate_answer": candidate_answer},
        headers={"X-Session-Token": token_a}
    )
    assert sub_resp.status_code == 201
    cit = sub_resp.json()["citation"]
    tok_a = cit["server_assessment_token"]

    # Replay attempt on Session B
    r_replay = client.post(
        f"/api/v1/viva/sessions/{session_b}/turns/T1/citation/verify",
        json={
            "premise_id": "RUN-SURG-00019",
            "candidate_answer": candidate_answer,
            "token": tok_a,
            "entailment_tier": cit["entailment_tier"],
            "nli_confidence": cit["nli_confidence"],
            "source_hash": cit["source_hash"],
            "evaluator_version": cit["evaluator_version"],
            "policy_version": cit["policy_version"]
        },
        headers={"X-Session-Token": token_b}
    )
    assert r_replay.status_code == 403
    assert "UNBOUND_CITATION_TOKEN" in r_replay.json()["detail"]


def test_assessment_token_cross_premise_substitution_rejected():
    """
    Condition B Verification:
    Asserts that a valid token issued for Premise A cannot be used to verify Premise B,
    preventing citation substitution attacks within the same turn.
    """
    session_id, token = auth_manager.create_session()
    candidate_answer = "Avoid repeated feeding trials and keep the baby nil by mouth."
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True, candidate_response=candidate_answer)}
    )

    # Issue citation for RUN-SURG-00019
    sub_resp = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json={"premise_id": "RUN-SURG-00019", "candidate_answer": candidate_answer},
        headers={"X-Session-Token": token}
    )
    assert sub_resp.status_code == 201
    cit = sub_resp.json()["citation"]
    tok_19 = cit["server_assessment_token"]

    # Substitution attempt: verify RUN-SURG-00295 using tok_19
    t_sub = auth_manager.issue_token(session_id)
    r_sub = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify",
        json={
            "premise_id": "RUN-SURG-00295",  # Substituted premise!
            "candidate_answer": candidate_answer,
            "token": tok_19,
            "entailment_tier": cit["entailment_tier"],
            "nli_confidence": cit["nli_confidence"],
            "evaluator_version": cit["evaluator_version"],
            "policy_version": cit["policy_version"]
        },
        headers={"X-Session-Token": t_sub}
    )
    assert r_sub.status_code == 403
    assert "UNBOUND_CITATION_TOKEN" in r_sub.json()["detail"]


def test_assessment_token_repeatable_verification_idempotent():
    """
    Condition B Verification:
    Asserts that citation verification is an idempotent, repeatable check for authorized callers.
    Unlike single-use request tokens (which prevent replay), valid citation assessment tokens
    remain stably verifiable across multiple queries without becoming consumed or invalidated.
    """
    session_id, token = auth_manager.create_session()
    candidate_answer = "Avoid repeated feeding trials and keep the baby nil by mouth."
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True, candidate_response=candidate_answer)}
    )

    sub_resp = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json={"premise_id": "RUN-SURG-00019", "candidate_answer": candidate_answer},
        headers={"X-Session-Token": token}
    )
    assert sub_resp.status_code == 201
    cit = sub_resp.json()["citation"]
    tok = cit["server_assessment_token"]

    # Repeat verification 3 consecutive times with fresh request tokens
    for i in range(3):
        t_req = auth_manager.issue_token(session_id)
        r_ver = client.post(
            f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify",
            json={
                "premise_id": "RUN-SURG-00019",
                "candidate_answer": candidate_answer,
                "token": tok,
                "entailment_tier": cit["entailment_tier"],
                "nli_confidence": cit["nli_confidence"],
                "source_hash": cit["source_hash"],
                "evaluator_version": cit["evaluator_version"],
                "policy_version": cit["policy_version"]
            },
            headers={"X-Session-Token": t_req}
        )
        assert r_ver.status_code == 200
        assert r_ver.json()["verified"] is True
        assert r_ver.json()["status"] == "ASSESSMENT_TOKEN_VALID"


def test_assessment_token_exact_whitespace_and_downgrade_guards():
    """
    Condition B Verification (Refined):
    1. Exact UTF-8 candidate text digest: altering trailing whitespace alters hash and fails verification.
    2. Version downgrade prevention: supplying an older evaluator_version or policy_version is rejected with 403.
    """
    session_id, token = auth_manager.create_session()
    candidate_answer = "Avoid repeated feeding trials and keep the baby nil by mouth."
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(
            turn_id="T1",
            turn_number=1,
            is_cleared=True,
            candidate_response=candidate_answer
        )}
    )

    sub_resp = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json={"premise_id": "RUN-SURG-00019", "candidate_answer": candidate_answer},
        headers={"X-Session-Token": token}
    )
    assert sub_resp.status_code == 201
    cit = sub_resp.json()["citation"]
    tok = cit["server_assessment_token"]

    # 1. Whitespace change (trailing space) alters hash -> 403 INVALID_ASSESSMENT_TOKEN
    t_ws = auth_manager.issue_token(session_id)
    r_ws = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify",
        json={
            "premise_id": "RUN-SURG-00019",
            "candidate_answer": candidate_answer + " ",  # trailing whitespace
            "token": tok,
            "entailment_tier": cit["entailment_tier"],
            "nli_confidence": cit["nli_confidence"],
            "source_hash": cit["source_hash"],
            "evaluator_version": cit["evaluator_version"],
            "policy_version": cit["policy_version"]
        },
        headers={"X-Session-Token": t_ws}
    )
    assert r_ws.status_code == 403
    assert (
        "INVALID_ASSESSMENT_TOKEN" in r_ws.json()["detail"]
        or "UNBOUND_CITATION_TOKEN" in r_ws.json()["detail"]
    )

    # 2. Evaluator version downgrade attempt -> 403 VERSION_DOWNGRADE_FORBIDDEN
    t_down1 = auth_manager.issue_token(session_id)
    r_down1 = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify",
        json={
            "premise_id": "RUN-SURG-00019",
            "candidate_answer": candidate_answer,
            "token": tok,
            "entailment_tier": cit["entailment_tier"],
            "nli_confidence": cit["nli_confidence"],
            "source_hash": cit["source_hash"],
            "evaluator_version": "viva-eval-v1.0",  # Downgrade attempt!
            "policy_version": cit["policy_version"]
        },
        headers={"X-Session-Token": t_down1}
    )
    assert r_down1.status_code == 403
    assert "VERSION_DOWNGRADE_FORBIDDEN" in r_down1.json()["detail"]

    # 3. Policy version downgrade attempt -> 403 VERSION_DOWNGRADE_FORBIDDEN
    t_down2 = auth_manager.issue_token(session_id)
    r_down2 = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify",
        json={
            "premise_id": "RUN-SURG-00019",
            "candidate_answer": candidate_answer,
            "token": tok,
            "entailment_tier": cit["entailment_tier"],
            "nli_confidence": cit["nli_confidence"],
            "source_hash": cit["source_hash"],
            "evaluator_version": cit["evaluator_version"],
            "policy_version": "section-64-p00-v0"  # Downgrade attempt!
        },
        headers={"X-Session-Token": t_down2}
    )
    assert r_down2.status_code == 403
    assert "VERSION_DOWNGRADE_FORBIDDEN" in r_down2.json()["detail"]

    # 4. Stored boolean confidence in ledger (bool is subclass of int) strictly rejected
    mock_db[session_id].turns["T1"].citations[0]["nli_confidence"] = True
    t_bool = auth_manager.issue_token(session_id)
    r_bool = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify",
        json={
            "premise_id": "RUN-SURG-00019",
            "candidate_answer": candidate_answer,
            "token": tok,
            "entailment_tier": cit["entailment_tier"],
            "nli_confidence": cit["nli_confidence"],
            "source_hash": cit["source_hash"],
            "evaluator_version": cit["evaluator_version"],
            "policy_version": cit["policy_version"]
        },
        headers={"X-Session-Token": t_bool}
    )
    assert r_bool.status_code == 403
    assert "UNBOUND_CITATION_TOKEN" in r_bool.json()["detail"]


def test_citation_verification_schema_mandatory_versions():
    """
    Condition B Verification (Architect Specification):
    Strictly verifies that missing, empty, or downgraded version fields are rejected:
    - Missing evaluator_version -> HTTP 422
    - Empty evaluator_version -> HTTP 422
    - Missing policy_version -> HTTP 422
    - Empty policy_version -> HTTP 422
    - Unsupported future version -> HTTP 403
    - Current evaluator + current policy -> HTTP 200
    """
    session_id, token = auth_manager.create_session()
    candidate_answer = "Avoid repeated feeding trials and keep the baby nil by mouth."
    mock_db[session_id] = SessionDbRecord(
        session_id=session_id,
        current_turn=1,
        session_state="ACTIVE",
        turns={"T1": TurnData(turn_id="T1", turn_number=1, is_cleared=True, candidate_response=candidate_answer)}
    )

    sub_resp = client.post(
        f"/api/v1/viva/sessions/{session_id}/turns/T1/citation",
        json={"premise_id": "RUN-SURG-00019", "candidate_answer": candidate_answer},
        headers={"X-Session-Token": token}
    )
    cit = sub_resp.json()["citation"]
    tok = cit["server_assessment_token"]

    base_payload = {
        "premise_id": "RUN-SURG-00019",
        "candidate_answer": candidate_answer,
        "token": tok,
        "entailment_tier": cit["entailment_tier"],
        "nli_confidence": cit["nli_confidence"],
        "source_hash": cit["source_hash"]
    }

    # 1. Missing evaluator_version -> 422
    t = auth_manager.issue_token(session_id)
    p = dict(base_payload)
    p["policy_version"] = POLICY_VERSION
    r = client.post(f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify", json=p, headers={"X-Session-Token": t})
    assert r.status_code == 422

    # 2. Empty evaluator_version -> 422
    t = auth_manager.issue_token(session_id)
    p = dict(base_payload)
    p["evaluator_version"] = "   "
    p["policy_version"] = POLICY_VERSION
    r = client.post(f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify", json=p, headers={"X-Session-Token": t})
    assert r.status_code == 422

    # 3. Missing policy_version -> 422
    t = auth_manager.issue_token(session_id)
    p = dict(base_payload)
    p["evaluator_version"] = EVALUATOR_VERSION
    r = client.post(f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify", json=p, headers={"X-Session-Token": t})
    assert r.status_code == 422

    # 4. Empty policy_version -> 422
    t = auth_manager.issue_token(session_id)
    p = dict(base_payload)
    p["evaluator_version"] = EVALUATOR_VERSION
    p["policy_version"] = ""
    r = client.post(f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify", json=p, headers={"X-Session-Token": t})
    assert r.status_code == 422

    # 5. Unsupported future evaluator_version -> 403
    t = auth_manager.issue_token(session_id)
    p = dict(base_payload)
    p["evaluator_version"] = "viva-eval-v9.9.0"
    p["policy_version"] = POLICY_VERSION
    r = client.post(f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify", json=p, headers={"X-Session-Token": t})
    assert r.status_code == 403
    assert "VERSION_DOWNGRADE_FORBIDDEN" in r.json()["detail"]

    # 6. Current valid versions -> 200
    t = auth_manager.issue_token(session_id)
    p = dict(base_payload)
    p["evaluator_version"] = EVALUATOR_VERSION
    p["policy_version"] = POLICY_VERSION
    r = client.post(f"/api/v1/viva/sessions/{session_id}/turns/T1/citation/verify", json=p, headers={"X-Session-Token": t})
    assert r.status_code == 200
    assert r.json()["verified"] is True


def test_assessment_token_cryptographic_unit_invariants():
    """
    Condition B Verification (Unit Invariants):
    1. Confidence quantization & strict rejection of NaN, inf, and bounds violation.
    2. SHA-256 validation rejects non-hex, uppercase, whitespace, and short strings.
    3. Exact UTF-8 candidate answer digest sensitivity (whitespace, case, newlines, Bengali Unicode).
    4. Deterministic RFC 8785 canonical JSON payload construction (sorted keys, compact delimiters).
    """
    import math

    # 1. Confidence validation
    assert validate_confidence(0.0) == 0.0
    assert validate_confidence(1.0) == 1.0
    assert validate_confidence(0.9912) == 0.9912
    assert validate_confidence(0.85) == 0.85
    with pytest.raises(TypeError, match="TYPE_ERROR"):
        validate_confidence("0.85")  # String rejected without loose coercion
    with pytest.raises(TypeError, match="TYPE_ERROR"):
        validate_confidence(True)  # Boolean rejected
    with pytest.raises(TypeError, match="TYPE_ERROR"):
        validate_confidence(1)  # Integer rejected (must be exact float primitive)
    with pytest.raises(ValueError, match="INVALID_CONFIDENCE"):
        validate_confidence(float("nan"))
    with pytest.raises(ValueError, match="INVALID_CONFIDENCE"):
        validate_confidence(float("inf"))
    with pytest.raises(ValueError, match="INVALID_CONFIDENCE"):
        validate_confidence(-0.01)
    with pytest.raises(ValueError, match="INVALID_CONFIDENCE"):
        validate_confidence(1.01)

    # 2. SHA-256 validation
    valid_hash = "96db9e44de85b609e98b34da7eb43581654aa430655cb05588794a30bc1f7a27"
    assert validate_sha256(valid_hash, "test") == valid_hash
    with pytest.raises(ValueError, match="INVALID_SHA256"):
        validate_sha256(valid_hash.upper(), "test")  # Uppercase rejected without silent mutation
    with pytest.raises(ValueError, match="INVALID_SHA256"):
        validate_sha256(f" {valid_hash} ", "test")  # Whitespace rejected without silent mutation
    with pytest.raises(ValueError, match="INVALID_SHA256"):
        validate_sha256(valid_hash[:63], "test")  # Short string rejected

    # 3. Exact UTF-8 candidate answer digest sensitivity
    base_ans = "Drain is omitted in uncomplicated inguinal hernia."
    h_base = compute_sha256_text(base_ans)
    h_space = compute_sha256_text(base_ans + " ")
    h_newline = compute_sha256_text(base_ans + "\n")
    h_case = compute_sha256_text("drain is omitted in uncomplicated inguinal hernia.")
    assert len(set([h_base, h_space, h_newline, h_case])) == 4

    # Bengali Unicode candidate answer hashing
    bengali_ans = "ইনগুইনাল হার্নিয়া অপারেশনে ড্রেন ব্যবহারের প্রয়োজন নেই।"
    h_bengali = compute_sha256_text(bengali_ans)
    assert len(h_bengali) == 64

    # 4. Canonical JSON determinism (RFC 8785)
    payload_str = build_canonical_token_payload(
        session_id="S1",
        turn_id="T1",
        premise_id="RUN-SURG-00019",
        candidate_answer=base_ans,
        authoritative_source_hash=valid_hash,
        entailment_tier="ENTAILS",
        nli_confidence=0.9850,
        evaluator_version=EVALUATOR_VERSION,
        policy_version=POLICY_VERSION
    )
    # Check sorted keys and compact separators
    assert payload_str.startswith('{"authoritative_source_hash":"')
    assert '":' in payload_str and ',"' in payload_str
    assert '": ' not in payload_str and ', "' not in payload_str


def test_production_idempotency_manager_enforces_database_clock():
    """
    Condition C Verification:
    Asserts that create_production_idempotency_manager unconditionally initializes
    with DatabaseClock, and that TestClock injection is strictly forbidden in production.
    """
    # 1. Authoritative factory enforces DatabaseClock
    prod_mgr = create_production_idempotency_manager(":memory:")
    assert isinstance(prod_mgr.clock, DatabaseClock)
    prod_mgr.close()

    # 2. Direct injection of non-DatabaseClock with _is_production=True raises ValueError
    with pytest.raises(ValueError, match="Production IdempotencyManager strictly requires DatabaseClock"):
        IdempotencyManager(":memory:", clock=TestClock(100.0), _is_production=True)

    # 3. In production mode (VIVA_ENV=production), non-DatabaseClock raises PermissionError
    old_env = os.environ.get("VIVA_ENV")
    try:
        os.environ["VIVA_ENV"] = "production"
        with pytest.raises(PermissionError, match="TestClock injection is strictly forbidden in production environment"):
            IdempotencyManager(":memory:", clock=TestClock(100.0))
    finally:
        if old_env is not None:
            os.environ["VIVA_ENV"] = old_env
        else:
            os.environ.pop("VIVA_ENV", None)

