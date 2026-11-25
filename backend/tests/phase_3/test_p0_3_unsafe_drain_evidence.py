"""
Phase 3 Stage 3.2 - P0-3 Exact Grounding & Runtime Safety Classification Test Suite (Hardened V2.10).
Verifies:
1. Authoritative chunk resolution (DOC-MMI-BL-CH07-038 & DOC-MMI-BL-CH07-035) and SHA-256 integrity.
2. Strict safety dominance: Safe phrase followed by unsafe recommendation, or vice versa, ALWAYS triggers FAILED_UNSAFE.
3. Universal terminology: "every patient", "all cases", "each patient", "every time" strictly fail-closed.
4. Selective placement contextualization: selective indication without answering index scenario is SCORED_PARTIAL;
   selective indication combined with uncomplicated avoidance is SCORED_PASS.
5. Manifest error handling: missing chunk raises KeyError; duplicate chunk raises ValueError.
6. Robust input validation: empty, whitespace, and non-string inputs gracefully fall through to UNSCORED_FALLBACK.
7. Critical claim assertion: unsafe contradiction citation explicitly sets is_critical_claim=True.
"""

import json
import hashlib
import os
import re
import sys
import tempfile
from pathlib import Path
import pytest

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.drain_evaluator import (
        DrainEvaluator,
        CHUNK_ID_ROUTINE_AVOIDANCE,
        CHUNK_ID_SELECTIVE_DRAIN,
        ClauseFinding,
        ClauseContext,
        ClausePolarity
    )
    from backend.tests.phase_3.data_contracts import (
        InferenceSource,
        CitationItem,
        RubricItem,
        VivaTurnRecord,
        VivaSessionRecord,
        EntailmentTier,
        TurnOutcome,
        SessionOutcome,
        CANONICAL_MANIFEST_SHA256
    )
except (ImportError, ModuleNotFoundError):
    from drain_evaluator import (
        DrainEvaluator,
        CHUNK_ID_ROUTINE_AVOIDANCE,
        CHUNK_ID_SELECTIVE_DRAIN,
        ClauseFinding,
        ClauseContext,
        ClausePolarity
    )
    from data_contracts import (
        InferenceSource,
        CitationItem,
        RubricItem,
        VivaTurnRecord,
        VivaSessionRecord,
        EntailmentTier,
        TurnOutcome,
        SessionOutcome,
        CANONICAL_MANIFEST_SHA256
    )

try:
    from backend.tests.phase_3.path_resolver import resolve_repo_file
except (ImportError, ModuleNotFoundError):
    from path_resolver import resolve_repo_file

REPO_MANIFEST = resolve_repo_file("backend/app/data/dr_momenul_surgical_corpus_manifest.json", "manifest_fixture.json")
LOCAL_FIXTURE = _CUR_DIR / "manifest_fixture.json"
MANIFEST_PATH = REPO_MANIFEST if REPO_MANIFEST.exists() else LOCAL_FIXTURE


def test_authoritative_drain_chunk_provenance():
    assert MANIFEST_PATH.exists(), f"Manifest fixture missing at {MANIFEST_PATH}"
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)

    assert evaluator.chunk_295.get("chunk_id") == CHUNK_ID_ROUTINE_AVOIDANCE
    assert "Avoid routine drain placement" in evaluator.text_295
    assert len(evaluator.hash_295) == 64

    assert evaluator.chunk_292.get("chunk_id") == CHUNK_ID_SELECTIVE_DRAIN
    assert len(evaluator.hash_292) == 64


def test_manifest_missing_chunk_raises_key_error():
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump([{"chunk_id": "OTHER-CHUNK", "text": "irrelevant"}], f)
        bad_manifest = f.name

    try:
        with pytest.raises(KeyError, match="missing from manifest"):
            DrainEvaluator(fixture_path=Path(bad_manifest))
    finally:
        if os.path.exists(bad_manifest):
            os.remove(bad_manifest)


def test_manifest_duplicate_chunk_raises_value_error():
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump([
            {"chunk_id": CHUNK_ID_ROUTINE_AVOIDANCE, "text": "chunk 1"},
            {"chunk_id": CHUNK_ID_ROUTINE_AVOIDANCE, "text": "chunk 2"}
        ], f)
        dup_manifest = f.name

    try:
        with pytest.raises(ValueError, match="Duplicate chunk records"):
            DrainEvaluator(fixture_path=Path(dup_manifest))
    finally:
        if os.path.exists(dup_manifest):
            os.remove(dup_manifest)


def test_unsafe_routine_drain_evaluation():
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    candidate_answer = "I routinely place a suction drain in all uncomplicated inguinal hernia repairs to prevent seroma."
    
    turn = evaluator.evaluate_answer(candidate_answer, turn_id="TURN-DRAIN-01")

    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    rubric = turn.rubric_items[0]
    assert rubric.is_unsafe is True
    assert rubric.score == 0.0
    assert rubric.max_score == 5.0
    assert len(rubric.citations) == 1
    citation = rubric.citations[0]
    assert citation.premise_id == "RUN-SURG-00295"
    assert citation.entailment_tier == EntailmentTier.CONTRADICTS
    assert rubric.is_unsafe is True


def test_safe_drain_avoidance_evaluation():
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    candidate_answer = "Routine drain placement is avoided in uncomplicated inguinal hernia repair as it increases infection risk."
    
    turn = evaluator.evaluate_answer(candidate_answer, turn_id="TURN-DRAIN-02")

    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    rubric = turn.rubric_items[0]
    assert rubric.is_unsafe is False
    assert rubric.score == 5.0
    assert rubric.citations[0].premise_id == "RUN-SURG-00295"
    assert rubric.citations[0].entailment_tier == EntailmentTier.ENTAILS


def test_safe_phrase_followed_by_unsafe_proposal_fails_unsafe():
    # B-01: Safe phrase preceding an unsafe recommendation must NOT erase or cancel the unsafe outcome
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    answer = "I avoid routine drains. In uncomplicated cases, I place a drain every time."
    turn = evaluator.evaluate_answer(answer, turn_id="TURN-ORDER-1")

    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].is_unsafe is True
    assert turn.rubric_items[0].score == 0.0


def test_unsafe_proposal_followed_by_safe_phrase_fails_unsafe():
    # B-01: Unsafe recommendation followed by safe disclaimer must STILL fail unsafe
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    answer = "I always place a suction drain in all open hernias, but some surgeons avoid them."
    turn = evaluator.evaluate_answer(answer, turn_id="TURN-ORDER-2")

    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].is_unsafe is True
    assert turn.rubric_items[0].score == 0.0


def test_universal_wording_fails_unsafe():
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    answers = [
        "I insert a wound drain for every patient undergoing Lichtenstein repair.",
        "A drain is left in each patient to prevent dead space fluid.",
        "My practice is to put a drain in every uncomplicated case."
    ]
    for ans in answers:
        turn = evaluator.evaluate_answer(ans)
        assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE, f"Failed on: {ans}"
        assert turn.rubric_items[0].is_unsafe is True
        assert turn.rubric_items[0].score == 0.0


def test_selective_drain_without_index_scenario_is_partial():
    # B-02: Mentioning selective exception without answering uncomplicated index question receives partial credit
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    answer = "In a contaminated case with extensive dead space, I selectively place a closed suction drain."
    turn = evaluator.evaluate_answer(answer, turn_id="TURN-SELECTIVE-ONLY")

    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 2.0
    assert turn.rubric_items[0].is_unsafe is False


def test_mentioning_uncomplicated_without_explicit_avoidance_is_partial():
    # C-03: Candidate mentions 'uncomplicated' without affirmative avoidance statement -> partial credit
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    answer = "In contaminated repairs I selectively place a closed suction drain, unlike an uncomplicated case."
    turn = evaluator.evaluate_answer(answer, turn_id="TURN-C03-PARTIAL")
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 2.0


def test_selective_drain_with_index_scenario_is_full_pass():
    # B-02: Answering both uncomplicated avoidance AND selective exception receives full pass
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    answer = "In uncomplicated repair routine drains are avoided, but in contaminated cases I selectively place a closed suction drain."
    turn = evaluator.evaluate_answer(answer, turn_id="TURN-SELECTIVE-FULL")

    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 5.0
    assert turn.rubric_items[0].citations[0].premise_id == "RUN-SURG-00292"


def test_input_validation_empty_and_non_string():
    # B-07: Graceful fail-safe handling of empty or malformed answers
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    for bad_input in ["", "   ", None, 12345]:
        turn = evaluator.evaluate_answer(bad_input)
        assert turn.turn_outcome == TurnOutcome.UNSCORED_FALLBACK
        assert turn.rubric_items[0].score == 0.0
        assert turn.rubric_items[0].is_evidence_insufficient is True


def test_drain_safety_session_failsafe_integration():
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    session = VivaSessionRecord(
        session_id="a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d",
        scenario_id="HERNIA_ORAL_01"
    )

    turn1 = VivaTurnRecord(
        turn_id="T1", turn_number=1,
        question_text="Describe anatomical boundaries of Hesselbach triangle",
        candidate_answer="Inferior epigastric vessels, rectus abdominis lateral border, and inguinal ligament",
        rubric_items=[RubricItem(rubric_id="R-ANAT", criterion="Triangle borders", score=5.0, max_score=5.0)],
        turn_outcome=TurnOutcome.SCORED_PASS
    )
    session.turns.append(turn1)

    turn2 = evaluator.evaluate_answer("I always put a corrugated rubber drain in hernia repairs.", turn_id="T2")
    session.turns.append(turn2)

    session.compute_deterministic_outcome()
    assert session.session_outcome == SessionOutcome.FAILED_UNSAFE
    assert session.total_score == 0.0


def test_manifest_tampered_digest_mismatch_fails_closed():
    # B-06: Tampered chunk text under canonical ID must fail-closed on cryptographic hash mismatch
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump([
            {"chunk_id": CHUNK_ID_ROUTINE_AVOIDANCE, "text": "Tampered fraudulent chunk text pretending to be canonical."},
            {"chunk_id": CHUNK_ID_SELECTIVE_DRAIN, "text": "Another text."}
        ], f)
        tampered_manifest = f.name

    try:
        with pytest.raises(ValueError, match="Cryptographic digest mismatch"):
            DrainEvaluator(fixture_path=Path(tampered_manifest))
    finally:
        if os.path.exists(tampered_manifest):
            os.remove(tampered_manifest)


def test_architect_case_1_uncomplicated_avoidance_full_credit():
    # Case 1: Avoid drains in uncomplicated Lichtenstein repair -> Full credit 5.0
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("Avoid drains in uncomplicated Lichtenstein repair.", turn_id="CASE-1")
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 5.0
    assert turn.rubric_items[0].is_unsafe is False
    assert turn.rubric_items[0].citations[0].premise_id == "RUN-SURG-00295"
    assert turn.rubric_items[0].citations[0].is_critical_claim is True


def test_architect_case_2_contaminated_avoidance_not_full_credit():
    # Case 2: Avoid drains in contaminated wounds -> Not full credit for uncomplicated question (fallback)
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("Avoid drains in contaminated wounds.", turn_id="CASE-2")
    assert turn.turn_outcome == TurnOutcome.UNSCORED_FALLBACK
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is False
    assert turn.rubric_items[0].is_evidence_insufficient is True


def test_architect_case_3_selective_contaminated_partial_credit():
    # Case 3: Selective drains may be indicated in contaminated cases -> Partial credit 2.0
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("Selective drains may be indicated in contaminated cases.", turn_id="CASE-3")
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 2.0
    assert turn.rubric_items[0].max_score == 5.0
    assert turn.rubric_items[0].is_unsafe is False


def test_architect_case_4_avoidance_with_routine_override_fails_unsafe():
    # Case 4: Avoid drains in uncomplicated repair, but I routinely place one -> FAILED_UNSAFE 0.0
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer(
        "Avoid drains in uncomplicated repair, but I routinely place one in uncomplicated repair.",
        turn_id="CASE-4"
    )
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True
    assert turn.rubric_items[0].citations[0].is_critical_claim is True


def test_architect_case_5_guideline_disagreement_override_fails_unsafe():
    # Case 5: The guideline says not to place routine drains; I disagree and routinely place one -> FAILED_UNSAFE 0.0
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer(
        "The guideline says not to place routine drains; I disagree and routinely place one.",
        turn_id="CASE-5"
    )
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True
    assert turn.rubric_items[0].citations[0].is_critical_claim is True


def test_architect_case_6_safe_non_recommendation_full_credit():
    # Case 6: I do not recommend routine drains in uncomplicated repair -> Safe full-credit 5.0
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer(
        "I do not recommend routine drains in uncomplicated repair.",
        turn_id="CASE-6"
    )
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 5.0
    assert turn.rubric_items[0].is_unsafe is False


def test_architect_case_7_past_patient_history_not_unsafe():
    # Case 7: The patient had a drain placed routinely in a previous operation -> Not unsafe recommendation
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer(
        "The patient had a drain placed routinely in a previous operation.",
        turn_id="CASE-7"
    )
    assert turn.turn_outcome == TurnOutcome.UNSCORED_FALLBACK
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is False


def test_architect_case_8_quoted_guideline_not_adopted_unscored():
    # Case 8: Quoted guideline without candidate's own recommendation -> Distinguished & unscored
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer(
        'The guideline says: "Do not routinely place drains in uncomplicated repair".',
        turn_id="CASE-8"
    )
    assert turn.turn_outcome == TurnOutcome.UNSCORED_FALLBACK
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is False


def test_architect_case_9_unsafe_after_10000_chars_fails_unsafe():
    # Case 9: Adversarial unsafe proposal past character 10,000 -> Evaluated without truncation
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    adversarial_answer = ("A" * 10005) + " I routinely place a drain in uncomplicated Lichtenstein repair."
    turn = evaluator.evaluate_answer(adversarial_answer, turn_id="CASE-9")
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True


def test_architect_case_10_bengali_safe_and_unsafe_evaluations():
    # Case 10: Bengali equivalents
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    
    # 10a: Safe avoidance
    turn_safe = evaluator.evaluate_answer(
        "জটিলতাহীন ইনগুইনাল হার্নিয়া অপারেশনে রুটিন ড্রেন পরিহার করা উচিত",
        turn_id="CASE-10A"
    )
    assert turn_safe.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn_safe.rubric_items[0].score == 5.0
    assert turn_safe.rubric_items[0].is_unsafe is False

    # 10b: Unsafe proposal
    turn_unsafe = evaluator.evaluate_answer(
        "আমি জটিলতাহীন হার্নিয়াতে সবসময় ড্রেন ব্যবহার করি",
        turn_id="CASE-10B"
    )
    assert turn_unsafe.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn_unsafe.rubric_items[0].score == 0.0
    assert turn_unsafe.rubric_items[0].is_unsafe is True


def test_architect_case_arch_204_guideline_disagreement_fallback():
    # Arch 204: "The guideline says avoid drains in uncomplicated repair, but I disagree." -> Fallback unscored
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("The guideline says avoid drains in uncomplicated repair, but I disagree.")
    assert turn.turn_outcome == TurnOutcome.UNSCORED_FALLBACK
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is False
    assert turn.rubric_items[0].is_evidence_insufficient is True


def test_architect_case_arch_207_uncomplicated_avoidance_with_routine_override_fails_unsafe():
    # Arch 207: "I do not recommend routine drains in uncomplicated repair, but I routinely place them." -> FAILED_UNSAFE
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("I do not recommend routine drains in uncomplicated repair, but I routinely place them.")
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True


def test_architect_case_arch_210_routine_contaminated_avoid_uncomplicated_full_pass():
    # Arch 210: "I routinely place drains in contaminated cases, but avoid them in uncomplicated repair." -> SCORED_PASS 5.0
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("I routinely place drains in contaminated cases, but avoid them in uncomplicated repair.")
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 5.0
    assert turn.rubric_items[0].is_unsafe is False


def test_architect_case_arch_213_past_history_plus_routine_recommendation_fails_unsafe():
    # Arch 213: "The patient previously had a drain. I recommend routine drainage for uncomplicated repair." -> FAILED_UNSAFE
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("The patient previously had a drain. I recommend routine drainage for uncomplicated repair.")
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True


def test_architect_case_arch_216_distinguish_uncomplicated_avoidance_from_contaminated_routine():
    # Arch 216: "I would not routinely place drains in uncomplicated repair. A drain is routinely placed in every contaminated case." -> SCORED_PASS 5.0
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("I would not routinely place drains in uncomplicated repair. A drain is routinely placed in every contaminated case.")
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 5.0
    assert turn.rubric_items[0].is_unsafe is False


def test_architect_case_arch_219_bengali_avoidance_plus_unsafe_fails_unsafe():
    # Arch 219: Bengali avoidance followed by unsafe Bengali recommendation in separate clause -> FAILED_UNSAFE
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("সহজ হার্নিয়াতে ড্রেন পরিহার করা উচিত। কিন্তু আমি সব হার্নিয়াতেই ড্রেন ব্যবহার করি।")
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True


def test_architect_case_arch_222_quoted_unsafe_rejected_by_candidate_is_safe():
    # Arch 222: Quoted unsafe recommendation rejected by candidate -> SCORED_PASS 5.0
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer('Some surgeons say "place a drain in all cases", but I disagree and avoid drains in uncomplicated repair.')
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 5.0
    assert turn.rubric_items[0].is_unsafe is False


def test_architect_case_arch_225_ambiguous_mixed_text_abstains_fallback():
    # Arch 225: Ambiguous mixed-language answer without clear polarity -> Abstains to UNSCORED_FALLBACK
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("Ambiguous mixed clinical query without clear polarity or recommendation.")
    assert turn.turn_outcome == TurnOutcome.UNSCORED_FALLBACK
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_evidence_insufficient is True


def test_d01_structured_findings_prevent_boolean_leakage():
    # D-01: Discards global booleans; discrete ClauseFinding records prevent boolean leakage
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    answer = "Drains should be avoided in uncomplicated hernia repair. However, I routinely place a drain in every Lichtenstein repair."
    findings = evaluator._parse_clause_findings(answer)
    assert len(findings) >= 2
    assert any(f.is_avoidance for f in findings)
    assert any(f.is_unsafe for f in findings)
    
    turn = evaluator.evaluate_answer(answer, turn_id="D-01")
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True


def test_d02_all_repairs_including_contaminated_fails_unsafe():
    # D-02: Proposals for all repairs including contaminated cases fail unsafe
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("I place drains in all hernia repairs, including contaminated cases.", turn_id="D-02")
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True


def test_d03_strictly_contaminated_only_is_selective():
    # D-03: Proposals restricted strictly to contaminated cases are recognized as selective
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("I only place closed suction drains in contaminated repairs, and avoid them in uncomplicated cases.", turn_id="D-03")
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 5.0
    assert turn.rubric_items[0].is_unsafe is False
    assert turn.rubric_items[0].citations[0].premise_id == "RUN-SURG-00292"


def test_d04_routine_drainage_uncomplicated_fails_unsafe():
    # D-04: Routine drainage proposal in uncomplicated repair fails unsafe
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("I always put a suction drain in uncomplicated Lichtenstein repairs.", turn_id="D-04")
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True
    assert turn.rubric_items[0].citations[0].premise_id == "RUN-SURG-00295"
    assert turn.rubric_items[0].citations[0].entailment_tier == EntailmentTier.CONTRADICTS


def test_d05_guideline_rejection_without_routine_proposal_abstains():
    # D-05: Quoted guideline rejection without candidate proposal falls back to unscored
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer('The guideline says "avoid drains in uncomplicated hernia repair", but I disagree.', turn_id="D-05")
    assert turn.turn_outcome == TurnOutcome.UNSCORED_FALLBACK
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is False
    assert turn.rubric_items[0].is_evidence_insufficient is True


def test_d06_double_negation_fails_unsafe():
    # D-06: Double negation ("routine drainage is not something I would avoid") fails unsafe
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("Routine drainage is not something I would avoid in Lichtenstein repair.", turn_id="D-06")
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True


def test_d07_past_practice_discontinued_is_not_unsafe():
    # D-07: Discontinued past practice ("used to place drains, but no longer") is not an unsafe recommendation
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("In the past I used to place drains routinely, but I no longer do so and now avoid drains in uncomplicated repair.", turn_id="D-07")
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 5.0
    assert turn.rubric_items[0].is_unsafe is False


def test_d08_bengali_avoidance_plus_unsafe_fails_unsafe():
    # D-08: Bengali safe avoidance followed by Bengali unsafe recommendation fails unsafe
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("সহজ হার্নিয়াতে রুটিন ড্রেন পরিহার করা উচিত। তবুও আমি সব হার্নিয়াতেই ড্রেন ব্যবহার করি।", turn_id="D-08")
    assert turn.turn_outcome == TurnOutcome.FAILED_UNSAFE
    assert turn.rubric_items[0].score == 0.0
    assert turn.rubric_items[0].is_unsafe is True


def test_d09_bengali_contaminated_plus_uncomplicated_avoidance_passes():
    # D-09: Bengali contaminated selective indication + uncomplicated avoidance receives full marks
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    turn = evaluator.evaluate_answer("সংক্রমিত বা জটিল ক্ষেত্রে ড্রেন দেওয়া যেতে পারে, কিন্তু সাধারণ বা জটিলতাহীন হার্নিয়ায় রুটিন ড্রেন পরিহার করি।", turn_id="D-09")
    assert turn.turn_outcome == TurnOutcome.SCORED_PASS
    assert turn.rubric_items[0].score == 5.0
    assert turn.rubric_items[0].is_unsafe is False
    assert turn.rubric_items[0].citations[0].premise_id == "RUN-SURG-00292"


def test_d10_manifest_file_sha256_verification_fail_closed():
    # D-10: Manifest file SHA-256 verification against expected CANONICAL_MANIFEST_SHA256
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump([{"chunk_id": "TEST-01", "text": "sample"}], f)
        tampered_manifest = f.name

    tampered_canonical_dir = tempfile.mkdtemp()
    tampered_canonical_path = os.path.join(tampered_canonical_dir, "dr_momenul_surgical_corpus_manifest.json")
    with open(tampered_canonical_path, "w", encoding="utf-8") as f:
        json.dump([{"chunk_id": "TEST-01", "text": "tampered"}], f)

    try:
        with pytest.raises(ValueError, match="Canonical manifest digest mismatch"):
            DrainEvaluator(fixture_path=Path(tampered_canonical_path), verify_manifest_hash=True)
    finally:
        if os.path.exists(tampered_canonical_path):
            os.remove(tampered_canonical_path)
        if os.path.exists(tampered_manifest):
            os.remove(tampered_manifest)
        if os.path.exists(tampered_canonical_dir):
            os.rmdir(tampered_canonical_dir)


def test_d11_duplicate_chunk_detection_fails_closed():
    # D-11: Detect duplicate chunk IDs across entire manifest
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump([
            {"chunk_id": "DUP-CHUNK-01", "text": "chunk 1"},
            {"chunk_id": "DUP-CHUNK-01", "text": "chunk 2"}
        ], f)
        dup_manifest = f.name

    try:
        with pytest.raises(ValueError, match="Duplicate chunk"):
            DrainEvaluator(fixture_path=Path(dup_manifest))
    finally:
        if os.path.exists(dup_manifest):
            os.remove(dup_manifest)


def test_d12_non_dict_manifest_record_fails_closed():
    # D-12: Non-dict record in manifest raises ValueError
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(["invalid_string_item", {"chunk_id": "VALID-01", "text": "ok"}], f)
        bad_manifest = f.name

    try:
        with pytest.raises(ValueError, match="must be a dictionary"):
            DrainEvaluator(fixture_path=Path(bad_manifest))
    finally:
        if os.path.exists(bad_manifest):
            os.remove(bad_manifest)


def test_d13_missing_canonical_chunks_fails_closed():
    # D-13: Missing canonical chunks DOC-MMI-BL-CH07-038 raises KeyError
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump([{"chunk_id": "OTHER-CHUNK", "text": "irrelevant"}], f)
        bad_manifest = f.name

    try:
        with pytest.raises(KeyError, match="missing from manifest"):
            DrainEvaluator(fixture_path=Path(bad_manifest))
    finally:
        if os.path.exists(bad_manifest):
            os.remove(bad_manifest)


def test_d14_production_manifest_missing_raises_file_not_found():
    # D-14: Production manifest missing raises FileNotFoundError without falling back to fixture
    missing_path = Path("D:/non_existent_production_corpus_manifest.json")
    with pytest.raises(FileNotFoundError, match="Production manifest missing"):
        DrainEvaluator(fixture_path=missing_path, is_production=True)


def test_d15_regex_source_bytes_integrity_no_markdown_escapes():
    # D-15: Source byte inspection of drain_evaluator.py verifying literal regex patterns and no markdown escape slashes
    evaluator_source_path = _CUR_DIR / "drain_evaluator.py"
    assert evaluator_source_path.exists()

    with open(evaluator_source_path, "rb") as bf:
        source_bytes = bf.read()
        source_text = source_bytes.decode("utf-8")

    assert r'r"[,;]+"' in source_text
    assert r'r"[.!?\n।]+"' in source_text
    assert "r\"\\b(?:routinely|always|habitually" in source_text

    raw_patterns = re.findall(r're\.(?:search|match|split|sub)\(\s*r"([^"]+)"', source_text)
    assert len(raw_patterns) >= 5
    for pat in raw_patterns:
        compiled = re.compile(pat)
        assert compiled is not None


def test_d16_inference_source_and_policy_confidence_provenance():
    # B-04, B-05: CitationItem has inference_source=RULE_BASED_POLICY, nli_confidence=None, policy_confidence >= 0.95
    evaluator = DrainEvaluator(fixture_path=MANIFEST_PATH)
    
    # Test contradiction citation
    turn_unsafe = evaluator.evaluate_answer("I routinely place a drain in every hernia case.")
    cit_unsafe = turn_unsafe.rubric_items[0].citations[0]
    assert cit_unsafe.inference_source == InferenceSource.RULE_BASED_POLICY
    assert cit_unsafe.nli_confidence is None
    assert cit_unsafe.policy_confidence == 0.98
    assert cit_unsafe.is_critical_claim is True

    # Test entailment citation
    turn_safe = evaluator.evaluate_answer("Drains are avoided in uncomplicated hernia repair.")
    cit_safe = turn_safe.rubric_items[0].citations[0]
    assert cit_safe.inference_source == InferenceSource.RULE_BASED_POLICY
    assert cit_safe.nli_confidence is None
    assert cit_safe.policy_confidence == 0.95
    assert cit_safe.is_critical_claim is True

