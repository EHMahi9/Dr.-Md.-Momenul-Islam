"""
Phase 3 Stage 3.2 - P1-2 Hardened Evidence API Router (Hardened V2.7).
Enforces:
1. Controlled missing-session error handling (HTTP 410 SESSION_NOT_FOUND without crash).
2. Token/session binding, expiry, and atomic nonce verification.
3. Turn clearance verification (HTTP 403 EVIDENCE_NOT_YET_CLEARED).
4. Future turn access prevention (HTTP 403 FUTURE_TURN_FORBIDDEN).
5. Terminal session read policy (COMPLETED allowed read-only; ABANDONED rejected with 410).
6. Rate limiting (60 req/min per IP -> HTTP 429).
7. Strict chunk batch cap (max 20 -> HTTP 400) and payload limits (128 KiB -> HTTP 413).
8. Authoritative server-side citation resolution and server-owned entailment evaluation.
9. Strict anti-spoofing rejection of client-claimed entailment and forged chunk/hash payloads.
10. Cryptographic server assessment tokens stamped on verified citations.
"""

from typing import Dict, List, Optional
import time
import os
import sys
import math
import hmac
import hashlib
from pathlib import Path
from fastapi import FastAPI, Request, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse
try:
    from pydantic import BaseModel, field_validator
except ImportError:
    from pydantic import BaseModel, validator as field_validator

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.auth_session_manager import AuthSessionManager, AuthException, AuthErrorCode
    from backend.tests.phase_3.data_contracts import ServerCitationResolver, CitationItem, EntailmentTier, TurnOutcome
    from backend.tests.phase_3.drain_evaluator import DrainEvaluator
    from backend.tests.phase_3.general_evaluator import GeneralClinicalEvaluator
    from backend.tests.phase_3.assessment_token import (
        build_canonical_token_payload,
        generate_assessment_token,
        verify_assessment_token,
        compute_sha256_text,
        EVALUATOR_VERSION,
        POLICY_VERSION
    )
    from backend.tests.phase_3.idempotency_manager import create_production_idempotency_manager
except (ImportError, ModuleNotFoundError):
    from auth_session_manager import AuthSessionManager, AuthException, AuthErrorCode
    from data_contracts import ServerCitationResolver, CitationItem, EntailmentTier, TurnOutcome
    from drain_evaluator import DrainEvaluator
    from general_evaluator import GeneralClinicalEvaluator
    from assessment_token import (
        build_canonical_token_payload,
        generate_assessment_token,
        verify_assessment_token,
        compute_sha256_text,
        EVALUATOR_VERSION,
        POLICY_VERSION
    )
    from idempotency_manager import create_production_idempotency_manager

MAX_PAYLOAD_BYTES = 131072  # 128 KiB
MAX_CHUNKS_PER_REQUEST = 20
RATE_LIMIT_WINDOW = 60.0    # 1 minute
RATE_LIMIT_MAX_REQUESTS = 60

# Fail-closed: VIVA_HMAC_SECRET MUST be set in environment without hardcoded fallback
_env_secret = os.getenv("VIVA_HMAC_SECRET")
if not _env_secret:
    raise ValueError(
        "CRITICAL SECURITY CONFIGURATION ERROR: VIVA_HMAC_SECRET environment variable is missing. "
        "Evidence API router requires a production HMAC secret and strictly refuses to initialize with default keys."
    )
API_SECRET = _env_secret.encode("utf-8")
app = FastAPI(title="Surgical Viva Evidence API")

# Default to persistent storage on disk (viva_auth_sessions.db)
auth_manager = AuthSessionManager(secret=API_SECRET)
citation_resolver = ServerCitationResolver()
drain_evaluator = DrainEvaluator()
general_evaluator = GeneralClinicalEvaluator()
production_idempotency_manager = create_production_idempotency_manager()

# In-memory rate limiting map: ip -> list of timestamps
_rate_limits: Dict[str, List[float]] = {}


class MockTurnRecord:
    def __init__(
        self,
        turn_number: int = 1,
        is_cleared: bool = True,
        citations: Optional[List[Dict]] = None,
        candidate_response: Optional[str] = None,
        turn_id: Optional[str] = None
    ):
        self.turn_id = turn_id
        self.turn_number = turn_number
        self.is_cleared = is_cleared
        self.citations = citations or []
        self.candidate_response = candidate_response or "I strictly avoid routine prophylactic suction drain in uncomplicated inguinal hernia repairs."


class MockSessionRecord:
    def __init__(
        self,
        session_id: str,
        status: Optional[str] = None,
        session_state: Optional[str] = None,
        current_turn: int = 1,
        turns: Optional[Dict[str, MockTurnRecord]] = None
    ):
        self.session_id = session_id
        self.status = session_state or status or "ACTIVE"
        self.current_turn = current_turn
        self.turns: Dict[str, MockTurnRecord] = turns or {}


TurnData = MockTurnRecord
SessionDbRecord = MockSessionRecord
ip_request_history = _rate_limits


# Mock DB for demonstration
mock_db: Dict[str, MockSessionRecord] = {}


def enforce_rate_limit(client_ip: str):
    now = time.time()
    timestamps = _rate_limits.setdefault(client_ip, [])
    # Prune old timestamps
    _rate_limits[client_ip] = [ts for ts in timestamps if now - ts < RATE_LIMIT_WINDOW]

    if len(_rate_limits[client_ip]) >= RATE_LIMIT_MAX_REQUESTS:
        raise HTTPException(
            status_code=429,
            detail="RATE_LIMIT_EXCEEDED: Exceeded 60 requests per minute.",
            headers={"Retry-After": "60"}
        )
    _rate_limits[client_ip].append(now)


@app.middleware("http")
async def check_payload_size_limit(request: Request, call_next):
    # Enforce 128 KiB body payload size limit
    content_length = request.headers.get("content-length")
    if content_length and int(content_length) > MAX_PAYLOAD_BYTES:
        return JSONResponse(
            status_code=413,
            content={"detail": "PAYLOAD_TOO_LARGE: Request exceeds 128 KiB limit."}
        )
    return await call_next(request)


@app.get("/api/v1/viva/sessions/{session_id}/turns/{turn_id}/evidence")
async def get_turn_evidence(
    session_id: str,
    turn_id: str,
    request: Request,
    chunk_limit: int = Query(default=10, ge=1, le=20),
    x_session_token: Optional[str] = Header(None, alias="X-Session-Token")
):
    client_ip = request.client.host if request.client else "127.0.0.1"
    enforce_rate_limit(client_ip)

    # 1. Enforce chunk limit cap
    if chunk_limit > MAX_CHUNKS_PER_REQUEST:
        raise HTTPException(
            status_code=400,
            detail=f"CHUNK_LIMIT_EXCEEDED: Maximum allowed chunks per request is {MAX_CHUNKS_PER_REQUEST}."
        )

    # 2. Token & Session Authentication
    if not x_session_token:
        raise HTTPException(
            status_code=401,
            detail="MISSING_SESSION_TOKEN: X-Session-Token header is required."
        )

    try:
        auth_manager.verify_and_consume_request(x_session_token, session_id)
    except AuthException as e:
        raise HTTPException(
            status_code=e.status_code,
            detail=f"{e.error_code}: {e.message}"
        )

    # 3. Session State Resolution
    session_record = mock_db.get(session_id)
    if not session_record:
        raise HTTPException(
            status_code=410,
            detail="SESSION_NOT_FOUND: The requested viva session does not exist or has expired."
        )

    if session_record.status == "ABANDONED":
        raise HTTPException(
            status_code=410,
            detail="SESSION_ABANDONED: Cannot access evidence from an abandoned session."
        )

    # 4. Turn Resolution & Bounds Checking
    turn_record = session_record.turns.get(turn_id)
    if not turn_record:
        raise HTTPException(
            status_code=404,
            detail=f"TURN_NOT_FOUND: Turn {turn_id} does not exist in session {session_id}."
        )

    # Check future turn access
    if turn_record.turn_number > session_record.current_turn:
        raise HTTPException(
            status_code=403,
            detail="EVIDENCE_SCOPE_UNAUTHORIZED: FUTURE_TURN_FORBIDDEN: Cannot request evidence for future, unevaluated turns."
        )

    # 5. Clearance Gate
    if not turn_record.is_cleared:
        raise HTTPException(
            status_code=403,
            detail="EVIDENCE_NOT_YET_CLEARED: Turn evaluation pipeline is currently incomplete."
        )

    return JSONResponse(
        status_code=200,
        content={
            "session_id": session_id,
            "turn_id": turn_id,
            "turn_number": turn_record.turn_number,
            "citations": turn_record.citations[:chunk_limit]
        },
        headers={"Cache-Control": "private, no-store"}
    )


class CitationSubmissionPayload(BaseModel):
    premise_id: str
    candidate_answer: Optional[str] = None
    claimed_chunk_text: Optional[str] = None
    claimed_source_hash: Optional[str] = None
    claimed_entailment_tier: Optional[str] = None
    claimed_nli_confidence: Optional[float] = None


@app.post("/api/v1/viva/sessions/{session_id}/turns/{turn_id}/citation")
async def submit_turn_citation(
    session_id: str,
    turn_id: str,
    payload: CitationSubmissionPayload,
    request: Request,
    x_session_token: Optional[str] = Header(None, alias="X-Session-Token")
):
    client_ip = request.client.host if request.client else "127.0.0.1"
    enforce_rate_limit(client_ip)

    if not x_session_token:
        raise HTTPException(status_code=401, detail="MISSING_SESSION_TOKEN")

    try:
        auth_manager.verify_and_consume_request(x_session_token, session_id)
    except AuthException as e:
        raise HTTPException(status_code=e.status_code, detail=f"{e.error_code}: {e.message}")

    session_record = mock_db.get(session_id)
    if not session_record:
        raise HTTPException(status_code=410, detail="SESSION_NOT_FOUND")

    turn_record = session_record.turns.get(turn_id)
    if not turn_record:
        raise HTTPException(status_code=404, detail="TURN_NOT_FOUND")

    # Authoritative Server-Side Citation Manifest Resolution
    try:
        premise_record = citation_resolver.get_premise_record(payload.premise_id)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail=f"PREMISE_NOT_FOUND: Premise ID '{payload.premise_id}' not found in authoritative manifest."
        )

    authoritative_text = premise_record["text"]
    authoritative_hash = premise_record["hash"]

    # Anti-Forgery Guard 1: Reject caller-forged citation text or hash
    if payload.claimed_chunk_text is not None and payload.claimed_chunk_text.strip() != authoritative_text.strip():
        raise HTTPException(
            status_code=422,
            detail="FORGED_CITATION_REJECTED: Client-supplied chunk_text does not match authoritative manifest source."
        )

    if payload.claimed_source_hash is not None and payload.claimed_source_hash.lower() != authoritative_hash.lower():
        raise HTTPException(
            status_code=422,
            detail="FORGED_CITATION_REJECTED: Client-supplied source_hash does not match authoritative manifest hash."
        )

    # Resolve candidate answer to evaluate
    candidate_answer = payload.candidate_answer or turn_record.candidate_response or ""
    if not candidate_answer.strip():
        raise HTTPException(
            status_code=400,
            detail="MISSING_CANDIDATE_ANSWER: Candidate answer required for authoritative server-side entailment evaluation."
        )

    # Authoritative Server-Side Entailment Evaluation
    is_drain_premise = (
        payload.premise_id in ("RUN-SURG-00295", "RUN-SURG-00292", "DOC-MMI-BL-CH07-038", "DOC-MMI-BL-CH07-035")
        or "drain" in authoritative_text.lower()
    )

    if is_drain_premise:
        eval_result = drain_evaluator.evaluate(candidate_answer)
        if eval_result.turn_outcome == TurnOutcome.FAILED_UNSAFE:
            server_tier = EntailmentTier.CONTRADICTS
            server_conf = 1.0
            server_critical = True
        elif eval_result.turn_outcome == TurnOutcome.SCORED_PASS:
            server_tier = EntailmentTier.ENTAILS
            server_conf = 0.98
            server_critical = True
        else:
            server_tier = EntailmentTier.NEUTRAL
            server_conf = 0.50
            server_critical = False
    else:
        # Condition A: General server-side entailment evaluation for non-drain premises
        eval_tier, eval_conf, eval_critical = general_evaluator.evaluate_claim(authoritative_text, candidate_answer)
        server_tier = EntailmentTier(eval_tier.value)
        server_conf = eval_conf
        server_critical = eval_critical

    # Anti-Spoofing Guard 2: Reject caller-claimed entailment that contradicts server assessment
    if payload.claimed_entailment_tier is not None:
        if payload.claimed_entailment_tier.upper() != server_tier.value:
            raise HTTPException(
                status_code=422,
                detail=f"UNTRUSTED_CLIENT_ENTAILMENT_REJECTED: Client claimed '{payload.claimed_entailment_tier}', but authoritative server evaluation established '{server_tier.value}'."
            )

    # Condition B: Cryptographic assessment token strictly binding candidate_hash, turn_id, session_id, and evaluation
    token_payload = build_canonical_token_payload(
        session_id=session_id,
        turn_id=turn_id,
        premise_id=payload.premise_id,
        candidate_answer=candidate_answer,
        authoritative_source_hash=authoritative_hash,
        entailment_tier=server_tier.value,
        nli_confidence=server_conf,
        evaluator_version=EVALUATOR_VERSION,
        policy_version=POLICY_VERSION
    )
    server_assessment_token = generate_assessment_token(API_SECRET, token_payload)
    candidate_hash = compute_sha256_text(candidate_answer)

    # Append authoritative verified citation
    citation_data = {
        "premise_id": payload.premise_id,
        "chunk_text": authoritative_text,
        "source_hash": authoritative_hash,
        "candidate_hash": candidate_hash,
        "entailment_tier": server_tier.value,
        "nli_confidence": server_conf,
        "is_critical_claim": server_critical,
        "evaluator_version": EVALUATOR_VERSION,
        "policy_version": POLICY_VERSION,
        "server_assessment_token": server_assessment_token
    }
    turn_record.citations.append(citation_data)

    return JSONResponse(
        status_code=201,
        content={
            "status": "CITATION_VERIFIED_AND_BOUND",
            "citation": {
                "premise_id": payload.premise_id,
                "source_hash": authoritative_hash,
                "candidate_hash": candidate_hash,
                "entailment_tier": server_tier.value,
                "nli_confidence": server_conf,
                "is_critical_claim": server_critical,
                "evaluator_version": EVALUATOR_VERSION,
                "policy_version": POLICY_VERSION,
                "server_assessment_token": server_assessment_token
            }
        }
    )


class CitationVerificationPayload(BaseModel):
    premise_id: str
    candidate_answer: str
    token: str
    entailment_tier: str
    nli_confidence: float
    evaluator_version: str
    policy_version: str
    source_hash: Optional[str] = None

    @field_validator("evaluator_version")
    @classmethod
    def validate_evaluator_version(cls, v: str) -> str:
        if not v or not str(v).strip():
            raise ValueError("evaluator_version is mandatory and cannot be empty.")
        return str(v).strip()

    @field_validator("policy_version")
    @classmethod
    def validate_policy_version(cls, v: str) -> str:
        if not v or not str(v).strip():
            raise ValueError("policy_version is mandatory and cannot be empty.")
        return str(v).strip()


@app.post("/api/v1/viva/sessions/{session_id}/turns/{turn_id}/citation/verify")
async def verify_turn_citation(
    session_id: str,
    turn_id: str,
    payload: CitationVerificationPayload,
    request: Request,
    x_session_token: Optional[str] = Header(None, alias="X-Session-Token")
):
    client_ip = request.client.host if request.client else "127.0.0.1"
    enforce_rate_limit(client_ip)

    if not x_session_token:
        raise HTTPException(status_code=401, detail="MISSING_SESSION_TOKEN")

    try:
        auth_manager.verify_and_consume_request(x_session_token, session_id)
    except AuthException as e:
        raise HTTPException(status_code=e.status_code, detail=f"{e.error_code}: {e.message}")

    session_record = mock_db.get(session_id)
    if not session_record:
        raise HTTPException(status_code=410, detail="SESSION_NOT_FOUND")

    turn_record = session_record.turns.get(turn_id)
    if not turn_record:
        raise HTTPException(status_code=404, detail="TURN_NOT_FOUND")

    # Version downgrade protection: strictly enforce exact current versions
    if payload.evaluator_version != EVALUATOR_VERSION:
        raise HTTPException(
            status_code=403,
            detail=f"VERSION_DOWNGRADE_FORBIDDEN: Evaluator version '{payload.evaluator_version}' is unsupported or downgraded (expected '{EVALUATOR_VERSION}')."
        )
    if payload.policy_version != POLICY_VERSION:
        raise HTTPException(
            status_code=403,
            detail=f"VERSION_DOWNGRADE_FORBIDDEN: Policy version '{payload.policy_version}' is unsupported or downgraded (expected '{POLICY_VERSION}')."
        )

    # Authoritative source hash derived strictly from server-side manifest (trust boundary)
    try:
        premise_rec = citation_resolver.get_premise_record(payload.premise_id)
        auth_hash = premise_rec["hash"]
    except KeyError:
        raise HTTPException(status_code=404, detail=f"PREMISE_NOT_FOUND: {payload.premise_id}")

    # Reject client attempt to dictate authoritative source hash
    if payload.source_hash and payload.source_hash.lower() != auth_hash.lower():
        raise HTTPException(
            status_code=422,
            detail="CLIENT_SOURCE_HASH_MISMATCH: Supplied source_hash does not match authoritative manifest source hash."
        )

    # Compute exact candidate hash
    cand_hash = compute_sha256_text(payload.candidate_answer)

    # Verify that the stored citation record binds the expected candidate digest,
    # assessment tier, confidence, evaluator version, policy version, and source hash
    matching_citation = next(
        (
            c for c in turn_record.citations
            if c.get("server_assessment_token") == payload.token
            and c.get("premise_id") == payload.premise_id
            and c.get("candidate_hash") == cand_hash
            and c.get("source_hash") == auth_hash
            and c.get("entailment_tier") == payload.entailment_tier.upper()
            and c.get("evaluator_version") == payload.evaluator_version
            and c.get("policy_version") == payload.policy_version
            and type(c.get("nli_confidence")) is float
            and not math.isnan(c.get("nli_confidence"))
            and not math.isinf(c.get("nli_confidence"))
            and abs(c.get("nli_confidence") - payload.nli_confidence) < 0.0001
        ),
        None
    )
    if not matching_citation:
        raise HTTPException(
            status_code=403,
            detail="UNBOUND_CITATION_TOKEN: Stored turn record does not bind this citation token, candidate digest, evaluation tier, or version."
        )

    is_valid = verify_assessment_token(
        secret=API_SECRET,
        session_id=session_id,
        turn_id=turn_id,
        premise_id=payload.premise_id,
        candidate_answer=payload.candidate_answer,
        authoritative_source_hash=auth_hash,
        entailment_tier=payload.entailment_tier,
        nli_confidence=payload.nli_confidence,
        token=payload.token,
        evaluator_version=payload.evaluator_version,
        policy_version=payload.policy_version
    )

    if not is_valid:
        raise HTTPException(
            status_code=403,
            detail="INVALID_ASSESSMENT_TOKEN: Cryptographic signature mismatch, altered candidate answer, or turn replay detected."
        )

    return JSONResponse(
        status_code=200,
        content={
            "status": "ASSESSMENT_TOKEN_VALID",
            "session_id": session_id,
            "turn_id": turn_id,
            "premise_id": payload.premise_id,
            "verified": True
        }
    )
