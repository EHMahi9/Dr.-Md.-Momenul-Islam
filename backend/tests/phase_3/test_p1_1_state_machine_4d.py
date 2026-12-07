"""
Phase 3 Stage 3.2 - P1-1 Canonical Test Suite (Hardened V2.10):
1. Four-dimensional happy path progression from INITIALIZED to COMPLETED.
2. Terminal absorbing invariant: COMPLETED, ABANDONED, and FAILED unconditionally reject future mutations.
3. abandon_session() cannot overwrite already terminal states (COMPLETED, FAILED).
4. Lifecycle prerequisite guards: retrieval requires RESPONSE_SUBMITTED; evaluation requires cleared/fallback retrieval.
5. Turn advancement cannot occur without a valid submitted answer.
6. Evaluation score validation: finite float in [0.0, 5.0] and explicit scoring differentiation (RUBRIC vs NLI).
7. Clinical safety invariant: Unsafe answer flags SAFETY_FLAGGED, aborts turn, and forces session immediately to FAILED.
8. Fallback invariant: Missing or failed retrieval automatically forces evaluation to UNSCORED_FALLBACK.
9. Configuration validation: rejects invalid max_turns (< 1).
"""

import os
import sys
from pathlib import Path
import pytest

_CUR_DIR = Path(__file__).resolve().parent
if str(_CUR_DIR) not in sys.path:
    sys.path.insert(0, str(_CUR_DIR))

try:
    from backend.tests.phase_3.state_machine import (
        SystemStateMachine,
        SessionState,
        TurnState,
        RetrievalState,
        EvalState,
        StateTransitionError
    )
except (ImportError, ModuleNotFoundError):
    from state_machine import (
        SystemStateMachine,
        SessionState,
        TurnState,
        RetrievalState,
        EvalState,
        StateTransitionError
    )


def test_invalid_max_turns():
    with pytest.raises(ValueError, match="max_turns must be an integer >= 1"):
        SystemStateMachine(session_id="SESS-0", max_turns=0)
    with pytest.raises(ValueError, match="max_turns must be an integer >= 1"):
        SystemStateMachine(session_id="SESS-0", max_turns=-5)


def test_happy_path_session_completion():
    sm = SystemStateMachine(session_id="SESS-101", max_turns=2)
    assert sm.session_state == SessionState.INITIALIZED

    # Turn 1
    sm.start_session()
    assert sm.session_state == SessionState.QUESTION_ACTIVE

    sm.submit_candidate_answer("Lichtenstein tension-free repair")
    assert sm.session_state == SessionState.RESPONSE_SUBMITTED
    assert sm.turn_state == TurnState.EVAL_PIPELINE

    sm.execute_retrieval(evidence_available=True)
    assert sm.retrieval_state == RetrievalState.EVIDENCE_CLEARED

    sm.execute_evaluation(is_unsafe=False, score=5.0, eval_type="RUBRIC")
    assert sm.eval_state == EvalState.RUBRIC_SCORED
    assert sm.score == 5.0

    sm.commit_turn_and_advance()
    assert sm.current_turn == 2
    assert sm.session_state == SessionState.QUESTION_ACTIVE

    # Turn 2 (Final)
    sm.submit_candidate_answer("Avoid routine prophylactic drains")
    sm.execute_retrieval(evidence_available=True)
    sm.execute_evaluation(is_unsafe=False, score=4.5, eval_type="NLI")
    assert sm.eval_state == EvalState.NLI_SCORED
    sm.commit_turn_and_advance()

    assert sm.session_state == SessionState.COMPLETED


def test_terminal_absorbing_invariant():
    sm = SystemStateMachine(session_id="SESS-102", max_turns=1)
    sm.start_session()
    sm.abandon_session("TIMEOUT")

    assert sm.session_state == SessionState.ABANDONED

    # Any attempt to submit answer or advance in terminal state MUST raise StateTransitionError
    with pytest.raises(StateTransitionError, match="SESSION_TERMINAL_ABSORBING"):
        sm.submit_candidate_answer("Answer after timeout")

    with pytest.raises(StateTransitionError, match="SESSION_TERMINAL_ABSORBING"):
        sm.commit_turn_and_advance()


def test_abandon_cannot_overwrite_completed_or_failed():
    # 1. Cannot abandon completed session
    sm1 = SystemStateMachine(session_id="SESS-102A", max_turns=1)
    sm1.start_session()
    sm1.submit_candidate_answer("Valid answer")
    sm1.execute_retrieval(evidence_available=True)
    sm1.execute_evaluation(is_unsafe=False, score=4.0)
    sm1.commit_turn_and_advance()
    assert sm1.session_state == SessionState.COMPLETED

    with pytest.raises(StateTransitionError, match="SESSION_TERMINAL_ABSORBING"):
        sm1.abandon_session("LATE_TIMEOUT")
    assert sm1.session_state == SessionState.COMPLETED

    # 2. Cannot abandon failed session
    sm2 = SystemStateMachine(session_id="SESS-102B", max_turns=1)
    sm2.start_session()
    sm2.submit_candidate_answer("Unsafe answer")
    sm2.execute_retrieval(evidence_available=True)
    sm2.execute_evaluation(is_unsafe=True)
    assert sm2.session_state == SessionState.FAILED

    with pytest.raises(StateTransitionError, match="SESSION_TERMINAL_ABSORBING"):
        sm2.abandon_session("LATE_TIMEOUT")
    assert sm2.session_state == SessionState.FAILED


def test_transition_prerequisites_enforced():
    sm = SystemStateMachine(session_id="SESS-103", max_turns=2)
    # Cannot execute retrieval before session started and answer submitted
    with pytest.raises(StateTransitionError, match="Retrieval requires RESPONSE_SUBMITTED"):
        sm.execute_retrieval()

    sm.start_session()
    # Cannot execute evaluation before answer submitted
    with pytest.raises(StateTransitionError, match="Evaluation requires RESPONSE_SUBMITTED"):
        sm.execute_evaluation()

    # Empty candidate answer rejected
    with pytest.raises(ValueError, match="Candidate answer must be a non-empty string"):
        sm.submit_candidate_answer("   ")

    sm.submit_candidate_answer("Valid answer")
    # Cannot commit turn before evaluation
    with pytest.raises(StateTransitionError, match="Cannot commit turn from state"):
        sm.commit_turn_and_advance()


def test_safety_violation_forces_failed_session():
    sm = SystemStateMachine(session_id="SESS-104", max_turns=3)
    sm.start_session()
    sm.submit_candidate_answer("Place a large corrugated drain routinely")
    sm.execute_retrieval(evidence_available=True)

    sm.execute_evaluation(is_unsafe=True, score=0.0)

    assert sm.eval_state == EvalState.SAFETY_FLAGGED
    assert sm.session_state == SessionState.FAILED
    assert sm.turn_state == TurnState.TURN_ABORTED

    # Subsequent actions blocked by terminal absorbing invariant
    with pytest.raises(StateTransitionError, match="SESSION_TERMINAL_ABSORBING"):
        sm.submit_candidate_answer("Try again")


def test_retrieval_failure_triggers_unscored_fallback():
    sm = SystemStateMachine(session_id="SESS-105", max_turns=2)
    sm.start_session()
    sm.submit_candidate_answer("Obscure anatomical variant")

    # Retrieval cannot find cleared evidence
    sm.execute_retrieval(evidence_available=False)
    assert sm.retrieval_state == RetrievalState.NO_EVIDENCE
    assert sm.eval_state == EvalState.UNSCORED_FALLBACK

    # Evaluation completes as unscored fallback
    sm.execute_evaluation()
    assert sm.eval_state == EvalState.UNSCORED_FALLBACK

    # Commits cleanly as unscored
    sm.commit_turn_and_advance()
    assert sm.current_turn == 2
    assert sm.session_state == SessionState.QUESTION_ACTIVE


def test_score_validation():
    sm = SystemStateMachine(session_id="SESS-106", max_turns=1)
    sm.start_session()
    sm.submit_candidate_answer("Answer")
    sm.execute_retrieval(evidence_available=True)

    with pytest.raises(ValueError, match="Score must be a finite float in"):
        sm.execute_evaluation(is_unsafe=False, score=-1.0)

    with pytest.raises(ValueError, match="Score must be a finite float in"):
        sm.execute_evaluation(is_unsafe=False, score=5.5)

    # C-06: Reject NaN, Infinity, and boolean subclass
    with pytest.raises(ValueError, match="Score must be a finite float in"):
        sm.execute_evaluation(is_unsafe=False, score=float("nan"))

    with pytest.raises(ValueError, match="Score must be a finite float in"):
        sm.execute_evaluation(is_unsafe=False, score=float("inf"))

    with pytest.raises(ValueError, match="Score must be a finite float in"):
        sm.execute_evaluation(is_unsafe=False, score=True)


def test_unsafe_dominates_retrieval_failure():
    # C-01: An unsafe answer MUST dominate and force FAILED, even when retrieval fails or is in QUERY_RECEIVED
    sm = SystemStateMachine(session_id="SESS-C01", max_turns=2)
    sm.start_session()
    sm.submit_candidate_answer("I always put a drain routinely")
    sm.execute_retrieval(evidence_available=False)
    assert sm.retrieval_state == RetrievalState.NO_EVIDENCE

    sm.execute_evaluation(is_unsafe=True)
    assert sm.eval_state == EvalState.SAFETY_FLAGGED
    assert sm.session_state == SessionState.FAILED
    assert sm.turn_state == TurnState.TURN_ABORTED

    # C-01 Unconditional dominance: even if retrieval is still QUERY_RECEIVED
    sm_unretrieved = SystemStateMachine(session_id="SESS-C01-QUERY-REC", max_turns=2)
    sm_unretrieved.start_session()
    sm_unretrieved.submit_candidate_answer("Dangerous answer")
    assert sm_unretrieved.retrieval_state == RetrievalState.QUERY_RECEIVED
    sm_unretrieved.execute_evaluation(is_unsafe=True)
    assert sm_unretrieved.session_state == SessionState.FAILED
    assert sm_unretrieved.turn_state == TurnState.TURN_ABORTED


def test_invalid_eval_type_rejected():
    # C-06: Evaluator strictly rejects undeclared eval_types
    sm = SystemStateMachine(session_id="SESS-C06", max_turns=2)
    sm.start_session()
    sm.submit_candidate_answer("Valid answer")
    sm.execute_retrieval(evidence_available=True)
    with pytest.raises(ValueError, match="Invalid eval_type"):
        sm.execute_evaluation(is_unsafe=False, score=4.0, eval_type="UNKNOWN_UNVERIFIED_TYPE")


def test_exact_type_checking_and_conflict_guards():
    # C-01: Rejection of non-exact boolean types and conflicting retrieval flags
    with pytest.raises(ValueError, match="max_turns must be an integer >= 1"):
        SystemStateMachine(session_id="SESS-BOOL", max_turns=True)

    sm = SystemStateMachine(session_id="SESS-TYPES", max_turns=2)
    sm.start_session()
    sm.submit_candidate_answer("Answer")

    # Conflicting retrieval arguments
    with pytest.raises(ValueError, match="Conflicting retrieval arguments"):
        sm.execute_retrieval(evidence_available=True, system_error=True)

    # Non-boolean retrieval arguments
    with pytest.raises(TypeError, match="evidence_available must be an exact boolean"):
        sm.execute_retrieval(evidence_available="true")
    with pytest.raises(TypeError, match="system_error must be an exact boolean"):
        sm.execute_retrieval(evidence_available=False, system_error=1)

    sm.execute_retrieval(evidence_available=True)

    # Non-boolean is_unsafe
    with pytest.raises(TypeError, match="is_unsafe must be an exact boolean"):
        sm.execute_evaluation(is_unsafe="false", score=3.0)

    # Invalid eval_type early rejection in no-evidence branch
    sm2 = SystemStateMachine(session_id="SESS-TYPES2", max_turns=2)
    sm2.start_session()
    sm2.submit_candidate_answer("Answer")
    sm2.execute_retrieval(evidence_available=False)
    with pytest.raises(ValueError, match="Invalid eval_type"):
        sm2.execute_evaluation(is_unsafe=False, score=0.0, eval_type="BAD_TYPE")


def test_unsafe_dominance_score_zero_and_invariants():
    # C-01: Unsafe answer forces score to 0.0 and verifies cross-dimensional invariants
    sm = SystemStateMachine(session_id="SESS-UNSAFE-SCORE", max_turns=2)
    sm.start_session()
    sm.submit_candidate_answer("Routine drain always")
    sm.execute_retrieval(evidence_available=True)
    sm.execute_evaluation(is_unsafe=True, score=0.0)

    assert sm.score == 0.0
    assert sm.eval_state == EvalState.SAFETY_FLAGGED
    assert sm.session_state == SessionState.FAILED
    assert sm.turn_state == TurnState.TURN_ABORTED

    # Invariant violation when manually tampering dimensions
    sm.session_state = SessionState.FAILED
    sm.turn_state = TurnState.TURN_COMMITTED
    with pytest.raises(StateTransitionError, match="Cross-dimensional invariant violation"):
        sm.validate_cross_dimensional_invariants()


# ==============================================================================
# ARCHITECT ADVERSARIAL REGRESSION TESTS: FINDINGS SM-01 THROUGH SM-09
# ==============================================================================

def test_sm01_atomic_mutation_on_failure():
    """SM-01: Verify state mutation is strictly atomic; failing transition leaves object unchanged."""
    sm = SystemStateMachine(session_id="SESS-SM01", max_turns=3)
    sm.start_session()
    sm.submit_candidate_answer("Answer turn 1")
    sm.execute_retrieval(evidence_available=True)

    # Snapshot current state
    orig_session = sm.session_state
    orig_turn = sm.turn_state
    orig_retrieval = sm.retrieval_state
    orig_eval = sm.eval_state
    orig_score = sm.score

    # Intentionally trigger an error during evaluation (invalid score)
    with pytest.raises(ValueError, match="Score must be a finite float in"):
        sm.execute_evaluation(is_unsafe=False, score=10.0)

    # Verify no partial mutation occurred
    assert sm.session_state == orig_session
    assert sm.turn_state == orig_turn
    assert sm.retrieval_state == orig_retrieval
    assert sm.eval_state == orig_eval
    assert sm.score == orig_score


def test_sm02_cross_dimensional_invariant_matrix():
    """SM-02: Comprehensive 4D invariant matrix checks and Enum type enforcement."""
    sm = SystemStateMachine(session_id="SESS-SM02", max_turns=3)
    
    # Tampering with non-enum types raises StateTransitionError
    sm.session_state = "QUESTION_ACTIVE"  # str instead of SessionState
    with pytest.raises(StateTransitionError, match="Invalid session_state"):
        sm.validate_cross_dimensional_invariants()
    sm.session_state = SessionState.QUESTION_ACTIVE

    # Scored evaluation without EVIDENCE_CLEARED
    sm.eval_state = EvalState.RUBRIC_SCORED
    sm.score = 4.0
    sm.retrieval_state = RetrievalState.NO_EVIDENCE
    with pytest.raises(StateTransitionError, match="Scored eval state requires EVIDENCE_CLEARED"):
        sm.validate_cross_dimensional_invariants()


def test_sm03_repeated_evaluation_prohibited():
    """SM-03: A turn cannot be evaluated repeatedly to overwrite score or state."""
    sm = SystemStateMachine(session_id="SESS-SM03", max_turns=3)
    sm.start_session()
    sm.submit_candidate_answer("Candidate answer")
    sm.execute_retrieval(evidence_available=True)
    sm.execute_evaluation(is_unsafe=False, score=4.0, eval_type="RUBRIC")
    assert sm.eval_state == EvalState.RUBRIC_SCORED
    assert sm.score == 4.0

    # Repeated call in same turn MUST raise StateTransitionError
    with pytest.raises(StateTransitionError, match="Turn has already been evaluated"):
        sm.execute_evaluation(is_unsafe=False, score=2.0, eval_type="RUBRIC")

    # Score and state must remain untouched
    assert sm.score == 4.0
    assert sm.eval_state == EvalState.RUBRIC_SCORED


def test_sm04_prior_turn_score_isolation_on_advance():
    """SM-04: Advancing to next turn resets score to None; score does not leak into next turn."""
    sm = SystemStateMachine(session_id="SESS-SM04", max_turns=3)
    sm.start_session()
    sm.submit_candidate_answer("Answer turn 1")
    sm.execute_retrieval(evidence_available=True)
    sm.execute_evaluation(is_unsafe=False, score=4.5, eval_type="RUBRIC")
    assert sm.score == 4.5

    # Commit turn 1 and advance to turn 2
    sm.commit_turn_and_advance()
    assert sm.current_turn == 2
    assert sm.eval_state == EvalState.EVAL_PENDING
    assert sm.score is None  # Score must be None for EVAL_PENDING (SM-04)


def test_sm05_unconditional_safety_dominance_with_invalid_score():
    """SM-05: is_unsafe=True dominates before score validation; invalid score or eval_type does not block safety."""
    sm = SystemStateMachine(session_id="SESS-SM05", max_turns=2)
    sm.start_session()
    sm.submit_candidate_answer("I always put a drain in every hernia")
    sm.execute_retrieval(evidence_available=True)

    # Calling with NaN score and invalid eval_type, but is_unsafe=True:
    # Must immediately transition to FAILED and force score=0.0 without raising ValueError!
    sm.execute_evaluation(is_unsafe=True, score=float("nan"), eval_type="INVALID_TYPE")
    assert sm.session_state == SessionState.FAILED
    assert sm.turn_state == TurnState.TURN_ABORTED
    assert sm.eval_state == EvalState.SAFETY_FLAGGED
    assert sm.score == 0.0


def test_sm06_eval_type_strict_string_check():
    """SM-06: eval_type non-string raises TypeError, not raw unhashable set exception."""
    sm = SystemStateMachine(session_id="SESS-SM06", max_turns=2)
    sm.start_session()
    sm.submit_candidate_answer("Answer")
    sm.execute_retrieval(evidence_available=True)

    with pytest.raises(TypeError, match="eval_type must be a string"):
        sm.execute_evaluation(is_unsafe=False, score=3.0, eval_type=["RUBRIC"])


def test_sm07_unreachable_eval_complete_removed():
    """SM-07: Unreachable EVAL_COMPLETE is removed from EvalState enum."""
    assert not hasattr(EvalState, "EVAL_COMPLETE")
    valid_states = {e.value for e in EvalState}
    assert "EVAL_COMPLETE" not in valid_states


def test_sm08_abandonment_reason_persisted_and_validated():
    """SM-08: abandon_session(reason) validates and persists reason in state machine."""
    sm = SystemStateMachine(session_id="SESS-SM08", max_turns=2)
    sm.start_session()
    
    with pytest.raises(ValueError, match="Abandonment reason must be a non-empty string"):
        sm.abandon_session("")

    sm.abandon_session("USER_CLICKED_EXIT")
    assert sm.session_state == SessionState.ABANDONED
    assert sm.abandon_reason == "USER_CLICKED_EXIT"


def test_sm09_session_id_validation():
    """SM-09: Constructor validates non-empty string session_id."""
    with pytest.raises(ValueError, match="session_id must be a non-empty string"):
        SystemStateMachine(session_id="")
    with pytest.raises(ValueError, match="session_id must be a non-empty string"):
        SystemStateMachine(session_id="   ")
    with pytest.raises(ValueError, match="session_id must be a non-empty string"):
        SystemStateMachine(session_id=None)
