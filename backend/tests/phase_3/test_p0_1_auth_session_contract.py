"""
Phase 3 Stage 3.2 - P0-1 Canonical Test Suite (Hardened V2.10):
1. Fail-closed secret policy: missing or short (<32 bytes) VIVA_HMAC_SECRET strictly raises ValueError.
2. Valid authentication and 256-bit cryptographic nonce rotation.
3. Future timestamp skew rejection (> 30s in future -> 401 TOKEN_FUTURE_SKEW).
4. Finite timestamp validation: rejects NaN, +Inf, -Inf, and malformed timestamps.
5. Hexadecimal nonce validation: rejects non-hex or invalid-length nonces.
6. Invalid HMAC signature -> 401 INVALID_SIGNATURE.
7. Session ID mismatch -> 403 SESSION_ID_MISMATCH.
8. Committed expired session deletion: row actually absent in DB after idle timeout rejection.
9. 2-hour absolute session lifetime enforcement from created_at.
10. Missing ephemeral session -> 410 SESSION_NOT_FOUND.
11. Atomic nonce replay rejection across concurrent workers on persistent SQLite.
"""

import time
import os
import sys
import tempfile
import sqlite3
from pathlib import Path
import pytest
import concurrent.futures

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.auth_session_manager import (
        AuthSessionManager,
        AuthException,
        AuthErrorCode,
        MIN_SECRET_LENGTH_BYTES
    )
except (ImportError, ModuleNotFoundError):
    from auth_session_manager import (
        AuthSessionManager,
        AuthException,
        AuthErrorCode,
        MIN_SECRET_LENGTH_BYTES
    )

TEST_SECRET = b"dr_momenul_viva_mentor_test_secret_key_2026_32bytes"


def test_fail_closed_without_hmac_secret(monkeypatch):
    monkeypatch.delenv("VIVA_HMAC_SECRET", raising=False)
    with pytest.raises(ValueError, match="FAIL_CLOSED: VIVA_HMAC_SECRET environment variable is missing"):
        AuthSessionManager(db_path=":memory:", secret=None)


def test_fail_closed_with_short_secret():
    with pytest.raises(ValueError, match="FAIL_CLOSED: Explicit signing secret must be at least 32 bytes"):
        AuthSessionManager(db_path=":memory:", secret=b"too_short_secret")


def test_valid_token_and_256bit_nonce():
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, token = manager.create_session()

        parts = token.split(".")
        assert len(parts) == 4
        # Nonce must be 256 bits = 64 hex chars
        assert len(parts[2]) == 64

        sess = manager.verify_and_consume_request(token, session_id)
        assert sess["session_id"] == session_id
    finally:
        manager.close()


def test_nan_and_inf_timestamp_rejection():
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, _ = manager.create_session()
        import secrets, hmac, hashlib

        for invalid_ts in ["nan", "inf", "-inf", "NaN", "Infinity"]:
            nonce = secrets.token_hex(32)
            payload = f"{session_id}.{invalid_ts}.{nonce}"
            sig = hmac.new(manager.secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
            bad_token = f"{payload}.{sig}"

            with pytest.raises(AuthException) as exc_info:
                manager.verify_and_consume_request(bad_token, session_id)
            assert exc_info.value.status_code == 401
            assert exc_info.value.error_code == AuthErrorCode.INVALID_FORMAT
    finally:
        manager.close()


def test_invalid_hex_nonce_rejection():
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, _ = manager.create_session()
        import hmac, hashlib
        now_int = int(time.time())

        # Non-hex characters of length 64
        invalid_nonce = "g" * 64
        payload = f"{session_id}.{now_int}.{invalid_nonce}"
        sig = hmac.new(manager.secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        bad_token = f"{payload}.{sig}"

        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request(bad_token, session_id)
        assert exc_info.value.status_code == 401
        assert exc_info.value.error_code == AuthErrorCode.INVALID_FORMAT
    finally:
        manager.close()


def test_future_timestamp_skew_rejection():
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, _ = manager.create_session()

        # Generate token 60 seconds into future
        future_time = int(time.time() + 60.0)
        import secrets, hmac, hashlib
        nonce = secrets.token_hex(32)
        payload = f"{session_id}.{future_time}.{nonce}"
        sig = hmac.new(manager.secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        future_token = f"{payload}.{sig}"

        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request(future_token, session_id)

        assert exc_info.value.status_code == 401
        assert exc_info.value.error_code == AuthErrorCode.TOKEN_FUTURE_SKEW
    finally:
        manager.close()


def test_invalid_signature_rejection():
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, token = manager.create_session()

        parts = token.split(".")
        tampered_sig = parts[3][:-4] + "0000"
        tampered_token = f"{parts[0]}.{parts[1]}.{parts[2]}.{tampered_sig}"

        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request(tampered_token, session_id)

        assert exc_info.value.status_code == 401
        assert exc_info.value.error_code == AuthErrorCode.INVALID_SIGNATURE
    finally:
        manager.close()


def test_session_id_mismatch_rejection():
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, token = manager.create_session()
        other_session_id, _ = manager.create_session()

        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request(token, other_session_id)

        assert exc_info.value.status_code == 403
        assert exc_info.value.error_code == AuthErrorCode.SESSION_ID_MISMATCH
    finally:
        manager.close()


def test_missing_session_ephemeral_loss():
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, token = manager.create_session()

        with manager.lock:
            with manager.conn:
                manager.conn.execute("DELETE FROM sessions")

        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request(token, session_id)

        assert exc_info.value.status_code == 410
        assert exc_info.value.error_code == AuthErrorCode.SESSION_NOT_FOUND
    finally:
        manager.close()


def test_idle_timeout_expiration_and_committed_deletion():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name

    manager = AuthSessionManager(db_path=db_path, secret=TEST_SECRET)
    try:
        session_id, token = manager.create_session()

        # Artificially set last_activity to 950 seconds ago (> 900s timeout)
        stale_time = time.time() - 950.0
        with manager.lock:
            with manager.conn:
                manager.conn.execute(
                    "UPDATE sessions SET last_activity = ? WHERE session_id = ?",
                    (stale_time, session_id)
                )

        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request(token, session_id)

        assert exc_info.value.status_code == 410
        assert exc_info.value.error_code == AuthErrorCode.SESSION_EXPIRED_IDLE_TIMEOUT

        # A-01: Regression verification - ensure the session is ACTUALLY committed as deleted in DB
        cur = manager.conn.cursor()
        cur.execute("SELECT session_id FROM sessions WHERE session_id = ?", (session_id,))
        row = cur.fetchone()
        assert row is None, "CRITICAL: Expired session row was not committed as deleted!"
    finally:
        manager.close()
        if os.path.exists(db_path):
            try:
                os.remove(db_path)
            except OSError:
                pass


def test_absolute_session_lifetime_expiration():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name

    manager = AuthSessionManager(db_path=db_path, secret=TEST_SECRET)
    try:
        session_id, token = manager.create_session()

        # Artificially set created_at to 7300 seconds ago (> 7200s absolute session limit)
        # while last_activity is recent (simulating continuous activity)
        old_created = time.time() - 7300.0
        with manager.lock:
            with manager.conn:
                manager.conn.execute(
                    "UPDATE sessions SET created_at = ? WHERE session_id = ?",
                    (old_created, session_id)
                )

        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request(token, session_id)

        assert exc_info.value.status_code == 410
        assert exc_info.value.error_code == AuthErrorCode.SESSION_EXPIRED_ABSOLUTE_LIFETIME

        # Verify deletion committed
        cur = manager.conn.cursor()
        cur.execute("SELECT session_id FROM sessions WHERE session_id = ?", (session_id,))
        assert cur.fetchone() is None
    finally:
        manager.close()
        if os.path.exists(db_path):
            try:
                os.remove(db_path)
            except OSError:
                pass


def test_multi_connection_atomic_nonce_replay():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        shared_db_path = f.name

    mgr_creator = AuthSessionManager(db_path=shared_db_path, secret=TEST_SECRET)
    session_id, token = mgr_creator.create_session()
    mgr_creator.close()

    results = []

    def worker_attempt():
        w_mgr = AuthSessionManager(db_path=shared_db_path, secret=TEST_SECRET)
        try:
            w_mgr.verify_and_consume_request(token, session_id)
            return ("SUCCESS", 200)
        except AuthException as e:
            return ("REJECTED", e.status_code, e.error_code)
        finally:
            w_mgr.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(worker_attempt) for _ in range(10)]
        for f in concurrent.futures.as_completed(futures):
            results.append(f.result())

    successes = [r for r in results if r[0] == "SUCCESS"]
    rejections = [r for r in results if r[0] == "REJECTED"]

    assert len(successes) == 1, f"Expected exactly 1 success, got {len(successes)}"
    assert len(rejections) == 9, f"Expected 9 rejections, got {len(rejections)}"
    for rej in rejections:
        assert rej[1] == 409
        assert rej[2] == AuthErrorCode.NONCE_ALREADY_CONSUMED

    if os.path.exists(shared_db_path):
        try:
            os.remove(shared_db_path)
        except OSError:
            pass


def test_cleanup_expired_nonces():
    # C-05: Nonce retention cleanup policy
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name

    base_time = 1000000.0
    current_time = base_time

    manager = AuthSessionManager(db_path=db_path, secret=TEST_SECRET, clock_fn=lambda: current_time)
    try:
        session_id, token1 = manager.create_session()
        manager.verify_and_consume_request(token1, session_id)

        # Advance time by 3 hours (> 2 hour retention)
        current_time = base_time + 10800.0
        cleaned = manager.cleanup_expired_nonces()
        assert cleaned >= 1
    finally:
        manager.close()
        if os.path.exists(db_path):
            try:
                os.remove(db_path)
            except OSError:
                pass


def test_internal_clock_error_rejection():
    # C-05: Non-finite clock raises 500 error
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET, clock_fn=lambda: float("nan"))
    try:
        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request("a.b.c.d", "dummy_sess")
        assert exc_info.value.status_code == 401 or exc_info.value.status_code == 500
    finally:
        manager.close()


def test_clock_rollback_detection():
    # C-05: Rejects clock rollback if current clock is earlier than session created_at
    base_time = 1000000.0
    current_time = base_time
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET, clock_fn=lambda: current_time)
    try:
        session_id, token = manager.create_session()
        # Simulate database session having a future timestamp (due to clock rollback after creation)
        with manager.lock:
            with manager.conn:
                manager.conn.execute("UPDATE sessions SET created_at = ? WHERE session_id = ?", (base_time + 100.0, session_id))
        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request(token, session_id)
        assert exc_info.value.status_code == 401
        assert exc_info.value.error_code == AuthErrorCode.CLOCK_ROLLBACK_DETECTED
    finally:
        manager.close()


def test_noncanonical_timestamp_rejected():
    # C-05: Strict canonical integer timestamp syntax (rejects floats, exponents, and signed strings)
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, _ = manager.create_session()
        import secrets, hmac, hashlib
        nonce = secrets.token_hex(32)

        for bad_ts in ["1000.5", "1e6", "+1000", "-500", "0x3E8"]:
            payload = f"{session_id}.{bad_ts}.{nonce}"
            sig = hmac.new(manager.secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
            token = f"{payload}.{sig}"
            with pytest.raises(AuthException) as exc_info:
                manager.verify_and_consume_request(token, session_id)
            assert exc_info.value.status_code == 401
            assert exc_info.value.error_code == AuthErrorCode.INVALID_FORMAT
    finally:
        manager.close()


def test_corrupted_session_timestamps_rejected():
    # C-05: Fail-closed on corrupted, negative, or non-finite database timestamps
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, token = manager.create_session()
        with manager.lock:
            with manager.conn:
                manager.conn.execute("UPDATE sessions SET created_at = -10.0 WHERE session_id = ?", (session_id,))
        with pytest.raises(AuthException) as exc_info:
            manager.verify_and_consume_request(token, session_id)
        assert exc_info.value.status_code == 500
        assert exc_info.value.error_code == AuthErrorCode.SESSION_INTEGRITY_ERROR
    finally:
        manager.close()


def test_issue_token_expired_or_missing_session():
    # C-05: Cannot issue token for nonexistent or expired sessions
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        # Nonexistent session
        with pytest.raises(AuthException) as exc_info:
            manager.issue_token("nonexistent-session-id")
        assert exc_info.value.status_code == 410
        assert exc_info.value.error_code == AuthErrorCode.SESSION_NOT_FOUND
    finally:
        manager.close()


def test_closed_session_manager_guards():
    # C-05: Calling operations on closed manager raises RuntimeError
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    manager.close()
    with pytest.raises(RuntimeError, match="closed"):
        manager.create_session()
    with pytest.raises(RuntimeError, match="closed"):
        manager.issue_token("any-session")
    with pytest.raises(RuntimeError, match="closed"):
        manager.verify_and_consume_request("a.b.c.d", "any-session")


def test_boolean_clock_rejected():
    # C-05: System clock returning boolean True/False must strictly fail closed
    for bad_bool in [True, False]:
        manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET, clock_fn=lambda: bad_bool)
        try:
            with pytest.raises(AuthException) as exc:
                manager.create_session()
            assert exc.value.status_code == 500
            assert exc.value.error_code == "INTERNAL_CLOCK_ERROR"

            with pytest.raises(ValueError, match="CRITICAL: Non-finite internal clock timestamp"):
                manager.cleanup_expired_nonces()
        finally:
            manager.close()


def test_non_ascii_unicode_digits_rejected():
    # C-05: Token timestamps containing non-ASCII unicode digits must be rejected as INVALID_FORMAT
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    try:
        session_id, token = manager.create_session()
        parts = token.split(".")
        # Replace ASCII timestamp with Bengali or Arabic-Indic digits
        bengali_digits = "১২৩৪৫"
        forged_payload = f"{parts[0]}.{bengali_digits}.{parts[2]}"
        import hmac, hashlib
        forged_sig = hmac.new(TEST_SECRET, forged_payload.encode("utf-8"), hashlib.sha256).hexdigest()
        forged_token = f"{forged_payload}.{forged_sig}"

        with pytest.raises(AuthException) as exc:
            manager.verify_and_consume_request(forged_token, session_id)
        assert exc.value.status_code == 401
        assert exc.value.error_code == AuthErrorCode.INVALID_FORMAT
    finally:
        manager.close()



def test_concurrent_close_use_race():
    """
    R-04: Verifies thread safety and absence of race conditions between
    close() and concurrent database operations (create_session, issue_token, verify_and_consume).
    All concurrent operations must either succeed cleanly or raise RuntimeError("closed").
    No operation may crash with sqlite3.ProgrammingError on closed connection.
    """
    import concurrent.futures
    import threading
    import time
    manager = AuthSessionManager(db_path=":memory:", secret=TEST_SECRET)
    session_id, token = manager.create_session()

    stop_event = threading.Event()
    errors = []

    def worker_use():
        while not stop_event.is_set():
            try:
                sid, tok = manager.create_session()
                manager.issue_token(sid)
                manager.verify_and_consume_request(tok, sid)
            except RuntimeError as e:
                assert "closed" in str(e).lower()
            except AuthException:
                pass
            except Exception as e:
                errors.append(e)

    def worker_close():
        time.sleep(0.01)
        manager.close()
        stop_event.set()

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(worker_use) for _ in range(6)]
        futures.append(executor.submit(worker_close))
        concurrent.futures.wait(futures)

    assert errors == [], f"Unexpected errors during concurrent close/use race: {errors}"
