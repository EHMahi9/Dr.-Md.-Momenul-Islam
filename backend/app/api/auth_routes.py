"""Account authentication and learner quota summaries."""

import re
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.auth import (
    create_role_token, get_authenticated_account, hash_password, verify_password,
)
from app.core.database import get_db
from app.models.schema import Account, Candidate, RevokedToken, StudyEntitlement

class CredentialRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "Invalid authentication request") from None

        return handle


router = APIRouter(prefix="/auth", tags=["auth"], route_class=CredentialRoute)
DB = Annotated[AsyncSession, Depends(get_db)]
Principal = Annotated[tuple[Account, dict], Depends(get_authenticated_account)]
_DUMMY_PASSWORD_HASH = "pbkdf2_sha256$210000$" + "00" * 16 + "$" + "00" * 32


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    email: str = Field(max_length=255)
    password: str = Field(min_length=1, max_length=1024)

    @field_validator("password")
    @classmethod
    def validate_password_encoding(cls, value: str) -> str:
        value.encode("utf-8")
        return value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        value = value.strip().lower()
        if len(value) > 255 or not value.isprintable() or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Invalid email address")
        return value


class RegisterCredentials(Credentials):
    password: str = Field(min_length=8, max_length=1024)


class ChangePasswordCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=8, max_length=1024)

    @field_validator("current_password", "new_password")
    @classmethod
    def validate_password_encoding(cls, value: str) -> str:
        return Credentials.validate_password_encoding(value)


def account_profile(account: Account, entitlement: StudyEntitlement | None) -> dict:
    limit = entitlement.free_turns_limit if entitlement else 0
    used = entitlement.free_turns_used if entitlement else 0
    expires = entitlement.expires_at if entitlement else None
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    active_subscription = bool(
        entitlement and entitlement.plan_code == "SUBSCRIBER"
        and entitlement.status == "ACTIVE" and account.status == "ACTIVE"
        and (expires is None or expires > datetime.now(timezone.utc))
    )
    return {
        "account_id": account.id, "email": account.email, "role": account.role,
        "plan_code": entitlement.plan_code if entitlement else None,
        "status": entitlement.status if entitlement else account.status,
        "free_turns_limit": limit, "free_turns_used": used,
        "remaining_free_turns": max(0, limit - used),
        "has_active_subscription": active_subscription,
        "has_password": account.has_password,
    }


def token_response(account: Account, candidate_id: str | None, entitlement: StudyEntitlement | None) -> dict:
    return {
        "access_token": create_role_token(account.id, candidate_id, account.role, account.token_version),
        "token_type": "bearer",
        "profile": account_profile(account, entitlement),
    }


async def find_entitlement(db: AsyncSession, account_id: str) -> StudyEntitlement | None:
    return await db.scalar(
        select(StudyEntitlement)
        .where(StudyEntitlement.account_id == account_id)
        .execution_options(populate_existing=True)
    )


@router.post("/register", status_code=201)
async def register(credentials: RegisterCredentials, db: DB) -> dict:
    password_hash = await run_in_threadpool(hash_password, credentials.password)
    account = Account(email=credentials.email, password_hash=password_hash, role="learner")
    try:
        db.add(account)
        await db.flush()
        candidate = Candidate(external_id=f"acct-{account.id}", account_id=account.id)
        entitlement = StudyEntitlement(account_id=account.id)
        db.add_all([candidate, entitlement])
        await db.flush()
        result = token_response(account, candidate.id, entitlement)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if await db.scalar(select(Account.id).where(Account.email == credentials.email)):
            raise HTTPException(409, "Email is already registered") from None
        raise
    return result


@router.post("/login")
async def login(credentials: Credentials, db: DB) -> dict:
    account = await db.scalar(select(Account).where(Account.email == credentials.email))
    valid = await run_in_threadpool(
        verify_password, credentials.password, account.password_hash if account and account.has_password else _DUMMY_PASSWORD_HASH,
    )
    if not valid or account is None or not account.has_password or account.status != "ACTIVE":
        raise HTTPException(401, "Invalid email or password")
    return await account_token_response(db, account)


async def account_token_response(db: AsyncSession, account: Account) -> dict:
    if account.role != "learner":
        return token_response(account, None, None)
    candidate_id = await db.scalar(select(Candidate.id).where(
        Candidate.account_id == account.id, Candidate.external_id == f"acct-{account.id}",
    ))
    return token_response(account, candidate_id, await find_entitlement(db, account.id))


@router.post("/change-password")
async def change_password(credentials: ChangePasswordCredentials, principal: Principal, db: DB) -> dict:
    account, _ = principal
    if not account.has_password or not await run_in_threadpool(
        verify_password, credentials.current_password, account.password_hash,
    ):
        raise HTTPException(401, "Invalid current password")
    password_hash = await run_in_threadpool(hash_password, credentials.new_password)
    # Guard against concurrent password resets, role changes and deactivation.
    result = await db.execute(
        update(Account)
        .where(
            Account.id == account.id, Account.status == "ACTIVE",
            Account.token_version == account.token_version,
        )
        .values(password_hash=password_hash, token_version=Account.token_version + 1)
    )
    if result.rowcount != 1:
        raise HTTPException(401, "Account token is no longer valid")
    await db.refresh(account)
    response = await account_token_response(db, account)
    await db.commit()
    return response


@router.post("/logout", status_code=204)
async def logout(principal: Principal, db: DB) -> Response:
    account, payload = principal
    db.add(RevokedToken(
        jti=payload["jti"], account_id=account.id,
        expires_at=datetime.fromtimestamp(payload["exp"], timezone.utc),
    ))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if await db.get(RevokedToken, payload["jti"]) is None:
            raise
    return Response(status_code=204)


@router.get("/me")
async def me(principal: Principal, db: DB) -> dict:
    account, _ = principal
    entitlement = await find_entitlement(db, account.id) if account.role == "learner" else None
    return account_profile(account, entitlement)
