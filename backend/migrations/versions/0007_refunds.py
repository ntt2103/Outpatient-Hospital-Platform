"""Record actual refunds and keep their original documents."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("audit_logs", "reason", existing_type=sa.String(500), type_=sa.Text())
    op.create_table(
        "refunds",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("encounter_id", sa.BigInteger(), sa.ForeignKey("encounters.id"), nullable=False, index=True),
        sa.Column("issue_id", sa.BigInteger(), sa.ForeignKey("reconciliation_issues.id"), nullable=False, index=True),
        sa.Column("payment_id", sa.BigInteger(), sa.ForeignKey("payments.id"), nullable=False, index=True),
        sa.Column("code", sa.String(32), nullable=False, unique=True),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("method", sa.String(12), nullable=False),
        sa.Column("reference", sa.String(120)),
        sa.Column("reference_key", sa.String(240)),
        sa.Column("override_reason", sa.String(1000)),
        sa.Column("reason", sa.String(1000), nullable=False),
        sa.Column("recorded_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("document_snapshot", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("method IN ('CASH', 'TRANSFER')", name="method"),
        sa.CheckConstraint("amount BETWEEN 1 AND 1000000000000", name="amount"),
        sa.CheckConstraint("method <> 'TRANSFER' OR reference_key IS NOT NULL", name="transfer_reference"),
    )
    op.create_index("ix_refunds_transfer_reference", "refunds", ["reference_key"], postgresql_where=sa.text("method = 'TRANSFER'"))


def downgrade():
    op.drop_table("refunds")
    op.alter_column("audit_logs", "reason", existing_type=sa.Text(), type_=sa.String(500))
