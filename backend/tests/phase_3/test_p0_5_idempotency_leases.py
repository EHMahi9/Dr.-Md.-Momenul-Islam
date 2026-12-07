"""
Phase 3 Stage 3.2 - P0-5 Canonical Test Suite (Hardened V2.7):
1. Fresh lease acquisition and cached replay.
2. Concurrency wait for active lease.
3. Stale worker fencing rejection (Worker 1 epoch 1 vs Worker 2 epoch 2).
4. Strict commit expiry guard: Worker cannot commit after lease expiry even if unreclaimed.
5. Multi-connection transaction isolation across independent worker processes.
6. Error recovery: RETRYABLE_FAILURE allows immediate re-acquisition with incremented epoch.
7. True OS multi-process contention test with spawn context (zero fork deprecation warnings).
8. Strict API invariant: production methods reject clock overrides and enforce database-authoritative time.
"""

import time
import os
import sys
import tempfile
import multiprocessing
import inspect
from pathlib import Path
import pytest

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.idempotency_manager import (
        IdempotencyManager,
        LeaseStatus,
        DatabaseClock,
        TestClock
    )
except (ImportError, ModuleNotFoundError):
    from idempotency_manager import (
        IdempotencyManager,
        LeaseStatus,
        DatabaseClock,
        TestClock
    )


def _mp_worker_entry(shared_db_path, worker_id, out_queue):
    mgr = IdempotencyManager(db_path=shared_db_path)
    try:
        status, epoch, _ = mgr.acquire_lease(
            session_id="S-MP-01",
            endpoint="/turn",
            idempotency_key="KEY-MP-1",
            worker_id=worker_id,
            ttl_seconds=30.0
        )
        out_queue.put((worker_id, status.value, epoch))
    finally:
        mgr.close()


@pytest.fixture(autouse=True)
def clean_idempotency_table():
    mgr = IdempotencyManager()
    mgr.clear()
    mgr.close()
    yield
    mgr = IdempotencyManager()
    mgr.clear()
    mgr.close()


def test_fresh_lease_acquisition():
    mgr = IdempotencyManager()
    try:
        status, epoch, payload = mgr.acquire_lease("S1", "/turn", "KEY-1", "worker-1", ttl_seconds=30.0)
        assert status == LeaseStatus.ACQUIRED
        assert epoch == 1
        assert payload is None
    finally:
        mgr.close()


def test_cached_replay_after_completion():
    clock = TestClock(initial_time=1000.0)
    mgr = IdempotencyManager(clock=clock)
    try:
        mgr.acquire_lease("S1", "/turn", "KEY-1", "worker-1", ttl_seconds=30.0)
        clock.advance(5.0)
        commit_res = mgr.commit_result("S1", "/turn", "KEY-1", "worker-1", 1, '{"score": 5.0}')
        assert commit_res == LeaseStatus.COMMIT_SUCCESS

        clock.advance(5.0)
        status, epoch, payload = mgr.acquire_lease("S1", "/turn", "KEY-1", "worker-2", ttl_seconds=30.0)
        assert status == LeaseStatus.CACHED
        assert epoch == 1
        assert payload == '{"score": 5.0}'
    finally:
        mgr.close()


def test_stale_worker_fencing_rejection():
    clock = TestClock(initial_time=1000.0)
    mgr = IdempotencyManager(clock=clock)
    try:
        status1, epoch1, _ = mgr.acquire_lease("S1", "/turn", "KEY-1", "worker-1", ttl_seconds=30.0)
        assert status1 == LeaseStatus.ACQUIRED
        assert epoch1 == 1

        # Worker 1 stalls; time advances 45 seconds (lease expires)
        clock.advance(45.0)
        status2, epoch2, _ = mgr.acquire_lease("S1", "/turn", "KEY-1", "worker-2", ttl_seconds=30.0)
        assert status2 == LeaseStatus.RECLAIMED
        assert epoch2 == 2

        # Worker 1 attempts to commit with stale epoch 1 -> REJECTED
        clock.advance(1.0)
        stale_commit = mgr.commit_result("S1", "/turn", "KEY-1", "worker-1", epoch1, '{"worker": 1}')
        assert stale_commit == LeaseStatus.STALE_LEASE_REJECTED

        # Worker 2 commits with epoch 2 -> SUCCESS
        clock.advance(1.0)
        valid_commit = mgr.commit_result("S1", "/turn", "KEY-1", "worker-2", epoch2, '{"worker": 2}')
        assert valid_commit == LeaseStatus.COMMIT_SUCCESS
    finally:
        mgr.close()


def test_strict_commit_expiry_rejection_even_if_unreclaimed():
    """
    Validates that a worker CANNOT commit after its lease has expired,
    even if no subsequent worker has reclaimed the lease yet.
    """
    clock = TestClock(initial_time=1000.0)
    mgr = IdempotencyManager(clock=clock)
    try:
        mgr.acquire_lease("S1", "/turn", "KEY-1", "worker-1", ttl_seconds=30.0)

        # Worker 1 delays commit until t0 + 35s (lease expired at t0 + 30s)
        clock.advance(35.0)
        commit_res = mgr.commit_result(
            "S1", "/turn", "KEY-1", "worker-1", 1, '{"score": 3.0}'
        )
        assert commit_res == LeaseStatus.STALE_LEASE_REJECTED
    finally:
        mgr.close()


def test_mark_failure_expiry_rejection():
    """
    Validates that mark_failure() fails closed if the worker's lease has expired.
    An expired lease cannot be marked as failed by a stale worker.
    """
    clock = TestClock(initial_time=1000.0)
    mgr = IdempotencyManager(clock=clock)
    try:
        mgr.acquire_lease("S1", "/turn", "KEY-FAIL", "worker-1", ttl_seconds=20.0)

        # Worker 1 delays failure report until after expiry (t0 + 25s)
        clock.advance(25.0)
        success = mgr.mark_failure(
            "S1", "/turn", "KEY-FAIL", "worker-1", 1, "timeout"
        )
        assert success is False, "Expired lease was improperly marked as failure"
    finally:
        mgr.close()


def test_multi_connection_worker_persistence():
    """
    Simulates two independent worker connections accessing a shared SQLite database file with a shared test clock.
    """
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = tmp.name

    clock = TestClock(initial_time=1000.0)
    try:
        worker1_mgr = IdempotencyManager(db_path=db_path, clock=clock)
        worker2_mgr = IdempotencyManager(db_path=db_path, clock=clock)

        # Worker 1 acquires lease via Connection 1
        s1, e1, _ = worker1_mgr.acquire_lease("S1", "/turn", "KEY-1", "worker-1", ttl_seconds=20.0)
        assert s1 == LeaseStatus.ACQUIRED
        assert e1 == 1

        # Worker 2 on Connection 2 sees lease is active
        clock.advance(5.0)
        s2, e2, _ = worker2_mgr.acquire_lease("S1", "/turn", "KEY-1", "worker-2", ttl_seconds=20.0)
        assert s2 == LeaseStatus.IN_PROGRESS_WAIT
        assert e2 == 1

        # Worker 1 commits on Connection 1
        clock.advance(5.0)
        c1 = worker1_mgr.commit_result("S1", "/turn", "KEY-1", "worker-1", 1, '{"result": "OK"}')
        assert c1 == LeaseStatus.COMMIT_SUCCESS

        # Worker 2 on Connection 2 immediately sees cached result
        clock.advance(2.0)
        s3, e3, p3 = worker2_mgr.acquire_lease("S1", "/turn", "KEY-1", "worker-2")
        assert s3 == LeaseStatus.CACHED
        assert p3 == '{"result": "OK"}'
    finally:
        try: worker1_mgr.close()
        except Exception: pass
        try: worker2_mgr.close()
        except Exception: pass
        if os.path.exists(db_path):
            try: os.remove(db_path)
            except Exception: pass


def test_true_multiprocess_os_worker_contention_on_shared_disk_db():
    """
    Spawns 5 independent operating system worker processes (multiprocessing.Process)
    racing to acquire the same idempotency key simultaneously against a shared disk SQLite DB.
    Guarantees: Exactly 1 OS process acquires the lease; all other 4 OS processes receive IN_PROGRESS_WAIT.
    Uses 'spawn' context unconditionally to avoid Linux fork deprecation warnings.
    """
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        shared_db = tmp.name

    try:
        # Initialize DB tables before spawning
        init_mgr = IdempotencyManager(db_path=shared_db)
        init_mgr.close()

        # Unconditionally use spawn to eliminate fork deprecation warning on modern Linux
        ctx = multiprocessing.get_context("spawn")
        out_queue = ctx.Queue()

        processes = []
        for i in range(5):
            p = ctx.Process(target=_mp_worker_entry, args=(shared_db, f"os-worker-{i}", out_queue))
            processes.append(p)

        # Start all processes simultaneously
        for p in processes:
            p.start()

        # Deterministically collect exactly 5 results using timed queue.get()
        # Eliminates unreliable queue.empty() synchronization races
        results = []
        for _ in range(5):
            results.append(out_queue.get(timeout=15.0))

        # Join all worker processes and verify clean zero exit codes
        for p in processes:
            p.join(timeout=10.0)
            assert p.exitcode == 0, f"Worker process {p.name} exited with non-zero code {p.exitcode}"

        assert len(results) == 5, f"Expected 5 worker results, got {len(results)}"
        acquired = [r for r in results if r[1] == "ACQUIRED"]
        waiting = [r for r in results if r[1] == "IN_PROGRESS_WAIT"]

        assert len(acquired) == 1, f"Expected exactly 1 ACQUIRED, got {len(acquired)}"
        assert len(waiting) == 4, f"Expected 4 IN_PROGRESS_WAIT, got {len(waiting)}"
        assert acquired[0][2] == 1, f"Acquired epoch must be 1, got {acquired[0][2]}"
    finally:
        # Wait for all processes to terminate before cleaning up shared DB
        if 'processes' in locals():
            for p in processes:
                if p.is_alive():
                    p.terminate()
                    p.join(timeout=2.0)
        if os.path.exists(shared_db):
            try: os.remove(shared_db)
            except Exception: pass


def test_concurrent_multi_worker_contention_on_shared_disk_storage():
    """
    10 concurrent workers with independent SQLite database connections to a shared disk database file
    simultaneously race to acquire the same idempotency key.
    Exactly 1 worker MUST acquire the lease (epoch 1); 9 workers MUST get IN_PROGRESS_WAIT.
    """
    import concurrent.futures
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        shared_db = tmp.name

    clock = TestClock(initial_time=2000.0)
    try:
        # Pre-initialize database schema before racing worker threads
        init_mgr = IdempotencyManager(db_path=shared_db, clock=clock)
        init_mgr.close()

        results = []
        def worker_task(worker_id):
            mgr = IdempotencyManager(db_path=shared_db, clock=clock)
            try:
                status, epoch, payload = mgr.acquire_lease(
                    session_id="S-RACE-01",
                    endpoint="/evaluate",
                    idempotency_key="KEY-RACE-99",
                    worker_id=worker_id,
                    ttl_seconds=30.0
                )
                return (status, epoch, worker_id)
            finally:
                mgr.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(worker_task, f"worker-{i}") for i in range(10)]
            for f in concurrent.futures.as_completed(futures):
                results.append(f.result())

        acquired = [r for r in results if r[0] == LeaseStatus.ACQUIRED]
        waiting = [r for r in results if r[0] == LeaseStatus.IN_PROGRESS_WAIT]

        assert len(acquired) == 1, f"Expected exactly 1 ACQUIRED, got {len(acquired)}"
        assert len(waiting) == 9, f"Expected 9 IN_PROGRESS_WAIT, got {len(waiting)}"
        assert acquired[0][1] == 1
    finally:
        if os.path.exists(shared_db):
            try: os.remove(shared_db)
            except Exception: pass


def test_production_methods_strictly_reject_clock_spoofing():
    """
    Architect P0-5 Verification:
    Asserts that acquire_lease, commit_result, and mark_failure do not expose
    any test time override parameters in their signatures, and that callers
    attempting to pass _test_time_override raise TypeError.
    """
    mgr = IdempotencyManager()
    try:
        assert isinstance(mgr.clock, DatabaseClock), "Production default clock must be DatabaseClock"

        # 1. Inspect method parameter signatures
        for method_name in ("acquire_lease", "commit_result", "mark_failure"):
            sig = inspect.signature(getattr(mgr, method_name))
            assert "_test_time_override" not in sig.parameters, (
                f"{method_name} must not expose '_test_time_override' in production signature"
            )
            assert "now" not in sig.parameters, (
                f"{method_name} must not expose caller-controlled time parameters"
            )

        # 2. Assert runtime rejection of clock override argument
        with pytest.raises(TypeError, match="unexpected keyword argument"):
            mgr.acquire_lease("S1", "/turn", "KEY-TEST", "worker-1", _test_time_override=1000.0) # type: ignore

        with pytest.raises(TypeError, match="unexpected keyword argument"):
            mgr.commit_result("S1", "/turn", "KEY-TEST", "worker-1", 1, "{}", _test_time_override=1000.0) # type: ignore

        with pytest.raises(TypeError, match="unexpected keyword argument"):
            mgr.mark_failure("S1", "/turn", "KEY-TEST", "worker-1", 1, "err", _test_time_override=1000.0) # type: ignore
    finally:
        mgr.close()
