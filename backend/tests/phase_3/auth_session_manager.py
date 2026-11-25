"""
Phase 3 Stage 3.2 - P0-1 Canonical Session Authentication & Replay Prevention Manager (Hardened V2.10).
Features:
1. Environment secret configuration via VIVA_HMAC_SECRET with minimum 256-bit (32 byte) entropy enforcement.
2. 256-bit cryptographic entropy nonces (secrets.token_hex(32)) strictly validated for 64 hex characters.
3. Strict finite integer timestamp parsing; rejects NaN, Inf, and future timestamp skew (> now + 30s).
4. Dual lifetime enforcement: 2-hour maximum session lifetime from created_at AND 2-hour maximum token lifetime from issued_at.
5. SQLite persistent nonce replay protection across independent processes/workers.
6. Nonce retention policy & committed deletion on idle / absolute lifetime expiry.
7. Explicit clock injection separation for deterministic testability vs production default.
"""

import hmac
import hashlib
import time
import uuid
import secrets
import os
import sqlite3
import threading
import math
from typing import Optional, Tuple, Callable
from dataclasses import dataclass

MAX_SESSION_LIFETIME_SECONDS = 7200.0  # 2 hours absolute session lifetime
MAX_TOKEN_LIFETIME_SECONDS = 7200.0    # 2 hours absolute token lifetime
IDLE_TIMEOUT_SECONDS = 900.0           # 15 minutes sliding idle window
MAX_ALLOWED_FUTURE_SKEW = 30.0         # 30 seconds max clock skew
MIN_SECRET_LENGTH_BYTES = 32           # 256 bits minimum secret length
DEFAULT_PERSISTENT_DB = "viva_auth_sessions.db"


class AuthErrorCode:
    INVALID_FORMAT = "INVALID_TOKEN_FORMAT"
    INVALID_SIGNATURE = "INVALID_SIGNATURE"
    TOKEN_FUTURE_SKEW = "TOKEN_FUTURE_SKEW_REJECTED"
    TOKEN_LIFETIME_EXPIRED = "TOKEN_LIFETIME_EXPIRED"
    SESSION_ID_MISMATCH = "SESSION_ID_MISMATCH"
    SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
    SESSION_EXPIRED_IDLE_TIMEOUT = "SESSION_EXPIRED_IDLE_TIMEOUT"
    SESSION_EXPIRED_ABSOLUTE_LIFETIME = "SESSION_EXPIRED_ABSOLUTE_LIFETIME"
    NONCE_ALREADY_CONSUMED = "NONCE_ALREADY_CONSUMED"
    CLOCK_ROLLBACK_DETECTED = "CLOCK_ROLLBACK_DETECTED"
    SESSION_INTEGRITY_ERROR = "SESSION_INTEGRITY_ERROR"


class AuthException(Exception):
    def __init__(self, status_code: int, error_code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message


class AuthSessionManager:
    def __init__(
        self,
        db_path: Optional[str] = None,
        secret: Optional[bytes] = None,
        clock_fn: Optional[Callable[[], float]] = None
    ):
        if secret is not None:
            if not isinstance(secret, (bytes, bytearray)) or len(secret) < MIN_SECRET_LENGTH_BYTES:
                raise ValueError(
                    f"FAIL_CLOSED: Explicit signing secret must be at least {MIN_SECRET_LENGTH_BYTES} bytes."
                )
            self.secret = bytes(secret)
        else:
            env_secret = os.getenv("VIVA_HMAC_SECRET")
            if not env_secret or len(env_secret.encode("utf-8")) < MIN_SECRET_LENGTH_BYTES:
                raise ValueError(
                    f"FAIL_CLOSED: VIVA_HMAC_SECRET environment variable is missing or shorter than "
                    f"{MIN_SECRET_LENGTH_BYTES} bytes. A high-entropy cryptographic secret is mandatory."
                )
            self.secret = env_secret.encode("utf-8")

        self.db_path = db_path or os.getenv("VIVA_SESSION_DB_PATH", DEFAULT_PERSISTENT_DB)
        self.clock_fn = clock_fn or time.time
        self.lock = threading.Lock()
        self._is_closed = False
        self.conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_db()

    def _check_closed(self):
        if self._is_closed:
            raise RuntimeError("AuthSessionManager is closed and cannot perform database operations.")

    def _init_db(self):
        with self.lock:
            self._check_closed()
            with self.conn:
                self.conn.execute("PRAGMA journal_mode = WAL;")
                self.conn.execute("PRAGMA synchronous = NORMAL;")
                self.conn.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    scenario_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    last_activity REAL NOT NULL,
                    current_turn INTEGER NOT NULL DEFAULT 1
                );
                """)
                self.conn.execute("""
                CREATE TABLE IF NOT EXISTS consumed_nonces (
                    session_id TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    consumed_at REAL NOT NULL,
                    PRIMARY KEY (session_id, nonce)
                );
                """)
                self.conn.execute("CREATE INDEX IF NOT EXISTS idx_nonces_consumed ON consumed_nonces (consumed_at);")

    def clear(self):
        with self.lock:
            self._check_closed()
            with self.conn:
                self.conn.execute("DELETE FROM sessions")
                self.conn.execute("DELETE FROM consumed_nonces")

    def create_session(self, scenario_id: str = "HERNIA_VIVA_01") -> Tuple[str, str]:
        with self.lock:
            self._check_closed()
            now = self.clock_fn()
            if type(now) is bool or not isinstance(now, (int, float)) or not math.isfinite(now) or now <= 0:
                raise AuthException(500, "INTERNAL_CLOCK_ERROR", "System clock returned non-finite timestamp.")

            session_id = str(uuid.uuid4())
            now_int = int(now)
            nonce = secrets.token_hex(32)
            payload = f"{session_id}.{now_int}.{nonce}"
            sig = hmac.new(self.secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
            token = f"{payload}.{sig}"

            # Atomic commit: insert session row together with verified initial state
            with self.conn:
                self.conn.execute("""
                    INSERT INTO sessions (session_id, scenario_id, created_at, last_activity, current_turn)
                    VALUES (?, ?, ?, ?, 1)
                """, (session_id, scenario_id, now, now))
            return session_id, token

    def issue_token(self, session_id: str) -> str:
        with self.lock:
            self._check_closed()
            now = self.clock_fn()
            if type(now) is bool or not isinstance(now, (int, float)) or not math.isfinite(now) or now <= 0:
                raise AuthException(500, "INTERNAL_CLOCK_ERROR", "System clock returned non-finite timestamp.")

            cursor = self.conn.cursor()
            cursor.execute("SELECT session_id, created_at, last_activity FROM sessions WHERE session_id = ?", (session_id,))
            row = cursor.fetchone()
            if not row:
                raise AuthException(
                    410,
                    AuthErrorCode.SESSION_NOT_FOUND,
                    f"Cannot issue token: session '{session_id}' not found."
                )

            created_at = row["created_at"]
            last_activity = row["last_activity"]

            # Integrity check on session timestamps
            if (
                type(created_at) is bool
                or not isinstance(created_at, (int, float))
                or not math.isfinite(created_at)
                or created_at <= 0
                or type(last_activity) is bool
                or not isinstance(last_activity, (int, float))
                or not math.isfinite(last_activity)
                or last_activity <= 0
            ):
                raise AuthException(500, AuthErrorCode.SESSION_INTEGRITY_ERROR, "Corrupted session timestamps in database.")

            # Clock rollback guard
            if now < created_at or now < last_activity:
                raise AuthException(
                    401,
                    AuthErrorCode.CLOCK_ROLLBACK_DETECTED,
                    f"System clock rollback detected: current time ({now}) is prior to session timestamps."
                )

            # Check absolute lifetime (2 hours)
            if now - created_at > MAX_SESSION_LIFETIME_SECONDS:
                with self.conn:
                    self.conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
                raise AuthException(
                    410,
                    AuthErrorCode.SESSION_EXPIRED_ABSOLUTE_LIFETIME,
                    "Session terminated due to 2-hour absolute lifetime expiration."
                )

            # Check sliding idle timeout (15 minutes)
            if now - last_activity > IDLE_TIMEOUT_SECONDS:
                with self.conn:
                    self.conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
                raise AuthException(
                    410,
                    AuthErrorCode.SESSION_EXPIRED_IDLE_TIMEOUT,
                    "Session terminated due to 15-minute inactivity timeout."
                )

            now_int = int(now)
            nonce = secrets.token_hex(32)
            payload = f"{session_id}.{now_int}.{nonce}"
            sig = hmac.new(self.secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
            return f"{payload}.{sig}"

    def verify_and_consume_request(
        self,
        token_str: str,
        requested_session_id: str
    ) -> dict:
        with self.lock:
            self._check_closed()
            now = self.clock_fn()
            if type(now) is bool or not isinstance(now, (int, float)) or not math.isfinite(now) or now <= 0:
                raise AuthException(500, "INTERNAL_CLOCK_ERROR", "System clock returned non-finite timestamp.")

            parts = token_str.split(".")
            if len(parts) != 4:
                raise AuthException(401, AuthErrorCode.INVALID_FORMAT, "Malformed bearer token format.")

            token_session_id, issued_at_str, nonce, signature = parts

            # 1. Nonce validation: exact 64 hex characters (256-bit entropy)
            if len(nonce) != 64 or not all(c in "0123456789abcdefABCDEF" for c in nonce):
                raise AuthException(
                    401,
                    AuthErrorCode.INVALID_FORMAT,
                    "Token nonce must provide 256-bit entropy (64 valid hexadecimal characters)."
                )

            # 2. Signature verification (constant time)
            payload = f"{token_session_id}.{issued_at_str}.{nonce}"
            expected_sig = hmac.new(self.secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected_sig):
                raise AuthException(401, AuthErrorCode.INVALID_SIGNATURE, "HMAC signature verification failed.")

            # 3. Canonical integer timestamp verification: strictly ASCII digits only
            if not issued_at_str.isascii() or not issued_at_str.isdigit():
                raise AuthException(
                    401,
                    AuthErrorCode.INVALID_FORMAT,
                    "Token timestamp must consist of canonical positive integer digits."
                )

            issued_at = int(issued_at_str)

            if issued_at > now + MAX_ALLOWED_FUTURE_SKEW:
                raise AuthException(401, AuthErrorCode.TOKEN_FUTURE_SKEW, f"Token timestamp {issued_at} exceeds max allowable future skew.")

            if now - issued_at > MAX_TOKEN_LIFETIME_SECONDS:
                raise AuthException(401, AuthErrorCode.TOKEN_LIFETIME_EXPIRED, "Token has exceeded maximum absolute lifetime.")

            # 4. Session ID URI path binding check
            if token_session_id != requested_session_id:
                raise AuthException(403, AuthErrorCode.SESSION_ID_MISMATCH, "Token session ID does not match request session URI.")

            # 5. Database lookup, expiration verification & atomic nonce consumption
            expired_error: Optional[AuthException] = None

            cursor = self.conn.cursor()
            cursor.execute("SELECT session_id, scenario_id, created_at, last_activity, current_turn FROM sessions WHERE session_id = ?", (requested_session_id,))
            sess = cursor.fetchone()

            if not sess:
                raise AuthException(
                    410,
                    AuthErrorCode.SESSION_NOT_FOUND,
                    "The examination session is no longer active. In-memory session state is ephemeral. Please initiate a new examination drill."
                )

            created_at = sess["created_at"]
            last_activity = sess["last_activity"]

            # Validate database integrity of timestamps
            if (
                type(created_at) is bool
                or not isinstance(created_at, (int, float))
                or not math.isfinite(created_at)
                or created_at <= 0
                or type(last_activity) is bool
                or not isinstance(last_activity, (int, float))
                or not math.isfinite(last_activity)
                or last_activity <= 0
            ):
                raise AuthException(
                    500,
                    AuthErrorCode.SESSION_INTEGRITY_ERROR,
                    "Corrupted or non-finite session timestamps detected in database."
                )

            # Clock rollback guard
            if now < created_at or now < last_activity:
                raise AuthException(
                    401,
                    AuthErrorCode.CLOCK_ROLLBACK_DETECTED,
                    f"System clock rollback detected: current time ({now}) is prior to session timestamps."
                )

            # Check absolute session lifetime (2 hours)
            if now - created_at > MAX_SESSION_LIFETIME_SECONDS:
                cursor.execute("DELETE FROM sessions WHERE session_id = ?", (requested_session_id,))
                self.conn.commit()
                expired_error = AuthException(
                    410,
                    AuthErrorCode.SESSION_EXPIRED_ABSOLUTE_LIFETIME,
                    "Session terminated due to 2-hour absolute session lifetime expiration."
                )

            # Check sliding idle timeout (15 minutes)
            elif now - last_activity > IDLE_TIMEOUT_SECONDS:
                cursor.execute("DELETE FROM sessions WHERE session_id = ?", (requested_session_id,))
                self.conn.commit()
                expired_error = AuthException(
                    410,
                    AuthErrorCode.SESSION_EXPIRED_IDLE_TIMEOUT,
                    "Session terminated due to 15-minute inactivity timeout."
                )

            if expired_error is not None:
                raise expired_error

            # Atomic nonce insert check (UNIQUE constraint for replay protection)
            try:
                cursor.execute(
                    "INSERT INTO consumed_nonces (session_id, nonce, consumed_at) VALUES (?, ?, ?)",
                    (requested_session_id, nonce, now)
                )
                # Slide idle activity window
                cursor.execute(
                    "UPDATE sessions SET last_activity = ? WHERE session_id = ?",
                    (now, requested_session_id)
                )
                self.conn.commit()
            except sqlite3.IntegrityError:
                self.conn.rollback()
                raise AuthException(
                    409,
                    AuthErrorCode.NONCE_ALREADY_CONSUMED,
                    "Token nonce has already been consumed. Replay rejected."
                )

            return dict(sess)

    def cleanup_expired_nonces(self) -> int:
        """C-05 / Nonce retention policy: cleans up consumed nonce records older than 2 hours using internal trusted clock."""
        with self.lock:
            self._check_closed()
            now = self.clock_fn()
            if type(now) is bool or not isinstance(now, (int, float)) or not math.isfinite(now) or now <= 0:
                raise ValueError(f"CRITICAL: Non-finite internal clock timestamp '{now}' in nonce cleanup")
            cutoff = now - (MAX_SESSION_LIFETIME_SECONDS + MAX_ALLOWED_FUTURE_SKEW)
            with self.conn:
                cursor = self.conn.cursor()
                cursor.execute("DELETE FROM consumed_nonces WHERE consumed_at < ?", (cutoff,))
                self.conn.commit()
                return cursor.rowcount

    def close(self):
        with self.lock:
            self._is_closed = True
            try:
                self.conn.close()
            except Exception:
                pass
