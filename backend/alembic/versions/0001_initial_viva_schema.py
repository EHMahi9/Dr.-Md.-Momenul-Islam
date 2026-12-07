"""Initial Stage 3.2-B.4.20 7-table viva PostgreSQL schema baseline.

Revision ID: 0001_initial_viva_schema
Revises:
Create Date: 2026-11-27 00:00:00+00:00

NOTE FOR OPERATORS:
- Preserves the exact audited PostgreSQL schema (columns, types, defaults, PKs,
  FK ON DELETE clauses, CHECK constraints, unique constraint names including
  ``evaluations_turn_id_key``, and indexes).
- Does NOT manage external SQLite sidecar files (``viva_auth_sessions.db``,
  ``viva_idempotency.db``).
- ``downgrade()`` drops all seven application tables and MUST ONLY be used on
  disposable test databases — NEVER as an operational rollback shortcut on
  persistent databases (use verified backup/restore instead).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0001_initial_viva_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the initial 7-table viva PostgreSQL schema."""
    op.create_table(
        "candidates",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("external_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="candidates_pkey"),
    )
    op.create_index("ix_candidates_external_id", "candidates", ["external_id"], unique=True)

    op.create_table(
        "candidate_sessions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("candidate_id", sa.String(length=36), nullable=False),
        sa.Column("session_state", sa.String(length=32), nullable=False),
        sa.Column("turn_counter", sa.Integer(), nullable=False),
        sa.Column("process_generation_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("idle_ttl_sec", sa.Integer(), server_default="900", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("idle_ttl_sec > 0", name="chk_candidate_session_idle_ttl_positive"),
        sa.ForeignKeyConstraint(
            ["candidate_id"],
            ["candidates.id"],
            name="candidate_sessions_candidate_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="candidate_sessions_pkey"),
    )
    op.create_index(
        "ix_candidate_sessions_candidate_id",
        "candidate_sessions",
        ["candidate_id"],
        unique=False,
    )

    op.create_table(
        "candidate_turns",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("turn_index", sa.Integer(), nullable=False),
        sa.Column("turn_state", sa.String(length=32), nullable=False),
        sa.Column("retrieval_state", sa.String(length=32), nullable=False),
        sa.Column("eval_state", sa.String(length=32), nullable=False),
        sa.Column("user_input", sa.Text(), nullable=False),
        sa.Column("safe_response", sa.Text(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["candidate_sessions.id"],
            name="candidate_turns_session_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="candidate_turns_pkey"),
        sa.UniqueConstraint("session_id", "turn_index", name="uq_session_turn_index"),
    )
    op.create_index(
        "ix_candidate_turns_session_id",
        "candidate_turns",
        ["session_id"],
        unique=False,
    )

    op.create_table(
        "evaluations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("turn_id", sa.String(length=36), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("rubric_version", sa.String(length=32), nullable=False),
        sa.Column("rubric_scores", sa.JSON(), nullable=False),
        sa.Column("unsafe_drain_flag", sa.Boolean(), nullable=False),
        sa.Column("eval_outcome", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("score >= 0.0 AND score <= 1.0", name="chk_evaluation_score_bounds"),
        sa.ForeignKeyConstraint(
            ["turn_id"],
            ["candidate_turns.id"],
            name="evaluations_turn_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="evaluations_pkey"),
        sa.UniqueConstraint("turn_id", name="evaluations_turn_id_key"),
    )

    op.create_table(
        "emergency_audits",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=True),
        sa.Column("query_intent_category", sa.String(length=64), nullable=False),
        sa.Column("input_length_chars", sa.Integer(), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["candidate_sessions.id"],
            name="emergency_audits_session_id_fkey",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="emergency_audits_pkey"),
    )

    op.create_table(
        "idempotency_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("candidate_id", sa.String(length=36), nullable=False),
        sa.Column("endpoint", sa.String(length=64), nullable=False),
        sa.Column("operation", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("canonical_request_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("owner_lease_token", sa.String(length=36), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("response_payload", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="idempotency_records_pkey"),
        sa.UniqueConstraint(
            "candidate_id",
            "endpoint",
            "operation",
            "idempotency_key",
            name="uq_idempotency_scope",
        ),
    )
    op.create_index(
        "ix_idempotency_lookup",
        "idempotency_records",
        ["candidate_id", "endpoint", "operation", "idempotency_key"],
        unique=False,
    )

    op.create_table(
        "nonce_ledger",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("candidate_id", sa.String(length=36), nullable=False),
        sa.Column("nonce_hex", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="nonce_ledger_pkey"),
        sa.UniqueConstraint("candidate_id", "nonce_hex", name="uq_candidate_nonce"),
    )
    op.create_index("ix_nonce_ledger_candidate_id", "nonce_ledger", ["candidate_id"], unique=False)
    op.create_index("ix_nonce_ledger_nonce_hex", "nonce_ledger", ["nonce_hex"], unique=False)
    op.create_index("ix_nonce_ledger_expires_at", "nonce_ledger", ["expires_at"], unique=False)


def downgrade() -> None:
    """Destructively drop all 7 application tables (disposable test databases ONLY)."""
    op.drop_index("ix_nonce_ledger_expires_at", table_name="nonce_ledger")
    op.drop_index("ix_nonce_ledger_nonce_hex", table_name="nonce_ledger")
    op.drop_index("ix_nonce_ledger_candidate_id", table_name="nonce_ledger")
    op.drop_table("nonce_ledger")

    op.drop_index("ix_idempotency_lookup", table_name="idempotency_records")
    op.drop_table("idempotency_records")

    op.drop_table("emergency_audits")
    op.drop_table("evaluations")

    op.drop_index("ix_candidate_turns_session_id", table_name="candidate_turns")
    op.drop_table("candidate_turns")

    op.drop_index("ix_candidate_sessions_candidate_id", table_name="candidate_sessions")
    op.drop_table("candidate_sessions")

    op.drop_index("ix_candidates_external_id", table_name="candidates")
    op.drop_table("candidates")
