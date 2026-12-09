"""Add accounts, role authentication, and study entitlements."""

from alembic import op
import sqlalchemy as sa

revision = "0003_accounts_rbac_study"
down_revision = "0002_retention_purge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(32), nullable=False, server_default='learner'),
        sa.Column("status", sa.String(32), nullable=False, server_default='ACTIVE'),
        sa.Column("token_version", sa.Integer, nullable=False, server_default='1'),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="accounts_pkey"),
        sa.UniqueConstraint('email', name="uq_accounts_email"),
    )
    op.create_table(
        "study_entitlements",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("account_id", sa.String(36), nullable=False),
        sa.Column("plan_code", sa.String(32), nullable=False, server_default='FREE_TRIAL'),
        sa.Column("status", sa.String(32), nullable=False, server_default='ACTIVE'),
        sa.Column("free_turns_limit", sa.Integer, nullable=False, server_default='5'),
        sa.Column("free_turns_used", sa.Integer, nullable=False, server_default='0'),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer, nullable=False, server_default='1'),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], name="study_entitlements_account_id_fkey", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="study_entitlements_pkey"),
        sa.UniqueConstraint('account_id', name="uq_study_entitlements_account_id"),
        sa.CheckConstraint("free_turns_limit >= 0", name="chk_study_entitlements_limit_nonneg"),
        sa.CheckConstraint("free_turns_used >= 0", name="chk_study_entitlements_used_nonneg"),
    )
    op.create_table(
        "study_usage_ledger",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("account_id", sa.String(36), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("outcome_type", sa.String(32), nullable=False),
        sa.Column("credits_delta", sa.Integer, nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], name="study_usage_ledger_account_id_fkey", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="study_usage_ledger_pkey"),
        sa.UniqueConstraint('account_id', 'idempotency_key', name="uq_study_usage_account_idem"),
    )
    op.create_table(
        "admin_audit_logs",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("actor_account_id", sa.String(36), nullable=True),
        sa.Column("actor_role", sa.String(32), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target_account_id", sa.String(36), nullable=True),
        sa.Column("details_json", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["actor_account_id"], ["accounts.id"], name="admin_audit_logs_actor_account_id_fkey", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="admin_audit_logs_pkey"),
    )
    op.create_table(
        "revoked_tokens",
        sa.Column("jti", sa.String(64), nullable=False),
        sa.Column("account_id", sa.String(36), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], name="revoked_tokens_account_id_fkey", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("jti", name="revoked_tokens_pkey"),
    )

    if op.get_context().dialect.name == "sqlite":
        op.execute(
            "ALTER TABLE candidates ADD COLUMN account_id VARCHAR(36) "
            "CONSTRAINT candidates_account_id_fkey REFERENCES accounts (id) ON DELETE SET NULL"
        )
    else:
        op.add_column("candidates", sa.Column("account_id", sa.String(36), nullable=True))
        op.create_foreign_key(
            "candidates_account_id_fkey", "candidates", "accounts",
            ["account_id"], ["id"], ondelete="SET NULL",
        )
    op.create_index("ix_candidates_account_id", "candidates", ["account_id"])


def downgrade() -> None:
    op.drop_index("ix_candidates_account_id", table_name="candidates")
    if op.get_context().dialect.name != "sqlite":
        op.drop_constraint("candidates_account_id_fkey", "candidates", type_="foreignkey")
    op.drop_column("candidates", "account_id")
    op.drop_table("revoked_tokens")
    op.drop_table("admin_audit_logs")
    op.drop_table("study_usage_ledger")
    op.drop_table("study_entitlements")
    op.drop_table("accounts")
