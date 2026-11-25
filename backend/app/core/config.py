"""
Application configuration for Dr. Md. Momenul Islam Backend.
"""

from dataclasses import dataclass
import ipaddress
import os
from typing import Iterable, List, Optional, Tuple, Union
from urllib.parse import urlsplit
from pydantic import BaseModel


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

    # Database URL
    DATABASE_URL: str = os.environ.get("DATABASE_URL", "sqlite:///./prototype_app.db")


settings = AppSettings()
