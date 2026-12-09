"""Add Google learner identities and short-lived session handoffs."""

import sqlalchemy as sa
from alembic import op

revision = "0004_google_oauth"
down_revision = "0003_accounts_rbac_study"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind()) if not op.get_context().as_sql else None
    # Unversioned SQLite development bootstrap may already have applied these additions.
    sqlite_bootstrap = inspector is not None and inspector.bind.dialect.name == "sqlite"
    if not sqlite_bootstrap or not any(col["name"] == "google_sub" for col in inspector.get_columns("accounts")):
        op.add_column("accounts", sa.Column("google_sub", sa.String(255), nullable=True))
    op.create_index("ix_accounts_google_sub", "accounts", ["google_sub"], unique=True, if_not_exists=True)
    if not sqlite_bootstrap or not inspector.has_table("google_oauth_handoffs"):
        op.create_table(
            "google_oauth_handoffs",
            sa.Column("code_hash", sa.String(64), primary_key=True),
            sa.Column("account_id", sa.String(36), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    op.create_index(
        "ix_google_oauth_handoffs_expires_at", "google_oauth_handoffs", ["expires_at"], if_not_exists=True,
    )


def downgrade():
    op.drop_table("google_oauth_handoffs")
    op.drop_index("ix_accounts_google_sub", table_name="accounts")
    op.drop_column("accounts", "google_sub")
