import uuid
from datetime import datetime, timezone, timedelta
from sqlalchemy import (
    Column, String, Integer, Float, Boolean, DateTime, ForeignKey, 
    Text, JSON, UniqueConstraint, Index, CheckConstraint, PrimaryKeyConstraint, event, inspect
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()

class Candidate(Base):
    __tablename__ = "candidates"
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    external_id = Column(String(64), unique=True, nullable=False, index=True) # Pseudonymized identifier
    status = Column(String(32), default="ACTIVE", nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    account_id = Column(
        String(36), ForeignKey("accounts.id", name="candidates_account_id_fkey", ondelete="SET NULL"),
        nullable=True, index=True,
    )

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


GOOGLE_ONLY_PASSWORD = "!google-only"


class Account(Base):
    __tablename__ = "accounts"
    id = Column(String(36), nullable=False, default=lambda: str(uuid.uuid4()))
    email = Column(String(255), nullable=False)
    password_hash = Column(String(255), nullable=False)
    google_sub = Column(String(255), nullable=True, unique=True, index=True)
    role = Column(String(32), nullable=False, server_default='learner', default='learner')
    status = Column(String(32), nullable=False, server_default='ACTIVE', default='ACTIVE')
    token_version = Column(Integer, nullable=False, server_default='1', default=1)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        PrimaryKeyConstraint("id", name="accounts_pkey"),
        UniqueConstraint('email', name="uq_accounts_email"),
    )


    @property
    def has_password(self) -> bool:
        return self.password_hash != GOOGLE_ONLY_PASSWORD


class GoogleOAuthHandoff(Base):
    __tablename__ = "google_oauth_handoffs"
    code_hash = Column(String(64), primary_key=True)
    account_id = Column(String(36), ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False)


class StudyEntitlement(Base):
    __tablename__ = "study_entitlements"
    id = Column(String(36), nullable=False, default=lambda: str(uuid.uuid4()))
    account_id = Column(String(36), ForeignKey("accounts.id", name="study_entitlements_account_id_fkey", ondelete="CASCADE"), nullable=False)
    plan_code = Column(String(32), nullable=False, server_default='FREE_TRIAL', default='FREE_TRIAL')
    status = Column(String(32), nullable=False, server_default='ACTIVE', default='ACTIVE')
    free_turns_limit = Column(Integer, nullable=False, server_default='5', default=5)
    free_turns_used = Column(Integer, nullable=False, server_default='0', default=0)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    version = Column(Integer, nullable=False, server_default='1', default=1)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        PrimaryKeyConstraint("id", name="study_entitlements_pkey"),
        UniqueConstraint('account_id', name="uq_study_entitlements_account_id"),
        CheckConstraint("free_turns_limit >= 0", name="chk_study_entitlements_limit_nonneg"),
        CheckConstraint("free_turns_used >= 0", name="chk_study_entitlements_used_nonneg"),
    )


class StudyUsageLedger(Base):
    __tablename__ = "study_usage_ledger"
    id = Column(String(36), nullable=False, default=lambda: str(uuid.uuid4()))
    account_id = Column(String(36), ForeignKey("accounts.id", name="study_usage_ledger_account_id_fkey", ondelete="CASCADE"), nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    outcome_type = Column(String(32), nullable=False)
    credits_delta = Column(Integer, nullable=False)
    request_digest = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        PrimaryKeyConstraint("id", name="study_usage_ledger_pkey"),
        UniqueConstraint('account_id', 'idempotency_key', name="uq_study_usage_account_idem"),
    )


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_logs"
    id = Column(String(36), nullable=False, default=lambda: str(uuid.uuid4()))
    actor_account_id = Column(String(36), ForeignKey("accounts.id", name="admin_audit_logs_actor_account_id_fkey", ondelete="SET NULL"), nullable=True)
    actor_role = Column(String(32), nullable=False)
    action = Column(String(64), nullable=False)
    target_account_id = Column(String(36), nullable=True)
    details_json = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        PrimaryKeyConstraint("id", name="admin_audit_logs_pkey"),
    )


class RevokedToken(Base):
    __tablename__ = "revoked_tokens"
    jti = Column(String(64), nullable=False)
    account_id = Column(String(36), ForeignKey("accounts.id", name="revoked_tokens_account_id_fkey", ondelete="CASCADE"), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        PrimaryKeyConstraint("jti", name="revoked_tokens_pkey"),
    )

@event.listens_for(Base.metadata, "after_create")
def upgrade_existing_sqlite_candidates(metadata, connection, **kwargs):
    """Add the account link when SQLite dev startup opens a pre-Phase 1 database."""
    if connection.dialect.name != "sqlite":
        return
    inspector = inspect(connection)
    if not inspector.has_table("candidates") or not inspector.has_table("accounts"):
        return
    if "account_id" in {column["name"] for column in inspector.get_columns("candidates")}:
        return
    connection.exec_driver_sql(
        "ALTER TABLE candidates ADD COLUMN account_id VARCHAR(36) "
        "CONSTRAINT candidates_account_id_fkey REFERENCES accounts (id) ON DELETE SET NULL"
    )
    connection.exec_driver_sql("CREATE INDEX ix_candidates_account_id ON candidates (account_id)")
