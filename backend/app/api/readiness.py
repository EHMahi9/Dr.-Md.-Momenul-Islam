import os
import hashlib
import logging
from typing import Tuple, Dict, Any
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger("dr_momenul_islam.readiness")

FROZEN_MANIFEST_SHA256 = "8A886B18366C91110A860D9C8C75E5F88CDBFE6DBB3F2F03EE6E75F643EC8C72"
FROZEN_EMBEDDINGS_SHA256 = "BAB7702658BB5C87248B991659D987150A280BC944C2E50863786E0098A01BD1"

async def check_readiness(
    db_session: AsyncSession,
    manifest_path: str,
    embeddings_path: str,
    include_diagnostics: bool = False
) -> Tuple[bool, Dict[str, Any]]:
    """
    Evaluates system readiness across DB, corpus manifest, embeddings, and secrets.
    Sanitizes public response (B41-P2-07): internal error strings and digests are not disclosed
    unless include_diagnostics=True.
    """
    checks = {
        "database": False,
        "manifest": False,
        "embeddings": False,
        "secrets": False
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
                    checks["manifest_diagnostic"] = f"Digest mismatch"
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
                    checks["embeddings_diagnostic"] = f"Digest mismatch"
                return False, {"status": "unhealthy", "checks": checks}
        except Exception as e:
            logger.error(f"Error reading embeddings: {e}")
            return False, {"status": "unhealthy", "checks": checks}
    else:
        logger.error("Embeddings file missing")
        return False, {"status": "unhealthy", "checks": checks}

    # 4. Secrets conditional check
    generation_enabled = os.getenv("GENERATION_ENABLED", "false").lower() == "true"
    if generation_enabled:
        api_key = os.getenv("GEMINI_API_KEY", "")
        if api_key:
            checks["secrets"] = True
        else:
            logger.error("GEMINI_API_KEY missing with generation enabled")
            return False, {"status": "unhealthy", "checks": checks}
    else:
        checks["secrets"] = True # Cleanly satisfied when generation is disabled

    return True, {"status": "ready", "checks": checks}

