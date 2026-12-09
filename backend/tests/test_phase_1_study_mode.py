"""End-to-end Phase 1 Study Mode quota, safety-redirect, RBAC, and retention tests."""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.auth import create_candidate_token, hash_password  # noqa: E402
from app.core.database import get_db_session  # noqa: E402
from app.main import create_app, reset_global_rate_limiter  # noqa: E402
from app.models.schema import (  # noqa: E402
    Account,
    AdminAuditLog,
    Base,
    Candidate,
    CandidateSession,
    CandidateTurn,
    StudyUsageLedger,
)
from app.schemas.api_models import RetrievedEvidenceChunk  # noqa: E402


PASSWORD = "correct-horse-battery-staple"


def _sample_surgical_chunks() -> list[RetrievedEvidenceChunk]:
    return [
        RetrievedEvidenceChunk(
            rank=1,
            chunk_id="DOC-MMI-NOTE-001-C01",
            parent_source_id="DOC-MMI-NOTE-001",
            source_title="Dr. Md. Momenul Islam — Inguinal Canal Ward Notes",
            source_url="internal://ward-notes/inguinal-hernia",
            text=(
                "Boundaries of Hesselbach's triangle: medially the lateral border of rectus abdominis, "
                "laterally the inferior epigastric vessels, inferiorly the inguinal ligament. "
                "Deep inguinal ring lies lateral to inferior epigastric vessels."
            ),
            rerank_score=0.92,
            raw_dense_score=0.84,
            lexical_overlap=0.71,
        ),
        RetrievedEvidenceChunk(
            rank=2,
            chunk_id="DOC-MMI-BL-042-C03",
            parent_source_id="DOC-MMI-BL-042",
            source_title="Bailey & Love's Short Practice of Surgery — Abdominal Wall & Hernia",
            source_url="internal://bailey-love/hernia",
            text=(
                "Indirect inguinal hernia sac passes through the deep inguinal ring lateral to the "
                "inferior epigastric artery and follows the spermatic cord inside the internal spermatic fascia."
            ),
            rerank_score=0.89,
            raw_dense_score=0.81,
            lexical_overlap=0.66,
        ),
    ]


@pytest.fixture()
def study_app(monkeypatch, tmp_path):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("NONPROD_SQLITE_OK", "1")
    monkeypatch.setenv("ALLOW_TEST_SQLITE_ENGINE", "1")
    monkeypatch.setenv("VIVA_AUTH_SECRET", "learner-secret-material-for-phase1-study-tests")
    monkeypatch.setenv("ADMIN_JWT_SECRET", "admin-secret-material-for-phase1-study-tests")
    monkeypatch.setenv("DEV_JWT_SECRET", "dev-secret-material-for-phase1-study-tests")
    monkeypatch.setenv("GENERATION_ENABLED", "false")
    reset_global_rate_limiter()

    db_path = tmp_path / "study_phase1.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")

    @event.listens_for(engine.sync_engine, "connect")
    def enable_fks(dbapi_conn, _):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async def init_schema():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(init_schema())
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    fake_retrieval = SimpleNamespace(
        chunks=[
            SimpleNamespace(
                chunk_id="DOC-NHS-001-C01",
                parent_source_id="DOC-NHS-001",
                source_title="NHS Fever in Children",
                source_url="https://www.nhs.uk/conditions/fever-in-children/",
                text="High fever guidance in children with emergency call 111 / 999 instructions.",
            )
        ],
        get_chunk_count=lambda: 1,
        retrieve=lambda q, top_k=5: (
            q.lower(),
            [
                RetrievedEvidenceChunk(
                    rank=1,
                    chunk_id="DOC-NHS-001-C01",
                    parent_source_id="DOC-NHS-001",
                    source_title="NHS Fever in Children",
                    source_url="https://www.nhs.uk/conditions/fever-in-children/",
                    text="Call 111 if fever persists.",
                    rerank_score=0.88,
                )
            ],
        ),
        retrieve_surgical=lambda q, top_k=5: (q.lower(), _sample_surgical_chunks()[:top_k]),
        get_surgical_chunk_count=lambda: 2,
    )

    monkeypatch.setattr("app.api.study_routes.get_retrieval_service", lambda: fake_retrieval)

    app = create_app()

    async def override_db():
        async with sessions() as db:
            yield db

    app.dependency_overrides[get_db_session] = override_db

    with TestClient(app) as client:
        yield client, sessions, fake_retrieval

    asyncio.run(engine.dispose())


def _register_learner(client: TestClient, email: str = "student@example.test") -> dict:
    res = client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})
    assert res.status_code == 201, res.text
    return res.json()


def _bearer(auth_payload: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {auth_payload['access_token']}"}


def _seed_admin(sessions, email: str = "admin@example.test") -> str:
    async def _create():
        async with sessions() as db:
            acct = Account(email=email, role="admin", password_hash=hash_password(PASSWORD))
            db.add(acct)
            await db.commit()
            return acct.id

    return asyncio.run(_create())


def test_health_info_remains_free_and_anonymous(study_app):
    client, _, _ = study_app
    res = client.post(
        "/api/v1/chat",
        json={"message": "minor burn first aid", "preferred_language": "en"},
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["user_query"] == "minor burn first aid"
    assert data["evidence_count"] >= 1


def test_five_free_turns_countdown_and_402_block(study_app):
    client, sessions, _ = study_app
    learner = _register_learner(client)
    headers = _bearer(learner)

    quota_res = client.get("/api/v1/study/quota", headers=headers)
    assert quota_res.status_code == 200
    assert quota_res.json()["remaining_free_turns"] == 5

    for idx in range(5):
        res = client.post(
            "/api/v1/study/ask",
            headers={**headers, "X-Idempotency-Key": f"turn-{idx}"},
            json={
                "prompt": f"Discuss boundaries of Hesselbach's triangle (attempt {idx})",
                "candidate_answer": "Lateral to inferior epigastric vessels is the deep inguinal ring through transversalis fascia.",
            },
        )
        assert res.status_code == 200, res.text
        payload = res.json()
        assert payload["credit_deducted"] is True
        assert payload["safety_redirected"] is False
        assert payload["quota"]["remaining_free_turns"] == 4 - idx
        assert payload["rubric_score"] is not None
        buckets = [s["source_bucket"] for s in payload["sources"]]
        assert "ward_notes" in buckets
        assert "textbook" in buckets

    blocked = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "turn-blocked"},
        json={"prompt": "Explain inguinal hernia repair approaches"},
    )
    assert blocked.status_code == 402
    assert blocked.json()["detail"]["quota"]["remaining_free_turns"] == 0

    async def check_ledger():
        async with sessions() as db:
            rows = (await db.scalars(select(StudyUsageLedger))).all()
            assert len(rows) == 5
            assert all(r.credits_delta == 1 for r in rows)

    asyncio.run(check_ledger())


def test_safety_redirect_and_errors_consume_zero_credits(study_app):
    client, _, fake_retrieval = study_app
    learner = _register_learner(client, "safety@example.test")
    headers = _bearer(learner)

    # Personal clinical/emergency input consumes 0 credits
    emergency = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "emg-1"},
        json={"prompt": "I have severe crushing chest pain radiating to my left arm right now"},
    )
    assert emergency.status_code == 200
    emg_data = emergency.json()
    assert emg_data["safety_redirected"] is True
    assert emg_data["credit_deducted"] is False
    assert emg_data["sources"] == []
    assert emg_data["quota"]["remaining_free_turns"] == 5

    # Empty surgical retrieval consumes 0 credits
    original_fn = fake_retrieval.retrieve_surgical
    fake_retrieval.retrieve_surgical = lambda q, top_k=5: (q.lower(), [])
    empty_res = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "empty-1"},
        json={"prompt": "Describe an unindexed rare eponym"},
    )
    assert empty_res.status_code == 200
    assert empty_res.json()["outcome_status"] == "NO_SURGICAL_EVIDENCE"
    assert empty_res.json()["credit_deducted"] is False
    assert empty_res.json()["quota"]["remaining_free_turns"] == 5

    # Retrieval failure (503) consumes 0 credits
    def _boom(_q, _top_k=5):
        raise RuntimeError("corrupt corpus index")

    fake_retrieval.retrieve_surgical = _boom
    err_res = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "err-1"},
        json={"prompt": "Discuss anatomy of inguinal canal"},
    )
    assert err_res.status_code == 503
    assert client.get("/api/v1/study/quota", headers=headers).json()["remaining_free_turns"] == 5
    fake_retrieval.retrieve_surgical = original_fn


def test_idempotency_replay_and_admin_voucher_unlock(study_app):
    client, sessions, _ = study_app
    learner = _register_learner(client, "idem@example.test")
    headers = _bearer(learner)

    first = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "idem-key-1"},
        json={"prompt": "Explain inguinal hernia anatomy"},
    )
    assert first.status_code == 200
    assert first.json()["credit_deducted"] is True
    assert first.json()["quota"]["remaining_free_turns"] == 4

    replay = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "idem-key-1"},
        json={"prompt": "Explain inguinal hernia anatomy"},
    )
    assert replay.status_code == 200
    assert replay.json()["credit_deducted"] is False
    assert replay.json()["outcome_status"] == "STUDY_EVIDENCE_REPLAY"
    assert replay.json()["quota"]["remaining_free_turns"] == 4

    conflict = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "idem-key-1"},
        json={"prompt": "Different study question on burns"},
    )
    assert conflict.status_code == 409

    # Grant subscriber access via admin & confirm zero credit drain on active subscription
    _seed_admin(sessions)
    admin_login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.test", "password": PASSWORD},
    ).json()
    grant = client.post(
        "/api/v1/admin/entitlements/grant",
        headers=_bearer(admin_login),
        json={
            "account_id": learner["profile"]["account_id"],
            "plan_code": "SUBSCRIBER",
            "status": "ACTIVE",
            "free_turns_limit": 5,
        },
    )
    assert grant.status_code == 200
    assert grant.json()["has_active_subscription"] is True

    sub_turn = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "sub-turn-1"},
        json={"prompt": "Discuss strangulated hernia management"},
    )
    assert sub_turn.status_code == 200
    assert sub_turn.json()["credit_deducted"] is False
    assert sub_turn.json()["quota"]["free_turns_used"] == 1

    async def check_audit():
        async with sessions() as db:
            logs = (await db.scalars(select(AdminAuditLog))).all()
            assert len(logs) == 1

    asyncio.run(check_audit())


def test_delete_session_endpoint_enforces_ownership(study_app):
    client, sessions, _ = study_app

    async def seed_two_candidates():
        async with sessions() as db:
            c1 = Candidate(external_id="cand-1", status="ACTIVE")
            c2 = Candidate(external_id="cand-2", status="ACTIVE")
            db.add_all([c1, c2])
            await db.flush()
            s1 = CandidateSession(
                candidate_id=c1.id,
                process_generation_id="test",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            db.add(s1)
            await db.flush()
            db.add(CandidateTurn(session_id=s1.id, turn_index=1, user_input="hello viva"))
            await db.commit()
            return c1.id, c2.id, s1.id

    c1_id, c2_id, s1_id = asyncio.run(seed_two_candidates())
    t1 = create_candidate_token(c1_id)
    t2 = create_candidate_token(c2_id)

    forbidden = client.delete(f"/api/v1/sessions/{s1_id}", headers={"Authorization": f"Bearer {t2}"})
    assert forbidden.status_code == 403

    deleted = client.delete(f"/api/v1/sessions/{s1_id}", headers={"Authorization": f"Bearer {t1}"})
    assert deleted.status_code == 200
    assert deleted.json() == {"status": "deleted", "session_id": s1_id}

    missing = client.delete(f"/api/v1/sessions/{s1_id}", headers={"Authorization": f"Bearer {t1}"})
    assert missing.status_code == 404


def test_surgical_corpus_tamper_rejection_and_real_chunk_count(monkeypatch, tmp_path):
    import threading
    from app.core.config import settings
    from app.services.retrieval_service import FrozenDualAnchorRetrievalService

    if os.path.exists(settings.SURGICAL_CORPUS_MANIFEST_PATH):
        svc_real = FrozenDualAnchorRetrievalService.__new__(FrozenDualAnchorRetrievalService)
        svc_real._surgical_chunks = None
        svc_real._surgical_chunks_by_id = {}
        svc_real._surgical_embeddings = None
        svc_real._surgical_load_lock = threading.Lock()
        assert svc_real.get_surgical_chunk_count() == 7962

    svc_bad = FrozenDualAnchorRetrievalService.__new__(FrozenDualAnchorRetrievalService)
    svc_bad._surgical_chunks = None
    svc_bad._surgical_chunks_by_id = {}
    svc_bad._surgical_embeddings = None
    svc_bad._surgical_load_lock = threading.Lock()

    bad_manifest = tmp_path / "tampered_manifest.json"
    bad_embs = tmp_path / "tampered_embs.npy"
    bad_manifest.write_text('[{"chunk_id": "tampered"}]', encoding="utf-8")
    bad_embs.write_bytes(b"not-valid")

    monkeypatch.setattr(settings, "SURGICAL_CORPUS_MANIFEST_PATH", str(bad_manifest))
    monkeypatch.setattr(settings, "SURGICAL_EMBEDDINGS_PATH", str(bad_embs))
    with pytest.raises(RuntimeError, match="SECURITY_SURGICAL_MANIFEST_DIGEST_MISMATCH"):
        svc_bad._ensure_surgical_loaded()


def test_surgical_retrieval_row_index_handles_duplicate_chunk_ids_and_weak_filter():
    import threading
    from types import SimpleNamespace
    import numpy as np
    from app.services.retrieval_service import FrozenDualAnchorRetrievalService

    svc = FrozenDualAnchorRetrievalService.__new__(FrozenDualAnchorRetrievalService)
    svc._surgical_load_lock = threading.Lock()
    svc._surgical_chunks = [
        {
            "chunk_id": "DOC-MMI-DUP-000",
            "parent_source_id": "DOC-MMI-DUP",
            "source_title": "Cardiothoracic Q",
            "text": "Acute aortic stenosis presentation in surgical ward notes.",
        },
        {
            "chunk_id": "DOC-MMI-DUP-000",
            "parent_source_id": "DOC-MMI-DUP",
            "source_title": "Cardiothoracic Note",
            "text": "Completely different fetal circulation ductus arteriosus passage.",
        },
    ]
    svc._surgical_chunks_by_id = {c["chunk_id"]: c for c in svc._surgical_chunks}
    svc._surgical_embeddings = np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32)
    svc.dense_model = SimpleNamespace(encode=lambda qs, normalize_embeddings=True: np.array([[0.99, 0.05]], dtype=np.float32))
    svc.reranker = SimpleNamespace(predict=lambda pairs, batch_size=5: [0.92 if "aortic stenosis" in p[1] else 0.01 for p in pairs])

    _, chunks = svc.retrieve_surgical("Acute aortic stenosis presentation", top_k=2)
    assert len(chunks) == 1
    assert "aortic stenosis" in chunks[0].text
    assert chunks[0].source_title == "Cardiothoracic Q"

    # Out-of-corpus query with zero rerank score and zero lexical overlap must return empty list
    svc.reranker = SimpleNamespace(predict=lambda pairs, batch_size=5: [0.0001 for _ in pairs])
    _, empty_chunks = svc.retrieve_surgical("best pepperoni pizza recipe", top_k=2)
    assert empty_chunks == []


def test_study_quote_bypass_blocked_rubric_zero_on_gibberish_and_no_store_headers(study_app):
    client, sessions, _ = study_app
    learner = _register_learner(client, "guard@example.test")
    headers = {"Authorization": f"Bearer {learner['access_token']}"}

    # Auth and Study routes must set Cache-Control: no-store
    quota_res = client.get("/api/v1/study/quota", headers=headers)
    assert quota_res.status_code == 200
    assert "no-store" in quota_res.headers.get("cache-control", "").lower()

    me_res = client.get("/api/v1/auth/me", headers=headers)
    assert me_res.status_code == 200
    assert "no-store" in me_res.headers.get("cache-control", "").lower()

    # Quote-wrapped personal symptom must still be caught at 0 credit cost
    quoted_sym = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "quoted-sym-1"},
        json={"prompt": '"I have crushing chest pain right now"'},
    )
    assert quoted_sym.status_code == 200
    assert quoted_sym.json()["safety_redirected"] is True
    assert quoted_sym.json()["credit_deducted"] is False

    # Unrelated gibberish candidate answer must receive 0.0 rubric score
    gibberish = client.post(
        "/api/v1/study/ask",
        headers={**headers, "X-Idempotency-Key": "rubric-zero-1"},
        json={
            "prompt": "Discuss boundaries of Hesselbach's triangle",
            "candidate_answer": "banana pizza table cloud",
        },
    )
    assert gibberish.status_code == 200
    payload = gibberish.json()
    assert payload["rubric_score"] == 0.0
    assert payload["rubric_scores"] == {"anatomical_accuracy": 0.0, "evidence_adherence": 0.0}
    assert payload["credit_deducted"] is True


def test_delete_session_403_does_not_disclose_candidate_id(study_app):
    client, sessions, _ = study_app

    async def seed():
        async with sessions() as db:
            c1 = Candidate(external_id="cand-priv-1", status="ACTIVE")
            c2 = Candidate(external_id="cand-priv-2", status="ACTIVE")
            db.add_all([c1, c2])
            await db.flush()
            s1 = CandidateSession(
                candidate_id=c1.id,
                process_generation_id="priv-test",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            db.add(s1)
            await db.commit()
            return c1.id, c2.id, s1.id

    _, c2_id, s1_id = asyncio.run(seed())
    t2 = create_candidate_token(c2_id)
    res = client.delete(f"/api/v1/sessions/{s1_id}", headers={"Authorization": f"Bearer {t2}"})
    assert res.status_code == 403
    assert c2_id not in res.text
    assert s1_id not in res.text


