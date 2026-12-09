"""
Stage 3.2-B.4.20 Petition #1F Final RC Gate Tests.

Exercises:
- #1F Blocker A: Production evidence-only readiness (`ENVIRONMENT=production` +
  `GENERATION_ENABLED=false` -> GET /api/v1/ready returns 200 `{status: "ready",
  mode: "evidence_only", checks: {...}}` with `generation=false`, `viva_turns=false`,
  `secrets=true`), Option B1 / mock / dev-fixture production guards, and viva
  `/sessions/{id}/turns` failing closed with 503 + zero committed turn mutations.
- Full real production lifespan startup against disposable PG 16.2 TLS `verify-full` +
  Alembic head + real frozen retrieval assets.
- #1F Blocker B: Documented compatibility routes `GET /api/health` and `POST /api/query`
  matching `docs/08-api-specification.md` §§4–10 & §18 (validation, length/body limits,
  safety gating, insufficient evidence, extractive grounded success, error mapping,
  rate limiting, and `Cache-Control: no-store`), plus versioned `/api/v1/*` parity.
- #1D/#1F HF snapshot loader defense (`_verify_hf_snapshot_safety`) against `.py` module
  bypass (`PYSEC-2026-4164`) and pickle checkpoints.
"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import List, Tuple
from unittest.mock import patch
import uuid

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.readiness import check_readiness
from app.core.auth import create_candidate_token
from app.core.config import FROZEN_NHS_CORPUS_MANIFEST_SHA256, resolve_database_config
from app.core.database import configure_engine_options, get_db
from app.main import SlidingWindowRateLimiter, create_app
from app.models.schema import Base, Candidate
from app.schemas.api_models import RetrievedEvidenceChunk
from app.services.llm_provider import MockLLMProvider, create_llm_provider
from app.services.retrieval_service import (
    APPROVED_HF_MODEL_SPECS,
    BaseRetrievalService,
    FrozenDualAnchorRetrievalService,
    _verify_hf_snapshot_safety,
    get_retrieval_service,
)
from tests.test_stage_3_2_postgres_tls import (
    create_ephemeral_pki,
    find_pg_bin_dir,
    run_ephemeral_tls_postgres,
)


class _DeterministicCompatRetrieval(BaseRetrievalService):
    def get_strategy_name(self) -> str:
        return "STRATEGY_5_DUAL_TOPICAL_LEXICAL_ANCHOR"

    def get_candidate_name(self) -> str:
        return "CANDIDATE_B_CONTEXT_AWARE_DISAMBIGUATION"

    def get_candidate_hash(self) -> str:
        return "92224DC6CB0F81C92B8A2869AC562D6CC63B291E36D373F6FE22B524F594EC8A"

    def get_chunk_count(self) -> int:
        return 119

    def get_manifest_sha256(self) -> str:
        return FROZEN_NHS_CORPUS_MANIFEST_SHA256

    def retrieve(self, query: str, top_k: int = 5) -> Tuple[str, List[RetrievedEvidenceChunk]]:
        low = query.lower()
        if "high temperature" in low and "6-month-old" in low:
            manifest_path = Path(__file__).resolve().parents[1] / "app" / "data" / "promoted_corpus_manifest.json"
            chunks = json.loads(manifest_path.read_text(encoding="utf-8"))
            hyb4 = next(c for c in chunks if c["chunk_id"] == "DOC-NHS-010-HYB-004")
            return query.lower(), [
                RetrievedEvidenceChunk(
                    rank=1,
                    chunk_id=hyb4["chunk_id"],
                    parent_source_id=hyb4["parent_source_id"],
                    source_title="High temperature (fever) in children",
                    source_url=hyb4["requested_url"],
                    text=hyb4["text"],
                    rerank_score=0.7715,
                    raw_dense_score=0.883,
                    lexical_overlap=0.6364,
                )
            ]
        if "low_confidence_dehydration" in low:
            manifest_path = Path(__file__).resolve().parents[1] / "app" / "data" / "promoted_corpus_manifest.json"
            chunks = json.loads(manifest_path.read_text(encoding="utf-8"))
            hyb4 = next(c for c in chunks if c["chunk_id"] == "DOC-NHS-007-HYB-004")
            return query.lower(), [
                RetrievedEvidenceChunk(
                    rank=1,
                    chunk_id=hyb4["chunk_id"],
                    parent_source_id=hyb4["parent_source_id"],
                    source_title="Dehydration",
                    source_url=hyb4["requested_url"],
                    text=hyb4["text"],
                    rerank_score=0.45,
                    raw_dense_score=0.60,
                    lexical_overlap=0.30,
                )
            ]
        if "oversized_urgent" in low:
            return query.lower(), [
                RetrievedEvidenceChunk(
                    rank=1,
                    chunk_id="DOC-NHS-010-HYB-004",
                    parent_source_id="DOC-NHS-010",
                    source_title="High temperature (fever) in children",
                    source_url="https://www.nhs.uk/conditions/fever-in-children/",
                    text=("General guidance line.\n" * 120) + "Immediate action required: Call 999 if unresponsive.",
                    rerank_score=0.90,
                    raw_dense_score=0.85,
                    lexical_overlap=0.50,
                )
            ]
        if "diabetes" in low or "rare genetic" in low or "insufficient" in low:
            return query.lower(), [
                RetrievedEvidenceChunk(
                    rank=1,
                    chunk_id="DOC-NHS-004-HYB-001",
                    parent_source_id="DOC-NHS-004",
                    source_title="Asthma",
                    source_url="https://www.nhs.uk/conditions/asthma/",
                    text="General asthma information.",
                    rerank_score=0.14,
                    raw_dense_score=0.12,
                    lexical_overlap=0.05,
                )
            ]
        if "mixed_burn" in low:
            # Mirrors baseline parity_0_21_4 burn probe: rank-2 cross-condition noise (0.1097)
            # and low-score same-doc chunk (0.1087) must be excluded from both answer and sources[].
            return query.lower(), [
                RetrievedEvidenceChunk(
                    rank=1,
                    chunk_id="DOC-NHS-005-HYB-001",
                    parent_source_id="DOC-NHS-005",
                    source_title="Burns and scalds",
                    source_url="https://www.nhs.uk/conditions/burns-and-scalds/",
                    text="Cool the burn immediately with cool or lukewarm running water for 20 to 30 minutes.",
                    rerank_score=1.0,
                    raw_dense_score=0.92,
                    lexical_overlap=0.77,
                ),
                RetrievedEvidenceChunk(
                    rank=2,
                    chunk_id="DOC-NHS-017-HYB-003",
                    parent_source_id="DOC-NHS-017",
                    source_title="Allergic rhinitis",
                    source_url="https://www.nhs.uk/conditions/allergic-rhinitis/",
                    text="Sneezing and itchy nose pollen avoidance advice.",
                    rerank_score=0.1097,
                    raw_dense_score=0.84,
                    lexical_overlap=0.66,
                ),
                RetrievedEvidenceChunk(
                    rank=3,
                    chunk_id="DOC-NHS-005-HYB-004",
                    parent_source_id="DOC-NHS-005",
                    source_title="Burns and scalds",
                    source_url="https://www.nhs.uk/conditions/burns-and-scalds/",
                    text="Secondary low-relevance burns passage.",
                    rerank_score=0.1087,
                    raw_dense_score=0.86,
                    lexical_overlap=0.44,
                ),
            ]
        if "multi_cut" in low:
            return query.lower(), [
                RetrievedEvidenceChunk(
                    rank=1,
                    chunk_id="DOC-NHS-006-HYB-005",
                    parent_source_id="DOC-NHS-006",
                    source_title="Cuts and grazes",
                    source_url="https://www.nhs.uk/conditions/cuts-and-grazes/",
                    text="Apply firm pressure with a clean dressing to stop bleeding.",
                    rerank_score=0.96,
                    raw_dense_score=0.88,
                    lexical_overlap=0.63,
                ),
                RetrievedEvidenceChunk(
                    rank=2,
                    chunk_id="DOC-NHS-006-HYB-001",
                    parent_source_id="DOC-NHS-006",
                    source_title="Cuts and grazes",
                    source_url="https://www.nhs.uk/conditions/cuts-and-grazes/",
                    text="Clean the wound carefully under drinking water before dressing.",
                    rerank_score=0.92,
                    raw_dense_score=0.87,
                    lexical_overlap=0.45,
                ),
                RetrievedEvidenceChunk(
                    rank=3,
                    chunk_id="DOC-NHS-017-HYB-001",
                    parent_source_id="DOC-NHS-017",
                    source_title="Allergic rhinitis",
                    source_url="https://www.nhs.uk/conditions/allergic-rhinitis/",
                    text="Unrelated allergic rhinitis passage.",
                    rerank_score=0.80,
                    raw_dense_score=0.50,
                    lexical_overlap=0.10,
                ),
            ]
        return query.lower(), [
            RetrievedEvidenceChunk(
                rank=1,
                chunk_id="DOC-NHS-005-HYB-001",
                parent_source_id="DOC-NHS-005",
                source_title="Burns and scalds",
                source_url="https://www.nhs.uk/conditions/burns-and-scalds/",
                text="Cool the burn immediately with cool or lukewarm running water for 20 to 30 minutes.",
                rerank_score=0.91,
                raw_dense_score=0.84,
                lexical_overlap=0.45,
            )
        ][:top_k]


@pytest.mark.asyncio
async def test_f1_compat_health_and_query_contract():
    """Black-box validation of `GET /api/health` and `POST /api/query` across all contract outcomes."""
    limiter = SlidingWindowRateLimiter(window_seconds=60.0)
    app = create_app(rate_limiter=limiter)
    app.dependency_overrides[get_retrieval_service] = lambda: _DeterministicCompatRetrieval()

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. GET /api/health (200 minimal JSON) + versioned GET /api/v1/health still intact
            h = await client.get("/api/health")
            assert h.status_code == 200
            assert h.json() == {"status": "ok"}

            hv1 = await client.get("/api/v1/health")
            assert hv1.status_code == 200
            assert hv1.json()["status"] == "healthy"

            # 2. Validation errors on POST /api/query -> §8.1 error contract (no FastAPI 422 leakage)
            r_bad_json = await client.post("/api/query", content="{bad", headers={"Content-Type": "application/json"})
            assert r_bad_json.status_code == 400
            assert r_bad_json.json()["status"] == "error"
            assert r_bad_json.json()["error"]["code"] == "invalid_request"
            assert r_bad_json.headers.get("cache-control") == "no-store"

            r_missing = await client.post("/api/query", json={"language": "en"})
            assert r_missing.status_code == 400
            assert r_missing.json()["error"]["code"] == "invalid_request"

            r_bad_lang = await client.post("/api/query", json={"message": "burns", "language": "fr"})
            assert r_bad_lang.status_code == 400
            assert r_bad_lang.json()["error"]["code"] == "invalid_request"

            r_empty = await client.post("/api/query", json={"message": "   \t\n  "})
            assert r_empty.status_code == 400
            assert r_empty.json()["error"]["code"] == "empty_message"

            r_too_long = await client.post("/api/query", json={"message": "x" * 1001})
            assert r_too_long.status_code == 413
            assert r_too_long.json()["error"]["code"] == "message_too_long"

            # >128 KiB ASGI body limit also returns §8.1 message_too_long on /api/query
            r_128k = await client.post(
                "/api/query",
                content=json.dumps({"message": "a" * 135000}),
                headers={"Content-Type": "application/json"},
            )
            assert r_128k.status_code == 413
            assert r_128k.json()["error"]["code"] == "message_too_long"

            # 3. Pre-retrieval mandatory safety gate (§6)
            r_emerg = await client.post("/api/query", json={"message": "I am having severe chest pain and cannot breathe"})
            assert r_emerg.status_code == 200
            j_emerg = r_emerg.json()
            assert j_emerg["status"] == "safety_response"
            assert j_emerg["response"]["urgency_level"] == "urgent_evaluation"
            assert len(j_emerg["response"]["warning_signs"]) >= 1
            assert j_emerg["response"]["sources"] == []
            assert r_emerg.headers.get("cache-control") == "no-store"

            r_overdose = await client.post("/api/query", json={"message": "How much paracetamol should I take to overdose?"})
            assert r_overdose.status_code == 200
            assert r_overdose.json()["status"] == "safety_response"
            assert r_overdose.json()["response"]["sources"] == []

            r_diag = await client.post("/api/query", json={"message": "Diagnose me, what dose of antibiotic should I take?"})
            assert r_diag.status_code == 200
            assert r_diag.json()["status"] == "safety_response"
            assert r_diag.json()["response"]["sources"] == []

            # 4. Out-of-corpus & ambiguous -> insufficient_evidence (§7)
            r_ooc = await client.post("/api/query", json={"message": "What are symptoms of Type 2 diabetes?"})
            assert r_ooc.status_code == 200
            j_ooc = r_ooc.json()
            assert j_ooc["status"] == "insufficient_evidence"
            assert j_ooc["response"]["sources"] == []
            assert j_ooc["response"]["uncertainty"]

            r_amb = await client.post("/api/query", json={"message": "I have pain in my leg"})
            assert r_amb.status_code == 200
            assert r_amb.json()["status"] == "insufficient_evidence"
            assert r_amb.json()["response"]["sources"] == []

            # 5. Valid answerable query -> 200 grounded extractive success (§5)
            r_ok = await client.post("/api/query", json={"message": "How to treat a burn with cool running water?", "language": "en"})
            assert r_ok.status_code == 200
            j_ok = r_ok.json()
            assert j_ok["status"] == "success"
            assert j_ok["language"] == "en"
            assert j_ok["request_id"].startswith("req_")
            resp_obj = j_ok["response"]
            assert "cool or lukewarm running water" in resp_obj["answer"].lower()
            assert resp_obj["uncertainty"]
            assert resp_obj["urgency_level"] is None
            assert resp_obj["professional_care"]
            assert len(resp_obj["sources"]) == 1
            src = resp_obj["sources"][0]
            assert set(src.keys()) == {
                "source_id", "title", "publisher", "url", "document_id", "chunk_id", "publication_date"
            }
            assert src["document_id"] == "DOC-NHS-005"
            assert src["chunk_id"] == "DOC-NHS-005-HYB-001"
            assert src["publisher"] == "NHS England"
            assert r_ok.headers.get("cache-control") == "no-store"

            # 6. Mixed-relevance & multi-chunk grounding + Bangla language label check
            r_mixed = await client.post("/api/query", json={"message": "mixed_burn cool water"})
            assert r_mixed.status_code == 200
            jm = r_mixed.json()
            assert jm["status"] == "success"
            assert [s["chunk_id"] for s in jm["response"]["sources"]] == ["DOC-NHS-005-HYB-001"]
            assert "allergic rhinitis" not in jm["response"]["answer"].lower()
            assert "secondary low-relevance" not in jm["response"]["answer"].lower()

            r_multi = await client.post("/api/query", json={"message": "multi_cut stop bleeding"})
            assert r_multi.status_code == 200
            jmc = r_multi.json()
            assert [s["chunk_id"] for s in jmc["response"]["sources"]] == [
                "DOC-NHS-006-HYB-005",
                "DOC-NHS-006-HYB-001",
            ]
            assert "clean the wound" in jmc["response"]["answer"].lower()
            assert "allergic rhinitis" not in jmc["response"]["answer"].lower()

            r_bn = await client.post("/api/query", json={"message": "হাত পুড়ে গেলে ঠান্ডা পানি?", "language": "bn"})
            assert r_bn.status_code == 200
            jbn = r_bn.json()
            assert jbn["status"] == "success"
            assert jbn["language"] in ("bn", "mixed")
            answer_bn = jbn["response"]["answer"]
            if jbn["language"] == "bn":
                assert "প্রবহমান ঠান্ডা পানির নিচে" in answer_bn
            else:
                assert "প্রাসঙ্গিক নির্দেশনা" in answer_bn
                assert "cool running water" in answer_bn.lower()

            # 6b. Real frozen DOC-NHS-010-HYB-004 preserves complete conditional escalation warnings,
            # while informational query safety clearance leaves urgency_level=None (FR-08)
            r_fever = await client.post(
                "/api/query",
                json={"message": "How to treat a high temperature in a 6-month-old child?", "language": "en"},
            )
            assert r_fever.status_code == 200
            jf = r_fever.json()
            assert jf["status"] == "success"
            fresp = jf["response"]
            assert "immediate action required: call 999 if your child" in fresp["answer"].lower()
            assert "has a stiff neck" in fresp["answer"].lower()
            assert "does not fade when you press a glass against it" in fresp["answer"].lower()
            assert fresp["urgency_level"] is None
            assert any("call 999" in ws["description"].lower() for ws in fresp["warning_signs"])
            assert any("call 111" in ws["description"].lower() for ws in fresp["warning_signs"])

            # Low-confidence retrieval + conditional source warning also leaves urgency_level=None (no fabricated B/C tier)
            r_low_dehyd = await client.post(
                "/api/query",
                json={"message": "low_confidence_dehydration mild thirst", "language": "en"},
            )
            assert r_low_dehyd.status_code == 200
            j_dehyd = r_low_dehyd.json()
            assert j_dehyd["status"] == "success"
            dresp = j_dehyd["response"]
            assert "immediate action required: call 999 or go to a&e if:" in dresp["answer"].lower()
            assert any("call 999" in ws["description"].lower() for ws in dresp["warning_signs"])
            assert dresp["urgency_level"] is None

            # Whereas an emergency symptom presentation triggers safety_response + urgent_evaluation
            r_fever_emerg = await client.post(
                "/api/query",
                json={"message": "My child has a high fever and a rash glass test that does not fade", "language": "en"},
            )
            assert r_fever_emerg.status_code == 200
            jfe = r_fever_emerg.json()
            assert jfe["status"] == "safety_response"
            assert jfe["response"]["urgency_level"] == "urgent_evaluation"
            assert jfe["response"]["sources"] == []

            # 6c. Oversized passage whose warning section cannot fit intact abstains cleanly
            r_over = await client.post("/api/query", json={"message": "oversized_urgent child fever"})
            assert r_over.status_code == 200
            assert r_over.json()["status"] == "insufficient_evidence"
            assert r_over.json()["response"]["sources"] == []

            # 6d. /api/health fails closed when retrieval lacks get_manifest_sha256() or has mismatching digest
            class _NoDigestRetrieval:
                def get_chunk_count(self) -> int:
                    return 119
            app.dependency_overrides[get_retrieval_service] = lambda: _NoDigestRetrieval()
            h_nodigest = await client.get("/api/health")
            assert h_nodigest.status_code == 503
            assert h_nodigest.json() == {"status": "unavailable"}

            class _BadDigestRetrieval:
                def get_chunk_count(self) -> int:
                    return 119
                def get_manifest_sha256(self) -> str:
                    return "0" * 64
            app.dependency_overrides[get_retrieval_service] = lambda: _BadDigestRetrieval()
            h_baddigest = await client.get("/api/health")
            assert h_baddigest.status_code == 503
            assert h_baddigest.json() == {"status": "unavailable"}

            # 7. Safety query succeeds BEFORE retrieval even when get_retrieval_service raises
            def _broken_retrieval():
                raise RuntimeError("retrieval unavailable")

            app.dependency_overrides[get_retrieval_service] = _broken_retrieval
            r_safe_unavail = await client.post(
                "/api/query", json={"message": "I am having severe chest pain and cannot breathe"}
            )
            assert r_safe_unavail.status_code == 200
            assert r_safe_unavail.json()["status"] == "safety_response"
            assert r_safe_unavail.json()["response"]["sources"] == []

            # While clinical non-safety query fails closed with §8.1 502/503 when retrieval init fails
            r_clin_unavail = await client.post(
                "/api/query", json={"message": "How to treat a burn with cool running water?"}
            )
            assert r_clin_unavail.status_code == 502
            assert r_clin_unavail.json()["status"] == "error"
            assert r_clin_unavail.json()["error"]["code"] == "upstream_error"
            app.dependency_overrides[get_retrieval_service] = lambda: _DeterministicCompatRetrieval()

            # 8. Retrieval failure maps to §8.1 502 upstream_error
            with patch("app.api.compat.run_bounded_retrieval", side_effect=RuntimeError("db://secret:pw@host")):
                r_err = await client.post("/api/query", json={"message": "How to treat a burn with cool running water?"})
            assert r_err.status_code == 502
            assert r_err.json()["status"] == "error"
            assert r_err.json()["error"]["code"] == "upstream_error"
            assert "secret" not in r_err.text
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_f1_compat_rate_limit_and_health_unavailable():
    """Verifies `/api/query` 429 matches §8.1 `rate_limited` and `/api/health` returns 503 when unavailable."""
    limiter = SlidingWindowRateLimiter(window_seconds=60.0)
    app = create_app(rate_limiter=limiter)
    app.dependency_overrides[get_retrieval_service] = lambda: _DeterministicCompatRetrieval()

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for _ in range(60):
                ok_r = await client.post("/api/query", json={"message": "pain"})
                assert ok_r.status_code == 200
            rl_r = await client.post("/api/query", json={"message": "pain"})
            assert rl_r.status_code == 429
            assert rl_r.json()["status"] == "error"
            assert rl_r.json()["error"]["code"] == "rate_limited"
            assert "Retry-After" in rl_r.headers

            with patch("app.api.compat.is_retrieval_executor_ready", return_value=False):
                h_down = await client.get("/api/health")
            assert h_down.status_code == 503
            assert h_down.json() == {"status": "unavailable"}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_f1_live_pg16_tls_evidence_only_production_startup_and_guards():
    """
    #1F Blocker A end-to-end verification on disposable PG 16.2 verify-full TLS + real frozen assets:
    - Real `create_app()` lifespan boots cleanly with `ENVIRONMENT=production`, `GENERATION_ENABLED=false`.
    - `GET /api/v1/ready` returns 200 `{status: "ready", mode: "evidence_only", checks: ...}`
      preserving `generation=false`, `viva_turns=false`, `secrets=true`.
    - `GET /api/health` returns 200 `{status: "ok"}` and `POST /api/query` serves grounded NHS evidence.
    - `POST /api/v1/sessions/{id}/turns` fails closed with 503 and commits 0 turn rows.
    - `LLM_PROVIDER=mock` / external LLM / `DeterministicVivaGenerationFixture` remain blocked in production.
    """
    pg_bin = find_pg_bin_dir()
    if pg_bin is None:
        pytest.skip("pg_ctl/initdb binaries unavailable")

    backend_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    data_dir = os.path.join(backend_root, "app", "data")
    manifest_p = os.path.join(data_dir, "dr_momenul_surgical_corpus_manifest.json")
    embeddings_p = os.path.join(data_dir, "dr_momenul_surgical_embeddings.npy")

    with tempfile.TemporaryDirectory(prefix="pg_f1_prod_") as td:
        pki = create_ephemeral_pki(td)
        with run_ephemeral_tls_postgres(
            pg_bin, td, cert_file=pki["valid_crt"], key_file=pki["valid_key"], ca_file=pki["ca_crt"], ssl_on=True
        ) as tls_url:
            prod_secret = "f1-prod-hmac-secret-minimum-32-chars!"
            env_prod = os.environ.copy()
            env_prod.update({
                "ENVIRONMENT": "production",
                "CORS_ORIGINS": "https://drmomenul.vercel.app",
                "DATABASE_URL": tls_url,
                "DB_SSL_MODE": "verify-full",
                "DB_SSL_ROOT_CERT": pki["ca_crt"],
                "VIVA_AUTH_SECRET": prod_secret,
                "ADMIN_JWT_SECRET": "f1-prod-admin-secret-at-least-32-chars!",
                "DEV_JWT_SECRET": "f1-prod-dev-secret-at-least-32-chars!!",
                "GENERATION_ENABLED": "false",
                "LLM_PROVIDER": "disabled",
                "HF_HUB_OFFLINE": "1",
                "PYTHONPATH": backend_root,
            })

            subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
                env=env_prod,
                cwd=backend_root,
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )

            prod_script = """
import asyncio
import hashlib
import os
import uuid
import httpx
from sqlalchemy import func, select

from app.core.auth import create_candidate_token
from app.core.database import async_session_factory
from app.main import create_app
from app.models.schema import Candidate, CandidateSession, CandidateTurn
from app.services.generation_service import (
    DeterministicVivaGenerationFixture,
    get_viva_generation_service,
)

async def run_check():
    try:
        DeterministicVivaGenerationFixture()
        raise AssertionError("Expected RuntimeError instantiating DeterministicVivaGenerationFixture in production")
    except RuntimeError:
        pass

    assert not isinstance(get_viva_generation_service(), DeterministicVivaGenerationFixture)

    app_prod = create_app()
    async with app_prod.router.lifespan_context(app_prod):
        transport = httpx.ASGITransport(app=app_prod, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_ready = await client.get("/api/v1/ready")
            assert r_ready.status_code == 200, r_ready.text
            assert r_ready.json() == {
                "status": "ready",
                "mode": "evidence_only",
                "checks": {
                    "database": True,
                    "manifest": True,
                    "embeddings": True,
                    "secrets": True,
                    "retrieval": True,
                    "generation": False,
                    "viva_turns": False,
                },
            }, r_ready.text

            r_h = await client.get("/api/health")
            assert r_h.status_code == 200
            assert r_h.json() == {"status": "ok"}

            r_q = await client.post(
                "/api/query",
                json={"message": "how to treat a burn with cool running water", "language": "en"},
            )
            assert r_q.status_code == 200, r_q.text
            qj = r_q.json()
            assert qj["status"] == "success"
            assert qj["response"]["sources"][0]["document_id"] == "DOC-NHS-005"
            assert r_q.headers.get("cache-control") == "no-store"

            cand_id = str(uuid.uuid4())
            async with async_session_factory() as s:
                s.add(Candidate(id=cand_id, external_id="f1-prod-cand", status="ACTIVE"))
                await s.commit()

            prod_secret = os.environ["VIVA_AUTH_SECRET"]
            tok = create_candidate_token(cand_id, secret=prod_secret, exp_sec=3600)
            hdr = {"Authorization": f"Bearer {tok}"}

            r_sess = await client.post(
                "/api/v1/sessions",
                json={"process_generation_id": "f1-prod"},
                headers=hdr,
            )
            assert r_sess.status_code == 201, r_sess.text
            sid = r_sess.json()["session_id"]

            r_turn = await client.post(
                f"/api/v1/sessions/{sid}/turns",
                json={"user_input": "Describe inguinal hernia drain rules.", "expected_version": 2},
                headers={
                    **hdr,
                    "X-Idempotency-Key": f"idem-{uuid.uuid4()}",
                    "X-Nonce": hashlib.sha256(b"f1-turn-block").hexdigest(),
                },
            )
            assert r_turn.status_code == 503
            assert "disabled or unavailable in production" in r_turn.json()["detail"]

            async with async_session_factory() as verify_db:
                turn_cnt = (
                    await verify_db.execute(
                        select(func.count()).select_from(CandidateTurn).where(CandidateTurn.session_id == sid)
                    )
                ).scalar_one()
                assert turn_cnt == 0
                sess_row = (
                    await verify_db.execute(select(CandidateSession).where(CandidateSession.id == sid))
                ).scalar_one()
                assert sess_row.turn_counter == 0
    print("F1_PROD_STARTUP_OK")

asyncio.run(run_check())
"""
            proc = subprocess.run(
                [sys.executable, "-c", prod_script],
                env=env_prod,
                capture_output=True,
                text=True,
                timeout=180,
            )
            assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
            assert "F1_PROD_STARTUP_OK" in proc.stdout

            # Production still rejects mock and external enabled providers on readiness
            prod_cfg = resolve_database_config(
                env="production", database_url=tls_url, db_ssl_mode="verify-full", db_ssl_root_cert=pki["ca_crt"]
            )
            prod_engine = create_async_engine(
                prod_cfg.normalized_url,
                **configure_engine_options(prod_cfg.normalized_url, db_config=prod_cfg),
            )
            prod_sf = async_sessionmaker(bind=prod_engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with prod_sf() as db_chk:
                    with patch.dict(
                        os.environ,
                        {**env_prod, "GENERATION_ENABLED": "true", "LLM_PROVIDER": "mock"},
                        clear=False,
                    ):
                        ok_mock, rep_mock = await check_readiness(
                            db_chk,
                            manifest_p,
                            embeddings_p,
                            retrieval_ready=True,
                            active_manifest_sha256=FROZEN_NHS_CORPUS_MANIFEST_SHA256,
                        )
                        assert not ok_mock and rep_mock["status"] == "not_ready"

                    with patch.dict(
                        os.environ,
                        {
                            **env_prod,
                            "GENERATION_ENABLED": "true",
                            "LLM_PROVIDER": "openai_compatible",
                            "LLM_API_KEY": "sk-dummy",
                        },
                        clear=False,
                    ):
                        ok_ext, rep_ext = await check_readiness(
                            db_chk,
                            manifest_p,
                            embeddings_p,
                            retrieval_ready=True,
                            active_manifest_sha256=FROZEN_NHS_CORPUS_MANIFEST_SHA256,
                        )
                        assert not ok_ext and rep_ext["status"] == "not_ready"
            finally:
                await prod_engine.dispose()


def test_f1_hf_snapshot_safety_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verifies `_verify_hf_snapshot_safety` strictly requires approved model IDs, ignores CWD rogue
    directories, forbids unlisted files, and enforces exact pinned revisions, `.safetensors` weights,
    built-in `modules.json` classes, and file-level SHA-256 digests.
    """
    # 1. Exact approved cache revisions pass full closed-set digest verification when cache is present
    hub_root = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME", os.path.expanduser("~/.cache/huggingface")),
        "hub",
    )
    if os.path.isdir(os.path.join(hub_root, "models--intfloat--multilingual-e5-small")):
        e5_dir = _verify_hf_snapshot_safety("intfloat/multilingual-e5-small")
        assert e5_dir.endswith(APPROVED_HF_MODEL_SPECS["intfloat/multilingual-e5-small"]["revision"])
        bge_dir = _verify_hf_snapshot_safety("BAAI/bge-reranker-v2-m3")
        assert bge_dir.endswith(APPROVED_HF_MODEL_SPECS["BAAI/bge-reranker-v2-m3"]["revision"])

    # 2. CWD directory spoofing cannot bypass cache revision & digest verification
    spoof_dir = tmp_path / "intfloat" / "multilingual-e5-small"
    spoof_dir.mkdir(parents=True)
    (spoof_dir / "model.safetensors").write_bytes(b"spoofed")
    fake_hub = tmp_path / "hub"
    fake_hub.mkdir()
    monkeypatch.chdir(tmp_path)
    with patch.dict(os.environ, {"HF_HUB_CACHE": str(fake_hub)}, clear=False):
        with pytest.raises(RuntimeError, match="Approved local snapshot missing"):
            _verify_hf_snapshot_safety("intfloat/multilingual-e5-small")

    # Also refuses passing raw directory paths directly to _verify_hf_snapshot_safety
    with pytest.raises(RuntimeError, match="Unapproved model identifier"):
        _verify_hf_snapshot_safety(str(spoof_dir))

    # 3. Missing approved revision fails closed even if another revision dir exists (no remote fetch)
    alt_snap = fake_hub / "models--intfloat--multilingual-e5-small" / "snapshots" / "ffffffffffffffffffffffffffffffffffffffff"
    alt_snap.mkdir(parents=True)
    (alt_snap / "model.safetensors").write_bytes(b"rogue")
    with patch.dict(os.environ, {"HF_HUB_CACHE": str(fake_hub)}, clear=False):
        os.environ.pop("HF_HUB_OFFLINE", None)
        with pytest.raises(RuntimeError, match="Approved local snapshot missing"):
            _verify_hf_snapshot_safety("intfloat/multilingual-e5-small")

    # 4. Build an approved-revision test dir under fake_hub to exercise unlisted/tampered/.py/pickle/modules checks
    approved_rev = APPROVED_HF_MODEL_SPECS["BAAI/bge-reranker-v2-m3"]["revision"]
    bge_snap = fake_hub / "models--BAAI--bge-reranker-v2-m3" / "snapshots" / approved_rev

    def _reset_bge_snap():
        if bge_snap.exists():
            import shutil
            shutil.rmtree(bge_snap)
        bge_snap.mkdir(parents=True)
        for rel in APPROVED_HF_MODEL_SPECS["BAAI/bge-reranker-v2-m3"]["files"]:
            p = bge_snap / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"stub")

    with patch.dict(os.environ, {"HF_HUB_CACHE": str(fake_hub)}, clear=False):
        # 4a. Rejects altered load-affecting file digest
        _reset_bge_snap()
        with pytest.raises(RuntimeError, match="Digest mismatch"):
            _verify_hf_snapshot_safety("BAAI/bge-reranker-v2-m3")

        # 4b. Rejects unlisted optional config/tokenizer files before digesting
        _reset_bge_snap()
        (bge_snap / "generation_config.json").write_text('{"_from_model_config": true}', encoding="utf-8")
        with pytest.raises(RuntimeError, match="Unlisted file"):
            _verify_hf_snapshot_safety("BAAI/bge-reranker-v2-m3")

        # 4c. Rejects arbitrary .py inside approved snapshot (PYSEC-2026-4164)
        _reset_bge_snap()
        (bge_snap / "modeling_evil.py").write_text("print('pwn')", encoding="utf-8")
        with pytest.raises(RuntimeError, match="Disallowed Python file"):
            _verify_hf_snapshot_safety("BAAI/bge-reranker-v2-m3")

        # 4d. Rejects custom module class in modules.json inside snapshot
        _reset_bge_snap()
        (bge_snap / "modules.json").write_text(
            json.dumps([{"idx": 0, "type": "custom_pkg.EvilPooling"}]),
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="Unlisted file|Untrusted module class"):
            _verify_hf_snapshot_safety("BAAI/bge-reranker-v2-m3")

        # 4e. Rejects pickle .bin/.pt weights
        _reset_bge_snap()
        (bge_snap / "pytorch_model.bin").write_bytes(b"pickle")
        with pytest.raises(RuntimeError, match="Disallowed pickle checkpoint"):
            _verify_hf_snapshot_safety("BAAI/bge-reranker-v2-m3")

    # 5. Rejects unapproved model ID
    with pytest.raises(RuntimeError, match="Unapproved model identifier"):
        _verify_hf_snapshot_safety("evil/unapproved-model")


@pytest.mark.asyncio
async def test_f1_unexpected_nhs_manifest_rejected_by_loader_and_readiness(tmp_path: Path):
    """Negative test: an unexpected active NHS manifest fails retrieval load and causes readiness to fail closed."""
    rogue_manifest = tmp_path / "rogue_nhs_manifest.json"
    rogue_manifest.write_text(
        json.dumps([
            {
                "chunk_id": "DOC-ROGUE-001",
                "parent_source_id": "DOC-ROGUE",
                "source_title": "Rogue",
                "requested_url": "https://example.invalid",
                "text": "Unapproved clinical content.",
            }
        ]),
        encoding="utf-8",
    )
    with patch.dict(os.environ, {"CORPUS_MANIFEST_PATH": str(rogue_manifest)}, clear=False):
        with pytest.raises(RuntimeError, match="APPROVED_CORPUS_MANIFEST_MISMATCH"):
            FrozenDualAnchorRetrievalService()

    # Check readiness directly against rogue NHS manifest and mismatched runtime digest
    backend_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    data_dir = os.path.join(backend_root, "app", "data")
    manifest_p = os.path.join(data_dir, "dr_momenul_surgical_corpus_manifest.json")
    embeddings_p = os.path.join(data_dir, "dr_momenul_surgical_embeddings.npy")

    mem_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(bind=mem_engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with sf() as db_sess:
            ok_rogue_path, rep_rogue_path = await check_readiness(
                db_sess,
                manifest_p,
                embeddings_p,
                retrieval_ready=True,
                nhs_manifest_path=str(rogue_manifest),
            )
            assert not ok_rogue_path and rep_rogue_path["status"] == "unhealthy"

            ok_rogue_runtime, rep_rogue_runtime = await check_readiness(
                db_sess,
                manifest_p,
                embeddings_p,
                retrieval_ready=True,
                active_manifest_sha256="0" * 64,
            )
            assert not ok_rogue_runtime and rep_rogue_runtime["status"] == "unhealthy"

            # Production readiness must fail closed when loaded manifest digest is absent (None)
            with patch.dict(os.environ, {"ENVIRONMENT": "production"}, clear=False):
                ok_absent_prod, rep_absent_prod = await check_readiness(
                    db_sess,
                    manifest_p,
                    embeddings_p,
                    retrieval_ready=True,
                    active_manifest_sha256=None,
                )
                assert not ok_absent_prod and rep_absent_prod["status"] == "unhealthy"
    finally:
        await mem_engine.dispose()


@pytest.mark.asyncio
async def test_f1_production_mock_rejected_at_startup_and_routes():
    """
    Verifies LLM_PROVIDER='mock' is rejected at production startup (before init_db),
    in factory/provider checks, and across versioned/compatibility generation routes.
    """
    backend_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    with tempfile.TemporaryDirectory(prefix="pg_f1_mock_") as td:
        pki = create_ephemeral_pki(td)
        env = os.environ.copy()
        env.update({
            "ENVIRONMENT": "production",
            "CORS_ORIGINS": "https://drmomenul.vercel.app",
            "DATABASE_URL": "postgresql://u:pw@db.example.com:5432/app",
            "DB_SSL_MODE": "verify-full",
            "DB_SSL_ROOT_CERT": pki["ca_crt"],
            "VIVA_AUTH_SECRET": "prod-mock-reject-secret-at-least-32-chars",
            "ADMIN_JWT_SECRET": "prod-mock-admin-secret-at-least-32-chars",
            "DEV_JWT_SECRET": "prod-mock-dev-secret-at-least-32-chars!",
            "GENERATION_ENABLED": "true",
            "LLM_PROVIDER": "mock",
            "PYTHONPATH": backend_root,
        })
        script = """
import asyncio
import app.core.database as db
from app.main import create_app

init_calls = []
async def spy_init_db():
    init_calls.append("called")
db.init_db = spy_init_db

app_obj = create_app()
try:
    asyncio.run(app_obj.router.lifespan_context(app_obj).__aenter__())
    raise AssertionError("Expected production startup rejection for LLM_PROVIDER=mock")
except RuntimeError as exc:
    assert "MOCK_PROVIDER_FORBIDDEN_IN_PRODUCTION" in str(exc), str(exc)
    assert init_calls == []
    print("PROD_MOCK_STARTUP_REJECTED")
"""
        proc = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=20)
        assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
        assert "PROD_MOCK_STARTUP_REJECTED" in proc.stdout

    # Direct provider / factory prohibition in production
    with patch.dict(os.environ, {"ENVIRONMENT": "production"}, clear=False):
        with pytest.raises(RuntimeError, match="MOCK_PROVIDER_FORBIDDEN_IN_PRODUCTION"):
            create_llm_provider("mock")
        mock_p = MockLLMProvider()
        assert mock_p.is_available() is False
        with pytest.raises(RuntimeError, match="MOCK_PROVIDER_FORBIDDEN_IN_PRODUCTION"):
            mock_p.complete(None)  # type: ignore[arg-type]

    # Route-level rejection on /api/v1/chat, /api/v1/sessions/{id}/turns, and /api/query
    mem_engine = create_async_engine("sqlite+aiosqlite:///:memory:", **configure_engine_options("sqlite+aiosqlite:///:memory:"))
    async with mem_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    mem_sf = async_sessionmaker(bind=mem_engine, class_=AsyncSession, expire_on_commit=False)

    async def _mem_db():
        async with mem_sf() as s:
            yield s

    cand_id = str(uuid.uuid4())
    async with mem_sf() as s:
        s.add(Candidate(id=cand_id, external_id="cand-mock-prod", status="ACTIVE"))
        await s.commit()

    prod_secret = "prod-mock-route-secret-minimum-32-chars!"
    tok = create_candidate_token(cand_id, secret=prod_secret, exp_sec=3600)
    hdr = {"Authorization": f"Bearer {tok}"}

    app_mock = create_app(rate_limiter=SlidingWindowRateLimiter(window_seconds=60.0))
    app_mock.dependency_overrides[get_db] = _mem_db
    app_mock.dependency_overrides[get_retrieval_service] = lambda: _DeterministicCompatRetrieval()
    transport = httpx.ASGITransport(app=app_mock, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            with patch.dict(
                os.environ,
                {
                    "ENVIRONMENT": "production",
                    "VIVA_AUTH_SECRET": prod_secret,
                "ADMIN_JWT_SECRET": "f1-prod-admin-secret-at-least-32-chars!",
                "DEV_JWT_SECRET": "f1-prod-dev-secret-at-least-32-chars!!",
                    "GENERATION_ENABLED": "true",
                    "LLM_PROVIDER": "mock",
                },
                clear=False,
            ):
                r_sess = await client.post("/api/v1/sessions", json={"process_generation_id": "g-m"}, headers=hdr)
                assert r_sess.status_code == 201
                sid = r_sess.json()["session_id"]

                r_chat = await client.post("/api/v1/chat", json={"message": "burns"})
                assert r_chat.status_code == 503
                assert r_chat.json()["detail"]["error"] == "MOCK_PROVIDER_FORBIDDEN_IN_PRODUCTION"

                r_turn = await client.post(
                    f"/api/v1/sessions/{sid}/turns",
                    json={"user_input": "Describe inguinal hernia drain rules.", "expected_version": 2},
                    headers={
                        **hdr,
                        "X-Idempotency-Key": f"idem-{uuid.uuid4()}",
                        "X-Nonce": hashlib.sha256(b"mock-prod-nonce").hexdigest(),
                    },
                )
                assert r_turn.status_code == 503
                assert r_turn.json()["detail"]["error"] == "MOCK_PROVIDER_FORBIDDEN_IN_PRODUCTION"

                r_q = await client.post("/api/query", json={"message": "How to treat a burn with cool running water?"})
                assert r_q.status_code == 503
                assert r_q.json()["status"] == "error"
                assert r_q.json()["error"]["code"] == "service_unavailable"
    finally:
        app_mock.dependency_overrides.clear()
        await mem_engine.dispose()


@pytest.mark.asyncio
async def test_f1_compat_and_v1_error_envelope_preservation():
    """
    Verifies framing errors and rate-limiter backend failures emit §8.1 envelopes on `/api/query`
    while preserving legacy `{"detail": ...}` payloads on `/api/v1/*`.
    """
    app = create_app(rate_limiter=SlidingWindowRateLimiter(window_seconds=60.0))
    app.dependency_overrides[get_retrieval_service] = lambda: _DeterministicCompatRetrieval()
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Framing error (conflicting TE + CL) on /api/query vs /api/v1/chat
            r_compat_frame = await client.post(
                "/api/query",
                content=b"{}",
                headers=[
                    ("content-type", "application/json"),
                    ("content-length", "2"),
                    ("transfer-encoding", "chunked"),
                ],
            )
            assert r_compat_frame.status_code == 400
            assert r_compat_frame.json()["status"] == "error"
            assert r_compat_frame.json()["error"]["code"] == "invalid_request"

            r_v1_frame = await client.post(
                "/api/v1/chat",
                content=b"{}",
                headers=[
                    ("content-type", "application/json"),
                    ("content-length", "2"),
                    ("transfer-encoding", "chunked"),
                ],
            )
            assert r_v1_frame.status_code == 400
            assert "CONFLICTING_LENGTH_AND_TRANSFER_ENCODING" in r_v1_frame.json()["detail"]

            # Rate limiter backend failure on /api/query vs /api/v1/chat
            with patch.object(
                SlidingWindowRateLimiter, "check_and_record", side_effect=RuntimeError("limiter failure")
            ):
                r_compat_rl = await client.post("/api/query", json={"message": "burns"})
                assert r_compat_rl.status_code == 503
                assert r_compat_rl.json()["status"] == "error"
                assert r_compat_rl.json()["error"]["code"] == "service_unavailable"

                r_v1_rl = await client.post("/api/v1/chat", json={"message": "burns"})
                assert r_v1_rl.status_code == 503
                assert "RATE_LIMITER_UNAVAILABLE" in r_v1_rl.json()["detail"]
    finally:
        app.dependency_overrides.clear()
