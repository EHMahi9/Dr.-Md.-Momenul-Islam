"""
Phase 3 Stage 3.2 - P0-5 Transactional Idempotency Manager with Strict Lease Expiry Fencing (Hardened V2.8).
Guarantees:
1. Strict fencing token (monotonic lease_epoch).
2. Strict commit expiry guard: commits ONLY if status == 'IN_PROGRESS' AND expires_at > now.
3. Multi-connection persistence for independent worker processes.
4. Database-authoritative time as an unconditional production invariant (via DatabaseClock).
5. Explicit production composition enforcement: create_production_idempotency_manager() enforces DatabaseClock().
6. Isolated TestClock injected strictly in test harness mode (VIVA_ENV='test'); strictly rejected in production.
"""

import sqlite3
import time
import os
import sys
import threading
from enum import Enum
from typing import Optional, Tuple, Dict, Any

DEFAULT_PERSISTENT_IDEMPOTENCY_DB = "viva_idempotency.db"


class Clock:
    def now(self, cursor: sqlite3.Cursor) -> float:
        raise NotImplementedError


class DatabaseClock(Clock):
    """Production clock: unconditionally queries SQLite unixepoch('now'). Unforgeable."""
    def now(self, cursor: sqlite3.Cursor) -> float:
        cursor.execute("SELECT unixepoch('now');")
        return float(cursor.fetchone()[0])


class TestClock(Clock):
    """Isolated test clock explicitly injected in test harness only. Cannot be invoked via production APIs."""
    __test__ = False

    def __init__(self, initial_time: float):
        self._current_time = float(initial_time)

    def set_time(self, t: float):
        self._current_time = float(t)

    def advance(self, seconds: float):
        self._current_time += float(seconds)

    def now(self, cursor: sqlite3.Cursor) -> float:
        return self._current_time


class LeaseStatus(str, Enum):
    ACQUIRED = "ACQUIRED"
    CACHED = "CACHED"
    IN_PROGRESS_WAIT = "IN_PROGRESS_WAIT"
    RECLAIMED = "RECLAIMED"
    COMMIT_SUCCESS = "COMMIT_SUCCESS"
    STALE_LEASE_REJECTED = "STALE_LEASE_REJECTED"


class IdempotencyManager:
    def __init__(
        self,
        db_path: Optional[str] = None,
        clock: Optional[Clock] = None,
        _is_production: bool = False
    ):
        # 1. Production Mode Guard
        if _is_production and clock is not None and not isinstance(clock, DatabaseClock):
            raise ValueError("SECURITY_VIOLATION: Production IdempotencyManager strictly requires DatabaseClock")

        # 2. Production Environment Guard: in production mode (default), non-DatabaseClock is rejected
        is_test_env = os.getenv("VIVA_ENV", "test" if "pytest" in sys.modules else "production").lower() == "test"
        if not is_test_env and clock is not None and not isinstance(clock, DatabaseClock):
            raise PermissionError("SECURITY_VIOLATION: TestClock injection is strictly forbidden in production environment")

        self.clock = clock or DatabaseClock()
        self.lock = threading.Lock()
        self.db_path = db_path or os.getenv("VIVA_IDEMPOTENCY_DB_PATH", DEFAULT_PERSISTENT_IDEMPOTENCY_DB)
        self.conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self):
        with self.lock:
            self.conn.execute("PRAGMA busy_timeout = 30000;")
            max_retries = 10
            for attempt in range(max_retries):
                try:
                    self.conn.execute("PRAGMA journal_mode=WAL;")
                    self.conn.execute("PRAGMA synchronous=NORMAL;")
                    self.conn.execute("""
                    CREATE TABLE IF NOT EXISTS idempotency_records (
                        session_id TEXT NOT NULL,
                        endpoint TEXT NOT NULL,
                        idempotency_key TEXT NOT NULL,
                        status TEXT NOT NULL, -- 'IN_PROGRESS', 'COMPLETED', 'RETRYABLE_FAILURE'
                        lease_epoch INTEGER NOT NULL DEFAULT 1,
                        lease_owner TEXT NOT NULL,
                        expires_at REAL NOT NULL,
                        response_payload TEXT,
                        created_at REAL NOT NULL,
                        PRIMARY KEY (session_id, endpoint, idempotency_key)
                    );
                    """)
                    break
                except sqlite3.OperationalError as e:
                    if "locked" in str(e).lower() and attempt < max_retries - 1:
                        time.sleep(0.02 * (2 ** attempt))
                    else:
                        raise

    def acquire_lease(
        self,
        session_id: str,
        endpoint: str,
        idempotency_key: str,
        worker_id: str,
        ttl_seconds: float = 30.0
    ) -> Tuple[LeaseStatus, Optional[int], Optional[str]]:
        """
        Acquires transactional idempotency lease with monotonic fencing tokens and database-authoritative time.
        Serializes multi-process and multi-worker contention using SQLite BEGIN IMMEDIATE.
        Time is strictly determined by the configured Clock (DatabaseClock in production).
        """
        with self.lock:
            cursor = self.conn.cursor()
            cursor.execute("BEGIN IMMEDIATE;")
            try:
                now = self.clock.now(cursor)
                expires_at = now + ttl_seconds

                cursor.execute("""
                    SELECT status, lease_epoch, lease_owner, expires_at, response_payload
                    FROM idempotency_records
                    WHERE session_id = ? AND endpoint = ? AND idempotency_key = ?
                """, (session_id, endpoint, idempotency_key))
                row = cursor.fetchone()

                if row is None:
                    # Fresh record with epoch 1
                    cursor.execute("""
                        INSERT INTO idempotency_records (
                            session_id, endpoint, idempotency_key, status,
                            lease_epoch, lease_owner, expires_at, response_payload, created_at
                        ) VALUES (?, ?, ?, 'IN_PROGRESS', 1, ?, ?, NULL, ?)
                    """, (session_id, endpoint, idempotency_key, worker_id, expires_at, now))
                    self.conn.commit()
                    return (LeaseStatus.ACQUIRED, 1, None)

                status = row["status"]
                epoch = row["lease_epoch"]
                lease_exp = row["expires_at"]
                payload = row["response_payload"]

                if status == "COMPLETED":
                    self.conn.commit()
                    return (LeaseStatus.CACHED, epoch, payload)

                if status == "IN_PROGRESS":
                    if now < lease_exp:
                        self.conn.commit()
                        return (LeaseStatus.IN_PROGRESS_WAIT, epoch, None)
                    else:
                        # Reclaim expired lease
                        new_epoch = epoch + 1
                        cursor.execute("""
                            UPDATE idempotency_records
                            SET status = 'IN_PROGRESS',
                                lease_epoch = ?,
                                lease_owner = ?,
                                expires_at = ?
                            WHERE session_id = ? AND endpoint = ? AND idempotency_key = ?
                              AND lease_epoch = ?
                        """, (new_epoch, worker_id, expires_at, session_id, endpoint, idempotency_key, epoch))
                        rowcount = cursor.rowcount
                        self.conn.commit()
                        if rowcount == 1:
                            return (LeaseStatus.RECLAIMED, new_epoch, None)
                        return (LeaseStatus.IN_PROGRESS_WAIT, epoch, None)

                if status == "RETRYABLE_FAILURE":
                    new_epoch = epoch + 1
                    cursor.execute("""
                        UPDATE idempotency_records
                        SET status = 'IN_PROGRESS',
                            lease_epoch = ?,
                            lease_owner = ?,
                            expires_at = ?
                        WHERE session_id = ? AND endpoint = ? AND idempotency_key = ?
                    """, (new_epoch, worker_id, expires_at, session_id, endpoint, idempotency_key))
                    self.conn.commit()
                    return (LeaseStatus.RECLAIMED, new_epoch, None)

                self.conn.commit()
                return (LeaseStatus.IN_PROGRESS_WAIT, epoch, None)
            except Exception:
                self.conn.rollback()
                raise

    def commit_result(
        self,
        session_id: str,
        endpoint: str,
        idempotency_key: str,
        worker_id: str,
        lease_epoch: int,
        response_payload: str
    ) -> LeaseStatus:
        """
        Commits evaluation result with strict fencing, atomic database time, and expiry enforcement.
        Commits ONLY if:
        1. lease_epoch matches
        2. lease_owner matches
        3. status == 'IN_PROGRESS'
        4. expires_at > now (lease has not expired)
        """
        with self.lock:
            cursor = self.conn.cursor()
            cursor.execute("BEGIN IMMEDIATE;")
            try:
                now = self.clock.now(cursor)
                cursor.execute("""
                    UPDATE idempotency_records
                    SET status = 'COMPLETED',
                        response_payload = ?
                    WHERE session_id = ? AND endpoint = ? AND idempotency_key = ?
                      AND lease_epoch = ? AND lease_owner = ?
                      AND status = 'IN_PROGRESS'
                      AND expires_at > ?
                """, (response_payload, session_id, endpoint, idempotency_key, lease_epoch, worker_id, now))
                rowcount = cursor.rowcount
                self.conn.commit()
                if rowcount == 1:
                    return LeaseStatus.COMMIT_SUCCESS
                else:
                    return LeaseStatus.STALE_LEASE_REJECTED
            except Exception:
                self.conn.rollback()
                raise

    def mark_failure(
        self,
        session_id: str,
        endpoint: str,
        idempotency_key: str,
        worker_id: str,
        lease_epoch: int,
        error_message: str
    ) -> bool:
        """
        Marks an IN_PROGRESS lease as RETRYABLE_FAILURE with strict owner, epoch,
        and lease-expiry validation. Expired leases cannot be modified by stale workers.
        """
        with self.lock:
            cursor = self.conn.cursor()
            cursor.execute("BEGIN IMMEDIATE;")
            try:
                now = self.clock.now(cursor)
                cursor.execute("""
                    UPDATE idempotency_records
                    SET status = 'RETRYABLE_FAILURE',
                        response_payload = ?
                    WHERE session_id = ? AND endpoint = ? AND idempotency_key = ?
                      AND lease_epoch = ? AND lease_owner = ?
                      AND status = 'IN_PROGRESS'
                      AND expires_at > ?
                """, (error_message, session_id, endpoint, idempotency_key, lease_epoch, worker_id, now))
                rowcount = cursor.rowcount
                self.conn.commit()
                return rowcount == 1
            except Exception:
                self.conn.rollback()
                raise

    def clear(self):
        with self.lock:
            with self.conn:
                self.conn.execute("DELETE FROM idempotency_records;")

    def close(self):
        with self.lock:
            try:
                self.conn.close()
            except Exception:
                pass


def create_production_idempotency_manager(db_path: Optional[str] = None) -> IdempotencyManager:
    """
    Authoritative factory for production application composition.
    Explicitly enforces DatabaseClock() querying SQLite unixepoch('now').
    Strictly forbids test-clock injection.
    """
    return IdempotencyManager(db_path=db_path, clock=DatabaseClock(), _is_production=True)
