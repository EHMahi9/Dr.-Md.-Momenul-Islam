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
from app.core.config import resolve_database_config
from app.core.database import configure_engine_options
from app.main import SlidingWindowRateLimiter, create_app
from app.schemas.api_models import RetrievedEvidenceChunk
from app.services.retrieval_service import (
    BaseRetrievalService,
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

    def retrieve(self, query: str, top_k: int = 5) -> Tuple[str, List[RetrievedEvidenceChunk]]:
        low = query.lower()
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
            assert resp_obj["urgency_level"] == "general_information"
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

            # 6. Retrieval failure maps to §8.1 502 upstream_error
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
                            db_chk, manifest_p, embeddings_p, retrieval_ready=True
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
                            db_chk, manifest_p, embeddings_p, retrieval_ready=True
                        )
                        assert not ok_ext and rep_ext["status"] == "not_ready"
            finally:
                await prod_engine.dispose()


def test_f1_hf_snapshot_safety_gate(tmp_path: Path):
    """Verifies `_verify_hf_snapshot_safety` blocks custom .py plugins, pickle weights, and tampered modules.json."""
    safe_dir = tmp_path / "safe_snap"
    safe_dir.mkdir()
    (safe_dir / "model.safetensors").write_bytes(b"safe")
    (safe_dir / "modules.json").write_text(
        json.dumps([{"idx": 0, "type": "sentence_transformers.models.Transformer"}]),
        encoding="utf-8",
    )
    _verify_hf_snapshot_safety(str(safe_dir))

    # Rejects arbitrary .py inside snapshot (PYSEC-2026-4164 defense-in-depth)
    py_dir = tmp_path / "py_snap"
    py_dir.mkdir()
    (py_dir / "model.safetensors").write_bytes(b"safe")
    (py_dir / "modeling_evil.py").write_text("print('pwn')", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Disallowed Python file"):
        _verify_hf_snapshot_safety(str(py_dir))

    # Rejects custom module class in modules.json
    mod_dir = tmp_path / "mod_snap"
    mod_dir.mkdir()
    (mod_dir / "model.safetensors").write_bytes(b"safe")
    (mod_dir / "modules.json").write_text(
        json.dumps([{"idx": 0, "type": "custom_pkg.EvilPooling"}]),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="Untrusted module class"):
        _verify_hf_snapshot_safety(str(mod_dir))

    # Rejects pickle .bin/.pt weights
    bin_dir = tmp_path / "bin_snap"
    bin_dir.mkdir()
    (bin_dir / "pytorch_model.bin").write_bytes(b"pickle")
    with pytest.raises(RuntimeError, match="Disallowed pickle checkpoint"):
        _verify_hf_snapshot_safety(str(bin_dir))
