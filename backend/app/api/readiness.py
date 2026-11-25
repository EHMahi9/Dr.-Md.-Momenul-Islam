import os
import hashlib
import logging
from typing import Tuple, Dict, Any
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings, is_production_environment
from app.services.llm_provider import create_llm_provider

logger = logging.getLogger("dr_momenul_islam.readiness")

FROZEN_MANIFEST_SHA256 = "8A886B18366C91110A860D9C8C75E5F88CDBFE6DBB3F2F03EE6E75F643EC8C72"
FROZEN_EMBEDDINGS_SHA256 = "BAB7702658BB5C87248B991659D987150A280BC944C2E50863786E0098A01BD1"


def _resolve_generation_flags() -> Tuple[bool, str]:
    """Resolves live GENERATION_ENABLED and effective LLM_PROVIDER consistently with generation service."""
    raw_enabled = os.environ.get("GENERATION_ENABLED")
    if raw_enabled is not None:
        gen_enabled = raw_enabled.strip().lower() in ("true", "1", "yes")
    else:
        gen_enabled = bool(settings.GENERATION_ENABLED)

    eff_provider = os.environ.get("LLM_PROVIDER", settings.LLM_PROVIDER).strip().lower()
    return gen_enabled, eff_provider


async def check_readiness(
    db_session: AsyncSession,
    manifest_path: str,
    embeddings_path: str,
    include_diagnostics: bool = False,
    retrieval_ready: bool = True,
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

    # 1. Database connectivity
    try:
        res = await db_session.execute(text("SELECT 1"))
        if res.scalar() == 1:
            checks["database"] = True
    except Exception as e:
        logger.error(f"Readiness DB check failed: {e}")
        if include_diagnostics:
            checks["database_diagnostic"] = str(e)
        return False, {"status": "unhealthy", "checks": checks}

    # 2. Manifest integrity
    if os.path.exists(manifest_path):
        try:
            with open(manifest_path, "rb") as f:
                m_bytes = f.read()
            m_sha = hashlib.sha256(m_bytes).hexdigest().upper()
            if m_sha == FROZEN_MANIFEST_SHA256:
                checks["manifest"] = True
            else:
                logger.error(f"Manifest digest mismatch: got {m_sha}")
                if include_diagnostics:
                    checks["manifest_diagnostic"] = "Digest mismatch"
                return False, {"status": "unhealthy", "checks": checks}
        except Exception as e:
            logger.error(f"Error reading manifest: {e}")
            return False, {"status": "unhealthy", "checks": checks}
    else:
        logger.error("Manifest file missing")
        return False, {"status": "unhealthy", "checks": checks}

    # 3. Embeddings integrity
    if os.path.exists(embeddings_path):
        try:
            with open(embeddings_path, "rb") as f:
                e_bytes = f.read()
            e_sha = hashlib.sha256(e_bytes).hexdigest().upper()
            if e_sha == FROZEN_EMBEDDINGS_SHA256:
                checks["embeddings"] = True
            else:
                logger.error(f"Embeddings digest mismatch: got {e_sha}")
                if include_diagnostics:
                    checks["embeddings_diagnostic"] = "Digest mismatch"
                return False, {"status": "unhealthy", "checks": checks}
        except Exception as e:
            logger.error(f"Error reading embeddings: {e}")
            return False, {"status": "unhealthy", "checks": checks}
    else:
        logger.error("Embeddings file missing")
        return False, {"status": "unhealthy", "checks": checks}

    # 4. Retrieval runtime capability
    checks["retrieval"] = bool(retrieval_ready)
    if not checks["retrieval"]:
        logger.error("Retrieval service unavailable or draining")
        if include_diagnostics:
            checks["retrieval_diagnostic"] = "Retrieval service unavailable or draining"
        return False, {"status": "unhealthy", "checks": checks}

    # 5. Provider-aligned generation & viva_turns readiness
    in_prod = is_production_environment()
    generation_enabled, eff_provider = _resolve_generation_flags()

    if not generation_enabled:
        checks["secrets"] = True  # No external LLM key required while disabled
        if in_prod:
            # Viva /sessions/{id}/turns fails closed with 503 when generation is disabled in production.
            checks["generation"] = False
            checks["viva_turns"] = False
            if include_diagnostics:
                checks["generation_diagnostic"] = "Generation disabled in production; viva /turns unavailable"
            return False, {"status": "not_ready", "checks": checks}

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

    if in_prod:
        # Built-in OpenAICompatibleProvider retries (~93s worst-case) + 75s retrieval exceed the 120s viva lease;
        # keep production generation/viva_turns not_ready until bounded external generation & lease coordination land.
        logger.warning(
            "Configured production provider '%s' has credentials present, but lacks hard <=40s bound inside 120s viva lease",
            eff_provider,
        )
        checks["generation"] = False
        checks["viva_turns"] = False
        if include_diagnostics:
            checks["generation_diagnostic"] = "External HTTP provider retry latency is unbounded within 120s viva lease"
        return False, {"status": "not_ready", "checks": checks}

    checks["generation"] = True
    checks["viva_turns"] = True
    return True, {"status": "ready", "checks": checks}
