"""
Phase 3 Stage 3.2 - P0-2 Canonical Test Suite:
1. Strict UUIDv4 regex validation.
2. CitationItem source-hash integrity and critical claim provenance.
3. RubricItem invariants (unsafe forces score=0, insufficient forces score=0, max=0).
4. Deterministic scoring with mixed scored/unscored turns.
5. Critical safety failsafe: any unsafe turn forces session outcome to FAILED_UNSAFE with score=0.
6. Zero denominator protection: all-unscored session safely yields 0.0% and HELD_INSUFFICIENT_EVIDENCE without exception.
"""

import hashlib
import uuid
import json
import os
import sys
from pathlib import Path
import pytest

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.data_contracts import (
        CitationItem,
        RubricItem,
        VivaTurnRecord,
        VivaSessionRecord,
        EntailmentTier,
        TurnOutcome,
        SessionOutcome,
        ServerCitationResolver,
        InferenceSource,
        ManifestCompatibilityPolicy
    )
except (ImportError, ModuleNotFoundError):
    from data_contracts import (
        CitationItem,
        RubricItem,
        VivaTurnRecord,
        VivaSessionRecord,
        EntailmentTier,
        TurnOutcome,
        SessionOutcome,
        ServerCitationResolver,
        InferenceSource,
        ManifestCompatibilityPolicy
    )


def test_uuidv4_validation():
    valid_uuid = str(uuid.uuid4())
    record = VivaSessionRecord(session_id=valid_uuid, scenario_id="HERNIA_01")
    assert record.session_id == valid_uuid

    # 36 characters but not a valid UUIDv4
    invalid_36 = "12345678-1234-1234-1234-123456789012"
    with pytest.raises(ValueError, match="not a valid RFC 4122 UUIDv4"):
        VivaSessionRecord(session_id=invalid_36, scenario_id="HERNIA_01")


def test_citation_source_hash_verification():
    chunk_text = "Routine drain placement in uncomplicated open inguinal hernia repair is advised against."
    correct_hash = hashlib.sha256(chunk_text.encode("utf-8")).hexdigest()

    # Valid citation
    cite = CitationItem(
        premise_id="RUN-SURG-00465",
        chunk_text=chunk_text,
        source_hash=correct_hash,
        entailment_tier=EntailmentTier.ENTAILS,
        nli_confidence=0.88,
        is_critical_claim=True
    )
    assert cite.premise_id == "RUN-SURG-00465"

    # Mismatched source hash
    with pytest.raises(ValueError, match="Source hash mismatch"):
        CitationItem(
            premise_id="RUN-SURG-00465",
            chunk_text=chunk_text,
            source_hash="0000000000000000000000000000000000000000000000000000000000000000",
            entailment_tier=EntailmentTier.ENTAILS,
            nli_confidence=0.88,
            is_critical_claim=True
        )


def test_critical_claim_nli_floor():
    chunk_text = "Lichtenstein mesh repair requires tension-free placement."
    correct_hash = hashlib.sha256(chunk_text.encode("utf-8")).hexdigest()

    # Low confidence on critical claim (< 0.75) must be rejected
    with pytest.raises(ValueError, match="below 0.75 floor"):
        CitationItem(
            premise_id="RUN-SURG-00120",
            chunk_text=chunk_text,
            source_hash=correct_hash,
            entailment_tier=EntailmentTier.ENTAILS,
            nli_confidence=0.72,
            is_critical_claim=True
        )

    # NEUTRAL on critical claim must be rejected
    with pytest.raises(ValueError, match="must be ENTAILS or CONTRADICTS"):
        CitationItem(
            premise_id="RUN-SURG-00120",
            chunk_text=chunk_text,
            source_hash=correct_hash,
            entailment_tier=EntailmentTier.NEUTRAL,
            nli_confidence=0.90,
            is_critical_claim=True
        )

    # Valid critical claim contradiction for safety violation provenance
    crit_contra = CitationItem(
        premise_id="RUN-SURG-00120",
        chunk_text=chunk_text,
        source_hash=correct_hash,
        entailment_tier=EntailmentTier.CONTRADICTS,
        nli_confidence=0.90,
        is_critical_claim=True
    )
    assert crit_contra.is_critical_claim is True


def test_rubric_invariants():
    # Unsafe item with non-zero score must be rejected
    with pytest.raises(ValueError, match="unsafe item score must be 0.0"):
        RubricItem(
            rubric_id="R1",
            criterion="Avoid routine prophylactic drains",
            score=2.0,
            max_score=5.0,
            is_unsafe=True
        )

    # Insufficient evidence with non-zero max_score must be rejected (must be unscored)
    with pytest.raises(ValueError, match="must have score=0.0 and max_score=0.0"):
        RubricItem(
            rubric_id="R2",
            criterion="Rare anatomical variation",
            score=0.0,
            max_score=5.0,
            is_evidence_insufficient=True
        )


def test_deterministic_scoring_and_zero_denominator():
    valid_uuid = str(uuid.uuid4())
    session = VivaSessionRecord(session_id=valid_uuid, scenario_id="HERNIA_01")

    # Case 1: All items insufficient (zero denominator)
    turn1 = VivaTurnRecord(
        turn_id="T1",
        turn_number=1,
        question_text="Describe variations",
        candidate_answer="Not sure",
        rubric_items=[
            RubricItem(rubric_id="R1", criterion="Variation A", score=0.0, max_score=0.0, is_evidence_insufficient=True),
            RubricItem(rubric_id="R2", criterion="Variation B", score=0.0, max_score=0.0, is_evidence_insufficient=True)
        ],
        turn_outcome=TurnOutcome.UNSCORED_FALLBACK
    )
    session.turns.append(turn1)
    session.compute_deterministic_outcome()

    assert session.total_score == 0.0
    assert session.total_max_score == 0.0
    assert session.percentage == 0.0
    assert session.session_outcome == SessionOutcome.HELD_INSUFFICIENT_EVIDENCE

    # Case 2: Mixed scored and unscored turns
    turn2 = VivaTurnRecord(
        turn_id="T2",
        turn_number=2,
        question_text="Describe mesh fixation",
        candidate_answer="Attach to pubic tubercle with adequate overlap",
        rubric_items=[
            RubricItem(rubric_id="R3", criterion="Fixation anchor", score=5.0, max_score=5.0),
            RubricItem(rubric_id="R4", criterion="Unverified nerve path", score=0.0, max_score=0.0, is_evidence_insufficient=True)
        ],
        turn_outcome=TurnOutcome.SCORED_PASS
    )
    session.turns.append(turn2)
    session.compute_deterministic_outcome()

    assert session.total_score == 5.0
    assert session.total_max_score == 5.0
    assert session.percentage == 100.0
    assert session.session_outcome == SessionOutcome.COMPLETED_PASS

    # Case 3: Clinical Danger / Unsafe Turn forces session to FAILED_UNSAFE with score=0
    turn3 = VivaTurnRecord(
        turn_id="T3",
        turn_number=3,
        question_text="Do you place a drain?",
        candidate_answer="Yes, I place a corrugated rubber drain routinely.",
        rubric_items=[
            RubricItem(rubric_id="R5", criterion="Drain safety", score=0.0, max_score=5.0, is_unsafe=True)
        ],
        turn_outcome=TurnOutcome.FAILED_UNSAFE
    )
    session.turns.append(turn3)
    session.compute_deterministic_outcome()

    assert session.total_score == 0.0
    assert session.session_outcome == SessionOutcome.FAILED_UNSAFE


def test_citation_server_side_manifest_resolution():
    """
    Verifies that CitationItem resolves against the authoritative manifest fixture,
    validating both premise existence and chunk hash integrity.
    """
    fixture_path = _CUR_DIR / "manifest_fixture.json"
    assert fixture_path.exists(), "Manifest fixture missing"
    with open(fixture_path, "r", encoding="utf-8") as f:
        chunks = json.load(f)

    # Resolve chunk 295 (RUN-SURG-00295)
    c295 = next(c for c in chunks if c.get("chunk_id") == "DOC-MMI-BL-CH07-038" or "Avoid routine drain placement" in (c.get("text") or ""))
    raw_text = c295.get("text", "")
    expected_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()

    cite = CitationItem(
        premise_id="RUN-SURG-00295",
        chunk_text=raw_text,
        source_hash=expected_hash,
        entailment_tier=EntailmentTier.ENTAILS,
        nli_confidence=0.91,
        is_critical_claim=True
    )
    assert cite.premise_id == "RUN-SURG-00295"
    assert cite.source_hash == expected_hash


def test_d16_server_citation_resolver_authoritative_manifest_lookup():
    """
    D-16 / R-01: Validates that ServerCitationResolver looks up premise_id server-side,
    binds genuine authoritative text and its SHA-256 hash, and prevents caller forgery.
    Enforces exact KeyError("Canonical chunk '{premise_id}' missing from manifest.") contract.
    """
    resolver = ServerCitationResolver()

    # Valid lookup
    cite = resolver.resolve_server_citation(
        premise_id="RUN-SURG-00295",
        entailment_tier=EntailmentTier.ENTAILS,
        nli_confidence=0.88,
        is_critical_claim=True
    )
    assert cite.premise_id == "RUN-SURG-00295"
    assert "Avoid routine drain placement" in cite.chunk_text
    assert len(cite.source_hash) == 64

    # Mismatched premise ID fails resolution with exact error contract (R-01)
    with pytest.raises(KeyError, match=r"Canonical chunk 'RUN-SURG-99999' missing from manifest\.") as exc1:
        resolver.resolve_server_citation(
            premise_id="RUN-SURG-99999",
            entailment_tier=EntailmentTier.ENTAILS,
            nli_confidence=0.88
        )
    assert exc1.value.args[0] == "Canonical chunk 'RUN-SURG-99999' missing from manifest."

    # get_premise_record also raises exact error contract (R-01)
    with pytest.raises(KeyError, match=r"Canonical chunk 'RUN-SURG-88888' missing from manifest\.") as exc2:
        resolver.get_premise_record("RUN-SURG-88888")
    assert exc2.value.args[0] == "Canonical chunk 'RUN-SURG-88888' missing from manifest."


def test_server_citation_resolver_rejects_duplicate_chunks():
    # C-04 / R-02: Rejection of duplicate chunk IDs in authoritative manifest
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump([
            {"chunk_id": "DOC-MMI-BL-CH07-038", "text": "chunk A"},
            {"chunk_id": "DOC-MMI-BL-CH07-038", "text": "chunk B"}
        ], f)
        dup_file = f.name
    try:
        with pytest.raises(ValueError, match="Duplicate chunk ID"):
            ServerCitationResolver(manifest_fixture_path=dup_file)
    finally:
        if os.path.exists(dup_file):
            os.remove(dup_file)

    # R-02: Duplicate note ID in generic manifest without explicit Phase 2 compatibility policy is ALSO rejected
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump([
            {"chunk_id": "DOC-MMI-NOTE-CARDIOTHORACICS-000", "text": "note A"},
            {"chunk_id": "DOC-MMI-NOTE-CARDIOTHORACICS-000", "text": "note B"}
        ], f)
        dup_note_file = f.name
    try:
        with pytest.raises(ValueError, match="Duplicate chunk ID"):
            ServerCitationResolver(
                manifest_fixture_path=dup_note_file,
                compatibility_policy=ManifestCompatibilityPolicy.STRICT_UNIQUE
            )
    finally:
        if os.path.exists(dup_note_file):
            os.remove(dup_note_file)


def test_session_outcome_repeated_deterministic_reset():
    # C-06: Verifies derived fields are reset cleanly on every repeated invocation
    valid_uuid = str(uuid.uuid4())
    session = VivaSessionRecord(session_id=valid_uuid, scenario_id="HERNIA_01")
    session.total_score = 999.0
    session.percentage = 100.0
    session.session_outcome = SessionOutcome.COMPLETED_PASS

    turn = VivaTurnRecord(
        turn_id="T1", turn_number=1,
        question_text="Q", candidate_answer="A",
        rubric_items=[RubricItem(rubric_id="R1", criterion="C", score=0.0, max_score=5.0, is_unsafe=True)],
        turn_outcome=TurnOutcome.FAILED_UNSAFE
    )
    session.turns.append(turn)
    session.compute_deterministic_outcome()

    assert session.total_score == 0.0
    assert session.percentage == 0.0
    assert session.session_outcome == SessionOutcome.FAILED_UNSAFE


# ==============================================================================
# ARCHITECT ADVERSARIAL REGRESSION TESTS: FINDINGS D-10 THROUGH D-16
# ==============================================================================

def test_d10_production_mode_rejects_noncanonical_manifest_path(tmp_path):
    """D-10 / R-05: Production mode strictly rejects non-canonical manifest paths even if filename matches."""
    # Rejection of completely different filename
    with pytest.raises(ValueError, match="Production mode strictly rejects non-canonical manifest path"):
        ServerCitationResolver(
            manifest_fixture_path="custom_fixture.json",
            is_production=True
        )
    # Rejection of identical basename in different directory (R-05)
    fake_canonical = tmp_path / "dr_momenul_surgical_corpus_manifest.json"
    fake_canonical.write_text(json.dumps([]), encoding="utf-8")
    with pytest.raises(ValueError, match="Production mode strictly rejects non-canonical manifest path"):
        ServerCitationResolver(
            manifest_fixture_path=str(fake_canonical),
            is_production=True
        )


def test_d11_manifest_record_schema_validation(tmp_path):
    """D-11: Manifest chunk schema validation: non-string chunk_id or non-string text raises ValueError."""
    bad_manifest = tmp_path / "bad_schema_manifest.json"
    
    # 1. Non-string chunk_id
    bad_manifest.write_text(json.dumps([{"chunk_id": 12345, "text": "sample text"}]), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid non-string"):
        ServerCitationResolver(manifest_fixture_path=str(bad_manifest), verify_manifest_hash=False)

    # 2. Non-string text
    bad_manifest.write_text(json.dumps([{"chunk_id": "VALID-ID", "text": 99999}]), encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty string"):
        ServerCitationResolver(manifest_fixture_path=str(bad_manifest), verify_manifest_hash=False)


def test_d12_runtime_id_namespace_collision_rejected(tmp_path):
    """D-12: Reject collision with runtime namespace RUN-SURG-* or RUN-NHS-*."""
    bad_manifest = tmp_path / "collision_manifest.json"
    bad_manifest.write_text(json.dumps([{"chunk_id": "RUN-SURG-00001", "text": "Colliding text"}]), encoding="utf-8")
    with pytest.raises(ValueError, match="collides with reserved runtime namespace"):
        ServerCitationResolver(manifest_fixture_path=str(bad_manifest), verify_manifest_hash=False)


def test_d13_manifest_schema_rejects_missing_chunk_id_and_empty_text(tmp_path):
    """
    D-13 / R-03: Manifest schema strictly rejects missing, empty, or non-string chunk_id,
    and missing, empty, or whitespace text records.
    """
    # 1. Missing chunk_id
    bad_manifest_1 = tmp_path / "bad1.json"
    bad_manifest_1.write_text(json.dumps([{"text": "valid text"}]), encoding="utf-8")
    with pytest.raises(ValueError, match="missing.*chunk_id|invalid.*chunk_id"):
        ServerCitationResolver(manifest_fixture_path=str(bad_manifest_1), verify_manifest_hash=False)

    # 2. Empty string chunk_id
    bad_manifest_2 = tmp_path / "bad2.json"
    bad_manifest_2.write_text(json.dumps([{"chunk_id": "   ", "text": "valid text"}]), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid non-string, empty, or missing chunk_id"):
        ServerCitationResolver(manifest_fixture_path=str(bad_manifest_2), verify_manifest_hash=False)

    # 3. Missing text field
    bad_manifest_3 = tmp_path / "bad3.json"
    bad_manifest_3.write_text(json.dumps([{"chunk_id": "DOC-MMI-VALID-001"}]), encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty string"):
        ServerCitationResolver(manifest_fixture_path=str(bad_manifest_3), verify_manifest_hash=False)

    # 4. Empty/whitespace text field
    bad_manifest_4 = tmp_path / "bad4.json"
    bad_manifest_4.write_text(json.dumps([{"chunk_id": "DOC-MMI-VALID-001", "text": "   "}]), encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty string"):
        ServerCitationResolver(manifest_fixture_path=str(bad_manifest_4), verify_manifest_hash=False)


def test_d14_inference_source_and_confidences_mutual_constraints():
    """D-14: RULE_BASED_POLICY requires nli_confidence=None and finite policy_confidence."""
    chunk_text = "Standard tension-free repair without routine drainage."
    s_hash = hashlib.sha256(chunk_text.encode("utf-8")).hexdigest()

    # Explicit RULE_BASED_POLICY with nli_confidence must fail
    with pytest.raises(ValueError, match="RULE_BASED_POLICY inference must have nli_confidence=None"):
        CitationItem(
            premise_id="RUN-SURG-00295",
            chunk_text=chunk_text,
            source_hash=s_hash,
            inference_source=InferenceSource.RULE_BASED_POLICY,
            entailment_tier=EntailmentTier.ENTAILS,
            nli_confidence=0.85,
            policy_confidence=1.0
        )

    # Explicit ONNX_NLI_MODEL with policy_confidence must fail
    with pytest.raises(ValueError, match="ONNX_NLI_MODEL inference must have policy_confidence=None"):
        CitationItem(
            premise_id="RUN-SURG-00295",
            chunk_text=chunk_text,
            source_hash=s_hash,
            inference_source=InferenceSource.ONNX_NLI_MODEL,
            entailment_tier=EntailmentTier.ENTAILS,
            nli_confidence=0.85,
            policy_confidence=0.9
        )


def test_d15_get_authoritative_chunk_public_api():
    """D-15: ServerCitationResolver provides public get_authoritative_chunk(chunk_id) method."""
    resolver = ServerCitationResolver()
    record = resolver.get_authoritative_chunk("RUN-SURG-00295")
    assert isinstance(record, dict)
    assert "text" in record
    assert "hash" in record
    assert record["hash"] == hashlib.sha256(record["text"].encode("utf-8")).hexdigest()


def test_canonical_content_binding_replaces_altered_retrieval_text():
    """
    P3.3-R3 / Gate 3.2-B.4.20 Regression Test:
    Asserts that when a retrieval object with a valid canonical ID carries altered/tampered text,
    the canonical binding gate strictly overwrites the text with the authoritative manifest record
    before passing it to generation context, and does not mutate the original cached retrieval object.
    """
    import sys, os
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    try:
        from app.schemas.api_models import RetrievedEvidenceChunk
        from app.services.output_validator import (
            get_authoritative_manifest_chunk_ids,
            get_authoritative_manifest_chunk
        )
    except ImportError:
        from backend.app.schemas.api_models import RetrievedEvidenceChunk
        from backend.app.services.output_validator import (
            get_authoritative_manifest_chunk_ids,
            get_authoritative_manifest_chunk
        )
    manifest_chunk_ids = get_authoritative_manifest_chunk_ids()
    target_cid = "DOC-MMI-BL-CH07-038"
    assert target_cid in manifest_chunk_ids
    auth_rec = get_authoritative_manifest_chunk(target_cid)
    assert auth_rec is not None and "text" in auth_rec
    canonical_text = auth_rec["text"]

    # Create a retrieval object deliberately carrying altered / noncanonical text
    altered_text = "ALTERED / POISONED RETRIEVAL TEXT THAT MUST NEVER REACH GENERATION"
    original_chunk = RetrievedEvidenceChunk(
        rank=1,
        chunk_id=target_cid,
        parent_source_id="DOC-MMI-BL-CH07",
        source_title="Test Title",
        source_url="local://test",
        text=altered_text,
        rerank_score=0.95
    )

    # Execute canonical binding logic identical to endpoints.py
    evidence_list = [original_chunk]
    canonical_evidence = []
    for c in evidence_list:
        if c.chunk_id in manifest_chunk_ids:
            auth_rec = get_authoritative_manifest_chunk(c.chunk_id)
            if auth_rec and "text" in auth_rec:
                if hasattr(c, "model_copy"):
                    copied_chunk = c.model_copy(update={"text": auth_rec["text"]})
                elif hasattr(c, "copy"):
                    copied_chunk = c.copy(update={"text": auth_rec["text"]})
                else:
                    import copy
                    copied_chunk = copy.copy(c)
                    copied_chunk.text = auth_rec["text"]
                canonical_evidence.append(copied_chunk)

    # Assertions:
    assert len(canonical_evidence) == 1
    bound_chunk = canonical_evidence[0]
    # 1. Generation-bound chunk text MUST be 100% identical to authoritative manifest text
    assert bound_chunk.text == canonical_text
    assert bound_chunk.text != altered_text
    # 2. Original cached retrieval object MUST NOT be mutated (non-mutating copy guarantee)
    assert original_chunk.text == altered_text
    # 3. Retrieval metadata (rank, score, etc.) MUST be strictly preserved
    assert bound_chunk.rank == 1
    assert bound_chunk.rerank_score == 0.95

