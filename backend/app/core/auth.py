"""
Cryptographic Bearer Authentication & Candidate Principal Authorization.
Implements HMAC-SHA256 signed bearer tokens with expiration enforcement,
scope validation, candidate identity binding, and database state verification (B42-P3-01, B42-P5-03, B43-P2-01, B43-P2-02, B43-P3-01).
"""

import hmac
import hashlib
import base64
import json
import os
import math
import secrets
from datetime import datetime, timezone
from uuid import uuid4
from typing import Optional, Dict, Any, Annotated
from fastapi import HTTPException, status, Header, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

try:
    from app.models.schema import Account, Candidate, RevokedToken
    from app.core.database import (
        build_pg_timeout_http_exception,
        classify_pg_timeout_exception,
        get_db,
        safe_rollback_and_invalidate,
    )
    from app.core.config import is_production_environment
except ImportError:
    from backend.app.models.schema import Account, Candidate, RevokedToken
    from backend.app.core.database import (
        build_pg_timeout_http_exception,
        classify_pg_timeout_exception,
        get_db,
        safe_rollback_and_invalidate,
    )
    from backend.app.core.config import is_production_environment

MIN_AUTH_SECRET_BYTES = 32
_DEV_FALLBACK_AUTH_SECRET = "dev-only-viva-mentor-auth-secret-key-3.2-development-only-hmac-sha256"


def _validate_secret_str(raw: Any, source_label: str) -> bytes:
    """
    Validates an authentication secret strictly on UTF-8 encoded byte length (>= 32 bytes).
    Rejects non-strings, control characters, leading/trailing whitespace, empty strings, and
    invalid UTF-8 sequences without ever exposing secret material in error messages.
    """
    if not isinstance(raw, str):
        raise RuntimeError(
            f"FATAL: {source_label} must be a non-empty string "
            f"(minimum {MIN_AUTH_SECRET_BYTES} UTF-8 bytes; secret redacted)."
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw) or raw != raw.strip():
        raise RuntimeError(
            f"FATAL: {source_label} contains forbidden control or leading/trailing whitespace "
            "characters (secret redacted)."
        )
    if not raw:
        raise RuntimeError(
            f"FATAL: {source_label} is empty; authentication fails closed "
            f"(minimum {MIN_AUTH_SECRET_BYTES} UTF-8 bytes required)."
        )
    try:
        secret_bytes = raw.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise RuntimeError(
            f"FATAL: {source_label} is not valid UTF-8 encoding (secret redacted)."
        ) from exc
    if len(secret_bytes) < MIN_AUTH_SECRET_BYTES:
        raise RuntimeError(
            f"FATAL: {source_label} length ({len(secret_bytes)} bytes) is below minimum "
            f"{MIN_AUTH_SECRET_BYTES} UTF-8 bytes required."
        )
    return secret_bytes


def _resolve_and_validate_secret(secret: Optional[str] = None) -> bytes:
    """
    Resolves and strictly validates the HMAC secret key with deterministic precedence:
    1. Explicit `secret` parameter (if not None): validated strictly; never falls back to env or dev key.
    2. `VIVA_AUTH_SECRET` environment variable (if key exists in os.environ): validated strictly even if empty;
       never silently falls back to `JWT_HMAC_SECRET` or dev key.
    3. `JWT_HMAC_SECRET` environment variable (if key exists in os.environ): validated strictly;
       never silently falls back to dev key.
    4. Unconfigured environment: fails closed in production (`ENVIRONMENT=production|prod|live`);
       returns isolated development-only fallback key in non-production when both env vars are absent.
    """
    if secret is not None:
        return _validate_secret_str(secret, "Explicit HMAC auth secret")

    if "VIVA_AUTH_SECRET" in os.environ:
        return _validate_secret_str(os.environ["VIVA_AUTH_SECRET"], "VIVA_AUTH_SECRET")

    if "JWT_HMAC_SECRET" in os.environ:
        return _validate_secret_str(os.environ["JWT_HMAC_SECRET"], "JWT_HMAC_SECRET")

    env_val = os.environ.get("ENVIRONMENT", "").strip().lower()
    allowed_dev_envs = ("development", "dev", "local", "test", "testing")
    is_explicit_dev_or_pytest = env_val in allowed_dev_envs or (
        not env_val and bool(os.environ.get("PYTEST_CURRENT_TEST"))
    )
    if is_production_environment() or not is_explicit_dev_or_pytest:
        raise RuntimeError(
            "FATAL: VIVA_AUTH_SECRET or JWT_HMAC_SECRET must be configured with at least "
            f"{MIN_AUTH_SECRET_BYTES} UTF-8 bytes in production or unrecognized environments."
        )

    return _DEV_FALLBACK_AUTH_SECRET.encode("utf-8")

def get_auth_secret() -> str:
    """Public accessor returning string representation of resolved secret."""
    return _resolve_and_validate_secret().decode("utf-8")

def validate_startup_secrets() -> None:
    """Validate each signing key and enforce production role isolation."""
    if is_production_environment():
        names = ("VIVA_AUTH_SECRET", *_PRIVILEGED_SECRET_NAMES.values())
        keys = []
        for name in names:
            raw = os.environ.get(name)
            key = _validate_secret_str(raw, name)
            normalized = raw.lower().replace("_", "-")
            if (
                len(raw) < 16 or len(set(raw)) == 1 or raw == _DEV_FALLBACK_AUTH_SECRET
                or normalized.startswith(("change-me", "changeme", "replace-me", "placeholder", "dev-only"))
            ):
                raise RuntimeError(f"FATAL: {name} is weak or a placeholder (secret redacted).")
            keys.append(key)
        if len(set(keys)) != len(names):
            raise RuntimeError("FATAL: VIVA_AUTH_SECRET, ADMIN_JWT_SECRET and DEV_JWT_SECRET must be distinct.")
        return

    get_auth_secret()
    for name in _PRIVILEGED_SECRET_NAMES.values():
        if name in os.environ:
            _validate_secret_str(os.environ[name], name)


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")

def b64url_decode(data: str) -> bytes:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("utf-8"))

def create_candidate_token(
    candidate_id: str,
    exp_sec: int = 3600,
    secret: Optional[str] = None,
    scope: str = "viva_candidate"
) -> str:
    """Creates an HMAC-SHA256 signed bearer token bound to a candidate principal."""
    if isinstance(exp_sec, bool) or not isinstance(exp_sec, int) or not (0 < exp_sec <= 86400 * 7):
        raise ValueError(f"exp_sec must be an integer between 1 and 604800 (7 days), got {exp_sec}")
    sec = _resolve_and_validate_secret(secret)
    now = int(datetime.now(timezone.utc).timestamp())
    header_bytes = json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    payload_bytes = json.dumps({
        "sub": candidate_id,
        "iat": now,
        "exp": now + exp_sec,
        "scope": scope
    }, separators=(",", ":")).encode("utf-8")

    h_b64 = b64url_encode(header_bytes)
    p_b64 = b64url_encode(payload_bytes)
    signing_input = f"{h_b64}.{p_b64}".encode("utf-8")
    sig = hmac.new(sec, signing_input, hashlib.sha256).digest()
    sig_b64 = b64url_encode(sig)
    return f"{h_b64}.{p_b64}.{sig_b64}"

def verify_candidate_token(
    token: str,
    secret: Optional[str] = None,
    required_scope: Optional[str] = "viva_candidate"
) -> Dict[str, Any]:
    """
    Cryptographically verifies HMAC-SHA256 signature, expiration, and scope of bearer token.
    Raises HTTPException(401) on malformed, expired, or invalid signatures.
    Raises HTTPException(403) on scope mismatches (B43-P2-02).
    """
    if not token or not isinstance(token, str):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid token string"
        )
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed bearer token structure"
        )
    h_b64, p_b64, sig_b64 = parts
    sec = _resolve_and_validate_secret(secret)
    signing_input = f"{h_b64}.{p_b64}".encode("utf-8")
    expected_sig = hmac.new(sec, signing_input, hashlib.sha256).digest()
    expected_sig_b64 = b64url_encode(expected_sig)

    try:
        sig_bytes = sig_b64.encode("ascii")
        expected_sig_bytes = expected_sig_b64.encode("ascii")
    except UnicodeEncodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed bearer token signature encoding"
        ) from exc

    if not hmac.compare_digest(sig_bytes, expected_sig_bytes):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token cryptographic signature"
        )

    try:
        header = json.loads(b64url_decode(h_b64).decode("utf-8"))
        if not isinstance(header, dict) or header.get("alg") != "HS256" or header.get("typ") != "JWT":
            raise ValueError("Invalid JWT header format or algorithm")
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token header structure"
        )

    try:
        payload = json.loads(b64url_decode(p_b64).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Payload must be a JSON dictionary")
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload encoding"
        )

    now = int(datetime.now(timezone.utc).timestamp())
    exp = payload.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token expiration timestamp format"
        )
    try:
        if not (0 < exp < 253402300799):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token expiration timestamp out of valid bounds"
            )
        if isinstance(exp, float) and not math.isfinite(exp):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token expiration timestamp format"
            )
    except (OverflowError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token expiration timestamp overflow or invalid"
        )
    if exp <= now:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token has expired"
        )

    iat = payload.get("iat")
    if iat is None or isinstance(iat, bool) or not isinstance(iat, (int, float)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid token issued-at timestamp format"
        )
    try:
        if not (0 < iat < 253402300799):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token issued-at timestamp out of valid bounds"
            )
        if isinstance(iat, float) and not math.isfinite(iat):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid token issued-at timestamp format"
            )
    except (OverflowError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token issued-at timestamp overflow or invalid"
        )
    if iat > now + 300:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token issued-at timestamp in future (clock skew)"
        )
    if exp < iat:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token expiration cannot precede issued-at timestamp"
        )
    # Maximum allowable token lifetime: 7 days (604800 seconds) (B43-P2-02)
    if (exp - iat) > (86400 * 7):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token lifetime exceeds maximum allowable threshold (7 days)"
        )

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing required candidate subject"
        )

    # Scope validation (B43-P2-02)
    if required_scope is not None:
        token_scope = payload.get("scope")
        if not isinstance(token_scope, str) or token_scope != required_scope:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Token scope '{token_scope}' does not match required scope '{required_scope}'"
            )

    return payload

async def get_authenticated_candidate(
    authorization: Annotated[Optional[str], Header(alias="Authorization")] = None,
    db: AsyncSession = Depends(get_db)
) -> Candidate:
    """
    FastAPI dependency extracting Bearer token from Authorization header,
    verifying signature and scope, and confirming candidate exists and is ACTIVE
    in database (B43-P3-01, ARCH-P3-02).
    Secret is resolved internally via trusted server configuration.
    Scope is strictly enforced as 'viva_candidate' internally.
    Neither secret nor scope can be injected or manipulated via client parameters.
    """
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header is required"
        )
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header must follow Bearer <token> format"
        )
    token = parts[1].strip()
    payload = verify_candidate_token(token, secret=None, required_scope="viva_candidate")
    cand_id = payload["sub"]

    stmt = select(Candidate).where(Candidate.id == cand_id)
    try:
        res = await db.execute(stmt)
        cand = res.scalar_one_or_none()
    except Exception as exc:
        classified = classify_pg_timeout_exception(exc)
        if classified is not None:
            await safe_rollback_and_invalidate(db, exc)
            raise build_pg_timeout_http_exception(classified, route_name="auth.candidate_lookup") from None
        await safe_rollback_and_invalidate(db)
        raise
    if cand is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated candidate record not found in system"
        )
    if cand.status != "ACTIVE":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Candidate account is inactive (status: {cand.status})"
        )
    return cand

# Canonical alias unifying candidate authentication dependency across B.4.11 and B.4.12
get_current_active_candidate = get_authenticated_candidate



_PRIVILEGED_SECRET_NAMES = {"admin": "ADMIN_JWT_SECRET", "developer": "DEV_JWT_SECRET"}
_ROLES = ("learner", "admin", "developer")
_PASSWORD_ITERATIONS = 210_000


def get_role_secret(role: str) -> str:
    if role == "learner":
        return get_auth_secret()
    name = _PRIVILEGED_SECRET_NAMES.get(role)
    if name is None:
        raise ValueError("Unknown account role")
    if name in os.environ:
        return _validate_secret_str(os.environ[name], name).decode("utf-8")
    environment = os.environ.get("ENVIRONMENT", "").strip().lower()
    if environment in {"development", "dev", "local", "test", "testing"} and not is_production_environment():
        return f"{_DEV_FALLBACK_AUTH_SECRET}:{role}"
    raise RuntimeError(f"FATAL: {name} must be configured for {role} authentication.")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${_PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, password_hash: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = password_hash.split("$")
        salt, expected = bytes.fromhex(salt_hex), bytes.fromhex(digest_hex)
    except (AttributeError, ValueError):
        return False
    if algorithm != "pbkdf2_sha256" or iterations != str(_PASSWORD_ITERATIONS):
        return False
    if len(salt) != 16 or len(expected) != 32:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PASSWORD_ITERATIONS)
    return hmac.compare_digest(digest, expected)


def create_role_token(
    account_id: str, candidate_id: Optional[str], role: str,
    token_version: int, expires_minutes: int = 60,
) -> str:
    if type(expires_minutes) is not int or not 1 <= expires_minutes <= 7 * 24 * 60:
        raise ValueError("Invalid role token lifetime")
    now = int(datetime.now(timezone.utc).timestamp())
    header = b64url_encode(b'{"alg":"HS256","typ":"JWT"}')
    payload = b64url_encode(json.dumps({
        "iss": "drmomenul-api", "aud": f"drmomenul-{role}", "sub": account_id,
        "jti": uuid4().hex, "role": role, "tv": token_version, "cid": candidate_id,
        "iat": now, "exp": now + expires_minutes * 60,
    }, separators=(",", ":")).encode())
    signed = f"{header}.{payload}"
    signature = hmac.new(get_role_secret(role).encode(), signed.encode(), hashlib.sha256)
    return f"{signed}.{b64url_encode(signature.digest())}"


def verify_role_token(token: str, expected_role: Optional[str]) -> Dict[str, Any]:
    # Use the unverified claim only to select a key from the fixed role allowlist.
    try:
        if len(token) > 4096:
            raise ValueError
        _, encoded, _ = token.split(".")
        role = json.loads(b64url_decode(encoded))["role"]
        if role not in _ROLES:
            raise ValueError
    except (ValueError, TypeError, KeyError, RecursionError):
        raise HTTPException(401, "Invalid role token") from None

    try:
        secret = get_role_secret(role)
    except RuntimeError:
        raise HTTPException(503, "Account authentication unavailable") from None
    payload = verify_candidate_token(token, secret=secret, required_scope=None)
    jti = payload.get("jti")
    cid = payload.get("cid")
    if (
        payload.get("iss") != "drmomenul-api"
        or payload.get("aud") != f"drmomenul-{role}"
        or not isinstance(jti, str) or not 1 <= len(jti) <= 64
        or len(payload["sub"]) > 36
        or type(payload.get("tv")) is not int or payload["tv"] < 1
        or type(payload["exp"]) is not int
        or "cid" not in payload
        or (cid is not None and (not isinstance(cid, str) or not 1 <= len(cid) <= 36))
    ):
        raise HTTPException(401, "Invalid role token claims")
    if expected_role is not None and role != expected_role:
        raise HTTPException(403, "Account role is forbidden")
    return payload


async def get_authenticated_account(
    authorization: Annotated[Optional[str], Header()] = None,
    db: AsyncSession = Depends(get_db),
) -> tuple[Account, Dict[str, Any]]:
    parts = (authorization or "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(401, "Bearer token required")
    payload = verify_role_token(parts[1], None)
    account = await db.get(Account, payload["sub"])
    if (
        account is None or account.status != "ACTIVE"
        or account.token_version != payload["tv"] or account.role != payload["role"]
        or await db.get(RevokedToken, payload["jti"]) is not None
    ):
        raise HTTPException(401, "Account token is no longer valid")
    return account, payload


def _require_role(role: str):
    async def dependency(
        principal: tuple[Account, Dict[str, Any]] = Depends(get_authenticated_account),
    ) -> Account:
        account, _ = principal
        if account.role != role:
            raise HTTPException(403, "Account role is forbidden")
        return account

    return dependency


require_study_learner = _require_role("learner")
require_admin = _require_role("admin")
require_developer = _require_role("developer")
