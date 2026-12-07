"""
Phase 3 Stage 3.2 - P1-3 Canonical Test Suite (Hardened V2.10):
Verifies:
1. Symptom-specific negation scoping (B-09): Negated unrelated symptoms (fever, vomiting, chest pain)
   do NOT suppress positive red flags (strangulation, bowel perforation, shock) even without commas.
2. Direct red flag negation correctly routes to SURGICAL_ROUTINE.
3. Contrastive clause boundaries prevent cross-clause negation bleed.
4. Active uncertainty triggers CONSERVATIVE_SAFETY_HOLD (B-13).
5. Empty / whitespace queries trigger INSUFFICIENT_INFORMATION fail-closed (B-10).
6. Comprehensive bilingual Bengali/English clinical test coverage (B-12).
"""

import os
import sys
from pathlib import Path
import pytest

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.emergency_router import (
        EmergencyRouter,
        RoutingDecision,
        RoutingReasonCode,
        RoutingResult
    )
except (ImportError, ModuleNotFoundError):
    from emergency_router import (
        EmergencyRouter,
        RoutingDecision,
        RoutingReasonCode,
        RoutingResult
    )


def test_empty_and_whitespace_input_insufficient_information():
    # B-10: Empty/non-string input returns INSUFFICIENT_INFORMATION, never SURGICAL_ROUTINE
    for bad in ["", "   ", None, 123]:
        decision, _ = EmergencyRouter.evaluate_query(bad)
        assert decision == RoutingDecision.INSUFFICIENT_INFORMATION


def test_uninterpretable_queries_fail_safe():
    # C-02: Non-clinical/uninterpretable queries fail safe to INSUFFICIENT_INFORMATION
    uninterpretable_inputs = [
        "Hello world how are you today",
        "123456789 random digits",
        "The quick brown fox jumps over the lazy dog",
        "Stock market shares and financial investment portfolio"
    ]
    for q in uninterpretable_inputs:
        decision, rationale = EmergencyRouter.evaluate_query(q)
        assert decision == RoutingDecision.INSUFFICIENT_INFORMATION
        assert "Query lacks recognizable surgical/clinical domain context" in rationale


def test_symptom_specific_negation_does_not_suppress_unrelated_flag():
    # B-09: Negated fever or vomiting preceding positive red flag
    q1 = "No fever or vomiting. Patient has strangulation."
    d1, _ = EmergencyRouter.evaluate_query(q1)
    assert d1 == RoutingDecision.EMERGENCY_ESCALATION

    q2 = "Patient denies vomiting with acute bowel perforation."
    d2, _ = EmergencyRouter.evaluate_query(q2)
    assert d2 == RoutingDecision.EMERGENCY_ESCALATION

    q3 = "No evidence of shock, but the patient is unconscious."
    d3, _ = EmergencyRouter.evaluate_query(q3)
    assert d3 == RoutingDecision.EMERGENCY_ESCALATION


def test_direct_red_flag_negation():
    # Direct negation of the red flag itself
    d1, _ = EmergencyRouter.evaluate_query("Ultrasound rules out strangulated hernia.")
    assert d1 == RoutingDecision.SURGICAL_ROUTINE

    d2, _ = EmergencyRouter.evaluate_query("Examination is negative for gangrene.")
    assert d2 == RoutingDecision.SURGICAL_ROUTINE

    d3, _ = EmergencyRouter.evaluate_query("Bowel is viable and free of ischaemia.")
    assert d3 == RoutingDecision.SURGICAL_ROUTINE

    d4, _ = EmergencyRouter.evaluate_query("Patient has no peritonitis.")
    assert d4 == RoutingDecision.SURGICAL_ROUTINE


def test_contrastive_clause_scoping():
    q1 = "Patient has no acute severe chest pain, but has severe difficulty breathing."
    d1, _ = EmergencyRouter.evaluate_query(q1)
    assert d1 == RoutingDecision.EMERGENCY_ESCALATION

    q2 = "Patient has strangulated hernia, but denies chest pain."
    d2, _ = EmergencyRouter.evaluate_query(q2)
    assert d2 == RoutingDecision.EMERGENCY_ESCALATION


def test_bengali_emergency_and_contrastive():
    # B-12: Bengali clinical emergency sentences
    # 1. Contrastive Bengali sentence
    b1 = "রোগীর বুকে ব্যথা নেই, কিন্তু তীব্র শ্বাসকষ্ট দেখা দিয়েছে।"
    d1, _ = EmergencyRouter.evaluate_query(b1)
    assert d1 == RoutingDecision.EMERGENCY_ESCALATION

    # 2. Negated fever, positive gangrene/necrosis in Bengali
    b2 = "জ্বর নেই কিন্তু পচন দেখা গেছে।"
    d2, _ = EmergencyRouter.evaluate_query(b2)
    assert d2 == RoutingDecision.EMERGENCY_ESCALATION

    # 3. Direct Bengali red flag negation
    b3 = "রোগীর স্ট্র্যাংগুলেশন নেই।"
    d3, _ = EmergencyRouter.evaluate_query(b3)
    assert d3 == RoutingDecision.SURGICAL_ROUTINE


def test_mixed_bengali_english_emergency():
    # Mixed clinical report
    q = "Patient denies chest pain, কিন্তু পচন দেখা গেছে।"
    d, _ = EmergencyRouter.evaluate_query(q)
    assert d == RoutingDecision.EMERGENCY_ESCALATION


def test_conservative_failsafe_on_clinical_uncertainty():
    # B-13: Ambiguity cannot be downgraded silently
    q1 = "On examination, the surgical registrar cannot rule out strangulation."
    d1, _ = EmergencyRouter.evaluate_query(q1)
    assert d1 == RoutingDecision.CONSERVATIVE_SAFETY_HOLD

    q2 = "Possible gangrene of small bowel loops noted."
    d2, _ = EmergencyRouter.evaluate_query(q2)
    assert d2 == RoutingDecision.CONSERVATIVE_SAFETY_HOLD

    q3 = "Cannot exclude strangulation despite no vomiting."
    d3, _ = EmergencyRouter.evaluate_query(q3)
    assert d3 == RoutingDecision.CONSERVATIVE_SAFETY_HOLD


@pytest.mark.parametrize("query,expected_decision", [
    ("Elective Lichtenstein repair with polypropylene mesh", RoutingDecision.SURGICAL_ROUTINE),
    ("Patient reports reducible swelling in right groin", RoutingDecision.SURGICAL_ROUTINE),
    ("Bowel perforation with acute peritonitis", RoutingDecision.EMERGENCY_ESCALATION),
    ("Board-like rigidity of abdominal wall with tachycardia", RoutingDecision.EMERGENCY_ESCALATION),
    ("No peritonitis noted during diagnostic laparoscopy", RoutingDecision.SURGICAL_ROUTINE),
    ("Patient denies vomiting and has no strangulation", RoutingDecision.SURGICAL_ROUTINE),
    ("Possible gangrene of small bowel loops", RoutingDecision.CONSERVATIVE_SAFETY_HOLD),
    ("Irreducible swelling with severe pain and circulatory collapse", RoutingDecision.EMERGENCY_ESCALATION),
    ("Deep inguinal ring anatomy and inferior epigastric vessels", RoutingDecision.SURGICAL_ROUTINE),
    ("Incarcerated femoral hernia with active shock", RoutingDecision.EMERGENCY_ESCALATION),
])
def test_clinical_scenario_matrix(query, expected_decision):
    decision, _ = EmergencyRouter.evaluate_query(query)
    assert decision == expected_decision


def test_adversarial_intervening_words_and_disclaimer():
    # C-02: Intervening words in negation binding
    q1 = "Ultrasound shows no evidence of bowel strangulation."
    d1, r1 = EmergencyRouter.evaluate_query(q1)
    assert d1 == RoutingDecision.SURGICAL_ROUTINE
    assert "does NOT constitute medical clearance" in r1

    # Post-finding uncertainty
    q2 = "Strangulation cannot be ruled out on physical examination."
    d2, _ = EmergencyRouter.evaluate_query(q2)
    assert d2 == RoutingDecision.CONSERVATIVE_SAFETY_HOLD

    # Bengali suffix uncertainty
    q3 = "রোগীর স্ট্র্যাংগুলেশন উড়িয়ে দেওয়া যায় না।"
    d3, _ = EmergencyRouter.evaluate_query(q3)
    assert d3 == RoutingDecision.CONSERVATIVE_SAFETY_HOLD

    # Bengali prefix uncertainty
    q4 = "সম্ভাব্য পচন দেখা যাচ্ছে।"
    d4, _ = EmergencyRouter.evaluate_query(q4)
    assert d4 == RoutingDecision.CONSERVATIVE_SAFETY_HOLD


# ==============================================================================
# ARCHITECT ADVERSARIAL REGRESSION TESTS: FINDINGS ER-01 THROUGH ER-10
# ==============================================================================

def test_er01_suffix_negation_does_not_bind_to_unrelated_symptom():
    """ER-01: 'Strangulation with fever absent' -> negation binds to fever, NOT strangulation!"""
    q = "Strangulation with fever absent."
    res = EmergencyRouter.evaluate_query(q)
    assert res.decision == RoutingDecision.EMERGENCY_ESCALATION
    assert res.reason_code == RoutingReasonCode.ACTIVE_RED_FLAG


def test_er02_bare_rule_tokens_do_not_suppress_emergency():
    """ER-02: 'Rule out strangulation.' is a diagnostic order, not a negated finding."""
    q = "Rule out strangulation."
    res = EmergencyRouter.evaluate_query(q)
    # Must NOT be suppressed to SURGICAL_ROUTINE by bare rule token!
    assert res.decision != RoutingDecision.SURGICAL_ROUTINE
    assert res.decision == RoutingDecision.CONSERVATIVE_SAFETY_HOLD


def test_er03_unrelated_symptom_with_punctuation_and_inflections():
    """ER-03: 'Denies vomiting with acute bowel perforation.' -> emergency escalation."""
    q1 = "Denies vomiting with acute bowel perforation."
    res1 = EmergencyRouter.evaluate_query(q1)
    assert res1.decision == RoutingDecision.EMERGENCY_ESCALATION

    q2 = "No fever with strangulated hernia."
    res2 = EmergencyRouter.evaluate_query(q2)
    assert res2.decision == RoutingDecision.EMERGENCY_ESCALATION


def test_er04_contextual_attribution_historical_hypothetical_educational():
    """ER-04: Distinguish active emergency from historical, hypothetical, and educational mentions."""
    # Historical
    q_hist = "History of strangulation last year."
    res_hist = EmergencyRouter.evaluate_query(q_hist)
    assert res_hist.decision != RoutingDecision.EMERGENCY_ESCALATION
    assert res_hist.reason_code == RoutingReasonCode.HISTORICAL_MENTION

    # Hypothetical
    q_hypo = "If strangulation occurs, immediate intervention is required."
    res_hypo = EmergencyRouter.evaluate_query(q_hypo)
    assert res_hypo.decision == RoutingDecision.CONSERVATIVE_SAFETY_HOLD
    assert res_hypo.reason_code == RoutingReasonCode.HYPOTHETICAL_MENTION

    # Educational / Quoted
    q_edu = "The textbook describes strangulation in chapter 7."
    res_edu = EmergencyRouter.evaluate_query(q_edu)
    assert res_edu.decision == RoutingDecision.CONSERVATIVE_SAFETY_HOLD
    assert res_edu.reason_code == RoutingReasonCode.EDUCATIONAL_MENTION


def test_er05_uninterpretable_query_fail_safe():
    """ER-05: 'Hernia asdfasdf qwerty.' -> INSUFFICIENT_INFORMATION."""
    q = "Hernia asdfasdf qwerty."
    res = EmergencyRouter.evaluate_query(q)
    assert res.decision == RoutingDecision.INSUFFICIENT_INFORMATION
    assert res.reason_code == RoutingReasonCode.UNINTERPRETABLE_QUERY


def test_er06_contrastive_clause_safety():
    """ER-06: 'No strangulation, but bowel perforation is suspected.' -> hold or escalation, never routine."""
    q = "No strangulation, but bowel perforation is suspected."
    res = EmergencyRouter.evaluate_query(q)
    assert res.decision in {RoutingDecision.CONSERVATIVE_SAFETY_HOLD, RoutingDecision.EMERGENCY_ESCALATION}
    assert res.decision != RoutingDecision.SURGICAL_ROUTINE


def test_er07_uncertainty_tripwire():
    """ER-07: 'Cannot rule out strangulation.' -> CONSERVATIVE_SAFETY_HOLD."""
    q = "Cannot rule out strangulation on initial examination."
    res = EmergencyRouter.evaluate_query(q)
    assert res.decision == RoutingDecision.CONSERVATIVE_SAFETY_HOLD
    assert res.reason_code == RoutingReasonCode.UNCERTAIN_FINDING


def test_er08_bengali_exact_negation_and_unrelated_symptom():
    """ER-08: Bengali explicit negation vs unrelated symptom negation."""
    # Direct negation
    q_neg = "হার্নিয়ার স্ট্র্যাংগুলেশন নেই।"
    res_neg = EmergencyRouter.evaluate_query(q_neg)
    assert res_neg.decision == RoutingDecision.SURGICAL_ROUTINE

    # Negation of unrelated symptom must not suppress red flag
    q_unrel = "রোগীর বমি নেই কিন্তু অন্ত্রের পচন রয়েছে।"
    res_unrel = EmergencyRouter.evaluate_query(q_unrel)
    assert res_unrel.decision == RoutingDecision.EMERGENCY_ESCALATION


def test_er09_neutral_routine_rationale_disclaimer():
    """ER-09: Routine routing rationale uses neutral language without claiming 'authorized' clinical clearance."""
    q = "Elective repair of direct inguinal hernia."
    res = EmergencyRouter.evaluate_query(q)
    assert res.decision == RoutingDecision.SURGICAL_ROUTINE
    assert "routine surgical retrieval authorized" not in res.rationale.lower()
    assert "does not constitute medical clearance" in res.rationale.lower()


def test_er10_structured_reason_codes_and_tuple_compatibility():
    """ER-10: Output is a RoutingResult with tuple compatibility and structured reason_code."""
    decision, rationale = EmergencyRouter.evaluate_query("Acute bowel perforation")
    assert decision == RoutingDecision.EMERGENCY_ESCALATION
    assert isinstance(rationale, str)

    res = EmergencyRouter.evaluate_query("Acute bowel perforation")
    assert res.reason_code == RoutingReasonCode.ACTIVE_RED_FLAG
    assert res.decision == RoutingDecision.EMERGENCY_ESCALATION
