"""Add immutable fee adjustments and a separate financial version."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("encounters", sa.Column("financial_version", sa.BigInteger(), nullable=False, server_default="1"))
    op.create_table(
        "charge_adjustments",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("encounter_id", sa.BigInteger(), sa.ForeignKey("encounters.id"), nullable=False, index=True),
        sa.Column("issue_id", sa.BigInteger(), sa.ForeignKey("reconciliation_issues.id"), nullable=False, index=True),
        sa.Column("charge_id", sa.BigInteger(), sa.ForeignKey("charges.id"), nullable=False, index=True),
        sa.Column("delta_amount", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("approved_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reverses_adjustment_id", sa.BigInteger(), sa.ForeignKey("charge_adjustments.id"), index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("delta_amount <> 0 AND delta_amount BETWEEN -1000000000000 AND 1000000000000", name="delta"),
    )


def downgrade():
    op.drop_table("charge_adjustments")
    op.drop_column("encounters", "financial_version")
