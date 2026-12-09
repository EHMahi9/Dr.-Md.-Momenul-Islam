"""Learner OpenID Connect and cookie-free bearer session redemption."""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.api.auth_routes import CredentialRoute, Credentials, DB, account_token_response
from app.core.auth import get_auth_secret
from app.core.config import GOOGLE_CALLBACK_PATH, GoogleOAuthConfig, get_google_oauth_config
from app.models.schema import Account, Candidate, GOOGLE_ONLY_PASSWORD, GoogleOAuthHandoff, StudyEntitlement

router = APIRouter(prefix="/auth/google", tags=["auth"], route_class=CredentialRoute)
COOKIE = "google_oauth_transaction"
COOKIE_PATH = GOOGLE_CALLBACK_PATH.rsplit("/", 1)[0]
RETURN_PATHS = {"/", "/study"}
ISSUERS = {"accounts.google.com", "https://accounts.google.com"}


def transaction_key() -> bytes:
    return hmac.digest(get_auth_secret().encode(), b"google-oauth-transaction", "sha256")


def digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def handoff_digest(code: str, origin: str) -> str:
    return digest(f"{origin}\n{code}")


def enabled_config() -> GoogleOAuthConfig:
    config = get_google_oauth_config()
    if not config.google_oauth_enabled:
        raise HTTPException(404, "Google sign-in unavailable")
    return config


@router.get("/status")
async def status():
    return {"enabled": get_google_oauth_config().google_oauth_enabled}


@router.get("/start")
async def start(request: Request, origin: str, next: str = "/"):
    config = enabled_config()
    if origin not in config.GOOGLE_OAUTH_ALLOWED_ORIGINS or next not in RETURN_PATHS:
        raise HTTPException(400, "Invalid Google sign-in destination")
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(bytes.fromhex(digest(verifier))).rstrip(b"=").decode()
    response = RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": config.GOOGLE_OAUTH_REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }), status_code=302)
    response.set_cookie(
        COOKIE,
        jwt.encode({
            "state": state, "nonce": nonce, "verifier": verifier, "origin": origin, "next": next,
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            "redirect": config.GOOGLE_OAUTH_REDIRECT_URI,
        }, transaction_key(), algorithm="HS256"),
        max_age=300, path=COOKIE_PATH, httponly=True, samesite="lax",
        secure=request.url.scheme == "https" or config.GOOGLE_OAUTH_REDIRECT_URI.startswith("https://"),
    )
    return response


async def google_identity(config: GoogleOAuthConfig, code: str, transaction: dict) -> tuple[str, str]:
    async with httpx.AsyncClient(timeout=5.0) as client:
        token_response = await client.post("https://oauth2.googleapis.com/token", data={
            "code": code,
            "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": config.GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": config.GOOGLE_OAUTH_REDIRECT_URI,
            "grant_type": "authorization_code",
            "code_verifier": transaction["verifier"],
        })
        token_response.raise_for_status()
        token = token_response.json()["id_token"]
        if not isinstance(token, str):
            raise ValueError("Invalid provider response")
        header = jwt.get_unverified_header(token)
        keys_response = await client.get("https://www.googleapis.com/oauth2/v3/certs")
        keys_response.raise_for_status()
        signing_key = None
        for key in keys_response.json()["keys"]:
            if key.get("kid") == header.get("kid") and key.get("alg") == "RS256":
                signing_key = jwt.PyJWK.from_dict(key).key
                break
        if signing_key is None:
            raise ValueError("Unknown provider signing key")
        claims = jwt.decode(
            token, signing_key, algorithms=["RS256"], audience=config.GOOGLE_OAUTH_CLIENT_ID,
            options={"require": ["iss", "aud", "exp", "sub", "nonce", "email", "email_verified"]},
        )
    sub, nonce = claims["sub"], claims["nonce"]
    if (
        claims["iss"] not in ISSUERS or claims["aud"] != config.GOOGLE_OAUTH_CLIENT_ID
        or not isinstance(nonce, str)
        or not hmac.compare_digest(nonce.encode(), transaction["nonce"].encode())
        or not isinstance(sub, str) or not 0 < len(sub) <= 255 or not sub.isascii()
        or not sub.isprintable() or any(c.isspace() for c in sub)
        or claims["email_verified"] is not True or not isinstance(claims["email"], str)
    ):
        raise ValueError("Invalid provider claims")
    return sub, Credentials.normalize_email(claims["email"])


def active_learner(account: Account | None) -> bool:
    return account is not None and account.role == "learner" and account.status == "ACTIVE"


async def resolve_learner(db: DB, sub: str, email: str) -> Account | None:
    subject = select(Account).where(Account.google_sub == sub)
    account = await db.scalar(subject)
    if account is not None:
        return account
    if await db.scalar(select(Account.id).where(Account.email == email)):
        return None
    try:
        account = Account(email=email, google_sub=sub, password_hash=GOOGLE_ONLY_PASSWORD, role="learner")
        db.add(account)
        await db.flush()
        db.add_all([Candidate(external_id=f"acct-{account.id}", account_id=account.id),
                    StudyEntitlement(account_id=account.id)])
        await db.flush()
    except IntegrityError:
        await db.rollback()
        account = await db.scalar(subject)
        if account is None and not await db.scalar(select(Account.id).where(Account.email == email)):
            raise
    return account


@router.get("/callback")
async def callback(request: Request, db: DB, state: str = "", code: str = "", error: str = ""):
    config = get_google_oauth_config()
    try:
        transaction = jwt.decode(request.cookies.get(COOKIE, ""), transaction_key(), algorithms=["HS256"],
                                 options={"require": ["exp"]})
    except jwt.InvalidTokenError:
        transaction = {}
    origin, path = transaction.get("origin"), transaction.get("next")

    def finish(response):
        response.delete_cookie(COOKIE, path=COOKIE_PATH, httponly=True, samesite="lax",
                               secure=request.url.scheme == "https" or
                               config.GOOGLE_OAUTH_REDIRECT_URI.startswith("https://"))
        return response

    if (
        not config.google_oauth_enabled or origin not in config.GOOGLE_OAUTH_ALLOWED_ORIGINS
        or path not in RETURN_PATHS or transaction.get("redirect") != config.GOOGLE_OAUTH_REDIRECT_URI
    ):
        return finish(JSONResponse({"detail": "Invalid Google sign-in transaction"}, status_code=400))

    def redirect(fragment: str):
        return finish(RedirectResponse(f"{origin}{path}#{fragment}", status_code=302))

    if not state or not hmac.compare_digest(state.encode(), transaction["state"].encode()):
        return redirect("google_error=failed")
    if error or not code:
        return redirect("google_error=cancelled" if error == "access_denied" else "google_error=failed")
    try:
        async with asyncio.timeout(12):
            sub, email = await google_identity(config, code, transaction)
    except (httpx.HTTPError, jwt.PyJWTError, ValueError, TypeError, KeyError, AttributeError,
            TimeoutError, OverflowError):
        return redirect("google_error=failed")

    try:
        account = await resolve_learner(db, sub, email)
        if account is None:
            return redirect("google_error=email_conflict")
        if not active_learner(account):
            return redirect("google_error=failed")

        now = datetime.now(timezone.utc)
        expired = select(GoogleOAuthHandoff.code_hash).where(GoogleOAuthHandoff.expires_at <= now).limit(100)
        await db.execute(delete(GoogleOAuthHandoff).where(GoogleOAuthHandoff.code_hash.in_(expired)))
        handoff = secrets.token_urlsafe(32)
        db.add(GoogleOAuthHandoff(code_hash=handoff_digest(handoff, origin), account_id=account.id,
                                 created_at=now, expires_at=now + timedelta(seconds=60)))
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        return redirect("google_error=failed")
    return redirect("google_handoff=" + handoff)


class HandoffCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


@router.post("/session")
async def session(credentials: HandoffCredentials, request: Request, db: DB):
    config = enabled_config()
    origin = request.headers.get("origin")
    if origin not in config.GOOGLE_OAUTH_ALLOWED_ORIGINS:
        raise HTTPException(403, "Invalid Google sign-in origin")
    account_id = await db.scalar(delete(GoogleOAuthHandoff).where(
        GoogleOAuthHandoff.code_hash == handoff_digest(credentials.code, origin),
        GoogleOAuthHandoff.expires_at > datetime.now(timezone.utc),
    ).returning(GoogleOAuthHandoff.account_id))
    account = await db.get(Account, account_id, with_for_update=True) if account_id else None
    if not active_learner(account):
        await db.commit()
        raise HTTPException(401, "Invalid or expired Google sign-in")
    result = await account_token_response(db, account)
    await db.commit()
    return result
