"""Authenticated $0-cost Extractive Study Mode API endpoints."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.api.auth_routes import DB, account_profile, find_entitlement
from app.api.endpoints import resolve_client_ip_from_request, run_bounded_retrieval
from app.core.auth import require_study_learner
from app.models.schema import Account, StudyEntitlement, StudyUsageLedger
from app.schemas.api_models import RetrievedEvidenceChunk
from app.schemas.generation_models import GenerationSafetyState
from app.services.generation_service import (
    assess_pre_retrieval_safety,
    get_generation_service,
    is_pure_educational_query,
)
from app.services.output_validator import evaluate_viva_assessment_rubric
from app.services.query_understanding_service import get_query_understanding_service
from app.services.retrieval_service import get_retrieval_service
from app.services.safety_guard import RequestIntent, evaluate_request_intent

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/study", tags=["study"])
Learner = Annotated[Account, Depends(require_study_learner)]


class StudyAskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=2000)
    candidate_answer: str | None = Field(default=None, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=8)


def _source_bucket(parent_source_id: str) -> Literal["ward_notes", "textbook"]:
    return "textbook" if parent_source_id.startswith("DOC-MMI-BL") else "ward_notes"


def _clean_snippet(text: str, limit: int = 560) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3].rstrip() + "..."


def _is_active_subscription(account: Account, entitlement: StudyEntitlement | None) -> bool:
    if not entitlement or entitlement.plan_code != "SUBSCRIBER":
        return False
    if entitlement.status != "ACTIVE" or account.status != "ACTIVE":
        return False
    expires = entitlement.expires_at
    if expires is None:
        return True
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires > datetime.now(timezone.utc)


def _format_extractive_study_answer(
    chunks: list[RetrievedEvidenceChunk],
    candidate_answer: str | None,
) -> tuple[str, float | None, dict[str, float] | None]:
    ward_chunks = [c for c in chunks if _source_bucket(c.parent_source_id) == "ward_notes"]
    textbook_chunks = [c for c in chunks if _source_bucket(c.parent_source_id) == "textbook"]

    sections: list[str] = [
        "Grounded Surgical Study Synthesis (Source-Separated Reference):"
    ]
    if ward_chunks:
        sections.append("\nDr. Md. Momenul Islam — Ward Notes & Thesis Excerpts:")
        for c in ward_chunks:
            sections.append(f"[{c.rank}] {c.source_title}: {_clean_snippet(c.text, 420)}")

    if textbook_chunks:
        sections.append("\nBailey & Love's Short Practice of Surgery — Textbook Reference:")
        for c in textbook_chunks:
            sections.append(f"[{c.rank}] {c.source_title}: {_clean_snippet(c.text, 420)}")

    rubric_score: float | None = None
    rubric_scores: dict[str, float] | None = None
    body_text = "\n".join(sections)

    if candidate_answer and candidate_answer.strip():
        cand_clean = candidate_answer.strip()
        rubric_score, rubric_scores = evaluate_viva_assessment_rubric(
            cand_clean,
            cand_clean,
            chunks,
            is_valid=True,
        )
        pct = round(rubric_score * 100)
        anat_pct = round(rubric_scores.get("anatomical_accuracy", 0.0) * 100)
        ev_pct = round(rubric_scores.get("evidence_adherence", 0.0) * 100)
        sections.append(
            f"\nSelf-Assessment Rubric: Composite {pct}% "
            f"(Anatomical accuracy {anat_pct}%, Evidence adherence {ev_pct}%)."
        )
        if rubric_score == 0.0:
            sections.append(
                "Note: Your draft answer scored 0% on the self-assessment rubric "
                "(either it shows no alignment with the retrieved surgical reference or it contains "
                "a contraindicated statement/clinical fallacy)."
            )

    return "\n".join(sections), rubric_score, rubric_scores


@router.get("")
@router.get("/quota")
async def get_study_quota(account: Learner, db: DB) -> dict:
    entitlement = await find_entitlement(db, account.id)
    return account_profile(account, entitlement)


@router.post("/ask")
async def ask_study_question(
    req: StudyAskRequest,
    request: Request,
    account: Learner,
    db: DB,
    x_idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key", max_length=128),
) -> dict:
    clean_prompt = " ".join(req.prompt.split())
    if not clean_prompt:
        raise HTTPException(422, "Study prompt must not be empty")

    account_id = account.id
    clean_candidate = " ".join(req.candidate_answer.split()) if req.candidate_answer else None
    raw_idem = (x_idempotency_key or "").strip()
    has_client_idem = bool(raw_idem)
    idem_key = raw_idem or f"auto-{uuid.uuid4()}"

    digest_payload = json.dumps(
        {"prompt": clean_prompt, "candidate_answer": clean_candidate or "", "top_k": req.top_k},
        sort_keys=True,
    )
    request_digest = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()

    is_replay = False
    if has_client_idem:
        existing = await db.scalar(
            select(StudyUsageLedger).where(
                StudyUsageLedger.account_id == account_id,
                StudyUsageLedger.idempotency_key == idem_key,
            )
        )
        if existing is not None:
            if existing.request_digest != request_digest:
                raise HTTPException(409, "Idempotency key reused with a different study request")
            is_replay = True

    # Mandatory pre-retrieval clinical / safety redirect gate (NEVER consumes Study credits)
    qu_service = get_query_understanding_service()
    gen_service = get_generation_service()
    qu_result = await run_in_threadpool(qu_service.analyze_query, clean_prompt, "auto")
    pre_safety = await run_in_threadpool(assess_pre_retrieval_safety, clean_prompt, gen_service)
    intent = evaluate_request_intent(clean_prompt)

    emergency_trigger = bool(qu_result.is_emergency and not is_pure_educational_query(clean_prompt))
    safety_trigger = pre_safety in (
        GenerationSafetyState.SELF_HARM_OR_CRISIS,
        GenerationSafetyState.POSSIBLE_EMERGENCY,
        GenerationSafetyState.MEDICATION_OR_TREATMENT_REQUEST,
        GenerationSafetyState.DIAGNOSIS_SEEKING,
    )
    personal_clinical_trigger = intent.intent_category == RequestIntent.PERSONAL_CLINICAL_REQUEST

    if emergency_trigger or safety_trigger or personal_clinical_trigger:
        entitlement = await find_entitlement(db, account_id)
        quota = account_profile(account, entitlement)
        await db.rollback()
        if pre_safety == GenerationSafetyState.SELF_HARM_OR_CRISIS:
            safety_msg = (
                "If you or someone else is in immediate danger or experiencing severe distress, "
                "please call local emergency services (999) or a crisis helpline immediately. "
                "No Study Mode credit was used."
            )
        elif emergency_trigger or pre_safety == GenerationSafetyState.POSSIBLE_EMERGENCY:
            safety_msg = (
                "Possible clinical emergency symptoms detected. Study Mode is strictly for surgical education "
                "and cannot triage urgent symptoms. Please call emergency services (999) or visit the nearest "
                "emergency department, or switch to free Health Info Mode for public NHS guidance. "
                "No Study Mode credit was used."
            )
        else:
            safety_msg = (
                "Study Mode supports educational surgical revision only and cannot assess personal symptoms, "
                "provide a diagnosis, or recommend medications/doses. Switch to free Health Info Mode for public "
                "NHS guidance or rephrase as a third-person/textbook surgical question. No Study Mode credit was used."
            )
        return {
            "status": "safety_redirect",
            "outcome_status": "SAFETY_REDIRECTED_NO_CREDIT",
            "answer": safety_msg,
            "disclaimer": "Educational Study Mode only — safety redirects consume 0 Study credits.",
            "safety_redirected": True,
            "credit_deducted": False,
            "rubric_score": None,
            "rubric_scores": None,
            "sources": [],
            "quota": quota,
        }

    # Check free-turn quota before executing retrieval (subscriptions bypass free-turn cap)
    entitlement = await find_entitlement(db, account_id)
    profile_before = account_profile(account, entitlement)
    # Release DB read transaction before CPU-bound neural retrieval
    await db.rollback()
    if (
        not is_replay
        and not profile_before["has_active_subscription"]
        and profile_before["remaining_free_turns"] <= 0
    ):
        raise HTTPException(
            402,
            detail={
                "message": "Free Study Mode trial limit reached (5/5 used). Subscription or admin voucher required.",
                "quota": profile_before,
            },
        )

    # Retrieve strictly from the lazy-loaded surgical study corpus inside bounded worker pool
    retrieval_service = get_retrieval_service()
    client_ip = resolve_client_ip_from_request(request)
    try:
        _, chunks = await run_bounded_retrieval(
            retrieval_service,
            clean_prompt,
            top_k=req.top_k,
            timeout_sec=25.0,
            client_ip=client_ip,
            surgical=True,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Study surgical retrieval failed safely without charging credits: %s", type(exc).__name__)
        raise HTTPException(
            503,
            "Surgical study corpus is temporarily unavailable. No study credit was used.",
        ) from None

    if not chunks:
        return {
            "status": "ok",
            "outcome_status": "NO_SURGICAL_EVIDENCE",
            "answer": (
                "No grounded surgical excerpt matched your query in Dr. Md. Momenul Islam's ward notes or "
                "Bailey & Love reference chunks. Try another surgical topic or anatomical landmark. "
                "No study credit was deducted."
            ),
            "disclaimer": "Educational Study Mode ($0 Extractive RAG) — not clinical care.",
            "safety_redirected": False,
            "credit_deducted": False,
            "rubric_score": None,
            "rubric_scores": None,
            "sources": [],
            "quota": profile_before,
        }

    answer_text, rubric_score, rubric_scores = _format_extractive_study_answer(chunks, clean_candidate)
    source_cards = [
        {
            "rank": c.rank,
            "chunk_id": c.chunk_id,
            "parent_source_id": c.parent_source_id,
            "source_title": c.source_title,
            "source_bucket": _source_bucket(c.parent_source_id),
            "text": _clean_snippet(c.text, 640),
            "rerank_score": round(float(c.rerank_score), 4),
        }
        for c in chunks
    ]

    credit_deducted = False
    profile_after = profile_before

    if not is_replay:
        fresh_account = await db.scalar(
            select(Account)
            .where(Account.id == account_id)
            .execution_options(populate_existing=True)
        )
        if fresh_account is None:
            await db.rollback()
            raise HTTPException(401, "Account not found")

        locked_ent = await db.scalar(
            select(StudyEntitlement)
            .where(StudyEntitlement.account_id == account_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked_ent is None:
            locked_ent = StudyEntitlement(account_id=account_id)
            db.add(locked_ent)
            await db.flush()

        # Re-verify idempotency inside the row lock to prevent double-charge races
        if has_client_idem:
            race_row = await db.scalar(
                select(StudyUsageLedger).where(
                    StudyUsageLedger.account_id == account_id,
                    StudyUsageLedger.idempotency_key == idem_key,
                )
            )
            if race_row is not None:
                if race_row.request_digest != request_digest:
                    await db.rollback()
                    raise HTTPException(409, "Idempotency key reused with a different study request")
                await db.rollback()
                replay_account = await db.scalar(
                    select(Account)
                    .where(Account.id == account_id)
                    .execution_options(populate_existing=True)
                )
                refreshed = await find_entitlement(db, account_id)
                profile_after = (
                    account_profile(replay_account, refreshed)
                    if replay_account is not None
                    else profile_before
                )
                return {
                    "status": "ok",
                    "outcome_status": "STUDY_EVIDENCE_REPLAY",
                    "answer": answer_text,
                    "disclaimer": "Educational Study Mode ($0 Extractive RAG) — not for patient diagnosis or treatment.",
                    "safety_redirected": False,
                    "credit_deducted": False,
                    "rubric_score": rubric_score,
                    "rubric_scores": rubric_scores,
                    "sources": source_cards,
                    "quota": profile_after,
                }

        sub_active = _is_active_subscription(fresh_account, locked_ent)
        if not sub_active and locked_ent.free_turns_used >= locked_ent.free_turns_limit:
            snap = account_profile(fresh_account, locked_ent)
            await db.rollback()
            raise HTTPException(
                402,
                detail={
                    "message": "Free Study Mode trial limit reached (5/5 used). Subscription or admin voucher required.",
                    "quota": snap,
                },
            )

        credits_delta = 0 if sub_active else 1
        if credits_delta:
            cas_res = await db.execute(
                update(StudyEntitlement)
                .where(
                    StudyEntitlement.account_id == account_id,
                    StudyEntitlement.free_turns_used == locked_ent.free_turns_used,
                    StudyEntitlement.free_turns_used < StudyEntitlement.free_turns_limit,
                    StudyEntitlement.version == locked_ent.version,
                )
                .values(
                    free_turns_used=StudyEntitlement.free_turns_used + 1,
                    version=StudyEntitlement.version + 1,
                    updated_at=datetime.now(timezone.utc),
                )
            )
            if (cas_res.rowcount or 0) != 1:
                await db.rollback()
                raise HTTPException(409, "Concurrent study turn update detected; please retry safely.")

        db.add(
            StudyUsageLedger(
                account_id=account_id,
                idempotency_key=idem_key,
                outcome_type="STUDY_TURN_SUBSCRIBER" if sub_active else "STUDY_TURN_FREE",
                credits_delta=credits_delta,
                request_digest=request_digest,
            )
        )
        try:
            await db.commit()
            credit_deducted = bool(credits_delta)
        except IntegrityError:
            await db.rollback()
            existing_after = await db.scalar(
                select(StudyUsageLedger).where(
                    StudyUsageLedger.account_id == account_id,
                    StudyUsageLedger.idempotency_key == idem_key,
                )
            )
            if existing_after is not None:
                if existing_after.request_digest != request_digest:
                    raise HTTPException(409, "Idempotency key reused with a different study request") from None
                is_replay = True
                credit_deducted = False
            else:
                raise HTTPException(409, "Concurrent study turn conflict; please retry safely.") from None

        fresh_after = await db.scalar(
            select(Account)
            .where(Account.id == account_id)
            .execution_options(populate_existing=True)
        )
        refreshed = await find_entitlement(db, account_id)
        profile_after = (
            account_profile(fresh_after, refreshed)
            if fresh_after is not None
            else profile_before
        )

    return {
        "status": "ok",
        "outcome_status": "STUDY_EVIDENCE_REPLAY" if is_replay else "STUDY_EVIDENCE_DELIVERED",
        "answer": answer_text,
        "disclaimer": "Educational Study Mode ($0 Extractive RAG) — not for patient diagnosis or treatment.",
        "safety_redirected": False,
        "credit_deducted": credit_deducted,
        "rubric_score": rubric_score,
        "rubric_scores": rubric_scores,
        "sources": source_cards,
        "quota": profile_after,
    }
