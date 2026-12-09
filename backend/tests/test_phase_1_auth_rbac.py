import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.api.auth_routes import router
from app.api.role_routes import admin_router, dev_router
from app.core.auth import (
    get_role_secret, hash_password, require_study_learner, validate_startup_secrets, verify_role_token,
)
from app.core.database import attach_sqlite_foreign_key_listener, get_db
from app.core.migrations import BASELINE_REVISION, collect_schema_invariant_errors
from app.models.schema import (
    Account, AdminAuditLog, Base, Candidate, CandidateSession, CandidateTurn, RevokedToken,
)

PASSWORD = "phase-1-test-password"


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "test")
    for name in ("VIVA_AUTH_SECRET", "JWT_HMAC_SECRET", "ADMIN_JWT_SECRET", "DEV_JWT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'phase1.db'}")
    attach_sqlite_foreign_key_listener(engine)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def init():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(init())

    async def db_override():
        async with sessions() as db:
            yield db

    app = FastAPI()
    app.dependency_overrides[get_db] = db_override
    for api_router in (router, admin_router, dev_router):
        app.include_router(api_router)

    @app.get("/study")
    async def study(account=Depends(require_study_learner)):
        return {"role": account.role}

    with TestClient(app) as client:
        yield client, sessions
    asyncio.run(engine.dispose())


def register(client):
    result = client.post("/auth/register", json={"email": "Student@example.test", "password": PASSWORD})
    assert result.status_code == 201, result.text
    return result.json()


def bearer(result):
    return {"Authorization": f"Bearer {result['access_token']}"}


def login(client, role):
    response = client.post("/auth/login", json={"email": f"{role}@example.test", "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()


def seed_role(sessions, role):
    async def seed():
        async with sessions() as db:
            db.add(Account(email=f"{role}@example.test", role=role, password_hash=hash_password(PASSWORD)))
            await db.commit()

    asyncio.run(seed())


def test_registration_and_me(app_client):
    client, sessions = app_client
    result = register(client)
    profile = result["profile"]
    assert profile == {
        "account_id": profile["account_id"], "email": "student@example.test",
        "role": "learner", "status": "ACTIVE", "plan_code": "FREE_TRIAL",
        "free_turns_limit": 5, "free_turns_used": 0, "remaining_free_turns": 5,
        "has_active_subscription": False,
    }
    assert result["token_type"] == "bearer"
    assert client.get("/auth/me", headers=bearer(result)).json() == profile
    assert login(client, "student")["profile"] == profile
    assert client.post("/auth/register", json={"email": "student@example.test", "password": PASSWORD}).status_code == 409
    claims = verify_role_token(result["access_token"], "learner")

    async def check_candidate():
        async with sessions() as db:
            candidate = await db.get(Candidate, claims["cid"])
            assert candidate.account_id == profile["account_id"]
            assert candidate.external_id == f"acct-{candidate.account_id}"

    asyncio.run(check_candidate())


@pytest.mark.parametrize("role", ["admin", "developer"])
def test_registration_rejects_role_escalation(app_client, role):
    client, _ = app_client
    response = client.post(
        "/auth/register", json={"email": "student@example.test", "password": PASSWORD, "role": role},
    )
    assert response.status_code == 422
    assert PASSWORD not in response.text
    assert register(client)["profile"]["role"] == "learner"


def test_wrong_password(app_client):
    client, _ = app_client
    register(client)
    response = client.post("/auth/login", json={"email": "student@example.test", "password": "wrong"})
    assert response.status_code == 401


def test_logout_revokes_only_caller_jti(app_client):
    client, sessions = app_client
    result = register(client)
    other = login(client, "student")
    claims = verify_role_token(result["access_token"], "learner")
    assert client.post("/auth/logout", headers=bearer(result)).status_code == 204
    assert client.get("/auth/me", headers=bearer(result)).status_code == 401
    assert client.get("/study", headers=bearer(result)).status_code == 401
    assert client.get("/auth/me", headers=bearer(other)).status_code == 200

    async def check_revocation():
        async with sessions() as db:
            revoked = await db.get(RevokedToken, claims["jti"])
            assert revoked.account_id == claims["sub"]

    asyncio.run(check_revocation())


def test_cross_role_access(app_client):
    client, sessions = app_client
    learner = register(client)
    seed_role(sessions, "admin")
    seed_role(sessions, "developer")
    tokens = {"learner": learner, "admin": login(client, "admin"), "developer": login(client, "developer")}
    paths = {"learner": "/study", "admin": "/admin/accounts", "developer": "/dev/diagnostics"}
    for role, token in tokens.items():
        for required, path in paths.items():
            response = client.get(path, headers=bearer(token))
            assert response.status_code == (200 if role == required else 403)


def test_entitlement_grant_audited(app_client):
    client, sessions = app_client
    learner = register(client)
    seed_role(sessions, "admin")
    admin = login(client, "admin")
    target = learner["profile"]["account_id"]
    grant = {"account_id": target, "plan_code": "SUBSCRIBER", "status": "ACTIVE", "free_turns_limit": 20}
    assert client.post("/admin/entitlements/grant", headers=bearer(learner), json=grant).status_code == 403
    response = client.post("/admin/entitlements/grant", headers=bearer(admin), json=grant)
    assert response.status_code == 200
    profile = client.get("/auth/me", headers=bearer(learner)).json()
    assert profile["has_active_subscription"] is True
    assert profile["remaining_free_turns"] == 20
    assert PASSWORD not in client.get("/admin/accounts", headers=bearer(admin)).text

    async def check_audit():
        async with sessions() as db:
            log = (await db.scalars(select(AdminAuditLog))).one()
            assert log.actor_account_id == admin["profile"]["account_id"]
            assert log.actor_role == "admin"
            assert log.target_account_id == target
            assert log.details_json["before"]["free_turns_limit"] == 5
            assert log.details_json["after"]["free_turns_limit"] == 20

    asyncio.run(check_audit())


def test_diagnostics_expose_only_counts(app_client, monkeypatch):
    client, sessions = app_client
    learner = register(client)
    seed_role(sessions, "developer")
    developer = login(client, "developer")
    claims = verify_role_token(learner["access_token"], "learner")
    marker = "private-clinical-transcript"

    async def seed_turn():
        async with sessions() as db:
            session = CandidateSession(
                candidate_id=claims["cid"], process_generation_id="test",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            db.add(session)
            await db.flush()
            db.add(CandidateTurn(session_id=session.id, turn_index=1, user_input=marker))
            await db.commit()

    asyncio.run(seed_turn())
    retrieval = SimpleNamespace(
        chunks=[{"parent_source_id": "private-source-id", "text": marker}],
        get_chunk_count=lambda: 1,
    )
    monkeypatch.setitem(sys.modules, "app.services.retrieval_service", SimpleNamespace(
        _retrieval_service_instance=retrieval,
    ))
    response = client.get("/dev/diagnostics", headers=bearer(developer))
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {"schema_revision", "retrieval", "table_counts"}
    assert data["schema_revision"] == BASELINE_REVISION
    assert data["table_counts"]["candidate_turns"] == 1
    assert data["retrieval"] == {"loaded": True, "chunk_count": 1, "source_count": 1}
    for secret in (marker, "private-source-id", "@example.test", learner["access_token"], claims["sub"]):
        assert secret not in response.text


@pytest.mark.parametrize("change", [{"token_version": 2}, {"status": "INACTIVE"}])
def test_account_state_invalidates_token(app_client, change):
    client, sessions = app_client
    learner = register(client)

    async def update_account():
        async with sessions() as db:
            account = await db.get(Account, learner["profile"]["account_id"])
            for field, value in change.items():
                setattr(account, field, value)
            await db.commit()

    asyncio.run(update_account())
    assert client.get("/auth/me", headers=bearer(learner)).status_code == 401


@pytest.mark.parametrize("role,name", [("admin", "ADMIN_JWT_SECRET"), ("developer", "DEV_JWT_SECRET")])
def test_privileged_secrets_fail_closed(monkeypatch, role, name):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("VIVA_AUTH_SECRET", "learner-test-credential" * 2)
    monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match=name):
        get_role_secret(role)
    monkeypatch.setenv(name, "weak")
    with pytest.raises(RuntimeError, match=name):
        validate_startup_secrets()


@pytest.mark.parametrize("via_alembic", [False, True])
def test_sqlite_upgrade_preserves_legacy_candidates_and_matches_schema(via_alembic, tmp_path):
    backend = Path(__file__).resolve().parents[1]
    config = Config(backend / "alembic.ini")
    config.set_main_option("script_location", str(backend / "alembic"))
    engine = create_engine(f"sqlite:///{tmp_path / 'schema.db'}")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            config.attributes["connection"] = connection
            command.upgrade(config, "0002_retention_purge")
            connection.exec_driver_sql(
                "INSERT INTO candidates (id, external_id, status, created_at) "
                "VALUES ('legacy', 'legacy', 'ACTIVE', CURRENT_TIMESTAMP)"
            )
            if via_alembic:
                command.upgrade(config, "head")
            else:
                Base.metadata.create_all(connection)
            assert collect_schema_invariant_errors(connection) == []
            assert connection.exec_driver_sql("SELECT id, account_id FROM candidates").one() == ("legacy", None)
            connection.exec_driver_sql(
                "INSERT INTO accounts (id, email, password_hash, created_at) "
                "VALUES ('account', 'test@example.test', 'placeholder', CURRENT_TIMESTAMP)"
            )
            connection.exec_driver_sql("UPDATE candidates SET account_id = 'account' WHERE id = 'legacy'")
            connection.exec_driver_sql("DELETE FROM accounts WHERE id = 'account'")
            assert connection.exec_driver_sql("SELECT id, account_id FROM candidates").one() == ("legacy", None)
            if via_alembic:
                command.downgrade(config, "0002_retention_purge")
                assert connection.exec_driver_sql("SELECT id FROM candidates").scalar_one() == "legacy"
    finally:
        engine.dispose()
