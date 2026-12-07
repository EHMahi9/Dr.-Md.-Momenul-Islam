import uuid
from datetime import datetime, timezone, timedelta
from sqlalchemy import (
    Column, String, Integer, Float, Boolean, DateTime, ForeignKey, 
    Text, JSON, UniqueConstraint, Index, CheckConstraint
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()

class Candidate(Base):
    __tablename__ = "candidates"
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    external_id = Column(String(64), unique=True, nullable=False, index=True) # Pseudonymized identifier
    status = Column(String(32), default="ACTIVE", nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    sessions = relationship("CandidateSession", back_populates="candidate", cascade="all, delete-orphan")

class CandidateSession(Base):
    __tablename__ = "candidate_sessions"
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    candidate_id = Column(String(36), ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False, index=True)
    session_state = Column(String(32), nullable=False, default="INITIALIZED")
    turn_counter = Column(Integer, default=0, nullable=False)
    process_generation_id = Column(String(36), nullable=False)
    version = Column(Integer, default=1, nullable=False)
    idle_ttl_sec = Column(Integer, default=900, server_default="900", nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    last_activity_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    candidate = relationship("Candidate", back_populates="sessions")
    turns = relationship("CandidateTurn", back_populates="session", cascade="all, delete-orphan")
    __table_args__ = (
        CheckConstraint("idle_ttl_sec > 0", name="chk_candidate_session_idle_ttl_positive"),
    )

class CandidateTurn(Base):
    __tablename__ = "candidate_turns"
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String(36), ForeignKey("candidate_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    turn_index = Column(Integer, nullable=False)
    turn_state = Column(String(32), nullable=False, default="RECEIVED")
    retrieval_state = Column(String(32), nullable=False, default="PENDING")
    eval_state = Column(String(32), nullable=False, default="PENDING_EVAL")
    user_input = Column(Text, nullable=False)
    safe_response = Column(Text, nullable=True) # Nullable while turn is pending
    version = Column(Integer, default=1, nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    session = relationship("CandidateSession", back_populates="turns")
    evaluation = relationship("Evaluation", back_populates="turn", uselist=False, cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint("session_id", "turn_index", name="uq_session_turn_index"),)

class Evaluation(Base):
    __tablename__ = "evaluations"
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    turn_id = Column(String(36), ForeignKey("candidate_turns.id", ondelete="CASCADE"), unique=True, nullable=False)
    score = Column(Float, nullable=False, default=0.0)
    rubric_version = Column(String(32), nullable=False, default="VIVA_RUBRIC_2026_V1")
    rubric_scores = Column(JSON, nullable=False)
    unsafe_drain_flag = Column(Boolean, default=False, nullable=False)
    eval_outcome = Column(String(32), nullable=False, default="EVALUATED")
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    turn = relationship("CandidateTurn", back_populates="evaluation")
    __table_args__ = (CheckConstraint("score >= 0.0 AND score <= 1.0", name="chk_evaluation_score_bounds"),)

class EmergencyAudit(Base):
    __tablename__ = "emergency_audits"
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String(36), ForeignKey("candidate_sessions.id", ondelete="SET NULL"), nullable=True)
    query_intent_category = Column(String(64), nullable=False) # Privacy: Category only, NO raw personal symptoms!
    input_length_chars = Column(Integer, nullable=False)
    reason_code = Column(String(64), nullable=False)
    timestamp = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    candidate_id = Column(String(36), nullable=False)
    endpoint = Column(String(64), nullable=False)
    operation = Column(String(64), nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    canonical_request_hash = Column(String(64), nullable=False)
    status = Column(String(32), nullable=False, default="CLAIMED") # CLAIMED, COMPLETED
    owner_lease_token = Column(String(36), nullable=False)
    epoch = Column(Integer, default=1, nullable=False)
    lease_expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    response_payload = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (
        UniqueConstraint("candidate_id", "endpoint", "operation", "idempotency_key", name="uq_idempotency_scope"),
        Index("ix_idempotency_lookup", "candidate_id", "endpoint", "operation", "idempotency_key"),
    )

class NonceLedger(Base):
    __tablename__ = "nonce_ledger"
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    candidate_id = Column(String(36), nullable=False, index=True)
    nonce_hex = Column(String(64), nullable=False, index=True)
    expires_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc) + timedelta(minutes=15), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (
        UniqueConstraint("candidate_id", "nonce_hex", name="uq_candidate_nonce"),
    )
