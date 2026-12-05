"""Indexes for bounded session and idempotency retention purges.

Revision ID: 0002_retention_purge
Revises: 0001_initial_viva_schema
Create Date: 2026-12-05

PostgreSQL 16.2 EXPLAIN (ANALYZE, BUFFERS) comparisons on 200,000-row disposable
fixtures are recorded in docs/operations/retention-backup-restore-runbook.md.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0002_retention_purge"
down_revision: Union[str, Sequence[str], None] = "0001_initial_viva_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add only indexes supported by disposable PostgreSQL 16.2 plan evidence."""
    op.create_index(
        "ix_candidate_sessions_expires_at",
        "candidate_sessions",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_candidate_sessions_created_at",
        "candidate_sessions",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_idempotency_records_lease_expires_at",
        "idempotency_records",
        ["lease_expires_at"],
        unique=False,
    )


def downgrade() -> None:
    """Drop only retention indexes; application tables and rows remain untouched."""
    op.drop_index("ix_idempotency_records_lease_expires_at", table_name="idempotency_records")
    op.drop_index("ix_candidate_sessions_created_at", table_name="candidate_sessions")
    op.drop_index("ix_candidate_sessions_expires_at", table_name="candidate_sessions")
