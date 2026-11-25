import asyncio
from collections import OrderedDict, deque
import ipaddress
import logging
import math
import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, Callable, Deque, Dict, FrozenSet, List, Optional, Tuple
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from app.core.auth import verify_candidate_token
from app.core.config import settings
from app.api.endpoints import router as api_router
from app.services.retrieval_service import get_retrieval_service

logger = logging.getLogger("dr_momenul_islam")

MAX_PAYLOAD_BYTES = 131072  # Strict 128 KiB limit (128 * 1024 bytes)
RATE_LIMIT_WINDOW_SECONDS = 60.0
RATE_LIMIT_PUBLIC_MAX_REQUESTS = 60
RATE_LIMIT_SESSION_MAX_REQUESTS = 60
RATE_LIMIT_IP_AGGREGATE_MAX_REQUESTS = 300
RATE_LIMIT_PROBE_MAX_REQUESTS = 300
RATE_LIMIT_MAX_TRACKED_KEYS = 10000


class _PayloadTooLargeError(Exception):
    """Internal control-flow signal raised by non-recursive ASGI receive wrapper on >128 KiB streams."""

    def __init__(self, observed_bytes: int, limit_bytes: int):
        self.observed_bytes = observed_bytes
        self.limit_bytes = limit_bytes
        super().__init__(f"Streamed payload {observed_bytes} exceeds {limit_bytes} bytes")


def _extract_payload_too_large(exc: BaseException) -> Optional[_PayloadTooLargeError]:
    """Unwraps _PayloadTooLargeError across __cause__, __context__, and BaseExceptionGroup."""
    seen: set[int] = set()
    stack: List[BaseException] = [exc]
    while stack:
        cur = stack.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        if isinstance(cur, _PayloadTooLargeError):
            return cur
        if getattr(cur, "__cause__", None) is not None:
            stack.append(cur.__cause__)
        if getattr(cur, "__context__", None) is not None:
            stack.append(cur.__context__)
        if isinstance(cur, BaseExceptionGroup):
            stack.extend(cur.exceptions)
    return None


def _validate_framing_headers(
    headers: List[Tuple[bytes, bytes]],
    max_body_bytes: int,
) -> Optional[JSONResponse]:
    """
    Strictly validates HTTP framing headers before body consumption:
    - Rejects duplicate Content-Length headers (`400 Bad Request`).
    - Rejects conflicting Content-Length + Transfer-Encoding (`400 Bad Request`).
    - Rejects non-chunked / invalid Transfer-Encoding (`400 Bad Request`).
    - Rejects non-ASCII, empty, negative, signed, float, or non-digit Content-Length (`400 Bad Request`).
    - Rejects declared Content-Length > max_body_bytes (`413 Payload Too Large`).
    """
    cl_values: List[bytes] = []
    te_values: List[bytes] = []
    for k, v in headers:
        lk = k.lower()
        if lk == b"content-length":
            cl_values.append(v)
        elif lk == b"transfer-encoding":
            te_values.append(v)

    if len(cl_values) > 1:
        return JSONResponse(
            status_code=400,
            content={"detail": "DUPLICATE_CONTENT_LENGTH_HEADER: Multiple Content-Length headers are prohibited."},
        )

    if cl_values and te_values:
        return JSONResponse(
            status_code=400,
            content={"detail": "CONFLICTING_LENGTH_AND_TRANSFER_ENCODING: Ambiguous HTTP framing rejected."},
        )

    if te_values:
        codings: List[str] = []
        for raw_te in te_values:
            if len(raw_te) > 128:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "INVALID_TRANSFER_ENCODING_HEADER: Transfer-Encoding header exceeds maximum length."},
                )
            try:
                te_str = raw_te.decode("ascii", errors="strict")
            except UnicodeDecodeError:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "INVALID_TRANSFER_ENCODING_HEADER: Non-ASCII Transfer-Encoding rejected."},
                )
            parts = [p.strip().lower() for p in te_str.split(",") if p.strip()]
            if not parts:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "INVALID_TRANSFER_ENCODING_HEADER: Empty Transfer-Encoding header rejected."},
                )
            codings.extend(parts)
        if codings != ["chunked"]:
            return JSONResponse(
                status_code=400,
                content={"detail": "UNSUPPORTED_TRANSFER_ENCODING: Only single 'chunked' encoding is accepted."},
            )

    if cl_values:
        if len(cl_values[0]) > 64:
            return JSONResponse(
                status_code=400,
                content={"detail": "INVALID_CONTENT_LENGTH_HEADER: Content-Length header exceeds maximum length."},
            )
        try:
            cl_raw = cl_values[0].decode("ascii", errors="strict").strip(" \t")
        except UnicodeDecodeError:
            return JSONResponse(
                status_code=400,
                content={"detail": "INVALID_CONTENT_LENGTH_HEADER: Non-ASCII Content-Length rejected."},
            )
        if not cl_raw or not (cl_raw.isascii() and cl_raw.isdigit()):
            return JSONResponse(
                status_code=400,
                content={"detail": "INVALID_CONTENT_LENGTH_HEADER: Content-Length must be a non-negative integer."},
            )
        if len(cl_raw) > 20:
            return JSONResponse(
                status_code=400,
                content={"detail": "INVALID_CONTENT_LENGTH_HEADER: Content-Length digit count exceeds 64-bit bound."},
            )
        try:
            declared_len = int(cl_raw)
        except (ValueError, OverflowError):
            return JSONResponse(
                status_code=400,
                content={"detail": "INVALID_CONTENT_LENGTH_HEADER: Unparseable integer Content-Length rejected."},
            )
        if declared_len > max_body_bytes:
            return JSONResponse(
                status_code=413,
                content={"detail": f"PAYLOAD_TOO_LARGE: Content-Length {declared_len} exceeds {max_body_bytes} byte (128 KiB) limit."},
            )

    return None


class RequestBodySizeLimitMiddleware:
    """
    Pure ASGI middleware enforcing strict HTTP framing rules and a hard 128 KiB payload limit.
    Captures the original ASGI `receive` callable directly (zero `request.receive()` recursion).

    Response Lifecycle Contract (P4-04):
    - Standard REST/FastAPI lifecycle (overflow before `http.response.start`): suppresses any
      downstream error-wrapper response (e.g., FastAPI `400` body-parse catch) and emits HTTP 413.
    - Post-response-start streaming handlers (where downstream already committed `http.response.start`
      before consuming request body): halts further body reads immediately by raising `_PayloadTooLargeError`
      and propagates the exception cleanly without emitting illegal duplicate `http.response.start` headers.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int = MAX_PAYLOAD_BYTES) -> None:
        if isinstance(max_body_bytes, bool) or not isinstance(max_body_bytes, int) or max_body_bytes <= 0:
            raise ValueError(f"max_body_bytes must be a positive integer, got {max_body_bytes!r}")
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        header_err = _validate_framing_headers(list(scope.get("headers") or ()), self.max_body_bytes)
        if header_err is not None:
            await header_err(scope, receive, send)
            return

        original_receive = receive
        accumulated_bytes = 0
        body_eof = False
        overflow_observed: Optional[int] = None
        response_started_before_overflow = False
        sent_413 = False

        def _make_413_response(observed: int) -> JSONResponse:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": (
                        f"PAYLOAD_TOO_LARGE: Streamed request body ({observed} bytes) "
                        f"exceeds {self.max_body_bytes} byte (128 KiB) limit."
                    )
                },
            )

        async def limited_receive() -> Message:
            nonlocal accumulated_bytes, body_eof, overflow_observed
            if overflow_observed is not None:
                raise _PayloadTooLargeError(overflow_observed, self.max_body_bytes)
            message = await original_receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                return message
            if msg_type == "http.request" and not body_eof:
                body_chunk = message.get("body", b"") or b""
                if not isinstance(body_chunk, (bytes, bytearray)):
                    overflow_observed = accumulated_bytes
                    raise _PayloadTooLargeError(overflow_observed, self.max_body_bytes)
                accumulated_bytes += len(body_chunk)
                if accumulated_bytes > self.max_body_bytes:
                    overflow_observed = accumulated_bytes
                    raise _PayloadTooLargeError(overflow_observed, self.max_body_bytes)
                if not message.get("more_body", False):
                    body_eof = True
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started_before_overflow, sent_413
            if overflow_observed is not None and not response_started_before_overflow:
                # Downstream (e.g., FastAPI get_request_handler) caught receive() error and tried to emit 400/500;
                # suppress masked response frames and emit authoritative HTTP 413 once.
                if not sent_413:
                    sent_413 = True
                    resp = _make_413_response(overflow_observed)
                    await resp(scope, original_receive, send)
                return
            if message.get("type") == "http.response.start":
                response_started_before_overflow = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except BaseException as exc:
            too_large = _extract_payload_too_large(exc)
            if too_large is not None or overflow_observed is not None:
                if not sent_413 and not response_started_before_overflow:
                    sent_413 = True
                    obs = too_large.observed_bytes if too_large is not None else int(overflow_observed or 0)
                    resp = _make_413_response(obs)
                    await resp(scope, original_receive, send)
                    return
                if sent_413:
                    return
            raise

        if overflow_observed is not None and not sent_413 and not response_started_before_overflow:
            sent_413 = True
            resp = _make_413_response(overflow_observed)
            await resp(scope, original_receive, send)


def _canonicalize_ip_token(raw_ip: str) -> str:
    """Canonicalizes IPv4, IPv6, and IPv4-mapped IPv6 addresses to compressed representation."""
    ip_obj = ipaddress.ip_address(raw_ip.strip())
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped.compressed
    return ip_obj.compressed


def _validate_positive_int(val: Any, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise ValueError(f"{name} must be a positive integer, got {val!r}")
    return val


class SlidingWindowRateLimiter:
    """
    Thread-safe, process-local sliding-window log rate limiter with LRU cardinality cap.

    ARCHITECTURE & DEPLOYMENT BOUNDARIES:
    - Algorithm: Sliding-window timestamp log per key using monotonic clock (`time.monotonic`).
      Clock reads and deque mutations occur atomically under `self._lock` to guarantee chronological order.
    - Storage: Process-local `OrderedDict[tuple, deque[float]]` guarded by `threading.Lock`,
      bounded to `max_keys` (LRU eviction) to prevent unbounded memory growth under IP/key cycling.
    - Multi-Worker Limitation: State is strictly per-worker process. Horizontally scaled or multi-worker
      deployments scale aggregate throughput by worker count N unless replaced by a shared Redis/DB store.
    - Proxy Trust: Client IP defaults to canonicalized direct TCP peer `scope["client"][0]`. `X-Forwarded-For`
      is strictly IGNORED unless direct peer IP belongs to configured `trusted_proxies`.
    - Failure Mode: Middleware fails CLOSED (`503 Service Unavailable`) if limiter evaluation raises.
    """

    def __init__(
        self,
        window_seconds: float = RATE_LIMIT_WINDOW_SECONDS,
        max_keys: int = RATE_LIMIT_MAX_TRACKED_KEYS,
        clock_fn: Callable[[], float] = time.monotonic,
        trusted_proxies: Optional[FrozenSet[str]] = None,
    ) -> None:
        if isinstance(window_seconds, bool) or not isinstance(window_seconds, (int, float)) or not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError(f"window_seconds must be a finite positive number, got {window_seconds!r}")
        self.window_seconds = float(window_seconds)
        self.max_keys = _validate_positive_int(max_keys, "max_keys")
        self.clock_fn = clock_fn
        raw_proxy_items = (
            trusted_proxies
            if trusted_proxies is not None
            else [p.strip() for p in os.environ.get("RATE_LIMIT_TRUSTED_PROXIES", "").split(",") if p.strip()]
        )
        self.trusted_proxies: FrozenSet[str] = frozenset(_canonicalize_ip_token(p) for p in raw_proxy_items)
        self._lock = threading.Lock()
        self._buckets: "OrderedDict[Tuple[Any, ...], Deque[float]]" = OrderedDict()

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def check_and_record(self, key: Tuple[Any, ...], max_requests: int) -> Tuple[bool, int, int]:
        _validate_positive_int(max_requests, "max_requests")
        with self._lock:
            # Synchronize clock read with deque update so multi-threaded timestamps stay strictly ordered.
            now = float(self.clock_fn())
            if not math.isfinite(now):
                raise RuntimeError("Rate limiter monotonic clock returned non-finite timestamp")
            cutoff = now - self.window_seconds

            q = self._buckets.get(key)
            if q is None:
                while len(self._buckets) >= self.max_keys:
                    self._buckets.popitem(last=False)
                q = deque()
                self._buckets[key] = q
            else:
                self._buckets.move_to_end(key)

            while q and q[0] <= cutoff:
                q.popleft()

            if len(q) >= max_requests:
                retry_after = max(1, math.ceil((q[0] + self.window_seconds) - now))
                return False, 0, retry_after

            q.append(now)
            remaining = max(0, max_requests - len(q))
            return True, remaining, 0


def _resolve_client_identity_ip(scope: Scope, trusted_proxies: FrozenSet[str]) -> str:
    client = scope.get("client")
    raw_peer = client[0] if isinstance(client, (tuple, list)) and client and isinstance(client[0], str) else "unknown"
    try:
        peer_ip = _canonicalize_ip_token(raw_peer)
    except ValueError:
        peer_ip = raw_peer

    if not trusted_proxies or peer_ip not in trusted_proxies:
        return peer_ip

    xff_vals: List[str] = []
    for k, v in scope.get("headers") or ():
        if k.lower() == b"x-forwarded-for":
            try:
                xff_vals.append(v.decode("ascii", errors="strict"))
            except UnicodeDecodeError:
                return peer_ip
    if not xff_vals:
        return peer_ip

    hops = [h.strip() for part in xff_vals for h in part.split(",") if h.strip()]
    for hop in reversed(hops):
        try:
            canon_hop = _canonicalize_ip_token(hop)
        except ValueError:
            return peer_ip
        if canon_hop not in trusted_proxies:
            return canon_hop
    return peer_ip


def _extract_verified_candidate_sub(scope: Scope) -> Optional[str]:
    """Extracts verified Bearer candidate `sub` for per-candidate bucket isolation without trusting forged tokens."""
    auth_val: Optional[str] = None
    for k, v in scope.get("headers") or ():
        if k.lower() == b"authorization":
            try:
                auth_val = v.decode("ascii", errors="strict")
            except UnicodeDecodeError:
                return None
            break
    if not auth_val:
        return None
    parts = auth_val.strip().split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    if not token:
        return None
    try:
        payload = verify_candidate_token(token, secret=None, required_scope="viva_candidate")
        sub = payload.get("sub")
        return sub if isinstance(sub, str) and sub.strip() else None
    except HTTPException:
        return None


global_rate_limiter = SlidingWindowRateLimiter()


def reset_global_rate_limiter() -> None:
    """Resets process-local rate limiter buckets (intended strictly for isolated test fixtures)."""
    global_rate_limiter.reset()


class SlidingWindowRateLimitMiddleware:
    """Pure ASGI rate-limiting middleware applying scoped sliding-window bounds with fail-closed 503 protection."""

    def __init__(
        self,
        app: ASGIApp,
        limiter: SlidingWindowRateLimiter = global_rate_limiter,
        public_max_requests: int = RATE_LIMIT_PUBLIC_MAX_REQUESTS,
        session_max_requests: int = RATE_LIMIT_SESSION_MAX_REQUESTS,
        ip_aggregate_max_requests: int = RATE_LIMIT_IP_AGGREGATE_MAX_REQUESTS,
        probe_max_requests: int = RATE_LIMIT_PROBE_MAX_REQUESTS,
    ) -> None:
        self.app = app
        self.limiter = limiter
        self.public_max_requests = _validate_positive_int(public_max_requests, "public_max_requests")
        self.session_max_requests = _validate_positive_int(session_max_requests, "session_max_requests")
        self.ip_aggregate_max_requests = _validate_positive_int(ip_aggregate_max_requests, "ip_aggregate_max_requests")
        self.probe_max_requests = _validate_positive_int(probe_max_requests, "probe_max_requests")

    def _evaluate_request(self, scope: Scope) -> Tuple[bool, int, int, int]:
        path = scope.get("path", "")
        client_ip = _resolve_client_identity_ip(scope, self.limiter.trusted_proxies)

        if path in (f"{settings.API_V1_PREFIX}/health", f"{settings.API_V1_PREFIX}/ready"):
            allowed, rem, retry = self.limiter.check_and_record(("probe", client_ip), self.probe_max_requests)
            return allowed, self.probe_max_requests, rem, retry

        if path.startswith(f"{settings.API_V1_PREFIX}/sessions"):
            cand_sub = _extract_verified_candidate_sub(scope)
            if cand_sub is not None:
                agg_ok, _, agg_retry = self.limiter.check_and_record(("ip_agg", client_ip), self.ip_aggregate_max_requests)
                if not agg_ok:
                    return False, self.ip_aggregate_max_requests, 0, agg_retry
                allowed, rem, retry = self.limiter.check_and_record(("cand", client_ip, cand_sub), self.session_max_requests)
                return allowed, self.session_max_requests, rem, retry
            allowed, rem, retry = self.limiter.check_and_record(("session_unauth", client_ip), self.session_max_requests)
            return allowed, self.session_max_requests, rem, retry

        allowed, rem, retry = self.limiter.check_and_record(("public", client_ip), self.public_max_requests)
        return allowed, self.public_max_requests, rem, retry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        try:
            allowed, limit, remaining, retry_after = self._evaluate_request(scope)
        except Exception as exc:
            logger.error("Rate limiter internal failure (failing closed): %s", exc, exc_info=True)
            resp = JSONResponse(
                status_code=503,
                content={"detail": "RATE_LIMITER_UNAVAILABLE: Request blocked due to rate-limiter backend error."},
            )
            await resp(scope, receive, send)
            return

        if not allowed:
            resp = JSONResponse(
                status_code=429,
                content={
                    "detail": (
                        f"RATE_LIMIT_EXCEEDED: Limit of {limit} requests per "
                        f"{int(self.limiter.window_seconds)}s window exceeded."
                    )
                },
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Scope": "process-local",
                },
            )
            await resp(scope, receive, send)
            return

        async def send_with_rate_headers(message: Message) -> None:
            if message.get("type") == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                raw_headers.extend([
                    (b"x-ratelimit-limit", str(limit).encode("ascii")),
                    (b"x-ratelimit-remaining", str(remaining).encode("ascii")),
                    (b"x-ratelimit-scope", b"process-local"),
                ])
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_rate_headers)

async def retention_purge_worker_loop(interval_sec: int = 3600):
    """
    Automated background worker running on a defined interval (default 3600s)
    to purge expired candidate sessions older than 30 days while preserving
    critical clinical audit logs (B41-P1-07, B41-P3-09, B42-P5-06).
    """
    from app.core.database import async_session_factory
    from app.services.session_service import purge_expired_sessions_atomic
    logger.info(f"Retention purge worker started with interval={interval_sec}s")
    try:
        while True:
            await asyncio.sleep(interval_sec)
            try:
                async with async_session_factory() as db:
                    purged_count = await purge_expired_sessions_atomic(db)
                    if purged_count > 0:
                        logger.info(f"Retention purge worker successfully cleaned {purged_count} expired sessions")
            except Exception as e:
                logger.error(f"Retention purge worker execution error: {e}", exc_info=True)
    except asyncio.CancelledError:
        logger.info("Retention purge worker cancelled cleanly during application shutdown")

@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.api.endpoints import start_retrieval_executor, stop_retrieval_executor
    from app.core.database import engine, init_db

    active_exc: Optional[BaseException] = None
    worker_task = None
    try:
        # 1. Start bounded retrieval executor (fails if prior incomplete drain is still running)
        start_retrieval_executor()

        # 2. Initialize database tables on startup (Fail closed in production) (B41-P2-08, B42-P2-11)
        try:
            await init_db()
            logger.info("Database initialized successfully on startup")
        except Exception as e:
            logger.error(f"Database init failure on startup: {e}", exc_info=True)
            if settings.ENVIRONMENT == "production":
                raise RuntimeError(f"Production database startup failure: {e}")

        # 3. Pre-warm retrieval service on startup (Fail closed if required models missing)
        try:
            get_retrieval_service()
            logger.info("Retrieval service pre-warmed successfully")
        except Exception as e:
            logger.warning(f"Retrieval pre-warm skipped or failed: {e}")
            if settings.ENVIRONMENT == "production":
                raise RuntimeError(f"Production retrieval pre-warm failure: {e}")

        # 4. Start automated retention purge worker background task (B42-P5-06)
        purge_interval = int(getattr(settings, "RETENTION_PURGE_INTERVAL_SEC", 3600))
        worker_task = asyncio.create_task(retention_purge_worker_loop(interval_sec=purge_interval))
        app.state.retention_worker_task = worker_task

        yield
    except BaseException as exc:
        active_exc = exc
        raise
    finally:
        shutdown_exc: Optional[BaseException] = None

        # A. Cancel and await background retention worker cleanly
        if worker_task is not None:
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass
            except BaseException as w_err:
                logger.error("Retention purge worker error during shutdown: %s", w_err, exc_info=True)
                if shutdown_exc is None:
                    shutdown_exc = w_err
            finally:
                app.state.retention_worker_task = None

        # B. Stop new retrieval work, cancel queued tasks, and drain active retrieval threads
        drained = False
        try:
            drained = await stop_retrieval_executor()
        except asyncio.CancelledError as cancel_err:
            if active_exc is None and shutdown_exc is None:
                shutdown_exc = cancel_err
        except BaseException as drain_err:
            logger.error("Retrieval executor drain failure during shutdown: %s", drain_err, exc_info=True)
            if shutdown_exc is None:
                shutdown_exc = drain_err

        # C. Dispose async SQLAlchemy engine pool cleanly once ONLY after active workers drained
        if drained:
            try:
                await engine.dispose()
                logger.info("Database engine disposed cleanly on shutdown")
            except BaseException as db_err:
                logger.error("Database engine disposal failure: %s", db_err, exc_info=True)
                if shutdown_exc is None:
                    shutdown_exc = db_err
        else:
            logger.critical("Skipping engine.dispose(): active retrieval worker(s) did not drain cleanly")
            if active_exc is None and shutdown_exc is None:
                shutdown_exc = RuntimeError(
                    "RETRIEVAL_DRAIN_INCOMPLETE: active retrieval workers still running during shutdown"
                )

        logger.info("Application shutdown sequence finished (drained=%s)", drained)
        if active_exc is None and shutdown_exc is not None:
            raise shutdown_exc


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.PROJECT_VERSION,
    description="Local Research Prototype API with Abstracted Retrieval Service (LLM Generation Disabled)",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan
)

# Configure CORS and Package 4 ASGI Security Middlewares (LIFO: CORSMiddleware outermost -> RequestBodySizeLimitMiddleware -> SlidingWindowRateLimitMiddleware)
app.add_middleware(SlidingWindowRateLimitMiddleware, limiter=global_rate_limiter)
app.add_middleware(RequestBodySizeLimitMiddleware, max_body_bytes=MAX_PAYLOAD_BYTES)
cors_origins = settings.get_cors_origins()
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True if cors_origins != ["*"] else False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix=settings.API_V1_PREFIX)

@app.get("/")
def root():
    return {
        "project": settings.APP_NAME,
        "version": settings.PROJECT_VERSION,
        "docs": "/docs",
        "health": f"{settings.API_V1_PREFIX}/health"
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
