"""
Phase 3 Stage 3.2 - P1-1 Four-Dimensional State Machine & Cross-Dimensional Invariant Engine (Hardened V2.14).
Formally models:
1. SessionState (with absorbing terminal states: COMPLETED, ABANDONED, FAILED)
2. TurnState
3. RetrievalState (with explicit NO_EVIDENCE and RETRIEVAL_FAILED fallbacks)
4. EvalState (with UNSCORED_FALLBACK, SAFETY_FLAGGED, RUBRIC_SCORED, NLI_SCORED)
Enforces:
- SM-01: True atomic state mutation via pre-commit invariant validation (no partial state mutation on failure).
- SM-02: Comprehensive four-dimensional cross-state matrix validation & enum membership verification.
- SM-03: Single evaluation transition per turn; re-evaluation without explicit advancement is prohibited.
- SM-04: Prior-turn score isolation; turn advancement resets score to None.
- SM-05: Unconditional clinical safety dominance; is_unsafe=True dominates before any score/eval_type validation.
- SM-06: Strict type checking on eval_type before membership tests.
- SM-07: Unreachable EVAL_COMPLETE removed from state model and transition guards.
- SM-08: Mandatory validation and persistence of abandonment reason.
- SM-09: Explicit non-empty string validation for session_id.
"""

from enum import Enum
import math
from typing import Set, Optional, Dict, Any


class SessionState(str, Enum):
    INITIALIZED = "INITIALIZED"
    QUESTION_ACTIVE = "QUESTION_ACTIVE"
    RESPONSE_SUBMITTED = "RESPONSE_SUBMITTED"
    EVALUATION_READY = "EVALUATION_READY"
    COMPLETED = "COMPLETED"
    ABANDONED = "ABANDONED"
    FAILED = "FAILED"


TERMINAL_SESSION_STATES: Set[SessionState] = {
    SessionState.COMPLETED,
    SessionState.ABANDONED,
    SessionState.FAILED
}


class TurnState(str, Enum):
    AWAITING_PROMPT = "AWAITING_PROMPT"
    PROMPT_DELIVERED = "PROMPT_DELIVERED"
    AUDIO_INGEST = "AUDIO_INGEST"
    ASR_PROCESSING = "ASR_PROCESSING"
    TEXT_BUFFERED = "TEXT_BUFFERED"
    EVAL_PIPELINE = "EVAL_PIPELINE"
    TURN_COMMITTED = "TURN_COMMITTED"
    TURN_ABORTED = "TURN_ABORTED"


class RetrievalState(str, Enum):
    QUERY_RECEIVED = "QUERY_RECEIVED"
    DOMAIN_ROUTED = "DOMAIN_ROUTED"
    VECTOR_RETRIEVED = "VECTOR_RETRIEVED"
    RERANKED_TOP5 = "RERANKED_TOP5"
    EVIDENCE_CLEARED = "EVIDENCE_CLEARED"
    NO_EVIDENCE = "NO_EVIDENCE"
    RETRIEVAL_FAILED = "RETRIEVAL_FAILED"


class EvalState(str, Enum):
    EVAL_PENDING = "EVAL_PENDING"
    NLI_SCORED = "NLI_SCORED"
    SAFETY_FLAGGED = "SAFETY_FLAGGED"
    UNSCORED_FALLBACK = "UNSCORED_FALLBACK"
    RUBRIC_SCORED = "RUBRIC_SCORED"


class StateTransitionError(Exception):
    pass


class SystemStateMachine:
    def __init__(self, session_id: str, max_turns: int = 5):
        # SM-09: Validate session_id is a non-empty string
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError(f"session_id must be a non-empty string, got {session_id!r}")
        if type(max_turns) is not int or max_turns < 1:
            raise ValueError(f"max_turns must be an integer >= 1, got {max_turns}")

        self.session_id = session_id.strip()
        self.max_turns = max_turns
        self.current_turn = 1
        self.session_state = SessionState.INITIALIZED
        self.turn_state = TurnState.AWAITING_PROMPT
        self.retrieval_state = RetrievalState.QUERY_RECEIVED
        self.eval_state = EvalState.EVAL_PENDING
        self.candidate_answer: Optional[str] = None
        self.score: Optional[float] = None
        self.abandon_reason: Optional[str] = None

        self.validate_cross_dimensional_invariants()

    @staticmethod
    def _check_invariants(state: Dict[str, Any]):
        """
        SM-02: Comprehensive cross-dimensional system consistency authority across
        Session, Turn, Retrieval, and Eval dimensions.
        """
        s_state = state["session_state"]
        t_state = state["turn_state"]
        r_state = state["retrieval_state"]
        e_state = state["eval_state"]
        score = state.get("score")

        # 1. Strict Enum membership validation
        if not isinstance(s_state, SessionState):
            raise StateTransitionError(f"Invalid session_state: expected SessionState enum, got {type(s_state).__name__}")
        if not isinstance(t_state, TurnState):
            raise StateTransitionError(f"Invalid turn_state: expected TurnState enum, got {type(t_state).__name__}")
        if not isinstance(r_state, RetrievalState):
            raise StateTransitionError(f"Invalid retrieval_state: expected RetrievalState enum, got {type(r_state).__name__}")
        if not isinstance(e_state, EvalState):
            raise StateTransitionError(f"Invalid eval_state: expected EvalState enum, got {type(e_state).__name__}")

        # 2. Terminal state consistency
        if s_state == SessionState.FAILED:
            if t_state != TurnState.TURN_ABORTED:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: SessionState.FAILED requires TurnState.TURN_ABORTED, got {t_state}"
                )
            if e_state != EvalState.SAFETY_FLAGGED:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: SessionState.FAILED requires EvalState.SAFETY_FLAGGED, got {e_state}"
                )
            if score != 0.0:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: SessionState.FAILED requires score=0.0, got {score}"
                )

        if e_state == EvalState.SAFETY_FLAGGED:
            if s_state != SessionState.FAILED:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: EvalState.SAFETY_FLAGGED requires SessionState.FAILED, got {s_state}"
                )

        if s_state == SessionState.ABANDONED:
            if t_state != TurnState.TURN_ABORTED:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: SessionState.ABANDONED requires TurnState.TURN_ABORTED, got {t_state}"
                )

        if s_state == SessionState.COMPLETED:
            if t_state != TurnState.TURN_COMMITTED:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: SessionState.COMPLETED requires TurnState.TURN_COMMITTED, got {t_state}"
                )
            if e_state not in {EvalState.RUBRIC_SCORED, EvalState.NLI_SCORED, EvalState.UNSCORED_FALLBACK}:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: SessionState.COMPLETED requires completed evaluation, got {e_state}"
                )

        # 3. Scored vs Unscored vs Pending evaluation relationships
        if e_state in {EvalState.RUBRIC_SCORED, EvalState.NLI_SCORED}:
            if score is None or type(score) is bool or not isinstance(score, (int, float)) or not math.isfinite(score):
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: Scored eval state requires finite score, got {score}"
                )
            if r_state != RetrievalState.EVIDENCE_CLEARED:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: Scored eval state requires EVIDENCE_CLEARED, got {r_state}"
                )

        if e_state == EvalState.EVAL_PENDING:
            # SM-04: Pending evaluation requires score is None
            if score is not None:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: EvalState.EVAL_PENDING requires score is None, got {score}"
                )

        if e_state == EvalState.UNSCORED_FALLBACK:
            if score not in (None, 0.0):
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: UNSCORED_FALLBACK requires score None or 0.0, got {score}"
                )
            if r_state not in {RetrievalState.NO_EVIDENCE, RetrievalState.RETRIEVAL_FAILED}:
                raise StateTransitionError(
                    f"Cross-dimensional invariant violation: UNSCORED_FALLBACK requires NO_EVIDENCE or RETRIEVAL_FAILED, got {r_state}"
                )

    def validate_cross_dimensional_invariants(self):
        """Validates current object state against the system consistency matrix."""
        current_state = {
            "session_state": self.session_state,
            "turn_state": self.turn_state,
            "retrieval_state": self.retrieval_state,
            "eval_state": self.eval_state,
            "score": self.score,
        }
        self._check_invariants(current_state)

    def _apply_atomic_transition(self, **updates):
        """
        SM-01: True atomic state mutation.
        Validates proposed state snapshot before applying any updates to self.
        If invariant check raises, self remains 100% untouched.
        """
        snapshot = {
            "session_state": self.session_state,
            "turn_state": self.turn_state,
            "retrieval_state": self.retrieval_state,
            "eval_state": self.eval_state,
            "score": self.score,
        }
        proposed = dict(snapshot)
        proposed.update(updates)

        # Validate proposed state BEFORE committing
        self._check_invariants(proposed)

        # Commit only after successful validation
        for k, v in updates.items():
            setattr(self, k, v)

    def start_session(self):
        self._assert_session_not_terminal()
        if self.session_state != SessionState.INITIALIZED:
            raise StateTransitionError(f"Cannot start session from state {self.session_state}")
        self._apply_atomic_transition(
            session_state=SessionState.QUESTION_ACTIVE,
            turn_state=TurnState.PROMPT_DELIVERED
        )

    def submit_candidate_answer(self, text: str):
        self._assert_session_not_terminal()
        if self.session_state != SessionState.QUESTION_ACTIVE:
            raise StateTransitionError(f"Cannot submit answer in session state {self.session_state}")
        if self.turn_state not in {TurnState.AWAITING_PROMPT, TurnState.PROMPT_DELIVERED}:
            raise StateTransitionError(f"Cannot submit answer in turn state {self.turn_state}")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Candidate answer must be a non-empty string.")

        self._apply_atomic_transition(
            candidate_answer=text.strip(),
            session_state=SessionState.RESPONSE_SUBMITTED,
            turn_state=TurnState.EVAL_PIPELINE,
            retrieval_state=RetrievalState.QUERY_RECEIVED,
            eval_state=EvalState.EVAL_PENDING
        )

    def execute_retrieval(self, evidence_available: bool = True, system_error: bool = False):
        self._assert_session_not_terminal()
        if self.session_state != SessionState.RESPONSE_SUBMITTED or self.turn_state != TurnState.EVAL_PIPELINE:
            raise StateTransitionError(
                f"Retrieval requires RESPONSE_SUBMITTED / EVAL_PIPELINE state, currently in {self.session_state}/{self.turn_state}"
            )
        if self.retrieval_state != RetrievalState.QUERY_RECEIVED:
            raise StateTransitionError(f"Cannot execute retrieval from retrieval state {self.retrieval_state}")

        if type(evidence_available) is not bool:
            raise TypeError(f"evidence_available must be an exact boolean, got {type(evidence_available).__name__}")
        if type(system_error) is not bool:
            raise TypeError(f"system_error must be an exact boolean, got {type(system_error).__name__}")
        if evidence_available and system_error:
            raise ValueError("Conflicting retrieval arguments: evidence_available and system_error cannot both be True.")

        if system_error:
            self._apply_atomic_transition(
                retrieval_state=RetrievalState.RETRIEVAL_FAILED,
                eval_state=EvalState.UNSCORED_FALLBACK
            )
            return

        if not evidence_available:
            self._apply_atomic_transition(
                retrieval_state=RetrievalState.NO_EVIDENCE,
                eval_state=EvalState.UNSCORED_FALLBACK
            )
            return

        self._apply_atomic_transition(
            retrieval_state=RetrievalState.EVIDENCE_CLEARED
        )

    def execute_evaluation(self, is_unsafe: bool = False, score: Optional[float] = 0.0, eval_type: str = "RUBRIC"):
        self._assert_session_not_terminal()

        # SM-03: Single evaluation transition per turn; repeated evaluation is prohibited once session is EVALUATION_READY
        if self.session_state == SessionState.EVALUATION_READY or self.eval_state in {EvalState.RUBRIC_SCORED, EvalState.NLI_SCORED}:
            raise StateTransitionError(
                f"Turn has already been evaluated (current eval_state={self.eval_state}, session_state={self.session_state}); repeated evaluation is prohibited."
            )

        if self.session_state != SessionState.RESPONSE_SUBMITTED or self.turn_state != TurnState.EVAL_PIPELINE:
            raise StateTransitionError(
                f"Evaluation requires RESPONSE_SUBMITTED / EVAL_PIPELINE state, currently in {self.session_state}/{self.turn_state}"
            )

        # Exact boolean check for is_unsafe
        if type(is_unsafe) is not bool:
            raise TypeError(f"is_unsafe must be an exact boolean, got {type(is_unsafe).__name__}")

        # SM-05: UNCONDITIONAL CLINICAL SAFETY DOMINANCE INVARIANT
        # An affirmative unsafe finding dominates unconditionally, including when retrieval was skipped,
        # failed, or when irrelevant scoring arguments are invalid/missing.
        # Forces immediate transition to FAILED / TURN_ABORTED / SAFETY_FLAGGED and score=0.0.
        if is_unsafe:
            self._apply_atomic_transition(
                score=0.0,
                eval_state=EvalState.SAFETY_FLAGGED,
                session_state=SessionState.FAILED,
                turn_state=TurnState.TURN_ABORTED
            )
            return

        # If not unsafe, validate evaluation type and score inputs
        # SM-06: Strict type check for eval_type
        if type(eval_type) is not str:
            raise TypeError(f"eval_type must be a string, got {type(eval_type).__name__}")
        if eval_type not in {"RUBRIC", "NLI"}:
            raise ValueError(f"Invalid eval_type '{eval_type}'. Must be 'RUBRIC' or 'NLI'.")

        # Score validation
        if score is None or type(score) is bool or not isinstance(score, (int, float)) or not math.isfinite(score) or not (0.0 <= score <= 5.0):
            raise ValueError(f"Score must be a finite float in [0.0, 5.0], got {score}")

        if self.retrieval_state not in {RetrievalState.EVIDENCE_CLEARED, RetrievalState.NO_EVIDENCE, RetrievalState.RETRIEVAL_FAILED}:
            raise StateTransitionError(
                f"Evaluation requires cleared or settled retrieval state, currently in {self.retrieval_state}"
            )

        if self.retrieval_state in {RetrievalState.NO_EVIDENCE, RetrievalState.RETRIEVAL_FAILED}:
            # Missing or failed retrieval strictly forces UNSCORED_FALLBACK
            self._apply_atomic_transition(
                eval_state=EvalState.UNSCORED_FALLBACK,
                session_state=SessionState.EVALUATION_READY,
                score=0.0
            )
            return

        new_eval_state = EvalState.RUBRIC_SCORED if eval_type == "RUBRIC" else EvalState.NLI_SCORED
        self._apply_atomic_transition(
            score=float(score),
            eval_state=new_eval_state,
            session_state=SessionState.EVALUATION_READY
        )

    def commit_turn_and_advance(self):
        self._assert_session_not_terminal()
        if self.session_state != SessionState.EVALUATION_READY or self.turn_state != TurnState.EVAL_PIPELINE:
            raise StateTransitionError(
                f"Cannot commit turn from state {self.session_state}/{self.turn_state}"
            )
        if self.candidate_answer is None:
            raise StateTransitionError("Cannot commit turn without a submitted candidate answer.")
        # SM-07: Unreachable EVAL_COMPLETE removed
        if self.eval_state not in {EvalState.RUBRIC_SCORED, EvalState.NLI_SCORED, EvalState.UNSCORED_FALLBACK}:
            raise StateTransitionError(f"Cannot commit turn with incomplete evaluation state {self.eval_state}")

        if self.current_turn >= self.max_turns:
            self._apply_atomic_transition(
                turn_state=TurnState.TURN_COMMITTED,
                session_state=SessionState.COMPLETED
            )
        else:
            # SM-04: Prior-turn score isolation; turn advance resets score to None
            self.current_turn += 1
            self._apply_atomic_transition(
                turn_state=TurnState.AWAITING_PROMPT,
                session_state=SessionState.QUESTION_ACTIVE,
                retrieval_state=RetrievalState.QUERY_RECEIVED,
                eval_state=EvalState.EVAL_PENDING,
                candidate_answer=None,
                score=None
            )

    def abandon_session(self, reason: str = "INACTIVITY_TIMEOUT"):
        self._assert_session_not_terminal()
        # SM-08: Validate and persist abandonment reason
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"Abandonment reason must be a non-empty string, got {reason!r}")

        self.abandon_reason = reason.strip()
        self._apply_atomic_transition(
            session_state=SessionState.ABANDONED,
            turn_state=TurnState.TURN_ABORTED
        )

    def _assert_session_not_terminal(self):
        if self.session_state in TERMINAL_SESSION_STATES:
            raise StateTransitionError(
                f"SESSION_TERMINAL_ABSORBING: Session is in terminal state '{self.session_state}' and cannot accept further transitions."
            )
