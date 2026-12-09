import asyncio
import os
import subprocess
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
    get_role_secret, hash_password, require_study_learner, validate_startup_secrets, verify_password, verify_role_token,
)
from app.core.database import attach_sqlite_foreign_key_listener, get_db
from app.core.migrations import GOOGLE_REVISION, collect_schema_invariant_errors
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
        "has_active_subscription": False, "has_password": True,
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
    assert data["schema_revision"] == GOOGLE_REVISION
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
    monkeypatch.setenv("ADMIN_JWT_SECRET", "admin-test-key-material" * 2)
    monkeypatch.setenv("DEV_JWT_SECRET", "developer-test-key-material" * 2)
    monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match=name):
        validate_startup_secrets()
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



@pytest.mark.parametrize("password", ["a", "short"])
def test_short_registration_password(app_client, password):
    client, _ = app_client
    response = client.post("/auth/register", json={"email": "student@example.test", "password": password})
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid authentication request"}


def test_change_password_revokes_old_tokens(app_client):
    client, _ = app_client
    original = register(client)
    other = login(client, "student")
    path = "/auth/change-password"
    new_password = "updated-test-password"

    def change(current, new, headers):
        return client.post(path, headers=headers, json={"current_password": current, "new_password": new})

    assert change(PASSWORD, new_password, {}).status_code == 401
    assert change("wrong", new_password, bearer(original)).status_code == 401
    assert change(PASSWORD, "short", bearer(original)).status_code == 422
    response = change(PASSWORD, new_password, bearer(original))
    assert response.status_code == 200
    fresh = response.json()
    before = verify_role_token(original["access_token"], "learner")
    after = verify_role_token(fresh["access_token"], "learner")
    assert after["tv"] == before["tv"] + 1
    assert after["cid"] == before["cid"]
    for token in (original, other):
        assert client.get("/auth/me", headers=bearer(token)).status_code == 401
    assert client.get("/auth/me", headers=bearer(fresh)).json() == original["profile"]
    credentials = {"email": "student@example.test", "password": PASSWORD}
    assert client.post("/auth/login", json=credentials).status_code == 401
    assert client.post("/auth/login", json={**credentials, "password": new_password}).status_code == 200


def test_production_secrets_must_be_distinct(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("VIVA_AUTH_SECRET", "learner-test-key-material" * 2)
    monkeypatch.setenv("ADMIN_JWT_SECRET", "admin-test-key-material" * 2)
    monkeypatch.setenv("DEV_JWT_SECRET", "developer-test-key-material" * 2)
    validate_startup_secrets()
    monkeypatch.setenv("ADMIN_JWT_SECRET", os.environ["VIVA_AUTH_SECRET"])
    with pytest.raises(RuntimeError, match="distinct"):
        validate_startup_secrets()


def test_registration_rate_limit_isolated_from_chat_and_login():
    from app.main import SlidingWindowRateLimiter, SlidingWindowRateLimitMiddleware

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    @app.post("/api/v1/chat")
    async def chat():
        return {"anonymous": True}

    app.add_middleware(
        SlidingWindowRateLimitMiddleware, limiter=SlidingWindowRateLimiter(),
        public_max_requests=1, auth_register_max_requests=2,
    )
    with TestClient(app) as client:
        for _ in range(2):
            assert client.post("/api/v1/auth/register", json={}).status_code == 422
        blocked = client.post("/api/v1/auth/register", json={
            "email": "student@example.test", "password": PASSWORD,
        })
        assert blocked.status_code == 429
        assert client.post("/api/v1/auth/login", json={}).status_code == 422
        assert client.post("/api/v1/chat").status_code == 200
        assert client.post("/api/v1/chat").status_code == 429


def test_manage_accounts_cli(tmp_path):
    from sqlalchemy.orm import Session

    db_path = tmp_path / "accounts.db"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    script = Path(__file__).resolve().parents[2] / "scripts" / "manage_accounts.py"
    email = "admin@example.test"
    env = {
        **os.environ, "ENVIRONMENT": "test", "DATABASE_URL": f"sqlite+aiosqlite:///{db_path}",
        "ACCOUNT_TEST_PASSWORD": PASSWORD,
    }

    def run(*args, password=None):
        return subprocess.run(
            [sys.executable, str(script), *args, "--email", email],
            env=env, input=password, capture_output=True, text=True, timeout=30,
        )

    created = run("create", "--role", "admin", "--password-env", "ACCOUNT_TEST_PASSWORD")
    assert created.returncode == 0, created.stderr
    assert run("create", "--role", "developer", "--password-env", "ACCOUNT_TEST_PASSWORD").returncode == 1
    with Session(engine) as db:
        account = db.scalar(select(Account))
        assert account.role == "admin"
        assert account.token_version == 1
        assert verify_password(PASSWORD, account.password_hash)

    new_password = "reset-test-password"
    reset = run("reset-password", "--password-stdin", password=new_password + "\n")
    assert reset.returncode == 0, reset.stderr
    assert run("set-status", "--status", "INACTIVE").returncode == 0
    assert run("set-role", "--role", "developer").returncode == 0
    with Session(engine) as db:
        account = db.scalar(select(Account))
        assert (account.token_version, account.status, account.role) == (4, "INACTIVE", "developer")
        assert verify_password(new_password, account.password_hash)
        assert not verify_password(PASSWORD, account.password_hash)
        audits = db.scalars(select(AdminAuditLog).order_by(AdminAuditLog.created_at)).all()
        assert [audit.action for audit in audits] == ["create", "reset-password", "set-status", "set-role"]
        assert all(audit.actor_role == "operator_cli" and audit.target_account_id == account.id for audit in audits)
        assert audits[1].details_json == {}

    # Promoting an admin/developer account to learner must provision Candidate + StudyEntitlement
    assert run("set-role", "--role", "learner").returncode == 0
    with Session(engine) as db:
        from app.models.schema import Candidate, StudyEntitlement

        cand = db.scalar(select(Candidate).where(Candidate.account_id == account.id))
        ent = db.scalar(select(StudyEntitlement).where(StudyEntitlement.account_id == account.id))
        assert cand is not None
        assert ent is not None
    engine.dispose()


def test_revoked_tokens_purge_removes_only_expired_rows(tmp_path):
    from datetime import datetime, timedelta, timezone
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.main import purge_expired_revoked_tokens
    from app.models.schema import RevokedToken

    db_path = tmp_path / "revoked.db"

    async def run_purge():
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            acc = Account(email="revoke-test@example.test", password_hash="x", role="learner")
            db.add(acc)
            await db.flush()
            now = datetime.now(timezone.utc)
            db.add_all([
                RevokedToken(jti="expired-jti", account_id=acc.id, expires_at=now - timedelta(hours=1)),
                RevokedToken(jti="active-jti", account_id=acc.id, expires_at=now + timedelta(hours=1)),
            ])
            await db.commit()

            deleted_count = await purge_expired_revoked_tokens(db)
            assert deleted_count == 1
            remaining = (await db.scalars(select(RevokedToken))).all()
            assert [row.jti for row in remaining] == ["active-jti"]
        await engine.dispose()

    asyncio.run(run_purge())
