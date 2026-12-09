"""Administrative account management and redacted developer diagnostics."""

import sys
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.api.auth_routes import DB, account_profile, find_entitlement
from app.core.auth import require_admin, require_developer
from app.core.migrations import BASELINE_REVISION
from app.models.schema import Account, AdminAuditLog, Base, StudyEntitlement

admin_router = APIRouter(prefix="/admin", tags=["admin"])
dev_router = APIRouter(prefix="/dev", tags=["developer"])
Admin = Annotated[Account, Depends(require_admin)]
Developer = Annotated[Account, Depends(require_developer)]


class EntitlementGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(min_length=1, max_length=36)
    plan_code: Literal["FREE_TRIAL", "VOUCHER", "SUBSCRIBER", "SCHOLARSHIP"] | None = None
    status: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{0,31}$")
    free_turns_limit: int | None = Field(default=None, strict=True, ge=0, le=2_147_483_647)


@admin_router.get("/accounts")
async def list_accounts(
    _: Admin, db: DB, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
) -> dict:
    rows = await db.execute(
        select(Account, StudyEntitlement).outerjoin(StudyEntitlement, StudyEntitlement.account_id == Account.id)
        .order_by(Account.id).offset(offset).limit(limit)
    )
    return {"accounts": [
        {**account_profile(account, entitlement), "account_status": account.status}
        for account, entitlement in rows
    ]}


@admin_router.post("/entitlements/grant")
async def grant_entitlement(grant: EntitlementGrant, actor: Admin, db: DB) -> dict:
    changes = grant.model_dump(exclude={"account_id"}, exclude_none=True)
    if not changes:
        raise HTTPException(422, "At least one entitlement field is required")
    account = await db.scalar(select(Account).where(Account.id == grant.account_id).with_for_update())
    if account is None:
        raise HTTPException(404, "Account not found")
    if account.role != "learner":
        raise HTTPException(409, "Study entitlements require a learner account")

    entitlement = await find_entitlement(db, account.id)
    before = {field: getattr(entitlement, field) for field in changes} if entitlement else None
    if entitlement is None:
        entitlement = StudyEntitlement(account_id=account.id)
        db.add(entitlement)
    else:
        entitlement.version += 1
    for field, value in changes.items():
        setattr(entitlement, field, value)
    entitlement.updated_at = datetime.now(timezone.utc)
    db.add(AdminAuditLog(
        actor_account_id=actor.id, actor_role=actor.role, action="ENTITLEMENT_GRANT",
        target_account_id=account.id, details_json={"before": before, "after": changes},
    ))
    await db.flush()
    result = account_profile(account, entitlement)
    await db.commit()
    return result


@dev_router.get("/diagnostics")
async def diagnostics(_: Developer, db: DB) -> dict:
    # Observe the already-loaded corpus without initializing models in a diagnostics request.
    module = sys.modules.get("app.services.retrieval_service")
    retrieval = getattr(module, "_retrieval_service_instance", None)
    chunks = getattr(retrieval, "chunks", ())
    return {
        "schema_revision": BASELINE_REVISION,
        "retrieval": {
            "loaded": retrieval is not None,
            "chunk_count": retrieval.get_chunk_count() if retrieval is not None else 0,
            "source_count": len({chunk["parent_source_id"] for chunk in chunks}),
        },
        "table_counts": {
            table.name: await db.scalar(select(func.count()).select_from(table))
            for table in Base.metadata.sorted_tables
        },
    }
