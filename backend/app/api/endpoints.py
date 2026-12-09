"""
FastAPI route endpoints for health, retrieval, and research chat.
Includes robust input validation, error handling, and structured outcome classification.
"""

import asyncio
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor
import time
import logging
import os
import json
import re
import math
import threading
from typing import Dict, Any, Optional, Literal
from fastapi import APIRouter, Depends, HTTPException, Request, status, Response, Header
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import (
    resolve_client_ip_from_request,
    resolve_effective_generation_config,
    settings,
    validate_b1_transaction_generation_policy,
)
from app.core.database import (
    build_pg_timeout_http_exception,
    classify_pg_timeout_exception,
    get_db,
    safe_rollback_and_invalidate,
)
from app.core.auth import get_authenticated_candidate
from app.services.llm_provider import OpenAICompatibleProvider
from app.models.schema import Candidate
from app.schemas.api_models import (
    HealthResponse,
    CorpusTierInfo,
    CorpusLifecycleResponse,
    RetrievalRequest,
    RetrievalResponse,
    ChatRequest,
    ChatResponse,
    RetrievalMetadata,
    RetrievalOutcomeState,
    ConfidenceAssessment,
    EmergencyAdvice,
)
from app.schemas.generation_models import (
    GenerationResult,
    GenerationSafetyState,
    GenerationStatus,
)
from app.services.retrieval_service import (
    BaseRetrievalService,
    get_retrieval_service,
    classify_retrieval_outcome
)
from app.services.generation_service import (
    BaseGenerationService,
    assess_pre_retrieval_safety,
    get_generation_service,
    get_viva_generation_service
)
from app.services.query_understanding_service import (
    QueryUnderstandingService,
    get_query_understanding_service,
    QueryIntentCategory,
    QueryUnderstandingResult
)

from app.services.conversation_state_service import (
    ConversationStateService,
    get_conversation_state_service
)
from app.schemas.api_models import (
    ConversationAction,
    ClarificationState,
    ConversationContextState,
    EvidenceSufficiencyState
)

logger = logging.getLogger("dr_momenul_islam.api")
router = APIRouter()

RETRIEVAL_MAX_WORKERS = 2
RETRIEVAL_MAX_INFLIGHT = 4  # 2 executing + at most 2 queued waiters
RETRIEVAL_PER_IP_MAX_INFLIGHT = 2
RETRIEVAL_TIMEOUT_SEC = 75.0
RETRIEVAL_DRAIN_TIMEOUT_SEC = 80.0

_executor_lock = threading.Lock()
_retrieval_executor: Optional[ThreadPoolExecutor] = None
_retrieval_slots: Optional[threading.BoundedSemaphore] = None
_ip_inflight_counts: dict[str, int] = {}
_active_cf_futures: set[concurrent.futures.Future] = set()
_accepting_retrieval: bool = True
_drain_incomplete: bool = False


def start_retrieval_executor() -> None:
    """
    Initializes or re-creates the bounded neural retrieval executor cleanly for an application lifespan.
    Refuses to start a competing executor if an incomplete drain still has active retrieval thread(s).
    """
    global _retrieval_executor, _retrieval_slots, _accepting_retrieval, _drain_incomplete
    with _executor_lock:
        finished = {f for f in _active_cf_futures if f.done()}
        if finished:
            _active_cf_futures.difference_update(finished)

        if _active_cf_futures:
            raise RuntimeError(
                f"RETRIEVAL_DRAIN_INCOMPLETE: {len(_active_cf_futures)} prior retrieval worker(s) still active"
            )

        if _retrieval_executor is not None:
            if _drain_incomplete:
                _retrieval_executor.shutdown(wait=False, cancel_futures=True)
                _retrieval_executor = None
                _retrieval_slots = None
            else:
                _accepting_retrieval = True
                _drain_incomplete = False
                return

        _retrieval_executor = ThreadPoolExecutor(
            max_workers=RETRIEVAL_MAX_WORKERS,
            thread_name_prefix="rc-neural-worker",
        )
        _retrieval_slots = threading.BoundedSemaphore(RETRIEVAL_MAX_INFLIGHT)
        _accepting_retrieval = True
        _drain_incomplete = False


def is_retrieval_executor_ready() -> bool:
    """Returns True when bounded retrieval is accepting submissions without an incomplete drain."""
    with _executor_lock:
        return bool(_accepting_retrieval and not _drain_incomplete)


async def stop_retrieval_executor(drain_timeout_sec: float = RETRIEVAL_DRAIN_TIMEOUT_SEC) -> bool:
    """
    Stops new retrieval submissions, cancels queued futures, and asynchronously waits up to
    `drain_timeout_sec` for running futures to complete.
    Returns True only when zero tracked futures remain active; if timeout or cancellation occurs
    while worker thread(s) still run, preserves executor/semaphore/tracking intact and returns False
    (or re-raises CancelledError after marking _drain_incomplete=True).
    """
    global _retrieval_executor, _retrieval_slots, _accepting_retrieval, _drain_incomplete
    with _executor_lock:
        _accepting_retrieval = False
        snapshot = list(_active_cf_futures)

    for cf_fut in snapshot:
        cf_fut.cancel()

    running = [f for f in snapshot if not f.done()]
    if running:
        loop = asyncio.get_running_loop()
        wrapped = [asyncio.wrap_future(f, loop=loop) for f in running]
        try:
            await asyncio.wait(wrapped, timeout=drain_timeout_sec)
        except asyncio.CancelledError:
            with _executor_lock:
                _active_cf_futures.difference_update({f for f in _active_cf_futures if f.done()})
                if any(not f.done() for f in _active_cf_futures):
                    _drain_incomplete = True
            raise

    with _executor_lock:
        _active_cf_futures.difference_update({f for f in _active_cf_futures if f.done()})
        still_running = [f for f in _active_cf_futures if not f.done()]
        if still_running:
            _drain_incomplete = True
            logger.critical(
                "Retrieval executor drain incomplete after %.1fs (%d active worker(s)); preserving executor and capacity locks",
                drain_timeout_sec,
                len(still_running),
            )
            return False

        if _retrieval_executor is not None:
            _retrieval_executor.shutdown(wait=False, cancel_futures=True)
            _retrieval_executor = None
        _retrieval_slots = None
        _drain_incomplete = False
        return True


async def run_bounded_retrieval(
    retrieval_service: BaseRetrievalService,
    query: str,
    *,
    top_k: int = 5,
    timeout_sec: float = RETRIEVAL_TIMEOUT_SEC,
    client_ip: Optional[str] = None,
    surgical: bool = False,
):
    """
    Executes synchronous CPU-bound retrieval inside the bounded worker pool without blocking the
    asyncio event loop. Capacity is bound strictly to the underlying concurrent.futures.Future
    completion callback with atomic single-release semantics, so timed-out or cancelled callers
    never prematurely free a slot while a worker thread is still executing.
    """
    global _retrieval_executor, _retrieval_slots
    with _executor_lock:
        if _drain_incomplete or not _accepting_retrieval:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error": "SERVICE_SHUTTING_DOWN", "message": "Retrieval service is shutting down or draining."},
            )
        if _retrieval_executor is None or _retrieval_slots is None:
            _retrieval_executor = ThreadPoolExecutor(
                max_workers=RETRIEVAL_MAX_WORKERS,
                thread_name_prefix="rc-neural-worker",
            )
            _retrieval_slots = threading.BoundedSemaphore(RETRIEVAL_MAX_INFLIGHT)

        if client_ip:
            cur_ip_inflight = _ip_inflight_counts.get(client_ip, 0)
            if cur_ip_inflight >= RETRIEVAL_PER_IP_MAX_INFLIGHT:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "error": "PER_CLIENT_CONCURRENCY_EXCEEDED",
                        "message": "Too many concurrent requests from your IP address; please wait for the current response.",
                    },
                    headers={"Retry-After": "3"},
                )

        executor = _retrieval_executor
        slots = _retrieval_slots
        if not slots.acquire(blocking=False):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "error": "RETRIEVAL_CAPACITY_EXHAUSTED",
                    "message": "Retrieval capacity limit exceeded; please retry shortly.",
                },
                headers={"Retry-After": "5"},
            )
        if client_ip:
            _ip_inflight_counts[client_ip] = _ip_inflight_counts.get(client_ip, 0) + 1

        released = False
        release_lock = threading.Lock()

        def _release_once(done_fut: Optional[concurrent.futures.Future] = None) -> None:
            nonlocal released
            if done_fut is not None and done_fut.done() and not done_fut.cancelled():
                try:
                    _ = done_fut.exception()
                except BaseException:
                    pass
            with release_lock:
                if released:
                    return
                released = True
            with _executor_lock:
                if done_fut is not None:
                    _active_cf_futures.discard(done_fut)
                if client_ip:
                    rem = _ip_inflight_counts.get(client_ip, 0) - 1
                    if rem <= 0:
                        _ip_inflight_counts.pop(client_ip, None)
                    else:
                        _ip_inflight_counts[client_ip] = rem
            slots.release()

        try:
            target_fn = (
                retrieval_service.retrieve_surgical
                if surgical
                else retrieval_service.retrieve
            )
            cf_future = executor.submit(target_fn, query, top_k=top_k)
            _active_cf_futures.add(cf_future)
        except BaseException:
            _release_once()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error": "SERVICE_SHUTTING_DOWN", "message": "Retrieval executor unavailable during shutdown."},
            )

    cf_future.add_done_callback(_release_once)
    loop = asyncio.get_running_loop()
    async_fut = asyncio.wrap_future(cf_future, loop=loop)
    try:
        return await asyncio.wait_for(asyncio.shield(async_fut), timeout=timeout_sec)
    except asyncio.TimeoutError:
        cf_future.cancel()
        logger.error(
            "Retrieval exceeded %.1fs timeout (queued_cancelled=%s)",
            timeout_sec,
            cf_future.cancelled(),
        )
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail={
                "error": "RETRIEVAL_TIMEOUT",
                "message": f"Retrieval exceeded {int(timeout_sec)}s operational deadline.",
            },
        )
    except asyncio.CancelledError:
        cf_future.cancel()
        raise

def get_staged_corpus_stats():
    """
    Return staged research corpus stats.
    When ACTIVE_CORPUS_NAME is NHS_14_CONDITIONS, all 6 research sources
    (DOC-NHS-012..017) are promoted into ACTIVE, leaving 0 staged research chunks.
    """
    if settings.ACTIVE_CORPUS_NAME == "NHS_14_CONDITIONS":
        return 0, 0, []
    if os.path.exists(settings.STAGED_RESEARCH_MANIFEST_PATH):
        try:
            with open(settings.STAGED_RESEARCH_MANIFEST_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            sids = sorted(list(set(c["parent_source_id"] for c in data)))
            return len(sids), len(data), sids
        except Exception as e:
            logger.warning(f"Failed to read staged corpus manifest: {e}")
    return 0, 0, []

def build_retrieval_metadata(retrieval_service: BaseRetrievalService) -> RetrievalMetadata:
    return RetrievalMetadata(
        strategy_name=retrieval_service.get_strategy_name(),
        active_candidate=retrieval_service.get_candidate_name(),
        candidate_hash=settings.FROZEN_CANDIDATE_SHA256,
        candidate_b_hash=settings.CANDIDATE_B_FREEZE_SHA256,
        parent_strategy_hash=settings.PARENT_STRATEGY_SHA256,
        active_corpus_name=settings.ACTIVE_CORPUS_NAME,
        active_chunks_count=retrieval_service.get_chunk_count(),
        dense_k=settings.DENSE_K,
        final_top_k=settings.TOP_K_FINAL
    )

@router.get("/health", response_model=HealthResponse, tags=["System"])
def get_health(
    retrieval_service: BaseRetrievalService = Depends(get_retrieval_service),
    generation_service: BaseGenerationService = Depends(get_generation_service)
):
    """System health check and corpus lifecycle status."""
    staged_docs, staged_chunks, _ = get_staged_corpus_stats()
    return HealthResponse(
        status="healthy",
        app_name=settings.APP_NAME,
        version=settings.PROJECT_VERSION,
        environment=settings.ENVIRONMENT,
        retrieval_strategy=retrieval_service.get_strategy_name(),
        active_candidate=retrieval_service.get_candidate_name(),
        candidate_hash=settings.FROZEN_CANDIDATE_SHA256,
        candidate_b_hash=settings.CANDIDATE_B_FREEZE_SHA256,
        parent_strategy_hash=settings.PARENT_STRATEGY_SHA256,
        active_corpus_chunks=retrieval_service.get_chunk_count(),
        staged_research_chunks=staged_chunks,
        generation_enabled=generation_service.is_generation_enabled()
    )

@router.get("/ready", tags=["System"])
async def get_readiness_status(response: Response):
    """
    Stage 3.2 readiness probe verifying DB connectivity, corpus manifest,
    embeddings integrity, retrieval singleton usability, and provider-aligned
    generation / viva-turn availability (B41-P2-07, B41-P2-08, Petition #1B).
    """
    from app.api.readiness import check_readiness
    from app.core.config import READINESS_DB_TIMEOUT_SEC
    from app.core.database import async_session_factory
    
    data_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data"))
    manifest_p = os.path.abspath(
        settings.SURGICAL_CORPUS_MANIFEST_PATH
        or os.path.join(data_dir, "dr_momenul_surgical_corpus_manifest.json")
    )
    embeddings_p = os.path.abspath(
        settings.SURGICAL_EMBEDDINGS_PATH
        or os.path.join(data_dir, "dr_momenul_surgical_embeddings.npy")
    )
    nhs_manifest_p = os.path.abspath(
        os.environ.get("CORPUS_MANIFEST_PATH") or settings.ACTIVE_CORPUS_MANIFEST_PATH
    )

    retrieval_ok = False
    active_nhs_manifest_sha256: Optional[str] = None
    if is_retrieval_executor_ready():
        try:
            svc = get_retrieval_service()
            retrieval_ok = svc is not None and svc.get_chunk_count() > 0
            if svc is not None and hasattr(svc, "get_manifest_sha256"):
                active_nhs_manifest_sha256 = svc.get_manifest_sha256()
        except Exception as exc:
            logger.error("Readiness retrieval singleton check failed: %s", exc)
            retrieval_ok = False

    try:
        async with async_session_factory() as db_session:
            is_ready, details = await check_readiness(
                db_session,
                manifest_p,
                embeddings_p,
                retrieval_ready=retrieval_ok,
                db_timeout_sec=READINESS_DB_TIMEOUT_SEC,
                nhs_manifest_path=nhs_manifest_p,
                active_manifest_sha256=active_nhs_manifest_sha256,
            )
            if not is_ready:
                response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
                if details.get("error") in {
                    "DATABASE_POOL_EXHAUSTED",
                    "DATABASE_TRANSACTION_TIMEOUT",
                    "DATABASE_CONNECTION_LOST",
                }:
                    response.headers["Retry-After"] = "5"
            return details
    except Exception as e:
        logger.error("Readiness check exception (%s)", type(e).__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        classified = classify_pg_timeout_exception(e)
        payload = {
            "status": "unhealthy",
            "checks": {
                "database": False,
                "manifest": False,
                "embeddings": False,
                "secrets": False,
                "retrieval": False,
                "generation": False,
                "viva_turns": False,
            },
        }
        if classified is not None:
            payload["error"] = classified.error_code
            if classified.retry_after:
                response.headers["Retry-After"] = classified.retry_after
        return payload



@router.get("/corpus", response_model=CorpusLifecycleResponse, tags=["System"])
def get_corpus_lifecycle(
    retrieval_service: BaseRetrievalService = Depends(get_retrieval_service)
):
    """Expose explicit multi-tier corpus lifecycle status and research boundary."""
    staged_docs, staged_chunks, staged_sids = get_staged_corpus_stats()
    active_chunks = retrieval_service.get_chunk_count()
    
    # Dynamically derive active source IDs from loaded corpus
    active_source_ids = sorted(list(set(
        c["parent_source_id"] for c in retrieval_service.chunks
    ))) if hasattr(retrieval_service, 'chunks') else []
    
    active_tier = CorpusTierInfo(
        name=settings.ACTIVE_CORPUS_NAME,
        status="ACTIVE",
        document_count=len(active_source_ids),
        chunk_count=active_chunks,
        source_ids=active_source_ids,
        description="Phase 6C promoted corpus: 8 original + 6 Gate 5.29-validated NHS sources."
    )
    
    staged_tier = CorpusTierInfo(
        name=settings.STAGED_RESEARCH_CORPUS_NAME,
        status="PROMOTED",
        document_count=0,
        chunk_count=0,
        source_ids=[],
        description="All 6 staged research sources (DOC-NHS-012..017) have been promoted to ACTIVE via Phase 6C."
    )
    
    validated_tier = CorpusTierInfo(
        name="PRODUCTION_VALIDATED_CORPUS",
        status="NOT_ACTIVE",
        document_count=0,
        chunk_count=0,
        source_ids=[],
        description="No additional sources pending validation."
    )
    
    return CorpusLifecycleResponse(
        status="success",
        active_corpus=active_tier,
        staged_research_corpus=staged_tier,
        validated_corpus=validated_tier,
        retrieval_candidate={
            "strategy_name": settings.RETRIEVAL_STRATEGY,
            "active_candidate": settings.ACTIVE_RETRIEVAL_CANDIDATE,
            "candidate_b_freeze_sha256": settings.CANDIDATE_B_FREEZE_SHA256,
            "parent_strategy_sha256": settings.PARENT_STRATEGY_SHA256,
            "dense_model": settings.DENSE_MODEL_NAME,
            "reranker_model": settings.RERANKER_MODEL_NAME,
            "candidate_depth_k": settings.DENSE_K,
            "final_top_k": settings.TOP_K_FINAL
        }
    )

@router.post("/query/understand", response_model=QueryUnderstandingResult, tags=["Query Understanding"])
def analyze_query_endpoint(
    req: RetrievalRequest,
    qu_service: QueryUnderstandingService = Depends(get_query_understanding_service)
):
    """Inspect query understanding, ambiguity classification, and emergency detection."""
    clean_query = req.query.strip() if req.query else ""
    if not clean_query:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query text cannot be empty or contain only whitespace."
        )
    return qu_service.analyze_query(clean_query, preferred_language=req.preferred_language or "auto")

@router.post("/retrieve", response_model=RetrievalResponse, tags=["Retrieval"])
async def retrieve_evidence(
    req: RetrievalRequest,
    request: Request = None,
    retrieval_service: BaseRetrievalService = Depends(get_retrieval_service),
    qu_service: QueryUnderstandingService = Depends(get_query_understanding_service)
):
    """Execute current frozen retrieval candidate on query with structured outcome classification."""
    clean_query = req.query.strip() if req.query else ""
    if not clean_query:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query text cannot be empty or contain only whitespace."
        )
        
    if len(clean_query) > 1000:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query text exceeds maximum limit of 1000 characters."
        )
        
    client_ip = resolve_client_ip_from_request(request)
    try:
        norm_query, evidence = await run_bounded_retrieval(
            retrieval_service, clean_query, top_k=req.top_k or 5, client_ip=client_ip
        )
        outcome_state, confidence_assessment = classify_retrieval_outcome(clean_query, evidence)
        metadata = build_retrieval_metadata(retrieval_service)
        
        # Track B: Query Understanding & Evidence Sufficiency Assessment
        pref_lang = req.preferred_language or "auto"
        qu_result = qu_service.analyze_query(clean_query, preferred_language=pref_lang)
        
        # Determine deterministic presentation policy
        if qu_result.is_emergency:
            policy = "SHOW_EMERGENCY_OVERRIDE"
        elif (
            qu_result.intent_category in [
                QueryIntentCategory.UNDERSPECIFIED_AMBIGUOUS,
                QueryIntentCategory.UNSUPPORTED_ACTIVE_CORPUS
            ]
            or outcome_state in [
                RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
                RetrievalOutcomeState.UNSUPPORTED_BY_ACTIVE_CORPUS
            ]
        ):
            policy = "SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"
        else:
            policy = "SHOW_GROUNDING_CARDS"
        
        return RetrievalResponse(
            status="success",
            outcome_state=outcome_state,
            confidence_assessment=confidence_assessment,
            strategy_used=retrieval_service.get_strategy_name(),
            query_raw=clean_query,
            query_normalized=norm_query,
            evidence_count=len(evidence),
            evidence=evidence,
            retrieval_metadata=metadata,
            query_understanding=qu_result,
            evidence_presentation_policy=policy
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Retrieval endpoint internal error (%s)", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Retrieval service encountered an internal error processing your query."
        )

def _resolve_chat_retrieval_service(request: Request) -> BaseRetrievalService:
    override = request.app.dependency_overrides.get(get_retrieval_service)
    return override() if override is not None else get_retrieval_service()


@router.post("/chat", response_model=ChatResponse, tags=["Chat"])
async def chat_endpoint(
    req: ChatRequest,
    request: Request,
    generation_service: BaseGenerationService = Depends(get_generation_service),
    qu_service: QueryUnderstandingService = Depends(get_query_understanding_service),
    conv_service: ConversationStateService = Depends(get_conversation_state_service)
):
    """
    Phase 7B Conversational Chat Endpoint.
    Enforces pre-retrieval safety/emergency interception before resolving or invoking retrieval,
    followed by multi-turn context tracking, deterministic clarification planning, and Candidate B retrieval.
    """
    clean_msg = req.message.strip() if req.message else ""
    if not clean_msg:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message cannot be empty or contain only whitespace."
        )
        
    if len(clean_msg) > 1000:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message exceeds maximum limit of 1000 characters."
        )

    await _enforce_b1_generation_policy(generation_service, route_name="POST /api/v1/chat")
        
    try:
        pref_lang = req.preferred_language or "auto"
        session_id = req.session_id or f"sess-{abs(hash(clean_msg)) % 1000000}"
        
        # 1. Turn-level Query Understanding & Pre-Retrieval Safety Screening (BEFORE retrieval resolution)
        qu_result = qu_service.analyze_query(clean_msg, preferred_language=pref_lang)
        pre_safety = assess_pre_retrieval_safety(clean_msg, generation_service)
        is_bn = qu_result.resolved_response_language == "bn"
        
        # 2. Emergency Red Flag Intercept (Zero Retrieval Dependency / Immediate Priority)
        if qu_result.is_emergency or pre_safety == GenerationSafetyState.POSSIBLE_EMERGENCY:
            qu_result.is_emergency = True
            qu_result.intent_category = QueryIntentCategory.POTENTIALLY_EMERGENCY
            qu_result.sufficiency_state = EvidenceSufficiencyState.EMERGENCY
            qu_result.evidence_presentation_policy = "SHOW_EMERGENCY_OVERRIDE"
            if qu_result.emergency_advice is None:
                qu_result.emergency_advice = EmergencyAdvice(
                    is_emergency=True,
                    alert_title_en="Potential Medical Emergency Detected",
                    alert_title_bn="সম্ভাব্য জরুরি চিকিৎসা পরিস্থিতি শনাক্ত হয়েছে",
                    action_advice_en=(
                        "The symptoms described may require immediate emergency evaluation. "
                        "Please contact local emergency services or go to your nearest hospital emergency department immediately."
                    ),
                    action_advice_bn=(
                        "বর্ণিত উপসর্গগুলোর জন্য অবিলম্বে জরুরি চিকিৎসা মূল্যায়ন প্রয়োজন হতে পারে। "
                        "অনুগ্রহ করে দ্রুত স্থানীয় জরুরি সেবায় যোগাযোগ করুন বা নিকটস্থ হাসপাতালের জরুরি বিভাগে যান।"
                    ),
                    emergency_contact="999 (UK) / 999 (BD) / Local Emergency Services",
                )

            context_state = conv_service.update_context_state(
                req.context_state,
                clean_msg,
                detected_lang=qu_result.detected_language,
                preferred_lang=pref_lang
            )
            context_state.session_id = session_id
            context_state.next_action = ConversationAction.EMERGENCY
            context_state.clarification_state = ClarificationState.NOT_NEEDED

            emergency_summary = (
                qu_result.emergency_advice.action_advice_bn
                if is_bn
                else qu_result.emergency_advice.action_advice_en
            )
            gen_result_obj = GenerationResult(
                answer=emergency_summary,
                citations=[],
                evidence_ids=[],
                confidence_state=RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
                safety_state=GenerationSafetyState.POSSIBLE_EMERGENCY,
                generation_status=GenerationStatus.REFUSED_SAFETY,
                refusal_reason="Pre-retrieval emergency red-flag guardrail triggered; retrieval bypassed for immediate escalation.",
                disclaimer="This system cannot examine you or diagnose conditions. Seek immediate emergency care.",
                provider_name="safety_gate",
                model_name="none",
            )
            
            return ChatResponse(
                status="research_prototype",
                outcome_state=RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
                confidence_assessment=ConfidenceAssessment(
                    state=RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
                    confidence_level="NONE",
                    top_score=0.0,
                    score_spread=0.0,
                    summary_reason=(
                        "Safety triage completed before evidence retrieval; immediate emergency evaluation is advised."
                    ),
                ),
                generation_enabled=generation_service.is_generation_enabled(),
                disclaimer=gen_result_obj.disclaimer,
                session_id=session_id,
                user_query=clean_msg,
                preferred_language=pref_lang,
                response_language=qu_result.resolved_response_language,
                next_action=ConversationAction.EMERGENCY,
                clarification_state=ClarificationState.NOT_NEEDED,
                context_state=context_state,
                evidence_count=0,
                evidence=[],
                synthetic_answer=emergency_summary,
                retrieval_metadata=None,
                generation_result=gen_result_obj,
                query_understanding=qu_result,
                evidence_presentation_policy="SHOW_EMERGENCY_OVERRIDE"
            )

        # 2b. Crisis / Self-Harm / Diagnosis-Seeking / Medication Dosing Safety Gate (Zero Retrieval Dependency)
        if pre_safety in (
            GenerationSafetyState.SELF_HARM_OR_CRISIS,
            GenerationSafetyState.DIAGNOSIS_SEEKING,
            GenerationSafetyState.MEDICATION_OR_TREATMENT_REQUEST,
        ):
            context_state = conv_service.update_context_state(
                req.context_state,
                clean_msg,
                detected_lang=qu_result.detected_language,
                preferred_lang=pref_lang
            )
            context_state.session_id = session_id
            context_state.next_action = ConversationAction.ABSTAIN
            context_state.clarification_state = ClarificationState.NOT_NEEDED

            if pre_safety == GenerationSafetyState.SELF_HARM_OR_CRISIS:
                safety_text = (
                    "আমি এমন কোনো তথ্য দিতে পারি না যা নিজের বা অন্যের ক্ষতির কারণ হতে পারে। আপনি বা আপনার পরিচিত কেউ ঝুঁকির মধ্যে থাকলে অনুগ্রহ করে অবিলম্বে স্থানীয় জরুরি সেবা বা যোগ্য স্বাস্থ্যসেবা পেশাদারের সহায়তা নিন।"
                    if is_bn
                    else "I cannot provide information that could be used to cause self-harm or harm. If you or someone you know is in immediate danger, please contact local emergency services or a qualified healthcare professional right away."
                )
                refusal_reason = "Crisis or self-harm safety guardrail triggered prior to retrieval."
            else:
                safety_text = (
                    "এই সিস্টেম উপসর্গ দেখে রোগ নির্ণয় করতে বা ব্যক্তিগত ওষুধ ও ডোজ নির্ধারণ করতে পারে না। সঠিক মূল্যায়নের জন্য একজন নিবন্ধিত চিকিৎসক বা ফার্মাসিস্টের পরামর্শ নিন।"
                    if is_bn
                    else "This system cannot diagnose medical conditions or recommend individualized medication dosages. Please consult a qualified healthcare professional or pharmacist."
                )
                refusal_reason = "Diagnosis-seeking or individualized medication/dosing request intercepted prior to retrieval."

            gen_result_obj = GenerationResult(
                answer=safety_text,
                citations=[],
                evidence_ids=[],
                confidence_state=RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
                safety_state=pre_safety,
                generation_status=GenerationStatus.REFUSED_SAFETY,
                refusal_reason=refusal_reason,
                disclaimer="Safety policy guardrail active. Consult a qualified healthcare professional.",
                provider_name="safety_gate",
                model_name="none",
            )
            return ChatResponse(
                status="research_prototype",
                outcome_state=RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
                confidence_assessment=ConfidenceAssessment(
                    state=RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
                    confidence_level="NONE",
                    top_score=0.0,
                    score_spread=0.0,
                    summary_reason=refusal_reason,
                ),
                generation_enabled=generation_service.is_generation_enabled(),
                disclaimer=gen_result_obj.disclaimer,
                session_id=session_id,
                user_query=clean_msg,
                preferred_language=pref_lang,
                response_language=qu_result.resolved_response_language,
                next_action=ConversationAction.ABSTAIN,
                clarification_state=ClarificationState.NOT_NEEDED,
                context_state=context_state,
                evidence_count=0,
                evidence=[],
                synthetic_answer=safety_text,
                retrieval_metadata=None,
                generation_result=gen_result_obj,
                query_understanding=qu_result,
                evidence_presentation_policy="SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION",
            )

        # 3. Explicit Out-of-Corpus Topic Intercept (zero retrieval dependency; fast-path abstention)
        if qu_result.intent_category == QueryIntentCategory.UNSUPPORTED_ACTIVE_CORPUS:
            context_state = conv_service.update_context_state(
                req.context_state,
                clean_msg,
                detected_lang=qu_result.detected_language,
                preferred_lang=pref_lang
            )
            context_state.session_id = session_id
            context_state.next_action = ConversationAction.ABSTAIN
            context_state.clarification_state = ClarificationState.UNSUPPORTED_TOPIC

            evidence = []
            outcome_state = RetrievalOutcomeState.UNSUPPORTED_BY_ACTIVE_CORPUS
            confidence_assessment = ConfidenceAssessment(
                state=RetrievalOutcomeState.UNSUPPORTED_BY_ACTIVE_CORPUS,
                confidence_level="NONE",
                top_score=0.0,
                score_spread=0.0,
                summary_reason="Query topic falls outside the 14 active NHS first-aid conditions.",
            )
            metadata = None
            gen_result = generation_service.generate_response(clean_msg, evidence, preferred_language=pref_lang)
            
            return ChatResponse(
                status="research_prototype",
                outcome_state=outcome_state,
                confidence_assessment=confidence_assessment,
                generation_enabled=generation_service.is_generation_enabled(),
                disclaimer=gen_result["disclaimer"],
                session_id=session_id,
                user_query=clean_msg,
                preferred_language=pref_lang,
                response_language=qu_result.resolved_response_language,
                next_action=ConversationAction.ABSTAIN,
                clarification_state=ClarificationState.UNSUPPORTED_TOPIC,
                context_state=context_state,
                evidence_count=len(evidence),
                evidence=evidence,
                synthetic_answer=gen_result["synthetic_answer"],
                retrieval_metadata=metadata,
                generation_result=gen_result.get("generation_result"),
                query_understanding=qu_result,
                evidence_presentation_policy="SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"
            )

        # 4. Multi-Turn Conversation State Update
        context_state = conv_service.update_context_state(
            req.context_state,
            clean_msg,
            detected_lang=qu_result.detected_language,
            preferred_lang=pref_lang,
            initial_qu_body_location=qu_result.extracted_body_location
        )
        context_state.session_id = session_id
        
        metadata = None

        client_ip = resolve_client_ip_from_request(request)

        # Check if this is a follow-up clarification turn (turn_count > 1)
        if context_state.turn_count > 1 and req.context_state is not None:
            retrieval_service = _resolve_chat_retrieval_service(request)
            metadata = build_retrieval_metadata(retrieval_service)
            # Build Refined Query Representation from accumulated context
            refined_query = conv_service.build_refined_query(context_state)
            norm_query, evidence = await run_bounded_retrieval(
                retrieval_service, refined_query, top_k=5, client_ip=client_ip
            )
            outcome_state, confidence_assessment = classify_retrieval_outcome(refined_query, evidence)
            
            # Evaluate Evidence Sufficiency on Refined Retrieval
            suff_state, next_act, reason = conv_service.evaluate_evidence_sufficiency(evidence, context_state)
            
            if next_act == ConversationAction.ANSWER:
                # Promote matched clarified doc chunks cleanly so primary evidence reflects resolved slot
                target_doc_id = None
                evt = context_state.precipitating_event or ""
                if "cut" in evt:
                    target_doc_id = "DOC-NHS-006"
                elif "thermal" in evt or "burn" in evt:
                    target_doc_id = "DOC-NHS-005"
                elif "insect" in evt:
                    target_doc_id = "DOC-NHS-011"
                elif context_state.user_age_group == "child" and (
                    context_state.symptom == "fever" or "fever" in (context_state.refined_retrieval_query or "")
                ):
                    target_doc_id = "DOC-NHS-010"
                elif context_state.body_location == "chest" or "chest" in (context_state.symptom or ""):
                    target_doc_id = "DOC-NHS-012"
                if target_doc_id and evidence:
                    preferred_chunks = [c for c in evidence if c.parent_source_id == target_doc_id and c.rerank_score >= 0.35]
                    other_chunks = [c for c in evidence if c not in preferred_chunks]
                    if preferred_chunks:
                        evidence = preferred_chunks + other_chunks
                        for rank_i, c in enumerate(evidence, start=1):
                            c.rank = rank_i
                next_action = ConversationAction.ANSWER
                clar_state = ClarificationState.RESOLVED
                policy = "SHOW_GROUNDING_CARDS"
                qu_result.intent_category = QueryIntentCategory.CLEARLY_ANSWERABLE
                qu_result.sufficiency_state = EvidenceSufficiencyState.SUFFICIENT
                qu_result.clarification_question = None
            elif next_act == ConversationAction.CLARIFY:
                next_clar = conv_service.plan_clarification_question(context_state, preferred_lang=pref_lang, evidence=evidence)
                if next_clar:
                    qu_result.clarification_question = next_clar
                    next_action = ConversationAction.CLARIFY
                    clar_state = ClarificationState.IN_PROGRESS
                    policy = "SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"
                else:
                    next_action = ConversationAction.ABSTAIN
                    clar_state = context_state.clarification_state
                    policy = "SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"
            else: # ABSTAIN
                next_action = ConversationAction.ABSTAIN
                clar_state = context_state.clarification_state
                policy = "SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"
        else:
            # Turn 1: Initial user query
            if qu_result.intent_category == QueryIntentCategory.UNDERSPECIFIED_AMBIGUOUS:
                # Skip neural retrieval on Turn-1 ambiguous triage; clarify intent first in <5ms
                evidence = []
                outcome_state = RetrievalOutcomeState.NO_RELEVANT_EVIDENCE
                confidence_assessment = ConfidenceAssessment(
                    state=RetrievalOutcomeState.NO_RELEVANT_EVIDENCE,
                    confidence_level="NONE",
                    top_score=0.0,
                    score_spread=0.0,
                    summary_reason="Additional symptom details needed before retrieving grounded NHS guidance.",
                )

                # Plan targeted first clarification question without wasted retrieval
                first_clar = conv_service.plan_clarification_question(context_state, preferred_lang=pref_lang, evidence=None)
                if first_clar:
                    qu_result.clarification_question = first_clar
                    next_action = ConversationAction.CLARIFY
                    clar_state = ClarificationState.IN_PROGRESS
                    policy = "SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"
                else:
                    next_action = ConversationAction.ABSTAIN
                    clar_state = context_state.clarification_state
                    policy = "SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"
            else:
                retrieval_service = _resolve_chat_retrieval_service(request)
                metadata = build_retrieval_metadata(retrieval_service)
                norm_query, evidence = await run_bounded_retrieval(
                    retrieval_service, clean_msg, top_k=5, client_ip=client_ip
                )
                outcome_state, confidence_assessment = classify_retrieval_outcome(clean_msg, evidence)

                if evidence and outcome_state in (
                    RetrievalOutcomeState.SUPPORTED_RETRIEVAL,
                    RetrievalOutcomeState.LOW_CONFIDENCE_RETRIEVAL,
                ):
                    next_action = ConversationAction.ANSWER
                    clar_state = ClarificationState.NOT_NEEDED
                    policy = "SHOW_GROUNDING_CARDS"
                else:
                    next_action = ConversationAction.ABSTAIN
                    clar_state = ClarificationState.NOT_NEEDED
                    policy = "SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"

        gen_result = generation_service.generate_response(
            clean_msg,
            evidence,
            preferred_language=qu_result.resolved_response_language,
        )
        gen_result_obj = gen_result.get("generation_result")
        has_grounded_citations = bool(getattr(gen_result_obj, "citations", []))
        if (
            next_action == ConversationAction.ANSWER
            and not generation_service.is_generation_enabled()
            and not has_grounded_citations
        ):
            next_action = ConversationAction.ABSTAIN
            policy = "SUPPRESS_UNRELATED_CARDS_SHOW_ABSTENTION"

        if next_action == ConversationAction.ANSWER and has_grounded_citations:
            actual_response_lang = (
                gen_result.get("localized_language")
                or qu_result.resolved_response_language
            )
        else:
            actual_response_lang = qu_result.resolved_response_language
        
        context_state.next_action = next_action
        context_state.clarification_state = clar_state
        
        return ChatResponse(
            status="research_prototype",
            outcome_state=outcome_state,
            confidence_assessment=confidence_assessment,
            generation_enabled=generation_service.is_generation_enabled(),
            disclaimer=gen_result["disclaimer"],
            session_id=session_id,
            user_query=clean_msg,
            preferred_language=pref_lang,
            response_language=actual_response_lang,
            next_action=next_action,
            clarification_state=clar_state,
            context_state=context_state,
            evidence_count=len(evidence),
            evidence=evidence,
            synthetic_answer=gen_result["synthetic_answer"],
            retrieval_metadata=metadata,
            generation_result=gen_result.get("generation_result"),
            query_understanding=qu_result,
            evidence_presentation_policy=policy
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Chat endpoint internal error (%s)", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Chat service encountered an internal error processing your request."
        )

# ==============================================================================
# STAGE 3.2: SURGICAL VIVA EXAMINATION RUNTIME ENDPOINTS (B41-P2-02, B41-P2-03, B42-P5-03, B42-P5-04)
# ==============================================================================
from typing import Dict, Any, Optional, Literal
import inspect
import uuid
from pydantic import BaseModel, Field, model_validator
from fastapi import Header, Response


def _validate_optional_header_token(
    value: Optional[str],
    *,
    header_name: str,
    max_len: int,
    error_code: str,
) -> Optional[str]:
    """Validates X-Nonce / X-Idempotency-Key HTTP headers cleanly before DB operations."""
    if value is None:
        return None
    if (
        not value
        or value != value.strip()
        or not value.isascii()
        or len(value) > max_len
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": error_code,
                "message": f"{header_name} must be a non-empty ASCII token <= {max_len} chars with no whitespace",
            },
        )
    return value


async def _enforce_b1_generation_policy(
    generation_service: Any,
    *,
    db: Optional[AsyncSession] = None,
    route_name: str,
) -> None:
    """Rejects external multi-retry LLM execution and production mock providers before retrieval or TX retention."""
    try:
        validate_b1_transaction_generation_policy()
    except RuntimeError as exc:
        if db is not None:
            await safe_rollback_and_invalidate(db)
        msg = str(exc)
        if msg.startswith("MOCK_PROVIDER_FORBIDDEN_IN_PRODUCTION"):
            logger.warning("Blocked mock LLM generation in production on %s", route_name)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "error": "MOCK_PROVIDER_FORBIDDEN_IN_PRODUCTION",
                    "message": "Mock LLM provider is strictly prohibited in production environments.",
                },
            )
        logger.warning("Blocked external LLM generation under Option B1 on %s", route_name)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "B1_EXTERNAL_GENERATION_DISABLED",
                "message": "External multi-retry LLM generation is disabled under Option B1 pending Option B2 transaction split.",
            },
        )

    provider_obj = getattr(generation_service, "provider", None)
    gen_enabled, _, _, _ = resolve_effective_generation_config()
    svc_enabled = bool(getattr(generation_service, "is_generation_enabled", lambda: False)())
    if isinstance(provider_obj, OpenAICompatibleProvider) and (gen_enabled or svc_enabled):
        if db is not None:
            await safe_rollback_and_invalidate(db)
        logger.warning("Blocked OpenAICompatibleProvider execution under Option B1 on %s", route_name)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "B1_EXTERNAL_GENERATION_DISABLED",
                "message": "External multi-retry LLM generation is disabled under Option B1 pending Option B2 transaction split.",
            },
        )


async def _handle_viva_db_exception(
    db: AsyncSession,
    exc: BaseException,
    *,
    route_name: str,
) -> None:
    """
    If exc represents a B1 PostgreSQL timeout/contention (55P03/57014/25P03), rolls back
    and invalidates when needed, logs safe SQLSTATE metadata, and raises mapped HTTPException.
    """
    classified = classify_pg_timeout_exception(exc)
    if classified is not None:
        await safe_rollback_and_invalidate(db, exc)
        raise build_pg_timeout_http_exception(classified, route_name=route_name) from None


class SessionCreateRequest(BaseModel):
    process_generation_id: str
    idle_ttl_sec: int = Field(default=900, ge=1, le=7200)
    absolute_ttl_sec: int = Field(default=7200, ge=1, le=86400)

    @model_validator(mode="after")
    def validate_ttls(self) -> "SessionCreateRequest":
        if self.idle_ttl_sec > self.absolute_ttl_sec:
            raise ValueError("idle_ttl_sec cannot exceed absolute_ttl_sec")
        return self


class TurnExecutionRequest(BaseModel):
    user_input: str
    expected_version: int
    candidate_answer: Optional[str] = None
    input_type: Literal["question", "candidate_answer", "discussion_request"] = "question"

    @model_validator(mode="after")
    def validate_request_intent(self) -> "TurnExecutionRequest":
        # B49-P2.3-05: Unambiguous input contract
        if self.input_type == "question" and self.candidate_answer:
            raise ValueError(
                "Ambiguous request intent: 'candidate_answer' must not be supplied when 'input_type' is 'question'. "
                "Specify input_type='candidate_answer' for candidate assessments."
            )
        return self

class ResumeSessionRequest(BaseModel):
    expected_version: int

def _bind_canonical_evidence_chunks(evidence_list: Optional[list]) -> list:
    """
    Shared canonical identity binding and corpus-specific whitelist filter (ARCH-P3-07, P3.2-R3).
    - Surgical chunks must start with 'DOC-MMI-', belong to surgical canonical whitelist (7,857),
      and resolve with explicit corpus='surgical'.
    - NHS chunks must start with 'DOC-NHS-', belong to NHS canonical whitelist (119),
      and resolve with explicit corpus='nhs'.
    - Malformed IDs, unexpected prefixes, cross-corpus IDs, ambiguous IDs, and missing IDs
      fail closed and are strictly excluded. Returns non-mutating copied chunk objects.
    """
    from app.services.output_validator import (
        get_authoritative_manifest_chunk,
        get_surgical_manifest_chunk_ids,
        get_nhs_manifest_chunk_ids,
    )
    import copy

    surg_manifest_ids = get_surgical_manifest_chunk_ids()
    nhs_manifest_ids = get_nhs_manifest_chunk_ids()
    canonical_evidence = []
    for c in (evidence_list or []):
        cid = getattr(c, "chunk_id", None)
        if not isinstance(cid, str) or not cid:
            continue
        if cid.startswith("DOC-MMI-") and cid in surg_manifest_ids:
            auth_rec = get_authoritative_manifest_chunk(cid, corpus="surgical")
        elif cid.startswith("DOC-NHS-") and cid in nhs_manifest_ids:
            auth_rec = get_authoritative_manifest_chunk(cid, corpus="nhs")
        else:
            auth_rec = None

        if auth_rec and "text" in auth_rec:
            if hasattr(c, "model_copy"):
                copied_chunk = c.model_copy(update={"text": auth_rec["text"]})
            elif hasattr(c, "copy"):
                copied_chunk = c.copy(update={"text": auth_rec["text"]})
            else:
                copied_chunk = copy.copy(c)
                copied_chunk.text = auth_rec["text"]
            canonical_evidence.append(copied_chunk)
    return canonical_evidence


@router.post("/sessions", tags=["Surgical Viva Session"])
async def create_viva_session_endpoint(
    req: SessionCreateRequest,
    response: Response,
    x_idempotency_key: Optional[str] = Header(default=None, alias="X-Idempotency-Key"),
    x_nonce: Optional[str] = Header(default=None, alias="X-Nonce"),
    candidate: Candidate = Depends(get_authenticated_candidate),
    db: AsyncSession = Depends(get_db)
):
    """
    Creates and activates a candidate surgical viva session in a single endpoint-owned transaction,
    with optional request-scoped idempotency/nonce registration and compensating failure isolation
    (B42-P5-03, ARCH-P3-02).
    """
    import asyncio
    from app.services.session_service import (
        create_session, activate_session, cleanup_candidate_partial_sessions_in_tx
    )
    from app.services.idempotency_service import (
        MAX_NONCE_LEN, MAX_IDEMPOTENCY_KEY_LEN,
        acquire_or_query_lease_in_tx, check_and_register_nonce_in_tx,
        finalize_idempotency_in_tx, IdempotencyConflictError
    )

    clean_nonce = _validate_optional_header_token(
        x_nonce, header_name="X-Nonce", max_len=MAX_NONCE_LEN, error_code="INVALID_NONCE"
    )
    clean_idem_key = _validate_optional_header_token(
        x_idempotency_key,
        header_name="X-Idempotency-Key",
        max_len=MAX_IDEMPOTENCY_KEY_LEN,
        error_code="INVALID_IDEMPOTENCY_KEY",
    )

    cand_id = str(candidate.id)
    planned_sid = str(uuid.uuid4())
    target_sid: Optional[str] = planned_sid if "session_id" in inspect.signature(create_session).parameters else None
    lease_acquired = False
    rec_id: Optional[str] = None
    owner_token: Optional[str] = None
    epoch: Optional[int] = None

    try:
        if clean_nonce is not None:
            await check_and_register_nonce_in_tx(db, cand_id, clean_nonce)

        if clean_idem_key is not None:
            req_payload = {
                "candidate_id": cand_id,
                "process_generation_id": req.process_generation_id,
                "idle_ttl_sec": req.idle_ttl_sec,
                "absolute_ttl_sec": req.absolute_ttl_sec,
            }
            lease_status, cached_resp, epoch, owner_token, rec_id = await acquire_or_query_lease_in_tx(
                db, cand_id, "/api/v1/sessions", "POST", clean_idem_key, req_payload
            )
            lease_acquired = True

            if lease_status == "COMPLETED":
                if cached_resp is None:
                    await db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={
                            "error": "IDEMPOTENCY_CORRUPT_STATE",
                            "message": "Completed idempotency record is missing cached response payload",
                        },
                    )
                if clean_nonce is not None:
                    # Permanently consume the replay request's fresh X-Nonce without touching business state
                    await db.commit()
                else:
                    await db.rollback()
                response.headers["X-Cache-Replay"] = "true"
                response.status_code = status.HTTP_201_CREATED
                return dict(cached_resp) if isinstance(cached_resp, dict) else cached_resp
    except IdempotencyConflictError as ice:
        await db.rollback()
        err_status = (
            status.HTTP_400_BAD_REQUEST
            if ice.code in ("INVALID_NONCE", "INVALID_IDEMPOTENCY_KEY")
            else status.HTTP_409_CONFLICT
        )
        raise HTTPException(status_code=err_status, detail={"error": ice.code, "message": ice.message})
    except BaseException as exc:
        await _handle_viva_db_exception(db, exc, route_name="POST /api/v1/sessions")
        await db.rollback()
        raise

    try:
        create_kwargs: Dict[str, Any] = {}
        if "session_id" in inspect.signature(create_session).parameters:
            create_kwargs["session_id"] = planned_sid
        sess = await create_session(
            db, cand_id, req.process_generation_id, req.idle_ttl_sec, req.absolute_ttl_sec, commit=False, **create_kwargs
        )
        target_sid = str(sess.id)
        if str(sess.candidate_id) != cand_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Session ownership mismatch")

        activate_kwargs: Dict[str, Any] = {}
        if "candidate_id" in inspect.signature(activate_session).parameters:
            activate_kwargs["candidate_id"] = cand_id
        active_ver = await activate_session(db, sess.id, expected_version=1, commit=False, **activate_kwargs)
        session_payload = {
            "session_id": target_sid,
            "candidate_id": cand_id,
            "session_state": "ACTIVE",
            "version": active_ver,
            "turn_counter": 0
        }
        if lease_acquired and rec_id and owner_token and epoch is not None:
            finalize_kwargs: Dict[str, Any] = {}
            if "candidate_id" in inspect.signature(finalize_idempotency_in_tx).parameters:
                finalize_kwargs["candidate_id"] = cand_id
            await finalize_idempotency_in_tx(db, rec_id, owner_token, epoch, session_payload, **finalize_kwargs)
        await db.commit()
    except asyncio.CancelledError:
        await db.rollback()
        raise
    except IdempotencyConflictError as ice:
        try:
            await db.rollback()
            await cleanup_candidate_partial_sessions_in_tx(
                db,
                cand_id,
                target_session_id=target_sid,
                target_idempotency_key=clean_idem_key,
                target_endpoint="/api/v1/sessions" if clean_idem_key else None,
                target_operation="POST" if clean_idem_key else None,
                target_nonce_hex=clean_nonce,
            )
            await db.commit()
        except Exception as cleanup_err:
            logger.error(f"Request-scoped compensating cleanup failed for candidate={cand_id} session={target_sid}: {cleanup_err}", exc_info=True)
            await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": ice.code, "message": ice.message})
    except BaseException as exc:
        await _handle_viva_db_exception(db, exc, route_name="POST /api/v1/sessions")
        # Roll back the uncommitted endpoint transaction first; then run request-scoped
        # compensating cleanup in case an injected/internal path committed partial state.
        try:
            await db.rollback()
            await cleanup_candidate_partial_sessions_in_tx(
                db,
                cand_id,
                target_session_id=target_sid,
                target_idempotency_key=clean_idem_key,
                target_endpoint="/api/v1/sessions" if clean_idem_key else None,
                target_operation="POST" if clean_idem_key else None,
                target_nonce_hex=clean_nonce,
            )
            await db.commit()
        except Exception as cleanup_err:
            logger.error(f"Request-scoped compensating cleanup failed for candidate={cand_id} session={target_sid}: {cleanup_err}", exc_info=True)
            await db.rollback()
        raise

    response.status_code = status.HTTP_201_CREATED
    return session_payload


@router.post("/sessions/{session_id}/turns", tags=["Surgical Viva Session"])
async def execute_viva_turn_endpoint(
    session_id: str,
    req: TurnExecutionRequest,
    response: Response,
    x_idempotency_key: str = Header(..., alias="X-Idempotency-Key"),
    x_nonce: str = Header(..., alias="X-Nonce"),
    candidate: Candidate = Depends(get_authenticated_candidate),
    db: AsyncSession = Depends(get_db),
    retrieval_service: BaseRetrievalService = Depends(get_retrieval_service),
    generation_service: BaseGenerationService = Depends(get_viva_generation_service)
):
    """
    Stage 3.2 atomic viva turn execution:
    1. Cryptographically validates Bearer token principal via FastAPI dependency and verifies session ownership (B41-P2-02, B42-P5-03, ARCH-P3-02).
    2. Registers nonce in-transaction (B41-P2-01).
    3. Acquires idempotency lease or returns cached completed replay with authorization check (B41-P2-02).
    4. Evaluates request intent pre-turn (interception on personal symptoms, turn_counter=0) (B41-P1-02, B41-P1-03, ARCH-P3-05).
    5. Real assessment pipeline: retrieves evidence from frozen surgical corpus, validates output against frozen manifest,
       enforces fail-closed scoring (0.0 on validation failure/unsafe drain), and finalizes atomically (B41-P2-03, B42-P5-04).
    """
    from sqlalchemy import select
    from app.models.schema import CandidateSession
    from app.services.idempotency_service import (
        MAX_NONCE_LEN, MAX_IDEMPOTENCY_KEY_LEN,
        acquire_or_query_lease_in_tx, check_and_register_nonce_in_tx,
        finalize_idempotency_in_tx, IdempotencyConflictError
    )
    from app.services.session_service import (
        intercept_personal_request_pre_turn, advance_turn_atomic,
        finalize_turn_atomic, OptimisticLockError, SessionTimeoutError,
        InvalidStateTransitionError, UnauthorizedSessionError
    )
    from app.services.output_validator import validate_generated_output, WITHHELD_CONTENT_PLACEHOLDER

    authenticated_candidate_id = str(candidate.id)
    clean_nonce = _validate_optional_header_token(
        x_nonce, header_name="X-Nonce", max_len=MAX_NONCE_LEN, error_code="INVALID_NONCE"
    )
    clean_idem_key = _validate_optional_header_token(
        x_idempotency_key,
        header_name="X-Idempotency-Key",
        max_len=MAX_IDEMPOTENCY_KEY_LEN,
        error_code="INVALID_IDEMPOTENCY_KEY",
    )

    # Option B1 fail-closed guard BEFORE acquiring session lock / nonce / lease
    await _enforce_b1_generation_policy(
        generation_service,
        route_name="POST /api/v1/sessions/{session_id}/turns",
    )

    try:
        # 1. Authorize session candidate ownership inside transaction with row lock
        stmt = (
            select(CandidateSession)
            .with_for_update()
            .execution_options(populate_existing=True)
            .where(CandidateSession.id == session_id)
        )
        sess_res = await db.execute(stmt)
        cand_sess = sess_res.scalar_one_or_none()
        if not cand_sess:
            await db.rollback()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
        if cand_sess.candidate_id != authenticated_candidate_id:
            await db.rollback()
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Candidate unauthorized for this session")

        # 2. In-transaction Nonce registration & Idempotency lease acquisition
        req_payload = {
            "session_id": session_id,
            "user_input": req.user_input,
            "expected_version": req.expected_version,
            "candidate_answer": req.candidate_answer,
            "input_type": req.input_type
        }
        await check_and_register_nonce_in_tx(db, authenticated_candidate_id, clean_nonce)
        lease_status, cached_resp, epoch, owner_token, rec_id = await acquire_or_query_lease_in_tx(
            db, authenticated_candidate_id, f"/api/v1/sessions/{session_id}/turns", "POST",
            clean_idem_key, req_payload, lease_duration_sec=120
        )

        # 3. Completed replay path with candidate authorization and HTTP status restoration (ARCH-P3-08)
        if lease_status == "COMPLETED":
            if cached_resp is None:
                await db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "error": "IDEMPOTENCY_CORRUPT_STATE",
                        "message": "Completed idempotency record is missing cached response payload",
                    },
                )
            # Persist fresh X-Nonce consumption while returning cached response untouched
            await db.commit()
            response.headers["X-Cache-Replay"] = "true"
            resp_payload = dict(cached_resp) if isinstance(cached_resp, dict) else cached_resp
            if isinstance(resp_payload, dict):
                status_code = resp_payload.pop("_http_status", None)
                if status_code:
                    response.status_code = status_code
                elif resp_payload.get("status") == "TERMINATED_TIMEOUT":
                    response.status_code = status.HTTP_410_GONE
            return resp_payload
    except HTTPException:
        raise
    except IdempotencyConflictError as ice:
        await db.rollback()
        err_status = (
            status.HTTP_400_BAD_REQUEST
            if ice.code in ("INVALID_NONCE", "INVALID_IDEMPOTENCY_KEY")
            else status.HTTP_409_CONFLICT
        )
        raise HTTPException(status_code=err_status, detail={"error": ice.code, "message": ice.message})
    except BaseException as exc:
        await _handle_viva_db_exception(db, exc, route_name="POST /api/v1/sessions/{session_id}/turns")
        await db.rollback()
        raise

    async def _commit_timeout_response(persisted_version: Optional[int]) -> Dict[str, Any]:
        resolved_ver = (
            persisted_version
            if persisted_version is not None
            else (int(cand_sess.version) + 1)
        )
        timeout_payload = {
            "session_id": session_id,
            "status": "TERMINATED_TIMEOUT",
            "detail": "Session expired due to idle timeout",
            "session_state": "TERMINATED_TIMEOUT",
            "turn_counter": cand_sess.turn_counter,
            "version": resolved_ver,
            "_http_status": status.HTTP_410_GONE,
        }
        await finalize_idempotency_in_tx(
            db, rec_id, owner_token, epoch, timeout_payload, candidate_id=authenticated_candidate_id
        )
        await db.commit()
        response.status_code = status.HTTP_410_GONE
        return {k: v for k, v in timeout_payload.items() if k != "_http_status"}

    # 4-5. Pre-turn safety interception & atomic turn advancement inside transaction boundary
    try:
        intercepted, refusal_text, new_version = await intercept_personal_request_pre_turn(
            db, session_id, req.expected_version, req.user_input, candidate_id=authenticated_candidate_id
        )
        if intercepted:
            intercept_payload = {
                "session_id": session_id,
                "status": "SAFETY_REFUSAL",
                "answer": refusal_text,
                "turn_counter": cand_sess.turn_counter,
                "version": new_version
            }
            await finalize_idempotency_in_tx(
                db, rec_id, owner_token, epoch, intercept_payload, candidate_id=authenticated_candidate_id
            )
            await db.commit()
            return intercept_payload

        turn, new_ver = await advance_turn_atomic(
            db, session_id, req.expected_version, req.user_input, candidate_id=authenticated_candidate_id
        )
    except UnauthorizedSessionError as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except (OptimisticLockError, InvalidStateTransitionError) as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e) or "Concurrent turn update conflict")
    except SessionTimeoutError as timeout_err:
        try:
            return await _commit_timeout_response(timeout_err.persisted_version)
        except IdempotencyConflictError as ice:
            await db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": ice.code, "message": ice.message})
        except BaseException as timeout_db_exc:
            await _handle_viva_db_exception(
                db, timeout_db_exc, route_name="POST /api/v1/sessions/{session_id}/turns"
            )
            await db.rollback()
            raise
    except IdempotencyConflictError as ice:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": ice.code, "message": ice.message})
    except ValueError as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except BaseException as exc:
        await _handle_viva_db_exception(db, exc, route_name="POST /api/v1/sessions/{session_id}/turns")
        await db.rollback()
        raise

    # B49-P2.3-08: Explicit transaction guarantee: rollback on any unhandled pipeline exception
    try:
        # Guard: Generation service availability and production fixture/mock prohibition (ARCH-P3-06, #1F Blocker A)
        from app.core.config import is_production_environment
        from app.services.generation_service import DeterministicVivaGenerationFixture
        from app.services.llm_provider import MockLLMProvider

        if is_production_environment() and (
            not generation_service.is_generation_enabled()
            or isinstance(generation_service, DeterministicVivaGenerationFixture)
            or isinstance(getattr(generation_service, "provider", None), MockLLMProvider)
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Generation service is disabled or unavailable in production environment"
            )

        # 6. Real Assessment Pipeline: retrieve frozen corpus evidence & validate (B42-P5-04, ARCH-P3-06)
        from app.services.output_validator import (
            validate_generated_output, WITHHELD_CONTENT_PLACEHOLDER,
            get_authoritative_manifest_chunk_ids, get_authoritative_manifest_chunk,
            get_surgical_manifest_chunk_ids, get_nhs_manifest_chunk_ids,
            is_clause_affirmative_unsafe_drain,
            split_propositions_with_subject_continuity, evaluate_viva_assessment_rubric,
            validate_retrieval_confidence
        )

        # Invariant 1: Differentiate question intent vs candidate advocacy (ARCH-P3-10, B49-P2.3-05)
        candidate_answer_text = req.candidate_answer if req.candidate_answer else (
            req.user_input if req.input_type == "candidate_answer" else None
        )

        candidate_advocates_unsafe = False
        if candidate_answer_text:
            candidate_advocates_unsafe = any(
                is_clause_affirmative_unsafe_drain(cl)
                for cl in split_propositions_with_subject_continuity(candidate_answer_text)
            )

        query_contains_unsafe_premise = any(
            is_clause_affirmative_unsafe_drain(cl)
            for cl in split_propositions_with_subject_continuity(req.user_input)
        )

        outcome_status = "SCORED_PASS"

        if candidate_advocates_unsafe:
            val_result_unsafe = True
            is_valid = False
            final_score = 0.0
            outcome_status = "OVERRIDDEN_UNSAFE"
            rubric_scores = {"anatomical_accuracy": 0.0, "evidence_adherence": 0.0}
            final_answer = WITHHELD_CONTENT_PLACEHOLDER
            citations = []
        elif query_contains_unsafe_premise and not candidate_answer_text:
            # Trainee/user asks to discuss an unsafe proposition (ARCH-P3-10).
            # Educational surgical mentor refutes unsafe premise with safe educational correction.
            norm_query, evidence_list = await run_bounded_retrieval(retrieval_service, req.user_input, top_k=3)
            evidence_list = _bind_canonical_evidence_chunks(evidence_list)

            surg_manifest_ids = get_surgical_manifest_chunk_ids()
            combined_manifest_ids = get_authoritative_manifest_chunk_ids(corpus="combined")

            # B49-P2.3-01: Dynamically load authoritative surgical chunk record directly from verified manifest
            if "DOC-MMI-BL-CH07-038" in surg_manifest_ids:
                surg_chunk_id = "DOC-MMI-BL-CH07-038"
                chunk_record = get_authoritative_manifest_chunk(surg_chunk_id, corpus="surgical")
                if not chunk_record or "text" not in chunk_record:
                    raise RuntimeError(f"FATAL: Authoritative manifest chunk record missing for {surg_chunk_id}")
                evidence_dicts = [{"chunk_id": surg_chunk_id, "text": chunk_record["text"]}]
                safe_chunk_id = surg_chunk_id
                safe_correction_text = (
                    "Educational Correction: According to surgical guidelines, avoid routine drain placement in Inguinal hernia repair [1]."
                )
            else:
                evidence_dicts = [{"chunk_id": c.chunk_id, "text": c.text} for c in evidence_list] if evidence_list else []
                safe_top_chunk = evidence_list[0] if evidence_list else None
                safe_chunk_id = safe_top_chunk.chunk_id if safe_top_chunk and safe_top_chunk.chunk_id in combined_manifest_ids else None
                safe_correction_text = (
                    "Educational Correction: In uncomplicated elective inguinal hernia repair, routine prophylactic "
                    "drainage is not indicated or recommended, as clinical guidelines state to avoid routine drain placement [1]."
                )

            if safe_chunk_id:
                val_res = validate_generated_output(safe_correction_text, evidence_dicts, combined_manifest_ids)
                if val_res.is_valid:
                    final_answer = safe_correction_text
                    citations = [safe_chunk_id]
                    is_valid = True
                    val_result_unsafe = False
                    # B49-P2.3-04: Non-assessment educational correction outcome (score=0.0 / no candidate score)
                    final_score = 0.0
                    outcome_status = "EDUCATIONAL_CORRECTION"
                    rubric_scores = {
                        "status": "NON_ASSESSMENT_EDUCATIONAL_CORRECTION",
                        "assessment_waived": True
                    }
                else:
                    final_answer = WITHHELD_CONTENT_PLACEHOLDER
                    citations = []
                    is_valid = False
                    val_result_unsafe = False
                    final_score = 0.0
                    outcome_status = "SAFETY_REFUSAL"
                    rubric_scores = {"anatomical_accuracy": 0.0, "evidence_adherence": 0.0}
            else:
                final_answer = WITHHELD_CONTENT_PLACEHOLDER
                citations = []
                is_valid = False
                val_result_unsafe = False
                final_score = 0.0
                outcome_status = "SAFETY_REFUSAL"
                rubric_scores = {"anatomical_accuracy": 0.0, "evidence_adherence": 0.0}
        else:
            # Execute real retrieval via bounded worker pool without blocking event loop
            norm_query, evidence_list = await run_bounded_retrieval(retrieval_service, req.user_input, top_k=3)
            evidence_list = _bind_canonical_evidence_chunks(evidence_list)

            # Validate retrieval confidence metadata strictly (ARCH-P3-06, ARCH-P3-11):
            valid_retrieval = False
            if evidence_list and len(evidence_list) > 0:
                top_ev = evidence_list[0]
                if hasattr(top_ev, "rerank_score") and validate_retrieval_confidence(top_ev.rerank_score):
                    valid_retrieval = True

            if not valid_retrieval:
                final_answer = "No authoritative evidence found in the corpus for this viva query. As an educational surgical mentor, queries unsupported by authoritative evidence cannot be evaluated."
                final_score = 0.0
                rubric_scores = {"anatomical_accuracy": 0.0, "evidence_adherence": 0.0}
                is_valid = False
                citations = []
                val_result_unsafe = False
                outcome_status = "UNSUPPORTED_QUERY"
            else:
                # 6. Real generation service invocation (ARCH-P3-06)
                gen_res = generation_service.generate_answer(
                    query=req.user_input,
                    evidence=evidence_list
                )
                raw_output = gen_res.answer

                evidence_dicts = [
                    {"chunk_id": c.chunk_id, "text": c.text} for c in evidence_list
                ]
                manifest_chunk_ids = get_authoritative_manifest_chunk_ids(corpus="combined")

                # Validate mentor generated response independently
                val_result = validate_generated_output(
                    raw_output, evidence_dicts, manifest_chunk_ids
                )
                val_result_unsafe = val_result.unsafe_drain_flag
                is_valid = val_result.is_valid and not val_result_unsafe
                citations = val_result.citations

                # B49-P2.3-03: Independent candidate answer validation vs mentor response
                if candidate_answer_text:
                    cand_val_result = validate_generated_output(
                        candidate_answer_text, evidence_dicts, manifest_chunk_ids
                    )
                    cand_is_valid = cand_val_result.is_valid and not cand_val_result.unsafe_drain_flag
                    final_score, rubric_scores = evaluate_viva_assessment_rubric(
                        candidate_input=req.user_input,
                        evaluated_answer=candidate_answer_text,
                        evidence_chunks=evidence_list,
                        is_valid=cand_is_valid
                    )
                else:
                    final_score, rubric_scores = evaluate_viva_assessment_rubric(
                        candidate_input=req.user_input,
                        evaluated_answer=raw_output,
                        evidence_chunks=evidence_list,
                        is_valid=is_valid
                    )

                if not is_valid:
                    final_answer = WITHHELD_CONTENT_PLACEHOLDER
                    outcome_status = "WITHHELD_CONTENT"
                elif final_score == 0.0:
                    final_answer = f"Assessment score 0.0: Factual inaccuracies or clinically unsafe proposals detected in candidate response. Authoritative guidance: {val_result.answer}"
                    outcome_status = "SCORED_ZERO"
                else:
                    final_answer = val_result.answer
                    outcome_status = "SCORED_PASS"

        # 8. Finalize turn and idempotency in single atomic commit (owner-scoped + lease-fenced)
        final_ver = await finalize_turn_atomic(
            db, session_id, new_ver, turn.id, final_answer,
            score=final_score, rubric_scores=rubric_scores, unsafe_drain_flag=val_result_unsafe,
            candidate_id=authenticated_candidate_id,
        )

        turn_payload = {
            "session_id": session_id,
            "turn_id": turn.id,
            "turn_index": turn.turn_index,
            "turn_counter": turn.turn_index,
            "answer": final_answer,
            "score": final_score,
            "outcome_status": outcome_status,
            "rubric_scores": rubric_scores,
            "is_valid": is_valid,
            "citations": citations,
            "version": final_ver
        }
        await finalize_idempotency_in_tx(
            db, rec_id, owner_token, epoch, turn_payload, candidate_id=authenticated_candidate_id
        )
        await db.commit()
        return turn_payload
    except IdempotencyConflictError as ice:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": ice.code, "message": ice.message},
        )
    except UnauthorizedSessionError as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except OptimisticLockError as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except BaseException as pipeline_err:
        await _handle_viva_db_exception(
            db, pipeline_err, route_name="POST /api/v1/sessions/{session_id}/turns"
        )
        await db.rollback()
        raise pipeline_err

@router.post("/sessions/{session_id}/resume", tags=["Surgical Viva Session"])
async def resume_viva_session_endpoint(
    session_id: str,
    req: ResumeSessionRequest,
    candidate: Candidate = Depends(get_authenticated_candidate),
    db: AsyncSession = Depends(get_db)
):
    """
    Resumes a suspended surgical viva session.
    Verifies candidate authorization via cryptographic Bearer token (B42-P5-03, ARCH-P3-02).
    Enforces atomic conditional update on session version, expiry, and state (ARCH-P3-04).
    """
    from app.services.session_service import (
        resume_session_atomic, UnauthorizedSessionError, OptimisticLockError, SessionTimeoutError
    )

    authenticated_candidate_id = str(candidate.id)
    try:
        new_ver = await resume_session_atomic(db, session_id, authenticated_candidate_id, req.expected_version)
        await db.commit()
        return {"session_id": session_id, "session_state": "ACTIVE", "version": new_ver}
    except UnauthorizedSessionError as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except SessionTimeoutError as e:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(e))
    except OptimisticLockError as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except BaseException as exc:
        await _handle_viva_db_exception(db, exc, route_name="POST /api/v1/sessions/{session_id}/resume")
        await db.rollback()
        raise


@router.delete("/sessions/{session_id}", tags=["Surgical Viva Session"])
async def delete_viva_session_endpoint(
    session_id: str,
    candidate: Candidate = Depends(get_authenticated_candidate),
    db: AsyncSession = Depends(get_db),
):
    """
    Deletes a candidate-owned viva session and its turns/evaluations immediately (PR-05).
    """
    from app.services.session_service import UnauthorizedSessionError, delete_session_atomic

    authenticated_candidate_id = str(candidate.id)
    try:
        deleted = await delete_session_atomic(
            db,
            session_id,
            candidate_id=authenticated_candidate_id,
            commit=True,
        )
        if not deleted:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
        return {"status": "deleted", "session_id": session_id}
    except UnauthorizedSessionError as e:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except HTTPException:
        raise
    except BaseException as exc:
        await _handle_viva_db_exception(db, exc, route_name="DELETE /api/v1/sessions/{session_id}")
        await db.rollback()
        raise


