"""
Application configuration for Dr. Md. Momenul Islam Backend.
"""

from dataclasses import dataclass
import hashlib
import ipaddress
import os
import ssl
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple, Union
from urllib.parse import urlsplit
from pydantic import BaseModel
from starlette.requests import Request
from starlette.types import Scope


MIN_TRUSTED_PROXY_IPV4_PREFIXLEN = 8
MIN_TRUSTED_PROXY_IPV6_PREFIXLEN = 32
DEV_DEFAULT_CORS_ORIGINS = (
    "https://drmomenul.vercel.app,"
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:3000,http://127.0.0.1:3000"
)
PROD_ALLOWED_CORS_METHODS: Tuple[str, ...] = ("GET", "POST", "OPTIONS")
PROD_ALLOWED_CORS_HEADERS: Tuple[str, ...] = (
    "Authorization",
    "Content-Type",
    "X-Idempotency-Key",
    "X-Nonce",
)
# Only headers actually emitted by endpoints.py (X-Cache-Replay) and SlidingWindowRateLimitMiddleware.
PROD_EXPOSED_CORS_HEADERS: Tuple[str, ...] = (
    "X-Cache-Replay",
    "X-RateLimit-Limit",
    "X-RateLimit-Remaining",
    "X-RateLimit-Scope",
    "Retry-After",
)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def is_production_environment(env: Optional[str] = None) -> bool:
    """Canonical environment resolver recognizing production, prod, and live aliases with whitespace stripping."""
    if env is None:
        env = os.environ.get("ENVIRONMENT", "development")
    return env.strip().lower() in ("production", "prod", "live")


def canonicalize_ip_address(raw_ip: str) -> Union[ipaddress.IPv4Address, ipaddress.IPv6Address]:
    """Parses an IP literal and unwraps IPv4-mapped IPv6 addresses to IPv4Address."""
    ip_obj = ipaddress.ip_address(raw_ip.strip())
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def canonicalize_ip_token(raw_ip: str) -> str:
    """Canonicalizes IPv4, IPv6, and IPv4-mapped IPv6 addresses to compressed representation."""
    return canonicalize_ip_address(raw_ip).compressed


def _canonicalize_proxy_network(raw_entry: str) -> Union[ipaddress.IPv4Network, ipaddress.IPv6Network]:
    token = raw_entry.strip()
    if not token:
        raise ValueError("Empty entry inside trusted proxy configuration")
    net = ipaddress.ip_network(token, strict=False)
    if isinstance(net, ipaddress.IPv6Network):
        mapped_base = ipaddress.IPv6Network("::ffff:0:0/96")
        if net.overlaps(mapped_base):
            if net.prefixlen < 96:
                raise ValueError(
                    f"Trusted proxy CIDR '{token}' is too broad across IPv4-mapped IPv6 space"
                )
            ipv4_addr = ipaddress.IPv4Address(int(net.network_address) & 0xFFFFFFFF)
            net = ipaddress.IPv4Network((ipv4_addr, net.prefixlen - 96), strict=False)

    if isinstance(net, ipaddress.IPv4Network):
        if net.prefixlen < MIN_TRUSTED_PROXY_IPV4_PREFIXLEN:
            raise ValueError(
                f"Trusted proxy CIDR '{token}' exceeds maximum allowed breadth "
                f"(minimum IPv4 prefix length is /{MIN_TRUSTED_PROXY_IPV4_PREFIXLEN})"
            )
    elif net.prefixlen < MIN_TRUSTED_PROXY_IPV6_PREFIXLEN:
        raise ValueError(
            f"Trusted proxy CIDR '{token}' exceeds maximum allowed breadth "
            f"(minimum IPv6 prefix length is /{MIN_TRUSTED_PROXY_IPV6_PREFIXLEN})"
        )
    return net


def parse_trusted_proxy_networks(
    raw_value: Optional[Union[str, Iterable[str]]] = None,
) -> Tuple[Union[ipaddress.IPv4Network, ipaddress.IPv6Network], ...]:
    """
    Parses trusted proxy IP literals and CIDRs while failing closed on malformed entries
    or overly broad catch-all networks (IPv4 < /8, IPv6 < /32, including /0).

    Explicit empty configuration returns an empty tuple (), which preserves the default
    rate-limiter contract: ignore X-Forwarded-For and key strictly on direct TCP peer IP.
    """
    if raw_value is None:
        env_raw = os.environ.get("TRUSTED_PROXY_CIDRS")
        if env_raw is None:
            env_raw = os.environ.get("RATE_LIMIT_TRUSTED_PROXIES", "")
        raw_value = env_raw

    if isinstance(raw_value, str):
        if not raw_value.strip():
            return ()
        items = raw_value.split(",")
    else:
        items = list(raw_value)
        if not items:
            return ()

    networks: List[Union[ipaddress.IPv4Network, ipaddress.IPv6Network]] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError(f"Trusted proxy entry must be a string, got {type(item).__name__}")
        networks.append(_canonicalize_proxy_network(item))
    return tuple(dict.fromkeys(networks))


def _coerce_trusted_networks(
    trusted_proxies: Any,
) -> Tuple[Union[ipaddress.IPv4Network, ipaddress.IPv6Network], ...]:
    if isinstance(trusted_proxies, str):
        return parse_trusted_proxy_networks(trusted_proxies)
    if not trusted_proxies:
        return ()
    if isinstance(trusted_proxies, tuple) and all(
        isinstance(item, (ipaddress.IPv4Network, ipaddress.IPv6Network)) for item in trusted_proxies
    ):
        return trusted_proxies
    nets: List[Union[ipaddress.IPv4Network, ipaddress.IPv6Network]] = []
    for item in trusted_proxies:
        if isinstance(item, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
            nets.append(item)
        else:
            nets.extend(parse_trusted_proxy_networks(str(item)))
    return tuple(dict.fromkeys(nets))


def _ip_in_trusted_networks(
    ip_obj: Union[ipaddress.IPv4Address, ipaddress.IPv6Address],
    trusted_networks: Tuple[Union[ipaddress.IPv4Network, ipaddress.IPv6Network], ...],
) -> bool:
    for net in trusted_networks:
        if isinstance(ip_obj, ipaddress.IPv4Address) and isinstance(net, ipaddress.IPv4Network):
            if ip_obj in net:
                return True
        elif isinstance(ip_obj, ipaddress.IPv6Address) and isinstance(net, ipaddress.IPv6Network):
            if ip_obj in net:
                return True
    return False


def resolve_client_identity_ip_from_scope(scope: Scope, trusted_proxies: Any) -> str:
    client = scope.get("client")
    raw_peer = client[0] if isinstance(client, (tuple, list)) and client and isinstance(client[0], str) else "unknown"
    try:
        peer_obj = canonicalize_ip_address(raw_peer)
        peer_ip = peer_obj.compressed
    except ValueError:
        return raw_peer

    trusted_nets = _coerce_trusted_networks(trusted_proxies)
    if not trusted_nets or not _ip_in_trusted_networks(peer_obj, trusted_nets):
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

    raw_hops = [h.strip() for part in xff_vals for h in part.split(",")]
    if not raw_hops or any(not h for h in raw_hops):
        return peer_ip

    for hop in reversed(raw_hops):
        try:
            hop_obj = canonicalize_ip_address(hop)
        except ValueError:
            return peer_ip
        if not _ip_in_trusted_networks(hop_obj, trusted_nets):
            return hop_obj.compressed
    return peer_ip


def resolve_client_ip_from_request(request: Optional[Request], trusted_proxies: Any = None) -> Optional[str]:
    """Resolve the client identity for a request using configured trusted proxies by default."""
    if request is None or request.client is None:
        return None
    if trusted_proxies is None:
        trusted_proxies = parse_trusted_proxy_networks()
    return resolve_client_identity_ip_from_scope(request.scope, trusted_proxies)


def _validate_production_cors_origin(raw_origin: str) -> str:
    origin = raw_origin.strip()
    if not origin:
        raise ValueError("Empty origin entry in production CORS_ORIGINS")
    if "*" in origin:
        raise ValueError(f"Wildcard origin rejected in production CORS_ORIGINS: {origin!r}")

    parsed = urlsplit(origin)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Non-HTTPS origin rejected in production CORS_ORIGINS: {origin!r}")
    if not parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Malformed or credential-bearing origin rejected in production: {origin!r}")
    if parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError(f"Origin must not contain path, query, or fragment: {origin!r}")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname in _LOOPBACK_HOSTS or hostname.endswith(".localhost"):
        raise ValueError(f"Loopback/localhost origin rejected in production CORS_ORIGINS: {origin!r}")
    return f"https://{parsed.netloc}"


def get_validated_cors_origins(
    raw_cors: Optional[str] = None,
    env: Optional[str] = None,
) -> List[str]:
    """
    Resolves CORS origins for the active environment.
    In production/prod/live, fails closed unless CORS_ORIGINS explicitly lists valid HTTPS origins
    with no wildcards, HTTP schemes, or localhost/loopback addresses.
    """
    env_provided = raw_cors is not None
    if raw_cors is None:
        if "CORS_ORIGINS" in os.environ:
            raw_cors = os.environ["CORS_ORIGINS"]
        elif is_production_environment(env):
            raise RuntimeError(
                "PRODUCTION_CORS_CONFIG_ERROR: CORS_ORIGINS must be explicitly configured in production."
            )
        else:
            raw_cors = DEV_DEFAULT_CORS_ORIGINS

    if is_production_environment(env):
        if not raw_cors or not raw_cors.strip():
            raise RuntimeError(
                "PRODUCTION_CORS_CONFIG_ERROR: CORS_ORIGINS cannot be empty in production."
            )
        origins = [_validate_production_cors_origin(part) for part in raw_cors.split(",")]
        return list(dict.fromkeys(origins))

    if not raw_cors or raw_cors.strip() == "*":
        return ["*"]
    origins = [origin.strip() for origin in raw_cors.split(",") if origin.strip()]
    if not origins:
        return ["*"] if env_provided else []
    return list(dict.fromkeys(origins))


def is_hsts_enabled(env: Optional[str] = None) -> bool:
    """
    HSTS is enabled ONLY when running in production AND HTTPS termination at ingress is
    explicitly attested via ENABLE_HSTS=true (never inferred merely from ENVIRONMENT=production).
    """
    if not is_production_environment(env):
        return False
    return os.environ.get("ENABLE_HSTS", "false").strip().lower() in ("true", "1", "yes")


@dataclass(frozen=True)
class SecurityConfigSnapshot:
    is_production: bool
    cors_origins: Tuple[str, ...]
    cors_methods: Tuple[str, ...]
    cors_headers: Tuple[str, ...]
    cors_expose_headers: Tuple[str, ...]
    cors_allow_credentials: bool
    trusted_proxy_networks: Tuple[str, ...]
    docs_enabled: bool
    hsts_enabled: bool


def resolve_security_config(env: Optional[str] = None) -> SecurityConfigSnapshot:
    """Builds and validates one immutable security configuration snapshot from live environment."""
    is_prod = is_production_environment(env)
    origins = tuple(get_validated_cors_origins(env=env))
    proxy_nets = tuple(sorted({net.compressed for net in parse_trusted_proxy_networks()}))

    if is_prod:
        return SecurityConfigSnapshot(
            is_production=True,
            cors_origins=origins,
            cors_methods=PROD_ALLOWED_CORS_METHODS,
            cors_headers=PROD_ALLOWED_CORS_HEADERS,
            cors_expose_headers=PROD_EXPOSED_CORS_HEADERS,
            cors_allow_credentials=True,
            trusted_proxy_networks=proxy_nets,
            docs_enabled=False,
            hsts_enabled=is_hsts_enabled(env=env),
        )

    return SecurityConfigSnapshot(
        is_production=False,
        cors_origins=origins,
        cors_methods=("*",),
        cors_headers=("*",),
        cors_expose_headers=PROD_EXPOSED_CORS_HEADERS,
        cors_allow_credentials=origins != ("*",),
        trusted_proxy_networks=proxy_nets,
        docs_enabled=True,
        hsts_enabled=False,
    )


def validate_production_security_config(env: Optional[str] = None) -> SecurityConfigSnapshot:
    """Validates live security configuration, failing closed on invalid production settings."""
    return resolve_security_config(env=env)


DEFAULT_NONPROD_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

# Stage 3.2-B.4.20 Remediation #1E-B (Option B1) Approved Timeout Budget
DB_CONNECT_TIMEOUT_SEC: float = 10.0
DB_POOL_TIMEOUT_SEC: int = 10
READINESS_DB_TIMEOUT_SEC: float = 2.5
DB_COMMAND_TIMEOUT_SEC: float = 15.0
PG_STATEMENT_TIMEOUT_MS: int = 10_000
PG_LOCK_TIMEOUT_MS: int = 5_000
PG_IDLE_IN_TX_TIMEOUT_MS: int = 100_000
B1_VIVA_IDEMPOTENCY_LEASE_SEC: int = 120
B1_RETRIEVAL_TIMEOUT_SEC: float = 75.0
B1_NON_EXTERNAL_LLM_PROVIDERS: FrozenSet[str] = frozenset({"", "disabled", "mock"})
FROZEN_NHS_CORPUS_MANIFEST_SHA256: str = "44d0602f730d6460e6fefa431bd5c09005b48ce92b47d02832532e5868d4aa58"
SUPPORTED_DB_SSL_MODES: Tuple[str, ...] = (
    "disable",
    "allow",
    "prefer",
    "require",
    "verify-ca",
    "verify-full",
)
_UNSUPPORTED_DB_SSL_QUERY_PARAMS = frozenset({
    "ssl",
    "sslcert",
    "sslkey",
    "sslcrl",
    "sslpassword",
    "sslnegotiation",
    "ssl_min_protocol_version",
    "ssl_max_protocol_version",
    "channel_binding",
})


@dataclass(frozen=True)
class DatabaseConfigSnapshot:
    is_production: bool
    dialect: str
    normalized_url: str
    redacted_target: str
    sslmode: Optional[str]
    root_cert_path: Optional[str]
    root_cert_sha256: Optional[str]


def _single_query_value(query_map: Dict[str, Any], key: str) -> Optional[str]:
    if key not in query_map:
        return None
    raw_val = query_map.pop(key)
    if isinstance(raw_val, (list, tuple)):
        if len(raw_val) != 1:
            raise ValueError(f"Duplicate database query parameter '{key}' is not permitted")
        val = str(raw_val[0]).strip()
    else:
        val = str(raw_val).strip()
    if not val:
        raise ValueError(f"Empty database query parameter '{key}' is not permitted")
    return val


def _validate_and_hash_root_cert(raw_path: str) -> Tuple[str, str]:
    clean = (raw_path or "").strip()
    if not clean:
        raise ValueError("Database root certificate path cannot be empty")
    abs_path = os.path.abspath(clean)
    if not os.path.isfile(abs_path):
        raise ValueError("Configured database TLS root certificate file does not exist or is not a file")
    try:
        with open(abs_path, "rb") as f:
            cert_bytes = f.read()
        if not cert_bytes.strip():
            raise ValueError("Configured database TLS root certificate file is empty")
        digest = hashlib.sha256(cert_bytes).hexdigest()
        # Verify PEM trust store parses cleanly before accepting traffic
        ssl.create_default_context(cafile=abs_path)
        return abs_path, digest
    except (OSError, ssl.SSLError, ValueError) as exc:
        raise ValueError(
            f"Configured database TLS root certificate is invalid or unreadable ({type(exc).__name__})"
        ) from None


def _is_unix_socket_pg_target(parsed_url: Any, query_map: Dict[str, Any]) -> bool:
    if parsed_url.host:
        return False
    host_param = query_map.get("host")
    if isinstance(host_param, (list, tuple)):
        return any(str(item).strip().startswith("/") for item in host_param)
    return isinstance(host_param, str) and host_param.strip().startswith("/")


def resolve_database_config(
    env: Optional[str] = None,
    *,
    database_url: Optional[str] = None,
    db_ssl_mode: Optional[str] = None,
    db_ssl_root_cert: Optional[str] = None,
) -> DatabaseConfigSnapshot:
    """
    Canonical resolver and fail-closed validator for database URL and PostgreSQL TLS policy.
    Uses SQLAlchemy structured URL parsing, rejects sqlite/:memory: and non-verify-full TLS in
    production, detects conflicting URL vs env TLS settings, and strips sslmode/sslrootcert from
    the normalized SQLAlchemy URL so asyncpg receives an explicit validated SSLContext.
    """
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError

    is_prod = is_production_environment(env)

    if database_url is None:
        raw_env_url = os.environ.get("DATABASE_URL")
        if raw_env_url is None:
            if is_prod:
                raise RuntimeError("CRITICAL: DATABASE_URL is required in production environment!")
            raw_url = DEFAULT_NONPROD_DATABASE_URL
        else:
            raw_url = raw_env_url.strip()
            if not raw_url:
                raise ValueError("DATABASE_URL cannot be empty")
    else:
        raw_url = database_url.strip()
        if not raw_url:
            raise ValueError("DATABASE_URL cannot be empty")

    if is_prod and ("sqlite" in raw_url.lower() or ":memory:" in raw_url.lower()):
        raise RuntimeError("CRITICAL: SQLite/in-memory database is strictly prohibited in production environment!")

    try:
        parsed = make_url(raw_url)
    except (ArgumentError, ValueError):
        raise ValueError("Invalid DATABASE_URL format") from None

    driver = (parsed.drivername or "").strip().lower()
    if driver in ("sqlite", "sqlite+aiosqlite"):
        if is_prod:
            raise RuntimeError("CRITICAL: SQLite/in-memory database is strictly prohibited in production environment!")
        env_ssl_mode = (os.environ.get("DB_SSL_MODE", "") if db_ssl_mode is None else db_ssl_mode).strip()
        env_ssl_cert = (os.environ.get("DB_SSL_ROOT_CERT", "") if db_ssl_root_cert is None else db_ssl_root_cert).strip()
        if env_ssl_mode or env_ssl_cert:
            raise ValueError("DB_SSL_MODE / DB_SSL_ROOT_CERT cannot be used with SQLite databases")
        norm_url_obj = parsed.set(drivername="sqlite+aiosqlite")
        norm_url = norm_url_obj.render_as_string(hide_password=False)
        if parsed.database == ":memory:":
            # SQLAlchemy's render_as_string URL-encodes ':memory:' -> '%3Amemory%3A', which would open a disk file instead of memory.
            norm_url = norm_url.replace("/%3Amemory%3A", "/:memory:", 1)
        redacted = f"sqlite+aiosqlite:///{parsed.database or ':memory:'}"
        return DatabaseConfigSnapshot(
            is_production=False,
            dialect="sqlite+aiosqlite",
            normalized_url=norm_url,
            redacted_target=redacted,
            sslmode=None,
            root_cert_path=None,
            root_cert_sha256=None,
        )

    if driver not in ("postgresql", "postgres", "postgresql+asyncpg"):
        raise ValueError("Unsupported DATABASE_URL driver; expected PostgreSQL or non-production SQLite")

    query_map: Dict[str, Any] = dict(parsed.query)
    for bad_key in sorted(_UNSUPPORTED_DB_SSL_QUERY_PARAMS):
        if bad_key in query_map:
            raise ValueError(
                f"Unsupported database TLS query parameter '{bad_key}'; fail closed without ignoring security parameter"
            )

    url_ssl_mode = _single_query_value(query_map, "sslmode")
    url_root_cert = _single_query_value(query_map, "sslrootcert")

    env_ssl_mode_raw = (os.environ.get("DB_SSL_MODE") if db_ssl_mode is None else db_ssl_mode)
    env_ssl_mode = env_ssl_mode_raw.strip().lower() if isinstance(env_ssl_mode_raw, str) and env_ssl_mode_raw.strip() else None
    url_ssl_mode_norm = url_ssl_mode.lower() if url_ssl_mode is not None else None

    if url_ssl_mode_norm is not None and env_ssl_mode is not None and url_ssl_mode_norm != env_ssl_mode:
        raise ValueError("Conflicting database TLS sslmode settings between DATABASE_URL and DB_SSL_MODE")

    if url_ssl_mode_norm is not None:
        effective_sslmode = url_ssl_mode_norm
    elif env_ssl_mode is not None:
        effective_sslmode = env_ssl_mode
    else:
        effective_sslmode = "verify-full" if is_prod else "prefer"

    if effective_sslmode not in SUPPORTED_DB_SSL_MODES:
        raise ValueError("Unsupported database TLS sslmode value")

    unix_socket = _is_unix_socket_pg_target(parsed, query_map)
    if is_prod:
        if unix_socket or not parsed.host:
            raise RuntimeError(
                "CRITICAL: Production PostgreSQL configuration requires a TCP hostname for verify-full TLS verification!"
            )
        if effective_sslmode != "verify-full":
            raise RuntimeError(
                "CRITICAL: Production PostgreSQL connections MUST use sslmode=verify-full (no require or plaintext fallback permitted)!"
            )

    env_cert_raw = (os.environ.get("DB_SSL_ROOT_CERT") if db_ssl_root_cert is None else db_ssl_root_cert)
    env_cert = env_cert_raw.strip() if isinstance(env_cert_raw, str) and env_cert_raw.strip() else None

    if url_root_cert is not None and env_cert is not None:
        if os.path.abspath(url_root_cert) != os.path.abspath(env_cert):
            raise ValueError("Conflicting database TLS root certificate paths between DATABASE_URL and DB_SSL_ROOT_CERT")

    raw_cert = url_root_cert if url_root_cert is not None else env_cert
    if raw_cert is not None and effective_sslmode == "disable":
        raise ValueError("Custom database TLS root certificate cannot be configured when sslmode=disable")

    root_cert_path: Optional[str] = None
    root_cert_sha256: Optional[str] = None
    if raw_cert is not None:
        root_cert_path, root_cert_sha256 = _validate_and_hash_root_cert(raw_cert)

    # Local dev Unix domain sockets (e.g. pgserver) do not negotiate TCP TLS unless explicitly verified on TCP
    if unix_socket and url_ssl_mode_norm is None and env_ssl_mode is None:
        effective_sslmode = "disable"

    norm_url_obj = parsed.set(drivername="postgresql+asyncpg", query=query_map)
    normalized_url = norm_url_obj.render_as_string(hide_password=False)
    host_label = parsed.host or ("unix-socket" if unix_socket else "<unknown-host>")
    if parsed.host and ":" in parsed.host and not parsed.host.startswith("["):
        host_label = f"[{parsed.host}]"
    port_label = f":{parsed.port}" if parsed.port else ""
    db_label = f"/{parsed.database}" if parsed.database else ""
    redacted_target = f"postgresql+asyncpg://{host_label}{port_label}{db_label}"

    return DatabaseConfigSnapshot(
        is_production=is_prod,
        dialect="postgresql+asyncpg",
        normalized_url=normalized_url,
        redacted_target=redacted_target,
        sslmode=effective_sslmode,
        root_cert_path=root_cert_path,
        root_cert_sha256=root_cert_sha256,
    )


def validate_production_database_config(env: Optional[str] = None) -> DatabaseConfigSnapshot:
    """Validates live database & TLS configuration, failing closed on invalid production settings."""
    return resolve_database_config(env=env)


def build_asyncpg_ssl_argument(db_cfg: DatabaseConfigSnapshot) -> Any:
    """Builds the explicit asyncpg connect_args['ssl'] parameter without silent downgrades."""
    if db_cfg.dialect != "postgresql+asyncpg":
        return None
    mode = db_cfg.sslmode
    if mode == "disable":
        return False
    if mode in ("allow", "prefer"):
        return mode
    if mode == "require":
        if db_cfg.is_production:
            raise RuntimeError("CRITICAL: sslmode=require is prohibited in production; verify-full is required")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx
    if mode == "verify-ca":
        if db_cfg.is_production:
            raise RuntimeError("CRITICAL: sslmode=verify-ca is prohibited as production default; verify-full is required")
        ctx = ssl.create_default_context(cafile=db_cfg.root_cert_path)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx
    if mode == "verify-full":
        ctx = ssl.create_default_context(cafile=db_cfg.root_cert_path)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.check_hostname = True
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx
    raise ValueError("Unsupported database TLS sslmode value")


def _hash_cert_path_nonraising(raw_path: str) -> str:
    clean = (raw_path or "").strip()
    if not clean:
        return ""
    abs_path = os.path.abspath(clean)
    try:
        if not os.path.isfile(abs_path):
            return "<missing>"
        with open(abs_path, "rb") as f:
            return f"sha256:{hashlib.sha256(f.read()).hexdigest()}"
    except OSError:
        return "<unreadable>"


def compute_database_config_fingerprint(
    db_cfg: DatabaseConfigSnapshot,
) -> Tuple[bool, str, str, str, str, str]:
    """Returns an immutable non-secret fingerprint of a resolved engine/database config and CA bytes."""
    url_hash = hashlib.sha256(db_cfg.normalized_url.encode("utf-8")).hexdigest()
    cert_path_hash = (
        hashlib.sha256(os.path.abspath(db_cfg.root_cert_path).encode("utf-8")).hexdigest()
        if db_cfg.root_cert_path
        else ""
    )
    return (
        db_cfg.is_production,
        db_cfg.dialect,
        url_hash,
        db_cfg.sslmode or "",
        cert_path_hash,
        db_cfg.root_cert_sha256 or "",
    )


def compute_database_env_fingerprint(env: Optional[str] = None) -> Tuple[bool, str, str, str, str]:
    """Non-raising fingerprint of database & TLS env inputs plus CA file bytes for lifespan drift detection."""
    is_prod = is_production_environment(env)
    raw_url = os.environ.get("DATABASE_URL")
    url_hash = hashlib.sha256((raw_url or "").strip().encode("utf-8")).hexdigest() if raw_url is not None else "<unset>"
    ssl_mode = (os.environ.get("DB_SSL_MODE") or "").strip().lower()
    raw_cert = (os.environ.get("DB_SSL_ROOT_CERT") or "").strip()
    if not raw_cert and raw_url:
        try:
            from sqlalchemy.engine import make_url
            parsed_url = make_url(raw_url.strip())
            q_cert = parsed_url.query.get("sslrootcert")
            if isinstance(q_cert, (list, tuple)):
                raw_cert = str(q_cert[-1]).strip() if q_cert else ""
            elif isinstance(q_cert, str):
                raw_cert = q_cert.strip()
        except Exception:
            raw_cert = ""
    cert_path_hash = hashlib.sha256(os.path.abspath(raw_cert).encode("utf-8")).hexdigest() if raw_cert else ""
    cert_content_hash = _hash_cert_path_nonraising(raw_cert)
    return (is_prod, url_hash, ssl_mode, cert_path_hash, cert_content_hash)


def _resolve_corpus_manifest_path() -> str:
    # 1. Check explicit env var
    env_path = os.environ.get("CORPUS_MANIFEST_PATH")
    if env_path and os.path.exists(env_path):
        return os.path.abspath(env_path)

    # 2. Check packaged data inside app/data/
    bundled_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "data", "promoted_corpus_manifest.json")
    )
    if os.path.exists(bundled_path):
        return bundled_path

    # 3. Check monorepo path (research/phase_6C/promoted_corpus_manifest.json)
    repo_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "research", "phase_6C", "promoted_corpus_manifest.json")
    )
    if os.path.exists(repo_path):
        return repo_path

    return bundled_path


def _resolve_surgical_manifest_path() -> str:
    # 1. Check explicit env var
    env_path = os.environ.get("SURGICAL_MANIFEST_PATH")
    if env_path and os.path.exists(env_path):
        return os.path.abspath(env_path)

    # 2. Check packaged data inside app/data/
    bundled_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "data", "dr_momenul_surgical_corpus_manifest.json")
    )
    if os.path.exists(bundled_path):
        return bundled_path

    # 3. Check monorepo knowledge-base path
    repo_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "knowledge-base", "processed_surgical_corpus", "dr_momenul_surgical_corpus_manifest.json")
    )
    if os.path.exists(repo_path):
        return repo_path

    return bundled_path


def _resolve_surgical_embeddings_path() -> str:
    # 1. Check explicit env var
    env_path = os.environ.get("SURGICAL_EMBEDDINGS_PATH")
    if env_path and os.path.exists(env_path):
        return os.path.abspath(env_path)

    # 2. Check packaged data inside app/data/
    bundled_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "data", "dr_momenul_surgical_embeddings.npy")
    )
    if os.path.exists(bundled_path):
        return bundled_path

    # 3. Check monorepo knowledge-base path
    repo_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "knowledge-base", "processed_surgical_corpus", "dr_momenul_surgical_embeddings.npy")
    )
    if os.path.exists(repo_path):
        return repo_path

    return bundled_path


def _resolve_surgical_metadata_path() -> str:
    # 1. Check explicit env var
    env_path = os.environ.get("SURGICAL_METADATA_PATH")
    if env_path and os.path.exists(env_path):
        return os.path.abspath(env_path)

    # 2. Check packaged data inside app/data/
    bundled_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "data", "dr_momenul_surgical_embeddings.meta.json")
    )
    if os.path.exists(bundled_path):
        return bundled_path

    # 3. Check monorepo knowledge-base path
    repo_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "knowledge-base", "processed_surgical_corpus", "dr_momenul_surgical_embeddings.meta.json")
    )
    if os.path.exists(repo_path):
        return repo_path

    return bundled_path


class AppSettings(BaseModel):
    APP_NAME: str = "Dr. Md. Momenul Islam - Clinical Health Intelligence"
    API_V1_PREFIX: str = "/api/v1"
    PROJECT_VERSION: str = "0.7.0-prototype"
    ENVIRONMENT: str = os.environ.get("ENVIRONMENT", "research_development")
    PORT: int = int(os.environ.get("PORT", "8000"))
    HOST: str = os.environ.get("HOST", "0.0.0.0")

    # CORS & Edge Security Configuration
    CORS_ORIGINS: str = os.environ.get("CORS_ORIGINS", DEV_DEFAULT_CORS_ORIGINS)
    TRUSTED_PROXY_CIDRS: str = (
        os.environ.get("TRUSTED_PROXY_CIDRS")
        or os.environ.get("RATE_LIMIT_TRUSTED_PROXIES", "")
    )
    ENABLE_HSTS: bool = os.environ.get("ENABLE_HSTS", "false").strip().lower() in ("true", "1", "yes")

    def get_cors_origins(self) -> List[str]:
        raw = os.environ.get("CORS_ORIGINS", self.CORS_ORIGINS) if not is_production_environment() else None
        return get_validated_cors_origins(raw_cors=raw)

    # Corpus Lifecycle Configuration — Phase 6C Promoted
    ACTIVE_CORPUS_NAME: str = "NHS_14_CONDITIONS"
    ACTIVE_CORPUS_MANIFEST_PATH: str = _resolve_corpus_manifest_path()
    # Legacy alias
    CORPUS_MANIFEST_PATH: str = ACTIVE_CORPUS_MANIFEST_PATH

    # Surgical Corpus Configuration — Dr. Md. Momenul Islam Knowledge Base (Phase 2 Dual-Corpus)
    SURGICAL_CORPUS_NAME: str = "DR_MOMENUL_ISLAM_SURGICAL_CORPUS"
    SURGICAL_CORPUS_MANIFEST_PATH: str = _resolve_surgical_manifest_path()
    SURGICAL_EMBEDDINGS_PATH: str = _resolve_surgical_embeddings_path()
    SURGICAL_METADATA_PATH: str = _resolve_surgical_metadata_path()
    SURGICAL_EMBEDDINGS_MMAP: bool = os.environ.get("SURGICAL_EMBEDDINGS_MMAP", "true").lower() in ("true", "1", "yes")
    ROUTER_MODE: str = os.environ.get("ROUTER_MODE", "AUTO")  # Options: "AUTO", "NHS_ONLY", "SURGERY_ONLY", "DUAL_FUSION"
    SURGICAL_DENSE_K: int = 15
    SURGICAL_TOP_K_FINAL: int = 5

    # Pre-promotion backup for rollback
    PRE_PROMOTION_BACKUP_PATH: str = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "research", "phase_6C", "backups", "pre_promotion_active_manifest.json")
    )

    # Staged corpus (now empty — all promoted)
    STAGED_RESEARCH_CORPUS_NAME: str = "STAGED_EMPTY"
    STAGED_RESEARCH_MANIFEST_PATH: str = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "research", "gate_5_27_ingestion", "provenance_manifest.json")
    )

    # Retrieval Configuration (Promoted Candidate B — Phase 7A; Parent Strategy 5 from Gate 5.24.1 / Gate 5.29)
    RETRIEVAL_RUNTIME: str = os.environ.get("RETRIEVAL_RUNTIME", "legacy")  # Options: "legacy" (Candidate B, PyTorch), "lite" / "onnx" (Candidate C Lite, Pure ONNX)
    RETRIEVAL_STRATEGY: str = "STRATEGY_5_DUAL_TOPICAL_LEXICAL_ANCHOR"
    ACTIVE_RETRIEVAL_CANDIDATE: str = "CANDIDATE_B_CONTEXT_AWARE_DISAMBIGUATION"
    CANDIDATE_B_FREEZE_SHA256: str = "92224DC6CB0F81C92B8A2869AC562D6CC63B291E36D373F6FE22B524F594EC8A"
    PARENT_STRATEGY_SHA256: str = "1cc216db046264d52bb05616e20123c71b77b56623b17a14c018d0e743ad86ae"
    # Legacy alias
    FROZEN_CANDIDATE_SHA256: str = PARENT_STRATEGY_SHA256
    DENSE_MODEL_NAME: str = "intfloat/multilingual-e5-small"
    RERANKER_MODEL_NAME: str = "BAAI/bge-reranker-v2-m3"
    DENSE_K: int = 15
    TOP_K_FINAL: int = 5
    OVERVIEW_DEBIAS_MULTIPLIER: float = 0.85
    LAMBDA_DENSE_FUSION: float = 0.10
    ALPHA_LEXICAL_OVERLAP: float = 0.03

    # LLM Generation Configuration (Phase 6D Architecture — Generation Disabled by Protocol)
    GENERATION_ENABLED: bool = os.environ.get("GENERATION_ENABLED", "false").lower() in ("true", "1", "yes")
    LLM_PROVIDER: str = os.environ.get("LLM_PROVIDER", "disabled")  # Options: "disabled", "mock", "gemini", "openai", "ollama"
    LLM_MODEL_NAME: str = os.environ.get("LLM_MODEL_NAME", "disabled")
    LLM_API_KEY_ENV_VAR: str = "LLM_API_KEY"  # Environment variable name for secret loading (NEVER hardcoded)
    LLM_MAX_TOKENS: int = int(os.environ.get("LLM_MAX_TOKENS", "1024"))
    LLM_TEMPERATURE: float = float(os.environ.get("LLM_TEMPERATURE", "0.2"))
    LLM_TIMEOUT_SECONDS: int = int(os.environ.get("LLM_TIMEOUT_SECONDS", "30"))
    LLM_MAX_RETRIES: int = int(os.environ.get("LLM_MAX_RETRIES", "2"))

    # Database URL (canonical default matches database.py non-production fallback)
    DATABASE_URL: str = os.environ.get("DATABASE_URL", DEFAULT_NONPROD_DATABASE_URL)


settings = AppSettings()


def resolve_effective_generation_config() -> Tuple[bool, str, int, int]:
    """
    Canonical live resolver for generation enablement, provider, HTTP timeout, and retries.
    Reads current os.environ overrides with fallback to AppSettings.
    """
    raw_enabled = os.environ.get("GENERATION_ENABLED")
    if raw_enabled is not None:
        gen_enabled = raw_enabled.strip().lower() in ("true", "1", "yes")
    else:
        gen_enabled = bool(settings.GENERATION_ENABLED)

    eff_provider = os.environ.get("LLM_PROVIDER", settings.LLM_PROVIDER).strip().lower()

    try:
        timeout_sec = int(os.environ.get("LLM_TIMEOUT_SECONDS", str(settings.LLM_TIMEOUT_SECONDS)))
    except ValueError:
        timeout_sec = int(settings.LLM_TIMEOUT_SECONDS)

    try:
        max_retries = int(os.environ.get("LLM_MAX_RETRIES", str(settings.LLM_MAX_RETRIES)))
    except ValueError:
        max_retries = int(settings.LLM_MAX_RETRIES)

    return gen_enabled, eff_provider, timeout_sec, max_retries


def is_external_llm_provider(provider_name: str) -> bool:
    """Returns True when provider_name denotes an external HTTP/remote model provider."""
    norm = (provider_name or "").strip().lower()
    return norm not in B1_NON_EXTERNAL_LLM_PROVIDERS


def validate_b1_transaction_generation_policy() -> None:
    """
    Enforces Stage 3.2 Option B1 transaction safety constraints:
    - Idle-in-transaction window (100s) must bracket the 75s retrieval cutoff while staying strictly
      below the 120s viva idempotency lease.
    - External multi-retry LLM generation must remain disabled until Option B2 (short-TX split
      with fenced finalization) lands.
    """
    if (
        PG_IDLE_IN_TX_TIMEOUT_MS < int(B1_RETRIEVAL_TIMEOUT_SEC * 1000)
        or PG_IDLE_IN_TX_TIMEOUT_MS >= B1_VIVA_IDEMPOTENCY_LEASE_SEC * 1000
    ):
        raise RuntimeError(
            "B1_TIMEOUT_INVARIANT_ERROR: PG_IDLE_IN_TX_TIMEOUT_MS must sit between retrieval deadline and idempotency lease."
        )

    gen_enabled, eff_provider, _timeout_sec, _max_retries = resolve_effective_generation_config()
    if is_production_environment() and eff_provider == "mock":
        raise RuntimeError(
            "MOCK_PROVIDER_FORBIDDEN_IN_PRODUCTION: LLM_PROVIDER='mock' is strictly prohibited in production environments."
        )
    if gen_enabled and is_external_llm_provider(eff_provider):
        raise RuntimeError(
            "B1_EXTERNAL_GENERATION_FORBIDDEN: External LLM generation is disabled under Option B1 "
            "(single transaction 100s idle-in-transaction / 120s lease ceiling); Option B2 transaction split required."
        )


GOOGLE_CALLBACK_PATH = "/api/v1/auth/google/callback"


def _google_origin(value: str, *, production: bool) -> bool:
    try:
        uri = urlsplit(value)
        port = uri.port
    except ValueError:
        return False
    if not uri.hostname or uri.username is not None or uri.password is not None:
        return False
    authority = uri.hostname + (f":{port}" if port else "")
    if value != f"{uri.scheme}://{authority}" or any(c.isspace() or c in "\\%" for c in value):
        return False
    return uri.scheme == "https" or (
        not production and uri.scheme == "http" and uri.hostname in {"localhost", "127.0.0.1"}
    )


@dataclass(frozen=True, repr=False)
class GoogleOAuthConfig:
    GOOGLE_OAUTH_CLIENT_ID: str
    GOOGLE_OAUTH_CLIENT_SECRET: str
    GOOGLE_OAUTH_REDIRECT_URI: str
    GOOGLE_OAUTH_ALLOWED_ORIGINS: tuple[str, ...]

    @property
    def google_oauth_enabled(self) -> bool:
        production = is_production_environment()
        redirect = self.GOOGLE_OAUTH_REDIRECT_URI
        return bool(
            self.GOOGLE_OAUTH_CLIENT_ID and self.GOOGLE_OAUTH_CLIENT_SECRET
            and redirect.endswith(GOOGLE_CALLBACK_PATH)
            and _google_origin(redirect[:-len(GOOGLE_CALLBACK_PATH)], production=production)
            and self.GOOGLE_OAUTH_ALLOWED_ORIGINS
            and all(_google_origin(origin, production=production) for origin in self.GOOGLE_OAUTH_ALLOWED_ORIGINS)
        )


def get_google_oauth_config() -> GoogleOAuthConfig:
    return GoogleOAuthConfig(
        os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip(),
        os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip(),
        os.getenv("GOOGLE_OAUTH_REDIRECT_URI", "").strip(),
        tuple(part.strip() for part in os.getenv("GOOGLE_OAUTH_ALLOWED_ORIGINS", "").split(",") if part.strip()),
    )
