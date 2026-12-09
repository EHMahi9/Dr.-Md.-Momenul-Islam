"""Google OAuth integration tests using ephemeral credentials and local storage."""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import httpx
import jwt
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import google_oauth
from app.core.database import get_db
from app.main import SlidingWindowRateLimiter, create_app
from app.models.schema import Account, Base, Candidate, GoogleOAuthHandoff, StudyEntitlement
from app.services.retrieval_service import get_retrieval_service
from tests.test_stage_3_2_rc_gate import _DeterministicCompatRetrieval


ORIGIN = "https://frontend.example.test"
API = "https://api.example.test"
AUTH = "/api/v1/auth"
GOOGLE = AUTH + "/google"


@pytest.fixture
def flow(tmp_path, monkeypatch):
    for suffix, value in {
        "CLIENT_ID": secrets.token_urlsafe(32),
        "CLIENT_SECRET": secrets.token_urlsafe(32),
        "ALLOWED_ORIGINS": ORIGIN,
        "REDIRECT_URI": API + GOOGLE + "/callback",
    }.items():
        monkeypatch.setenv("GOOGLE_OAUTH_" + suffix, value)
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("CORS_ORIGINS", ORIGIN)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'google.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def initialize():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(initialize())
    app = create_app(rate_limiter=SlidingWindowRateLimiter(), auth_login_max_requests=50)

    async def db_override():
        async with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[get_retrieval_service] = _DeterministicCompatRetrieval
    @asynccontextmanager
    async def test_lifespan(_app):
        # This app uses an isolated database and deterministic retrieval dependency.
        yield

    app.router.lifespan_context = test_lifespan
    with TestClient(app, base_url=API, follow_redirects=False) as client:
        yield client, sessions
    asyncio.run(engine.dispose())


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def start(client):
    response = client.get(GOOGLE + "/start", params={"origin": ORIGIN, "next": "/study"})
    assert response.status_code == 302
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    cookie = response.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("httponly", "samesite=lax", "secure", "max-age=300"))
    return {key: values[0] for key, values in parse_qs(urlsplit(response.headers["location"]).query).items()}


def authorize(client, monkeypatch, signing_key, *, fault=None):
    query = start(client)
    config = google_oauth.get_google_oauth_config()
    claims = {
        "iss": "https://accounts.google.com",
        "aud": config.GOOGLE_OAUTH_CLIENT_ID,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=1),
        "nonce": query["nonce"],
        "sub": "test-subject",
        "email": " Learner@example.test ",
        "email_verified": True,
    }
    if fault in {"nonce", "aud", "iss", "sub"}:
        claims[fault] = ""
    if fault == "email_verified":
        claims["email_verified"] = "true"
    if fault == "exp":
        claims["exp"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    key.update(kid="test-key", alg="RS256")
    auth_code = secrets.token_urlsafe(32)
    actual_client = httpx.AsyncClient

    def provider(request):
        if request.url.host == "oauth2.googleapis.com":
            if fault == "timeout":
                raise httpx.ReadTimeout("provider timeout")
            data = parse_qs(request.content.decode())
            verifier = data["code_verifier"][0]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if not (
                challenge == query["code_challenge"] and query["code_challenge_method"] == "S256"
                and data["code"] == [auth_code] and data["redirect_uri"] == [query["redirect_uri"]]
            ):
                pytest.fail("Incorrect OAuth exchange parameters", pytrace=False)
            if fault == "pkce":
                return httpx.Response(400, json={"error": "invalid_grant"})
            if fault == "malformed":
                return httpx.Response(200, json={})
            signer = rsa.generate_private_key(public_exponent=65537, key_size=2048) if fault == "signature" else signing_key
            return httpx.Response(200, json={"id_token": jwt.encode(claims, signer, algorithm="RS256",
                                                                    headers={"kid": "test-key"})})
        assert str(request.url) == "https://www.googleapis.com/oauth2/v3/certs"
        return httpx.Response(200, json={"keys": [key]})

    with monkeypatch.context() as patch:
        patch.setattr(google_oauth.httpx, "AsyncClient", lambda **kw: actual_client(
            transport=httpx.MockTransport(provider), **kw
        ))
        result = client.get(GOOGLE + "/callback", params={"state": query["state"], "code": auth_code})
    assert result.status_code == 302
    assert "Max-Age=0" in result.headers["set-cookie"]
    return parse_qs(urlsplit(result.headers["location"]).fragment)


def redeem(client, code, origin=ORIGIN):
    return client.post(GOOGLE + "/session", headers={"Origin": origin}, json={"code": code})


@pytest.mark.parametrize("key,value", [
    ("CLIENT_SECRET", ""), ("CLIENT_ID", ""), ("ALLOWED_ORIGINS", "*"),
    ("REDIRECT_URI", API + "/wrong"), ("REDIRECT_URI", "http://api.example.test" + GOOGLE + "/callback"),
])
def test_configuration(flow, monkeypatch, key, value):
    client, _ = flow
    assert client.get(GOOGLE + "/status").json() == {"enabled": True}
    monkeypatch.setenv("GOOGLE_OAUTH_" + key, value)
    assert client.get(GOOGLE + "/status").json() == {"enabled": False}
    assert client.get(GOOGLE + "/start", params={"origin": ORIGIN}).status_code == 404


@pytest.mark.parametrize("path,origin", [
    ("//other.test", ORIGIN), ("/%2fother.test", ORIGIN), ("/\\other.test", ORIGIN),
    ("https://other.test", ORIGIN), ("/study?x=1", ORIGIN), ("/", ORIGIN + ".other.test"),
])
def test_destination_rejection(flow, path, origin):
    client, _ = flow
    result = client.get(GOOGLE + "/start", params={"origin": origin, "next": path})
    assert result.status_code == 400
    assert "set-cookie" not in result.headers


@pytest.mark.parametrize("fault", ["missing", "tampered", "expired", "mismatch", "cancelled"])
def test_state_validation(flow, fault):
    client, _ = flow
    query = start(client)
    cookie = client.cookies.get(google_oauth.COOKIE)
    if fault in ("missing", "tampered", "expired"):
        client.cookies.clear()
    if fault == "tampered":
        client.cookies.set(google_oauth.COOKIE, cookie + "invalid")
    if fault == "expired":
        tx = jwt.decode(cookie, google_oauth.transaction_key(), algorithms=["HS256"])
        tx["exp"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        client.cookies.set(google_oauth.COOKIE, jwt.encode(tx, google_oauth.transaction_key(), algorithm="HS256"))
    result = client.get(GOOGLE + "/callback", params={
        "state": "wrong" if fault == "mismatch" else query["state"], "error": "access_denied",
    })
    if fault in ("missing", "tampered", "expired"):
        assert result.status_code == 400
    else:
        expected = "failed" if fault == "mismatch" else "cancelled"
        assert result.headers["location"] == f"{ORIGIN}/study#google_error={expected}"
    assert "Max-Age=0" in result.headers["set-cookie"]


@pytest.mark.parametrize("fault", ["nonce", "email_verified", "timeout", "malformed", "signature",
                                  "pkce", "aud", "iss", "exp", "sub"])
def test_provider_failures(flow, monkeypatch, signing_key, fault):
    client, _ = flow
    assert authorize(client, monkeypatch, signing_key, fault=fault) == {"google_error": ["failed"]}


def test_learner_session_quota_and_health_info(flow, monkeypatch, signing_key):
    client, sessions = flow
    code = authorize(client, monkeypatch, signing_key)["google_handoff"][0]
    assert redeem(client, code, "https://other.test").status_code == 403
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: redeem(client, code), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 401]
    result = next(response.json() for response in responses if response.status_code == 200)
    headers = {"Authorization": f"Bearer {result['access_token']}"}
    profile = result["profile"]
    assert profile["email"] == "learner@example.test"
    assert profile["role"] == "learner"
    assert profile["has_password"] is False
    assert profile["remaining_free_turns"] == 5
    assert client.get(AUTH + "/me", headers=headers).json() == profile
    assert client.post(AUTH + "/login", json={"email": profile["email"], "password": "!google-only"}).status_code == 401
    assert client.post(AUTH + "/change-password", headers=headers, json={
        "current_password": "!google-only", "new_password": "new-test-password",
    }).status_code == 401

    async def exhaust_trial():
        async with sessions() as db:
            for model in (Account, Candidate, StudyEntitlement):
                assert await db.scalar(select(func.count()).select_from(model)) == 1
            assert await db.scalar(select(func.count()).select_from(GoogleOAuthHandoff)) == 0
            await db.execute(update(StudyEntitlement).values(free_turns_used=5))
            await db.commit()

    asyncio.run(exhaust_trial())
    code = authorize(client, monkeypatch, signing_key)["google_handoff"][0]
    repeat = redeem(client, code).json()["profile"]
    assert repeat["account_id"] == profile["account_id"]
    assert repeat["remaining_free_turns"] == 0
    payload = {"message": "How to treat a burn with cool running water?", "language": "en"}
    for _ in range(6):
        anonymous = client.post("/api/query", json=payload)
        signed_in = client.post("/api/query", json=payload, headers=headers)
        assert anonymous.status_code == signed_in.status_code == 200
        assert anonymous.json()["status"] == signed_in.json()["status"] == "success"
        assert anonymous.json()["response"] == signed_in.json()["response"]
    assert client.post(AUTH + "/logout", headers=headers).status_code == 204
    assert client.get(AUTH + "/me", headers=headers).status_code == 401


@pytest.mark.parametrize("role,status,linked,error", [
    ("learner", "ACTIVE", False, "email_conflict"),
    ("admin", "ACTIVE", True, "failed"),
    ("learner", "DISABLED", True, "failed"),
])
def test_existing_account_guards(flow, monkeypatch, signing_key, role, status, linked, error):
    client, sessions = flow

    async def seed():
        async with sessions() as db:
            db.add(Account(email="learner@example.test", role=role, status=status,
                           password_hash="reserved", google_sub="test-subject" if linked else None))
            await db.commit()

    asyncio.run(seed())
    assert authorize(client, monkeypatch, signing_key) == {"google_error": [error]}


def test_expired_handoff(flow, monkeypatch, signing_key):
    client, sessions = flow
    code = authorize(client, monkeypatch, signing_key)["google_handoff"][0]

    async def expire():
        async with sessions() as db:
            await db.execute(update(GoogleOAuthHandoff).values(
                expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            ))
            await db.commit()

    asyncio.run(expire())
    assert redeem(client, code).status_code == 401


def test_session_cors_preflight(flow):
    client, _ = flow
    response = client.options(GOOGLE + "/session", headers={
        "Origin": ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ORIGIN
