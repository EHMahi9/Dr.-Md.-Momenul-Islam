import asyncio
from collections import OrderedDict, deque
import ipaddress
import logging
import math
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, Callable, Deque, Dict, FrozenSet, Iterable, List, Optional, Tuple, Union
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from app.core.auth import validate_startup_secrets, verify_candidate_token
from app.core.config import (
    SecurityConfigSnapshot,
    canonicalize_ip_token,
    compute_database_env_fingerprint,
    is_production_environment,
    parse_trusted_proxy_networks,
    resolve_client_identity_ip_from_scope as _resolve_client_identity_ip,
    resolve_database_config,
    resolve_security_config,
    settings,
    validate_b1_transaction_generation_policy,
    validate_production_database_config,
)
from app.api.compat import compat_router, make_compat_error_response
from app.api.endpoints import router as api_router
from app.services.retrieval_service import get_retrieval_service

logger = logging.getLogger("dr_momenul_islam")

MAX_PAYLOAD_BYTES = 131072  # Strict 128 KiB limit (128 * 1024 bytes)
RATE_LIMIT_WINDOW_SECONDS = 60.0
RATE_LIMIT_PUBLIC_MAX_REQUESTS = 60
RATE_LIMIT_SESSION_MAX_REQUESTS = 60
RATE_LIMIT_IP_AGGREGATE_MAX_REQUESTS = 300
RATE_LIMIT_PROBE_MAX_REQUESTS = 300
RATE_LIMIT_AUTH_LOGIN_MAX_REQUESTS = 12
RATE_LIMIT_AUTH_REGISTER_MAX_REQUESTS = 6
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


def _compat_or_legacy_error(
    *,
    path: str,
    status_code: int,
    compat_code: str,
    compat_message: str,
    legacy_detail: str,
    headers: Optional[Dict[str, str]] = None,
) -> JSONResponse:
    """Returns §8.1 error JSON for `/api/query` while preserving legacy `{"detail": ...}` for `/api/v1/*`."""
    if path == "/api/query":
        return make_compat_error_response(
            status_code=status_code,
            code=compat_code,
            message=compat_message,
            headers=headers,
        )
    return JSONResponse(status_code=status_code, content={"detail": legacy_detail}, headers=headers)


def _validate_framing_headers(
    headers: List[Tuple[bytes, bytes]],
    max_body_bytes: int,
    *,
    path: str = "",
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
        return _compat_or_legacy_error(
            path=path,
            status_code=400,
            compat_code="invalid_request",
            compat_message="Multiple Content-Length headers are prohibited.",
            legacy_detail="DUPLICATE_CONTENT_LENGTH_HEADER: Multiple Content-Length headers are prohibited.",
        )

    if cl_values and te_values:
        return _compat_or_legacy_error(
            path=path,
            status_code=400,
            compat_code="invalid_request",
            compat_message="Conflicting Content-Length and Transfer-Encoding headers are prohibited.",
            legacy_detail="CONFLICTING_LENGTH_AND_TRANSFER_ENCODING: Ambiguous HTTP framing rejected.",
        )

    if te_values:
        codings: List[str] = []
        for raw_te in te_values:
            if len(raw_te) > 128:
                return _compat_or_legacy_error(
                    path=path,
                    status_code=400,
                    compat_code="invalid_request",
                    compat_message="Transfer-Encoding header exceeds maximum length.",
                    legacy_detail="INVALID_TRANSFER_ENCODING_HEADER: Transfer-Encoding header exceeds maximum length.",
                )
            try:
                te_str = raw_te.decode("ascii", errors="strict")
            except UnicodeDecodeError:
                return _compat_or_legacy_error(
                    path=path,
                    status_code=400,
                    compat_code="invalid_request",
                    compat_message="Non-ASCII Transfer-Encoding header rejected.",
                    legacy_detail="INVALID_TRANSFER_ENCODING_HEADER: Non-ASCII Transfer-Encoding rejected.",
                )
            parts = [p.strip().lower() for p in te_str.split(",") if p.strip()]
            if not parts:
                return _compat_or_legacy_error(
                    path=path,
                    status_code=400,
                    compat_code="invalid_request",
                    compat_message="Empty Transfer-Encoding header rejected.",
                    legacy_detail="INVALID_TRANSFER_ENCODING_HEADER: Empty Transfer-Encoding header rejected.",
                )
            codings.extend(parts)
        if codings != ["chunked"]:
            return _compat_or_legacy_error(
                path=path,
                status_code=400,
                compat_code="invalid_request",
                compat_message="Only single 'chunked' Transfer-Encoding is accepted.",
                legacy_detail="UNSUPPORTED_TRANSFER_ENCODING: Only single 'chunked' encoding is accepted.",
            )

    if cl_values:
        if len(cl_values[0]) > 64:
            return _compat_or_legacy_error(
                path=path,
                status_code=400,
                compat_code="invalid_request",
                compat_message="Content-Length header exceeds maximum length.",
                legacy_detail="INVALID_CONTENT_LENGTH_HEADER: Content-Length header exceeds maximum length.",
            )
        try:
            cl_raw = cl_values[0].decode("ascii", errors="strict").strip(" \t")
        except UnicodeDecodeError:
            return _compat_or_legacy_error(
                path=path,
                status_code=400,
                compat_code="invalid_request",
                compat_message="Non-ASCII Content-Length header rejected.",
                legacy_detail="INVALID_CONTENT_LENGTH_HEADER: Non-ASCII Content-Length rejected.",
            )
        if not cl_raw or not (cl_raw.isascii() and cl_raw.isdigit()):
            return _compat_or_legacy_error(
                path=path,
                status_code=400,
                compat_code="invalid_request",
                compat_message="Content-Length must be a non-negative integer.",
                legacy_detail="INVALID_CONTENT_LENGTH_HEADER: Content-Length must be a non-negative integer.",
            )
        if len(cl_raw) > 20:
            return _compat_or_legacy_error(
                path=path,
                status_code=400,
                compat_code="invalid_request",
                compat_message="Content-Length digit count exceeds 64-bit bound.",
                legacy_detail="INVALID_CONTENT_LENGTH_HEADER: Content-Length digit count exceeds 64-bit bound.",
            )
        try:
            declared_len = int(cl_raw)
        except (ValueError, OverflowError):
            return _compat_or_legacy_error(
                path=path,
                status_code=400,
                compat_code="invalid_request",
                compat_message="Unparseable Content-Length header rejected.",
                legacy_detail="INVALID_CONTENT_LENGTH_HEADER: Unparseable integer Content-Length rejected.",
            )
        if declared_len > max_body_bytes:
            return _compat_or_legacy_error(
                path=path,
                status_code=413,
                compat_code="message_too_long",
                compat_message=f"Request payload ({declared_len} bytes) exceeds {max_body_bytes} byte limit.",
                legacy_detail=f"PAYLOAD_TOO_LARGE: Content-Length {declared_len} exceeds {max_body_bytes} byte (128 KiB) limit.",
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

        req_path = scope.get("path", "")
        header_err = _validate_framing_headers(list(scope.get("headers") or ()), self.max_body_bytes, path=req_path)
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
            if req_path == "/api/query":
                return make_compat_error_response(
                    status_code=413,
                    code="message_too_long",
                    message=f"Streamed request body ({observed} bytes) exceeds {self.max_body_bytes} byte limit.",
                )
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
    return canonicalize_ip_token(raw_ip)


_SENSITIVE_LOG_URL_RE = re.compile(r"postgres(?:ql)?(?:\+asyncpg)?://[^\s'\"]+", re.IGNORECASE)
_SENSITIVE_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_SENSITIVE_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}", re.IGNORECASE)
_SECRET_ENV_NAMES = (
    "VIVA_AUTH_SECRET",
    "JWT_HMAC_SECRET",
    "GEMINI_API_KEY",
    "LLM_API_KEY",
    "LIBERTAI_API_KEY",
    "OPENAI_API_KEY",
    "DATABASE_URL",
    "DB_SSL_ROOT_CERT",
)


def _redact_sensitive_text(text: str) -> str:
    redacted = _SENSITIVE_LOG_URL_RE.sub("postgresql://<redacted>", text)
    redacted = _SENSITIVE_BEARER_RE.sub("Bearer <redacted>", redacted)
    redacted = _SENSITIVE_TOKEN_RE.sub("<redacted-api-key>", redacted)
    for key in _SECRET_ENV_NAMES:
        val = os.environ.get(key)
        if val and len(val) >= 6:
            redacted = redacted.replace(val, "<redacted>")
    return redacted


def _format_trusted_proxy_label(net: Union[ipaddress.IPv4Network, ipaddress.IPv6Network]) -> str:
    if net.prefixlen == net.max_prefixlen:
        return net.network_address.compressed
    return net.compressed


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
        trusted_proxies: Optional[Union[FrozenSet[str], Iterable[str]]] = None,
    ) -> None:
        if isinstance(window_seconds, bool) or not isinstance(window_seconds, (int, float)) or not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError(f"window_seconds must be a finite positive number, got {window_seconds!r}")
        self.window_seconds = float(window_seconds)
        self.max_keys = _validate_positive_int(max_keys, "max_keys")
        self.clock_fn = clock_fn
        self._lock = threading.Lock()
        self._buckets: "OrderedDict[Tuple[Any, ...], Deque[float]]" = OrderedDict()
        self.trusted_proxy_networks: Tuple[Union[ipaddress.IPv4Network, ipaddress.IPv6Network], ...] = ()
        self.trusted_proxies: FrozenSet[str] = frozenset()
        self.configure_trusted_proxies(trusted_proxies)

    def configure_trusted_proxies(
        self,
        trusted_proxies: Optional[Union[FrozenSet[str], Iterable[str]]] = None,
    ) -> None:
        nets = parse_trusted_proxy_networks(trusted_proxies)
        labels = frozenset(_format_trusted_proxy_label(net) for net in nets)
        with self._lock:
            self.trusted_proxy_networks = nets
            self.trusted_proxies = labels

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
                if len(self._buckets) >= self.max_keys:
                    expired_keys = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
                    for k in expired_keys:
                        self._buckets.pop(k, None)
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
    parts = auth_val.strip().split(None, 1)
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
        auth_login_max_requests: int = RATE_LIMIT_AUTH_LOGIN_MAX_REQUESTS,
        auth_register_max_requests: int = RATE_LIMIT_AUTH_REGISTER_MAX_REQUESTS,
    ) -> None:
        self.app = app
        self.limiter = limiter
        self.public_max_requests = _validate_positive_int(public_max_requests, "public_max_requests")
        self.session_max_requests = _validate_positive_int(session_max_requests, "session_max_requests")
        self.ip_aggregate_max_requests = _validate_positive_int(ip_aggregate_max_requests, "ip_aggregate_max_requests")
        self.probe_max_requests = _validate_positive_int(probe_max_requests, "probe_max_requests")

        self.auth_limits = {
            f"{settings.API_V1_PREFIX}/auth/login": (
                "auth_login", _validate_positive_int(auth_login_max_requests, "auth_login_max_requests"),
            ),
            f"{settings.API_V1_PREFIX}/auth/register": (
                "auth_register", _validate_positive_int(auth_register_max_requests, "auth_register_max_requests"),
            ),
        }

        for endpoint in ("start", "callback", "session"):
            self.auth_limits[f"{settings.API_V1_PREFIX}/auth/google/{endpoint}"] = (
                f"auth_google_{endpoint}", auth_login_max_requests,
            )

    def _evaluate_request(self, scope: Scope) -> Tuple[bool, int, int, int]:
        path = scope.get("path", "")
        trusted_nets = self.limiter.trusted_proxy_networks or self.limiter.trusted_proxies
        client_ip = _resolve_client_identity_ip(scope, trusted_nets)

        auth_limit = self.auth_limits.get(path)
        if auth_limit is not None and (scope.get("method") == "POST" or (
            scope.get("method") == "GET" and "/auth/google/" in path
        )):
            bucket, limit = auth_limit
            allowed, rem, retry = self.limiter.check_and_record((bucket, client_ip), limit)
            return allowed, limit, rem, retry

        if path in (
            "/api/health",
            f"{settings.API_V1_PREFIX}/health",
            f"{settings.API_V1_PREFIX}/ready",
        ):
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
            resp = _compat_or_legacy_error(
                path=scope.get("path", ""),
                status_code=503,
                compat_code="service_unavailable",
                compat_message="Service temporarily unavailable due to rate-limiter backend error.",
                legacy_detail="RATE_LIMITER_UNAVAILABLE: Request blocked due to rate-limiter backend error.",
            )
            await resp(scope, receive, send)
            return

        if not allowed:
            rl_headers = {
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Scope": "process-local",
            }
            if scope.get("path") == "/api/query":
                resp = make_compat_error_response(
                    status_code=429,
                    code="rate_limited",
                    message=f"Rate limit of {limit} requests per {int(self.limiter.window_seconds)}s window exceeded.",
                    headers=rl_headers,
                )
            else:
                resp = JSONResponse(
                    status_code=429,
                    content={
                        "detail": (
                            f"RATE_LIMIT_EXCEEDED: Limit of {limit} requests per "
                            f"{int(self.limiter.window_seconds)}s window exceeded."
                        )
                    },
                    headers=rl_headers,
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

async def purge_expired_revoked_tokens(db: Any) -> int:
    """Delete expired rows from revoked_tokens so the revocation table does not grow unbounded."""
    from datetime import datetime, timezone
    from sqlalchemy import delete
    from app.models.schema import RevokedToken

    res = await db.execute(
        delete(RevokedToken).where(RevokedToken.expires_at < datetime.now(timezone.utc))
    )
    purged = int(res.rowcount or 0)
    await db.commit()
    return purged


async def retention_purge_worker_loop(interval_sec: int = 3600):
    """
    Automated background worker running on a defined interval (default 3600s)
    to purge expired candidate sessions, idempotency records, and expired revoked tokens
    after their grace period, while preserving emergency audit records.
    (B41-P1-07, B41-P3-09, B42-P5-06, #1E-D)
    """
    from app.core.database import async_session_factory
    from app.services.idempotency_service import cleanup_expired_idempotency_records
    from app.services.session_service import purge_expired_sessions_atomic
    logger.info(f"Retention purge worker started with interval={interval_sec}s")
    try:
        while True:
            await asyncio.sleep(interval_sec)
            try:
                async with async_session_factory() as db:
                    purged_count = await purge_expired_sessions_atomic(db)
                    idempotency_purged_count = await cleanup_expired_idempotency_records(db)
                    revoked_purged_count = await purge_expired_revoked_tokens(db)
                    if purged_count > 0 or idempotency_purged_count > 0 or revoked_purged_count > 0:
                        logger.info(
                            "Retention purge worker cleaned sessions=%d idempotency_records=%d revoked_tokens=%d",
                            purged_count,
                            idempotency_purged_count,
                            revoked_purged_count,
                        )
            except Exception as e:
                logger.error("Retention purge worker execution failed (%s)", type(e).__name__)
    except asyncio.CancelledError:
        logger.info("Retention purge worker cancelled cleanly during application shutdown")

class SanitizedInternalErrorMiddleware:
    """
    Innermost ASGI safety net catching unexpected non-HTTP exceptions escaping FastAPI's
    ExceptionMiddleware *inside* CORSMiddleware and SecurityHeadersMiddleware, ensuring HTTP 500
    responses still receive security headers and CORS headers while redacting secrets from logs.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as exc:
            path = scope.get("path", "")
            logger.error(
                "Unhandled application error on %s (%s): %s",
                path,
                type(exc).__name__,
                _redact_sensitive_text(str(exc)),
            )
            if response_started:
                raise
            if path == "/api/query":
                resp = make_compat_error_response(
                    status_code=500,
                    code="internal_error",
                    message="An unexpected internal error occurred.",
                )
            else:
                resp = JSONResponse(
                    status_code=500,
                    content={"detail": "INTERNAL_SERVER_ERROR: An unexpected internal error occurred."},
                )
            await resp(scope, receive, send)


class GoogleOAuthAccessLogFilter(logging.Filter):
    """Keep OAuth callback parameters out of Uvicorn access records."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path = args[2].split("?", 1)[0]
            if path.startswith(f"{settings.API_V1_PREFIX}/auth/google/"):
                record.args = (*args[:2], path, *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(GoogleOAuthAccessLogFilter())


class SecurityHeadersMiddleware:
    """
    Outermost pure ASGI middleware consistently attaching hardened security response headers
    across normal responses, CORS preflights, middleware short-circuit errors (400/413/429/503),
    and sanitized framework/exception responses without overwriting pre-existing headers.
    """

    def __init__(self, app: ASGIApp, *, docs_enabled: bool = True, hsts_enabled: bool = False) -> None:
        self.app = app
        self.docs_enabled = bool(docs_enabled)
        self.hsts_enabled = bool(hsts_enabled)

    def _compute_csp(self, path: str) -> str:
        if self.docs_enabled and path in ("/docs", "/docs/oauth2-redirect", "/redoc"):
            return (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "img-src 'self' data: https://fastapi.tiangolo.com; "
                "font-src 'self' data: https://cdn.jsdelivr.net; "
                "frame-ancestors 'none'; base-uri 'self'"
            )
        return "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"

    def _is_sensitive_or_error(self, path: str, status_code: int) -> bool:
        if status_code >= 400:
            return True
        sessions_prefix = f"{settings.API_V1_PREFIX}/sessions"
        auth_prefix = f"{settings.API_V1_PREFIX}/auth"
        study_prefix = f"{settings.API_V1_PREFIX}/study"
        admin_prefix = f"{settings.API_V1_PREFIX}/admin"
        return (
            path in (sessions_prefix, auth_prefix, study_prefix, admin_prefix)
            or path.startswith((f"{sessions_prefix}/", f"{auth_prefix}/", f"{study_prefix}/", f"{admin_prefix}/"))
            or path in ("/api/query", f"{settings.API_V1_PREFIX}/chat", f"{settings.API_V1_PREFIX}/retrieve")
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        async def send_with_security_headers(message: Message) -> None:
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 200))
                raw_headers = list(message.get("headers") or [])
                existing_names = {k.lower() for k, _ in raw_headers}

                defaults: List[Tuple[bytes, bytes]] = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
                    (b"content-security-policy", self._compute_csp(path).encode("ascii")),
                ]
                if self.hsts_enabled:
                    defaults.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                if self._is_sensitive_or_error(path, status_code):
                    defaults.extend([
                        (b"cache-control", b"no-store"),
                        (b"pragma", b"no-cache"),
                    ])

                for hdr_name, hdr_val in defaults:
                    if hdr_name not in existing_names:
                        raw_headers.append((hdr_name, hdr_val))
                        existing_names.add(hdr_name)
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.api.endpoints import start_retrieval_executor, stop_retrieval_executor
    from app.core.database import engine, init_db, verify_engine_database_config

    active_exc: Optional[BaseException] = None
    worker_task = None
    try:
        # 0. Revalidate live security and database configurations against immutable engine & app snapshots (fail closed on drift)
        live_sec = resolve_security_config()
        constructed_sec = getattr(app.state, "_constructed_security_config", None)
        if constructed_sec is not None and live_sec != constructed_sec:
            raise RuntimeError(
                "SECURITY_CONFIG_DRIFT: Environment, CORS, or trusted proxy configuration changed between app construction and startup."
            )
        is_prod = live_sec.is_production

        live_db_cfg = validate_production_database_config() if is_prod else resolve_database_config()
        verify_engine_database_config(live_db_cfg)

        live_db_fp = compute_database_env_fingerprint()
        constructed_db_fp = getattr(app.state, "_constructed_db_fingerprint", None)
        if constructed_db_fp is not None and live_db_fp != constructed_db_fp:
            raise RuntimeError(
                "DATABASE_CONFIG_DRIFT: Database or TLS configuration changed between app construction and startup."
            )

        validate_b1_transaction_generation_policy()
        validate_startup_secrets()

        # 1. Start bounded retrieval executor (fails if prior incomplete drain is still running)
        start_retrieval_executor()

        # 2. Initialize database schema (fail-closed Alembic + invariant verification in production;
        #    SQLite test/non-prod bootstrap preserves local create_all + ensure_schema_upgrades)
        try:
            await init_db()
            logger.info(
                "Production Alembic schema version and invariants verified on startup"
                if is_prod
                else "Database initialized successfully on startup"
            )
        except Exception as e:
            logger.error("Database init failure on startup (%s): %s", type(e).__name__, _redact_sensitive_text(str(e)))
            if is_prod:
                raise RuntimeError("Production database startup failure") from e

        # 3. Pre-warm retrieval service on startup (Fail closed if required models missing)
        try:
            get_retrieval_service()
            logger.info("Retrieval service pre-warmed successfully")
        except Exception as e:
            logger.warning("Retrieval pre-warm skipped or failed (%s): %s", type(e).__name__, _redact_sensitive_text(str(e)))
            if is_prod:
                raise RuntimeError("Production retrieval pre-warm failure") from e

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


def create_app(
    security_config: Optional[SecurityConfigSnapshot] = None,
    rate_limiter: Optional[SlidingWindowRateLimiter] = None,
    *,
    auth_login_max_requests: int = RATE_LIMIT_AUTH_LOGIN_MAX_REQUESTS,
    auth_register_max_requests: int = RATE_LIMIT_AUTH_REGISTER_MAX_REQUESTS,
) -> FastAPI:
    sec = security_config if security_config is not None else resolve_security_config()
    if rate_limiter is not None:
        active_limiter = rate_limiter
    elif security_config is not None:
        active_limiter = SlidingWindowRateLimiter(trusted_proxies=sec.trusted_proxy_networks)
    else:
        global_rate_limiter.configure_trusted_proxies(sec.trusted_proxy_networks)
        active_limiter = global_rate_limiter

    app_instance = FastAPI(
        title=settings.APP_NAME,
        version=settings.PROJECT_VERSION,
        description="Local Research Prototype API with Abstracted Retrieval Service (LLM Generation Disabled)",
        docs_url="/docs" if sec.docs_enabled else None,
        redoc_url="/redoc" if sec.docs_enabled else None,
        openapi_url="/openapi.json" if sec.docs_enabled else None,
        lifespan=lifespan,
    )
    app_instance.state._constructed_security_config = sec
    app_instance.state._constructed_db_fingerprint = compute_database_env_fingerprint()

    @app_instance.exception_handler(StarletteHTTPException)
    async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
        if request.url.path == "/api/query":
            code = "invalid_request" if exc.status_code == 400 else "internal_error"
            if exc.status_code == 413:
                code = "message_too_long"
            elif exc.status_code == 429:
                code = "rate_limited"
            elif exc.status_code == 503:
                code = "service_unavailable"
            return make_compat_error_response(
                status_code=exc.status_code,
                code=code,
                message=str(exc.detail) if exc.status_code < 500 else "Service unavailable.",
            )
        return await http_exception_handler(request, exc)

    @app_instance.exception_handler(RequestValidationError)
    async def sanitized_validation_exception_handler(request: Request, exc: RequestValidationError):
        errs = [
            {
                "loc": err.get("loc"),
                "msg": str(err.get("msg", "Invalid input")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        logger.warning("Request validation error on %s (%d error(s))", request.url.path, len(errs))
        if request.url.path == "/api/query":
            return make_compat_error_response(
                status_code=422,
                code="invalid_request",
                message="Invalid request payload or parameters.",
            )
        return JSONResponse(status_code=422, content={"detail": errs})

    @app_instance.exception_handler(SQLAlchemyError)
    async def sanitized_sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
        from app.core.database import classify_pg_timeout_exception

        classified = classify_pg_timeout_exception(exc)
        if classified is not None:
            logger.error(
                "Database timeout/contention on %s (sqlstate=%s code=%s status=%d)",
                request.url.path,
                classified.sqlstate,
                classified.error_code,
                classified.status_code,
            )
            headers = {"Retry-After": classified.retry_after} if classified.retry_after else None
            if request.url.path == "/api/query":
                return make_compat_error_response(
                    status_code=classified.status_code,
                    code="service_unavailable",
                    message=classified.message,
                    headers=headers,
                )
            return JSONResponse(
                status_code=classified.status_code,
                content={"detail": {"error": classified.error_code, "message": classified.message}},
                headers=headers,
            )
        logger.error("Unhandled database error on %s (%s)", request.url.path, type(exc).__name__)
        return _compat_or_legacy_error(
            path=request.url.path,
            status_code=500,
            compat_code="internal_error",
            compat_message="An unexpected database error occurred.",
            legacy_detail="DATABASE_ERROR: An unexpected database error occurred.",
        )

    @app_instance.exception_handler(Exception)
    async def sanitized_unhandled_exception_handler(request: Request, exc: Exception):
        logger.error(
            "Unhandled application error on %s (%s): %s",
            request.url.path,
            type(exc).__name__,
            _redact_sensitive_text(str(exc)),
        )
        return _compat_or_legacy_error(
            path=request.url.path,
            status_code=500,
            compat_code="internal_error",
            compat_message="An unexpected internal error occurred.",
            legacy_detail="INTERNAL_SERVER_ERROR: An unexpected internal error occurred.",
        )

    # Configure Package 4 & #1C Security Middlewares (LIFO order -> outermost last):
    # SecurityHeadersMiddleware -> CORSMiddleware -> RequestBodySizeLimitMiddleware ->
    # SlidingWindowRateLimitMiddleware -> SanitizedInternalErrorMiddleware (inside middleware stack, outside ExceptionMiddleware)
    app_instance.add_middleware(SanitizedInternalErrorMiddleware)
    app_instance.add_middleware(
        SlidingWindowRateLimitMiddleware, limiter=active_limiter,
        auth_login_max_requests=auth_login_max_requests,
        auth_register_max_requests=auth_register_max_requests,
    )
    app_instance.add_middleware(RequestBodySizeLimitMiddleware, max_body_bytes=MAX_PAYLOAD_BYTES)
    app_instance.add_middleware(
        CORSMiddleware,
        allow_origins=list(sec.cors_origins),
        allow_credentials=sec.cors_allow_credentials,
        allow_methods=list(sec.cors_methods),
        allow_headers=list(sec.cors_headers),
        expose_headers=list(sec.cors_expose_headers),
    )
    app_instance.add_middleware(
        SecurityHeadersMiddleware,
        docs_enabled=sec.docs_enabled,
        hsts_enabled=sec.hsts_enabled,
    )

    app_instance.include_router(compat_router, prefix="/api")
    app_instance.include_router(api_router, prefix=settings.API_V1_PREFIX)

    from app.api.auth_routes import router as auth_router
    from app.api.google_oauth import router as google_oauth_router
    from app.api.role_routes import admin_router, dev_router
    from app.api.study_routes import router as study_router

    app_instance.include_router(auth_router, prefix=settings.API_V1_PREFIX)
    app_instance.include_router(google_oauth_router, prefix=settings.API_V1_PREFIX)
    app_instance.include_router(study_router, prefix=settings.API_V1_PREFIX)
    app_instance.include_router(admin_router, prefix=settings.API_V1_PREFIX)
    app_instance.include_router(dev_router, prefix=settings.API_V1_PREFIX)

    @app_instance.get("/")
    def root():
        payload: Dict[str, Any] = {
            "project": settings.APP_NAME,
            "version": settings.PROJECT_VERSION,
            "health": f"{settings.API_V1_PREFIX}/health",
        }
        if sec.docs_enabled:
            payload["docs"] = "/docs"
        return payload

    return app_instance


app = create_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
