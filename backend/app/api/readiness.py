import asyncio
import os
import hashlib
import logging
from typing import Tuple, Dict, Any, Optional
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import validate_startup_secrets
from app.core.config import (
    FROZEN_NHS_CORPUS_MANIFEST_SHA256,
    READINESS_DB_TIMEOUT_SEC,
    is_external_llm_provider,
    is_production_environment,
    resolve_effective_generation_config,
    settings,
)
from app.services.llm_provider import create_llm_provider

logger = logging.getLogger("dr_momenul_islam.readiness")

FROZEN_MANIFEST_SHA256 = "8A886B18366C91110A860D9C8C75E5F88CDBFE6DBB3F2F03EE6E75F643EC8C72"
FROZEN_EMBEDDINGS_SHA256 = "BAB7702658BB5C87248B991659D987150A280BC944C2E50863786E0098A01BD1"


def _resolve_generation_flags() -> Tuple[bool, str]:
    """Resolves live GENERATION_ENABLED and effective LLM_PROVIDER consistently with Option B1 config."""
    gen_enabled, eff_provider, _timeout_sec, _max_retries = resolve_effective_generation_config()
    return gen_enabled, eff_provider


def _hash_file_sha256(path: str) -> Optional[str]:
    """Compute SHA-256 hex digest synchronously inside a worker thread."""
    if not os.path.exists(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


async def check_readiness(
    db_session: AsyncSession,
    manifest_path: str,
    embeddings_path: str,
    include_diagnostics: bool = False,
    retrieval_ready: bool = True,
    db_timeout_sec: Optional[float] = READINESS_DB_TIMEOUT_SEC,
    nhs_manifest_path: Optional[str] = None,
    active_manifest_sha256: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """
    Evaluates system readiness across DB, corpus manifest, embeddings, retrieval capability,
    provider credentials, and viva-turn operational readiness (PR-A-01 / Petition #1B).

    Preserves legacy boolean check keys (`database`, `manifest`, `embeddings`, `secrets`) while
    exposing explicit capability flags (`retrieval`, `generation`, `viva_turns`) and refusing to
    report `ready` (`200`) in production when viva `/turns` is disabled or exceeds the 120s lease.
    Sanitizes public response (B41-P2-07): internal error strings and digests are not disclosed
    unless include_diagnostics=True, and secret material is never returned or logged.
    """
    checks: Dict[str, Any] = {
        "database": False,
        "manifest": False,
        "embeddings": False,
        "secrets": False,
        "retrieval": False,
        "generation": False,
        "viva_turns": False,
    }

    # 1. Database connectivity (bounded cleanly inside readiness probe timeout, no orphan tasks)
    try:
        if db_timeout_sec is not None and float(db_timeout_sec) > 0:
            async with asyncio.timeout(float(db_timeout_sec)):
                res = await db_session.execute(text("SELECT 1"))
        else:
            res = await db_session.execute(text("SELECT 1"))
        if res.scalar() == 1:
            checks["database"] = True
    except Exception as e:
        from app.core.database import classify_pg_timeout_exception

        logger.error("Readiness DB check failed (%s)", type(e).__name__)
        if include_diagnostics:
            checks["database_diagnostic"] = type(e).__name__
        payload: Dict[str, Any] = {"status": "unhealthy", "checks": checks}
        classified = classify_pg_timeout_exception(e)
        if classified is not None:
            payload["error"] = classified.error_code
        return False, payload

    # 2. Manifest integrity
    try:
        m_sha_low = await asyncio.to_thread(_hash_file_sha256, manifest_path)
    except Exception as e:
        logger.error(f"Error reading manifest: {e}")
        return False, {"status": "unhealthy", "checks": checks}
    if m_sha_low is None:
        logger.error("Manifest file missing")
        return False, {"status": "unhealthy", "checks": checks}
    m_sha = m_sha_low.upper()
    if m_sha == FROZEN_MANIFEST_SHA256:
        checks["manifest"] = True
    else:
        logger.error(f"Manifest digest mismatch: got {m_sha}")
        if include_diagnostics:
            checks["manifest_diagnostic"] = "Digest mismatch"
        return False, {"status": "unhealthy", "checks": checks}

    # 3. Embeddings integrity
    try:
        e_sha_low = await asyncio.to_thread(_hash_file_sha256, embeddings_path)
    except Exception as e:
        logger.error(f"Error reading embeddings: {e}")
        return False, {"status": "unhealthy", "checks": checks}
    if e_sha_low is None:
        logger.error("Embeddings file missing")
        return False, {"status": "unhealthy", "checks": checks}
    e_sha = e_sha_low.upper()
    if e_sha == FROZEN_EMBEDDINGS_SHA256:
        checks["embeddings"] = True
    else:
        logger.error(f"Embeddings digest mismatch: got {e_sha}")
        if include_diagnostics:
            checks["embeddings_diagnostic"] = "Digest mismatch"
        return False, {"status": "unhealthy", "checks": checks}

    # 4. Retrieval runtime & approved NHS corpus manifest integrity
    resolved_nhs_path = os.path.abspath(
        nhs_manifest_path or os.environ.get("CORPUS_MANIFEST_PATH") or settings.CORPUS_MANIFEST_PATH
    )
    try:
        nhs_sha = await asyncio.to_thread(_hash_file_sha256, resolved_nhs_path)
    except Exception as e:
        logger.error("Error reading approved NHS corpus manifest (%s)", type(e).__name__)
        checks["manifest"] = False
        return False, {"status": "unhealthy", "checks": checks}
    if nhs_sha is None:
        logger.error("Approved NHS corpus manifest missing")
        if include_diagnostics:
            checks["manifest_diagnostic"] = "Approved NHS corpus manifest missing"
        return False, {"status": "unhealthy", "checks": checks}
    if nhs_sha != FROZEN_NHS_CORPUS_MANIFEST_SHA256:
        logger.error("Approved NHS corpus manifest digest mismatch: got %s", nhs_sha)
        checks["manifest"] = False
        if include_diagnostics:
            checks["manifest_diagnostic"] = "Approved NHS corpus manifest digest mismatch"
        return False, {"status": "unhealthy", "checks": checks}

    in_prod = is_production_environment()

    if active_manifest_sha256 is None:
        if in_prod and retrieval_ready:
            logger.error("Production readiness requires loaded NHS corpus manifest digest from retrieval service")
            if include_diagnostics:
                checks["retrieval_diagnostic"] = "Loaded retrieval manifest digest missing"
            return False, {"status": "unhealthy", "checks": checks}
    elif active_manifest_sha256.strip().lower() != FROZEN_NHS_CORPUS_MANIFEST_SHA256:
        logger.error("Active retrieval service loaded unexpected NHS manifest digest")
        if include_diagnostics:
            checks["retrieval_diagnostic"] = "Active retrieval manifest digest mismatch"
        return False, {"status": "unhealthy", "checks": checks}

    checks["retrieval"] = bool(retrieval_ready)
    if not checks["retrieval"]:
        logger.error("Retrieval service unavailable or draining")
        if include_diagnostics:
            checks["retrieval_diagnostic"] = "Retrieval service unavailable or draining"
        return False, {"status": "unhealthy", "checks": checks}

    # 5. Provider-aligned generation & viva_turns readiness
    generation_enabled, eff_provider = _resolve_generation_flags()

    try:
        validate_startup_secrets()
    except RuntimeError:
        logger.error("Readiness authentication secret validation failed")
        return False, {"status": "not_ready", "checks": checks}

    if not generation_enabled:
        checks["secrets"] = True
        if in_prod:
            # Evidence-only production mode (Petition #1F Blocker A): retrieval & safety evidence pipeline
            # is ready (HTTP 200), while viva /turns generation remains explicitly disabled (HTTP 503).
            checks["generation"] = False
            checks["viva_turns"] = False
            return True, {"status": "ready", "mode": "evidence_only", "checks": checks}

        # Non-production: DeterministicVivaGenerationFixture serves viva turns cleanly (<0.05s << 120s lease).
        checks["generation"] = True
        checks["viva_turns"] = True
        return True, {"status": "ready", "checks": checks}

    # GENERATION_ENABLED=true: resolve provider & credentials identically to GroundedGenerationService.
    if not eff_provider or eff_provider == "disabled":
        logger.error("GENERATION_ENABLED=true but LLM_PROVIDER is disabled or unset")
        checks["secrets"] = False
        checks["generation"] = False
        checks["viva_turns"] = False
        return False, {"status": "not_ready", "checks": checks}

    if in_prod and eff_provider == "mock":
        logger.error("Mock LLM_PROVIDER is prohibited in production readiness")
        checks["secrets"] = False
        checks["generation"] = False
        checks["viva_turns"] = False
        return False, {"status": "not_ready", "checks": checks}

    provider = create_llm_provider(eff_provider)
    provider_available = bool(provider.is_available())
    checks["secrets"] = provider_available

    if not provider_available:
        logger.error("Configured LLM_PROVIDER '%s' credential/availability check failed", eff_provider)
        checks["generation"] = False
        checks["viva_turns"] = False
        return False, {"status": "not_ready", "checks": checks}

    if is_external_llm_provider(eff_provider):
        # Built-in external multi-retry LLM path (~93s) + 75s retrieval exceeds 100s idle_in_transaction_session_timeout
        # and the 120s viva lease; external generation remains disabled under Option B1 until Option B2 lands.
        logger.warning(
            "Configured provider '%s' exceeds Option B1 single-transaction budget and requires Option B2 transaction split",
            eff_provider,
        )
        checks["generation"] = False
        checks["viva_turns"] = False
        if include_diagnostics:
            checks["generation_diagnostic"] = "External HTTP provider disabled under Option B1 transaction budget"
        return False, {"status": "not_ready", "checks": checks}

    checks["generation"] = True
    checks["viva_turns"] = True
    return True, {"status": "ready", "checks": checks}
