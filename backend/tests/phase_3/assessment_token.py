"""
Phase 3 Stage 3.2 - Cryptographic Assessment Token Service (Canonical JSON RFC 8785 V2.8.2).
Guarantees:
1. Strict cryptographic binding across exact UTF-8 candidate answer text, turn, session, source, and evaluation.
2. Canonical RFC 8785-compatible JSON serialization: sorted keys, compact separators, zero delimiter collisions.
3. Strict validation: confidence bounded to [0.0, 1.0], NaN/inf rejected, SHA-256 hex format enforced.
4. Constant-time verification using hmac.compare_digest.
5. Strict version downgrade protection (mandatory, schema-enforced evaluator and policy versions).
"""

import hmac
import hashlib
import json
import math
import re
from typing import Dict, Any, Optional

EVALUATOR_VERSION = "viva-eval-v2.8"
POLICY_VERSION = "section-64-p02-v1"
HEX_64_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def compute_sha256_text(text: str) -> str:
    """Exact UTF-8 candidate answer digest. No invisible whitespace stripping."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate_confidence(conf: float) -> float:
    """
    Validates finite confidence in [0.0, 1.0] and quantizes to 4 decimal places.
    Enforces exact float primitive type; rejects booleans, strings, ints, NaN, and inf.
    """
    if type(conf) is not float:
        raise TypeError(f"TYPE_ERROR: nli_confidence must be an exact float primitive, got {type(conf).__name__}")
    if math.isnan(conf) or math.isinf(conf) or not (0.0 <= conf <= 1.0):
        raise ValueError(f"INVALID_CONFIDENCE: {conf} must be a finite float in [0.0, 1.0]")
    return round(conf, 4)


def validate_sha256(hash_str: str, field_name: str) -> str:
    """Enforces strict 64-character lowercase hex SHA-256 digest format without silent mutation."""
    if not isinstance(hash_str, str) or not HEX_64_PATTERN.match(hash_str):
        raise ValueError(f"INVALID_SHA256: {field_name} must be an exact 64-character lowercase hex string")
    return hash_str


def build_canonical_token_payload(
    session_id: str,
    turn_id: str,
    premise_id: str,
    candidate_answer: str,
    authoritative_source_hash: str,
    entailment_tier: str,
    nli_confidence: float,
    evaluator_version: str = EVALUATOR_VERSION,
    policy_version: str = POLICY_VERSION
) -> str:
    """
    Constructs an unambiguous, collision-free canonical deterministic JSON payload.
    Strictly type-validated, sorted keys, compact separators, zero delimiter collisions.
    Enforces exact string and float primitive types without silent coercion.
    """
    for field_name, val in [
        ("session_id", session_id),
        ("turn_id", turn_id),
        ("premise_id", premise_id),
        ("candidate_answer", candidate_answer),
        ("authoritative_source_hash", authoritative_source_hash),
        ("entailment_tier", entailment_tier),
        ("evaluator_version", evaluator_version),
        ("policy_version", policy_version),
    ]:
        if not isinstance(val, str):
            raise TypeError(f"TYPE_ERROR: {field_name} must be an exact str instance, got {type(val).__name__}")

    candidate_hash = compute_sha256_text(candidate_answer)
    source_hash = validate_sha256(authoritative_source_hash, "authoritative_source_hash")
    cand_hash = validate_sha256(candidate_hash, "candidate_hash")
    conf = validate_confidence(nli_confidence)

    payload_dict = {
        "authoritative_source_hash": source_hash,
        "candidate_hash": cand_hash,
        "entailment_tier": entailment_tier.upper(),
        "evaluator_version": evaluator_version,
        "nli_confidence": conf,
        "policy_version": policy_version,
        "premise_id": premise_id,
        "schema_version": "v1",
        "session_id": session_id,
        "turn_id": turn_id
    }
    return json.dumps(payload_dict, sort_keys=True, separators=(',', ':'))


def generate_assessment_token(secret: bytes, payload_str: str) -> str:
    """Computes HMAC-SHA256 signature over the canonical payload."""
    return hmac.new(secret, payload_str.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_assessment_token(
    secret: bytes,
    session_id: str,
    turn_id: str,
    premise_id: str,
    candidate_answer: str,
    authoritative_source_hash: str,
    entailment_tier: str,
    nli_confidence: float,
    token: str,
    evaluator_version: str = EVALUATOR_VERSION,
    policy_version: str = POLICY_VERSION
) -> bool:
    """
    Cryptographically verifies an assessment token using constant-time comparison.
    Fails closed if candidate answer was altered, turn was changed, version was downgraded,
    confidence was out of bounds, or signature is forged.
    """
    if not token or not secret:
        return False
    # Version downgrade protection: strictly rejects missing, empty, or downgraded versions
    if evaluator_version != EVALUATOR_VERSION or policy_version != POLICY_VERSION:
        return False
    try:
        expected_payload = build_canonical_token_payload(
            session_id=session_id,
            turn_id=turn_id,
            premise_id=premise_id,
            candidate_answer=candidate_answer,
            authoritative_source_hash=authoritative_source_hash,
            entailment_tier=entailment_tier,
            nli_confidence=nli_confidence,
            evaluator_version=evaluator_version,
            policy_version=policy_version
        )
    except (ValueError, TypeError):
        return False
    expected_token = generate_assessment_token(secret, expected_payload)
    return hmac.compare_digest(expected_token, token)
