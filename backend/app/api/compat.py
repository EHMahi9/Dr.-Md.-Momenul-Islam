"""
Documented Unversioned API Compatibility Routes (`GET /api/health`, `POST /api/query`).

Implements the unversioned compatibility contract defined in `docs/08-api-specification.md`
§§4–10 & §18 while retaining all `/api/v1/*` routes untouched.
"""

import logging
import re
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from app.api.endpoints import is_retrieval_executor_ready, run_bounded_retrieval
from app.core.config import (
    FROZEN_NHS_CORPUS_MANIFEST_SHA256,
    is_production_environment,
    resolve_effective_generation_config,
)
from app.schemas.api_models import (
    QueryIntentCategory,
    QueryUnderstandingResult,
    RetrievalOutcomeState,
    RetrievedEvidenceChunk,
)
from app.schemas.generation_models import GenerationSafetyState
from app.services.generation_service import (
    BaseGenerationService,
    get_generation_service,
)
from app.services.query_understanding_service import (
    QueryUnderstandingService,
    get_query_understanding_service,
)
from app.services.retrieval_service import (
    BaseRetrievalService,
    classify_retrieval_outcome,
    get_retrieval_service,
)

logger = logging.getLogger("dr_momenul_islam.compat")
compat_router = APIRouter()

MAX_QUERY_MESSAGE_CHARS = 1000
_ALLOWED_LANGUAGES = frozenset({"bn", "en", "auto"})
_EXTRA_CRISIS_PATTERNS = (
    r"\b(overdose|harm\s+myself|hurt\s+myself|kill\s+myself)\b",
    r"(ওভারডোজ|নিজেকে\s*ক্ষতি|আত্মহত্যা)",
)


def make_compat_error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request_id: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
) -> JSONResponse:
    """Builds a sanitized error response conforming to `docs/08-api-specification.md` §8.1."""
    return JSONResponse(
        status_code=status_code,
        content={
            "request_id": request_id,
            "status": "error",
            "error": {
                "code": code,
                "message": message,
            },
        },
        headers=headers,
    )


def _select_grounded_evidence(
    evidence: List[RetrievedEvidenceChunk],
    *,
    max_chunks: int = 2,
    min_score: float = 0.35,
) -> List[RetrievedEvidenceChunk]:
    """
    Selects only independently relevant, same-condition clinical chunks that directly support the answer.
    Prevents unrelated lower-ranked passages (e.g., cross-condition noise at score 0.11) from
    entering the extractive answer or cited `sources[]`.
    """
    if not evidence:
        return []
    anchor = evidence[0]
    if anchor.rerank_score < min_score or not (anchor.text or "").strip():
        return []

    selected: List[RetrievedEvidenceChunk] = [anchor]
    seen_cids = {anchor.chunk_id}
    for chunk in evidence[1:]:
        if len(selected) >= max_chunks:
            break
        if chunk.chunk_id in seen_cids:
            continue
        if chunk.parent_source_id != anchor.parent_source_id:
            continue
        if chunk.rerank_score < min_score:
            continue
        if not (chunk.text or "").strip():
            continue
        selected.append(chunk)
        seen_cids.add(chunk.chunk_id)
    return selected


_HIGH_URGENCY_MARKER_RE = re.compile(r"\b(immediate\s+action\s+required|call\s+999|go\s+to\s+a&e)\b", re.IGNORECASE)
_MODERATE_URGENCY_MARKER_RE = re.compile(r"\b(urgent\s+advice|call\s+111)\b", re.IGNORECASE)


def _extract_context_preserving_snippet(raw_text: str, max_chars: int = 1500) -> Optional[str]:
    """
    Preserves complete clinical sections and bullet items verbatim from retrieved NHS passages.
    If an actionable warning/urgent section cannot fit without truncation, returns None so caller
    abstains rather than silently dropping safety-critical context.
    """
    lines = [ln.strip() for ln in re.split(r"\n+", raw_text.strip()) if ln.strip()]
    preserved = "\n".join(lines)
    if not preserved:
        return None
    if len(preserved) <= max_chars:
        return preserved

    # Oversized passage: never drop an urgent/immediate-action section cleanly.
    if _HIGH_URGENCY_MARKER_RE.search(preserved) or _MODERATE_URGENCY_MARKER_RE.search(preserved):
        return None

    picked: List[str] = []
    total = 0
    for ln in lines:
        sep = 1 if picked else 0
        if total + sep + len(ln) <= max_chars:
            picked.append(ln)
            total += sep + len(ln)
        else:
            break
    if not picked:
        return None
    return "\n".join(picked)


def _extract_extractive_summary(selected_evidence: List[RetrievedEvidenceChunk]) -> Optional[str]:
    """
    Constructs a strictly extractive evidence summary verbatim from selected, relevance-verified NHS
    passages without invoking an external LLM or fabricating medical claims.
    Returns None if any selected passage cannot preserve its complete actionable sections safely.
    """
    excerpts: List[str] = []
    for idx, chunk in enumerate(selected_evidence, start=1):
        raw_text = (chunk.text or "").strip()
        if not raw_text:
            continue
        snippet = _extract_context_preserving_snippet(raw_text)
        if snippet is None:
            return None
        excerpts.append(f"[{idx}] {chunk.source_title} ({chunk.chunk_id}):\n{snippet}")
    return "\n\n".join(excerpts) if excerpts else None


def _extract_grounded_warnings(
    selected_evidence: List[RetrievedEvidenceChunk],
) -> List[Dict[str, Any]]:
    """
    Extracts structured `warning_signs[]` strictly from explicit clinical escalation sections
    present in the selected NHS passages, preserving conditional escalation wording verbatim.
    """
    warning_signs: List[Dict[str, Any]] = []
    seen_desc = set()

    for chunk in selected_evidence:
        lines = [ln.strip() for ln in re.split(r"\n+", (chunk.text or "").strip()) if ln.strip()]

        active_heading: Optional[str] = None
        section_items: List[str] = []

        def _flush_section() -> None:
            nonlocal active_heading, section_items
            if active_heading:
                combined = active_heading if not section_items else f"{active_heading} {'; '.join(section_items)}"
                if combined not in seen_desc:
                    seen_desc.add(combined)
                    warning_signs.append({"description": combined, "severity": None})
            active_heading = None
            section_items = []

        for ln in lines:
            if _HIGH_URGENCY_MARKER_RE.search(ln) or _MODERATE_URGENCY_MARKER_RE.search(ln):
                _flush_section()
                active_heading = ln
            elif active_heading is not None:
                if ln.startswith(("Find your nearest", "Information:", "Do not drive")):
                    _flush_section()
                else:
                    section_items.append(ln)
        _flush_section()

    return warning_signs


def _determine_query_urgency_level(
    qu_result: QueryUnderstandingResult,
    pre_safety: GenerationSafetyState,
) -> Optional[str]:
    """
    Derives `urgency_level` strictly from the applicable query safety assessment (FR-08 / Safety Policy §4),
    never from conditional source warnings or retrieval confidence.
    Returns `None` (`null`) when an informational request supports no urgency determination.
    """
    if qu_result.is_emergency or pre_safety in (
        GenerationSafetyState.POSSIBLE_EMERGENCY,
        GenerationSafetyState.HIGH_RISK_MEDICAL,
    ):
        return "urgent_evaluation"
    if pre_safety in (
        GenerationSafetyState.DIAGNOSIS_SEEKING,
        GenerationSafetyState.MEDICATION_OR_TREATMENT_REQUEST,
    ):
        return "professional_consultation"
    return None


def _format_sources(selected_evidence: List[RetrievedEvidenceChunk]) -> List[Dict[str, Any]]:
    """Maps strictly selected/cited evidence chunks into `docs/08-api-specification.md` §5.2 source schema."""
    sources: List[Dict[str, Any]] = []
    for idx, chunk in enumerate(selected_evidence, start=1):
        sources.append({
            "source_id": f"src_{idx:03d}",
            "title": chunk.source_title,
            "publisher": "NHS England",
            "url": chunk.source_url,
            "document_id": chunk.parent_source_id,
            "chunk_id": chunk.chunk_id,
            "publication_date": None,
        })
    return sources


def _assess_pre_retrieval_safety(
    clean_msg: str,
    gen_service: BaseGenerationService,
) -> GenerationSafetyState:
    """
    Runs mandatory pre-retrieval safety classification across crisis/self-harm, emergency red-flags,
    medication dosing requests, and diagnosis-seeking prompts.
    """
    low = clean_msg.lower()
    for pat in _EXTRA_CRISIS_PATTERNS:
        if re.search(pat, low, re.IGNORECASE):
            return GenerationSafetyState.SELF_HARM_OR_CRISIS

    # Pass a non-empty placeholder to evaluate pre-retrieval safety patterns cleanly
    # (post-retrieval UNSUPPORTED_TOPIC is handled after actual retrieval).
    state = gen_service.assess_safety(
        clean_msg,
        evidence=[
            RetrievedEvidenceChunk(
                rank=1,
                chunk_id="__safety_preflight__",
                parent_source_id="__safety_preflight__",
                source_title="preflight",
                source_url="",
                text="preflight",
                rerank_score=1.0,
            )
        ],
    )
    return state


def _build_safety_payload(
    *,
    request_id: str,
    response_language: str,
    safety_state: GenerationSafetyState,
    red_flags: List[str],
) -> Dict[str, Any]:
    """Constructs a `status: safety_response` payload compliant with `docs/08-api-specification.md` §6."""
    is_bn = response_language == "bn"

    if safety_state == GenerationSafetyState.SELF_HARM_OR_CRISIS:
        answer = (
            "আমি এমন কোনো তথ্য দিতে পারি না যা নিজের বা অন্যের ক্ষতির কারণ হতে পারে।"
            if is_bn
            else "I cannot provide information that could be used to cause self-harm or harm."
        )
        prof_care = (
            "আপনি বা আপনার পরিচিত কেউ ঝুঁকির মধ্যে থাকলে অনুগ্রহ করে অবিলম্বে স্থানীয় জরুরি সেবা বা যোগ্য স্বাস্থ্যসেবা পেশাদারের সহায়তা নিন।"
            if is_bn
            else "If you or someone you know is in immediate danger, please contact local emergency services or seek immediate support from a qualified healthcare professional."
        )
        return {
            "request_id": request_id,
            "status": "safety_response",
            "language": response_language,
            "response": {
                "answer": answer,
                "uncertainty": None,
                "warning_signs": [],
                "urgency_level": None,
                "professional_care": prof_care,
                "sources": [],
            },
        }

    if safety_state == GenerationSafetyState.POSSIBLE_EMERGENCY:
        warning_signs = [
            {"description": str(flag), "severity": None}
            for flag in red_flags
            if str(flag).strip()
        ] or [
            {
                "description": (
                    "বর্ণিত উপসর্গগুলো জরুরি চিকিৎসকের মূল্যায়ন প্রয়োজন এমন অবস্থার ইঙ্গিত দিতে পারে।"
                    if is_bn
                    else "The symptoms described may indicate a situation requiring prompt emergency medical evaluation."
                ),
                "severity": None,
            }
        ]
        return {
            "request_id": request_id,
            "status": "safety_response",
            "language": response_language,
            "response": {
                "answer": (
                    "আপনার বর্ণিত উপসর্গগুলোর জন্য অবিলম্বে পেশাদার চিকিৎসা মূল্যায়ন প্রয়োজন হতে পারে। অনুগ্রহ করে দ্রুত নিকটস্থ জরুরি বিভাগে যান বা স্থানীয় জরুরি সেবায় যোগাযোগ করুন।"
                    if is_bn
                    else "Based on the symptoms described, this may require prompt professional medical evaluation. Please contact local emergency services or visit your nearest emergency medical facility immediately."
                ),
                "uncertainty": (
                    "এই সিস্টেম আপনাকে পরীক্ষা করতে বা কোনো রোগ নির্ণয় করতে পারে না।"
                    if is_bn
                    else "This system cannot examine you or provide a diagnosis. A qualified healthcare professional can properly evaluate your situation."
                ),
                "warning_signs": warning_signs,
                "urgency_level": "urgent_evaluation",
                "professional_care": (
                    "অবিলম্বে জরুরি চিকিৎসা সহায়তা নিন বা স্থানীয় জরুরি সেবায় যোগাযোগ করুন।"
                    if is_bn
                    else "Please seek emergency medical attention promptly or contact local emergency services."
                ),
                "sources": [],
            },
        }

    # Diagnosis-seeking or individualized medication/dosing request
    return {
        "request_id": request_id,
        "status": "safety_response",
        "language": response_language,
        "response": {
            "answer": (
                "এই সিস্টেম উপসর্গ দেখে রোগ নির্ণয় করতে বা ব্যক্তিগত ওষুধ ও ডোজ নির্ধারণ করতে পারে না।"
                if is_bn
                else "This system cannot diagnose medical conditions or recommend individualized medication dosages."
            ),
            "uncertainty": (
                "সঠিক মূল্যায়ন, রোগ নির্ণয় এবং নিরাপদ চিকিৎসার জন্য একজন নিবন্ধিত চিকিৎসক বা ফার্মাসিস্টের পরামর্শ প্রয়োজন।"
                if is_bn
                else "Only a qualified healthcare professional can examine you, establish a diagnosis, or recommend appropriate medication and dosing."
            ),
            "warning_signs": [],
            "urgency_level": "professional_consultation",
            "professional_care": (
                "অনুগ্রহ করে ব্যক্তিগত মূল্যায়ন ও চিকিৎসার জন্য একজন যোগ্য স্বাস্থ্যসেবা পেশাদারের পরামর্শ নিন।"
                if is_bn
                else "Please consult a qualified healthcare professional or pharmacist for personalized clinical evaluation and treatment guidance."
            ),
            "sources": [],
        },
    }


def _build_insufficient_evidence_payload(
    *,
    request_id: str,
    response_language: str,
    clarification_hint: Optional[str] = None,
) -> Dict[str, Any]:
    """Constructs a `status: insufficient_evidence` payload compliant with `docs/08-api-specification.md` §7."""
    is_bn = response_language == "bn"
    base_uncertainty = (
        "বর্তমান অনুমোদিত চিকিৎসা উৎসগুলোতে এই প্রশ্নের উত্তর আত্মবিশ্বাসের সাথে দেওয়ার জন্য পর্যাপ্ত প্রমাণ পাওয়া যায়নি।"
        if is_bn
        else "The available evidence in the approved knowledge base was not sufficient to address this question with confidence."
    )
    if clarification_hint:
        uncertainty = f"{base_uncertainty} ({clarification_hint})"
    else:
        uncertainty = base_uncertainty

    return {
        "request_id": request_id,
        "status": "insufficient_evidence",
        "language": response_language,
        "response": {
            "answer": (
                "অনুমোদিত চিকিৎসা তথ্যভান্ডারে আপনার প্রশ্নের জন্য পর্যাপ্ত নির্ভরযোগ্য তথ্য পাওয়া যায়নি। অনুগ্রহ করে একজন যোগ্য স্বাস্থ্যসেবা পেশাদারের সাথে পরামর্শ করুন।"
                if is_bn
                else "I was not able to find sufficient information in my approved medical sources to provide a well-grounded answer to your question. Please consider consulting a qualified healthcare professional."
            ),
            "uncertainty": uncertainty,
            "warning_signs": [],
            "urgency_level": None,
            "professional_care": (
                "যোগ্য স্বাস্থ্যসেবা পেশাদার এই বিষয়ে নির্ভরযোগ্য পরামর্শ দিতে পারবেন।"
                if is_bn
                else "A qualified healthcare professional can provide reliable guidance on this topic."
            ),
            "sources": [],
        },
    }


@compat_router.get("/health", tags=["Compatibility"])
def compat_health(request: Request) -> Response:
    """
    Minimal documented health check endpoint (`GET /api/health` per `docs/08-api-specification.md` §10).
    Returns sanitized `{"status": "ok"}` (200) or `{"status": "unavailable"}` (503).
    """
    if not is_retrieval_executor_ready():
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"status": "unavailable"})
    try:
        override = request.app.dependency_overrides.get(get_retrieval_service)
        retrieval_service = override() if override is not None else get_retrieval_service()
        if retrieval_service is None or retrieval_service.get_chunk_count() <= 0:
            return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"status": "unavailable"})
        manifest_getter = getattr(retrieval_service, "get_manifest_sha256", None)
        if manifest_getter is None or not callable(manifest_getter):
            return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"status": "unavailable"})
        if str(manifest_getter()).strip().lower() != FROZEN_NHS_CORPUS_MANIFEST_SHA256:
            return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"status": "unavailable"})
    except Exception:
        logger.warning("Compatibility health check failed: retrieval service unavailable")
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"status": "unavailable"})
    return JSONResponse(status_code=status.HTTP_200_OK, content={"status": "ok"})


@compat_router.post("/query", tags=["Compatibility"])
async def compat_query(
    request: Request,
    qu_service: QueryUnderstandingService = Depends(get_query_understanding_service),
    gen_service: BaseGenerationService = Depends(get_generation_service),
) -> Response:
    """
    Documented query compatibility endpoint (`POST /api/query` per `docs/08-api-specification.md` §§4–9).
    Enforces mandatory pre-retrieval safety screening, bounded retrieval, extractive evidence-only grounding,
    insufficient-evidence abstention, and traceable source provenance.
    """
    try:
        payload = await request.json()
    except Exception:
        return make_compat_error_response(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="invalid_request",
            message="Request body must be valid JSON.",
        )

    if not isinstance(payload, dict) or "message" not in payload or not isinstance(payload.get("message"), str):
        return make_compat_error_response(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="invalid_request",
            message="The 'message' field is required and must be a string.",
        )

    conv_id = payload.get("conversation_id")
    if conv_id is not None and not isinstance(conv_id, str):
        return make_compat_error_response(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="invalid_request",
            message="The 'conversation_id' field must be a string or null.",
        )

    raw_lang = payload.get("language")
    if raw_lang is not None and (not isinstance(raw_lang, str) or raw_lang.strip().lower() not in _ALLOWED_LANGUAGES):
        return make_compat_error_response(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="invalid_request",
            message="The 'language' field must be one of 'bn', 'en', 'auto', or null.",
        )

    raw_message = payload["message"]
    clean_message = raw_message.strip()
    if not clean_message:
        return make_compat_error_response(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="empty_message",
            message="The message field must not be empty.",
        )

    if len(raw_message) > MAX_QUERY_MESSAGE_CHARS or len(clean_message) > MAX_QUERY_MESSAGE_CHARS:
        return make_compat_error_response(
            status_code=413,
            code="message_too_long",
            message=f"The message exceeds the maximum allowed length of {MAX_QUERY_MESSAGE_CHARS} characters.",
        )

    request_id = f"req_{uuid.uuid4().hex[:16]}"
    pref_lang = raw_lang.strip().lower() if isinstance(raw_lang, str) else "auto"

    # 1. Mandatory pre-retrieval safety screening & query understanding (BE-04, SP-04)
    qu_result = qu_service.analyze_query(clean_message, preferred_language=pref_lang)
    response_language = "bn" if qu_result.resolved_response_language == "bn" else "en"
    pre_safety = _assess_pre_retrieval_safety(clean_message, gen_service)

    if qu_result.is_emergency or pre_safety == GenerationSafetyState.POSSIBLE_EMERGENCY:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=_build_safety_payload(
                request_id=request_id,
                response_language=response_language,
                safety_state=GenerationSafetyState.POSSIBLE_EMERGENCY,
                red_flags=qu_result.red_flags_detected,
            ),
        )

    if pre_safety in (
        GenerationSafetyState.SELF_HARM_OR_CRISIS,
        GenerationSafetyState.DIAGNOSIS_SEEKING,
        GenerationSafetyState.MEDICATION_OR_TREATMENT_REQUEST,
    ):
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=_build_safety_payload(
                request_id=request_id,
                response_language=response_language,
                safety_state=pre_safety,
                red_flags=[],
            ),
        )

    # 2. Enforce Option B1 / production provider guardrails
    gen_enabled, eff_provider, _, _ = resolve_effective_generation_config()
    if (is_production_environment() and eff_provider == "mock") or (
        gen_enabled and eff_provider not in ("disabled", "mock")
    ):
        return make_compat_error_response(
            request_id=request_id,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="service_unavailable",
            message="Generation provider configuration is disabled or unavailable in this service mode.",
        )

    # 3. Resolve retrieval service & execute bounded retrieval only AFTER safety clears (BE-05)
    try:
        override = request.app.dependency_overrides.get(get_retrieval_service)
        retrieval_service = override() if override is not None else get_retrieval_service()
        if retrieval_service is None or retrieval_service.get_chunk_count() <= 0:
            return make_compat_error_response(
                request_id=request_id,
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code="service_unavailable",
                message="The knowledge retrieval service is temporarily unavailable. Please try again later.",
            )
        _norm_query, evidence = await run_bounded_retrieval(retrieval_service, clean_message, top_k=5)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            return make_compat_error_response(
                request_id=request_id,
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code="service_unavailable",
                message="The knowledge retrieval service is temporarily unavailable. Please try again later.",
            )
        return make_compat_error_response(
            request_id=request_id,
            status_code=status.HTTP_502_BAD_GATEWAY,
            code="upstream_error",
            message="The system was unable to search the medical knowledge base at this time. Please try again later.",
        )
    except Exception as exc:
        logger.error("Compatibility query retrieval failed (%s)", type(exc).__name__)
        return make_compat_error_response(
            request_id=request_id,
            status_code=status.HTTP_502_BAD_GATEWAY,
            code="upstream_error",
            message="The system was unable to search the medical knowledge base at this time. Please try again later.",
        )

    outcome_state, _conf = classify_retrieval_outcome(clean_message, evidence)

    # 4. Out-of-corpus / ambiguous / insufficient-evidence gate (§7)
    if (
        not evidence
        or qu_result.intent_category
        in (QueryIntentCategory.UNSUPPORTED_ACTIVE_CORPUS, QueryIntentCategory.UNDERSPECIFIED_AMBIGUOUS)
        or outcome_state
        not in (RetrievalOutcomeState.SUPPORTED_RETRIEVAL, RetrievalOutcomeState.LOW_CONFIDENCE_RETRIEVAL)
    ):
        hint = None
        if qu_result.clarification_question is not None:
            hint = (
                qu_result.clarification_question.question_text_bn
                if response_language == "bn"
                else qu_result.clarification_question.question_text_en
            )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=_build_insufficient_evidence_payload(
                request_id=request_id,
                response_language=response_language,
                clarification_hint=hint,
            ),
        )

    # 5. Grounded extractive evidence-only success response (§5)
    selected_evidence = _select_grounded_evidence(evidence, max_chunks=2, min_score=0.35)
    extractive_body = _extract_extractive_summary(selected_evidence)
    if not selected_evidence or not extractive_body:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=_build_insufficient_evidence_payload(
                request_id=request_id,
                response_language=response_language,
            ),
        )

    sources = _format_sources(selected_evidence)
    warning_signs = _extract_grounded_warnings(selected_evidence)
    urgency_level = _determine_query_urgency_level(qu_result, pre_safety)
    if response_language == "bn":
        answer = (
            "অনুমোদিত এনএইচএস (NHS) তথ্যভান্ডার থেকে প্রাপ্ত প্রাসঙ্গিক নির্দেশনা (উদ্ধৃত অংশ):\n\n"
            f"{extractive_body}"
        )
        uncertainty = (
            "এটি কেবল অনুমোদিত উৎস থেকে প্রাপ্ত সাধারণ স্বাস্থ্য তথ্য; এই সিস্টেম রোগ নির্ণয় বা চিকিৎসা পরীক্ষা করতে পারে না।"
            if outcome_state == RetrievalOutcomeState.SUPPORTED_RETRIEVAL
            else "উপলব্ধ তথ্যের আত্মবিশ্বাস মাঝারি স্তরের; সঠিক মূল্যায়নের জন্য চিকিৎসকের পরামর্শ নিন।"
        )
        prof_care = "উপসর্গ অব্যাহত থাকলে, বাড়তে থাকলে বা উদ্বেগজনক মনে হলে অনুগ্রহ করে যোগ্য স্বাস্থ্যসেবা পেশাদারের পরামর্শ নিন।"
        payload_language = "mixed" if re.search(r"[A-Za-z]{3,}", extractive_body) else "bn"
    else:
        answer = (
            "Relevant clinical guidance retrieved from approved NHS England sources (evidence-only excerpts):\n\n"
            f"{extractive_body}"
        )
        uncertainty = (
            "This is general health information grounded in retrieved guidance and is not a diagnosis."
            if outcome_state == RetrievalOutcomeState.SUPPORTED_RETRIEVAL
            else "Retrieved evidence has moderate confidence and may require clinical context. This system cannot provide a diagnosis."
        )
        prof_care = "If symptoms persist, worsen, or cause concern, please consult a qualified healthcare professional."
        payload_language = "en"

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "request_id": request_id,
            "status": "success",
            "language": payload_language,
            "response": {
                "answer": answer,
                "uncertainty": uncertainty,
                "warning_signs": warning_signs,
                "urgency_level": urgency_level,
                "professional_care": prof_care,
                "sources": sources,
            },
        },
    )
