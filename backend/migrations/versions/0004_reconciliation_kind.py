"""Classify reconciliation issues while preserving existing notes and statuses."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reconciliation_issues", sa.Column("kind", sa.String(24), nullable=False, server_default="OTHER"))
    op.create_check_constraint(
        "kind", "reconciliation_issues",
        "kind IN ('FEE_ERROR', 'SERVICE_CANCEL', 'RECEIPT_ERROR', 'REFUND_ERROR', "
        "'CORRECTION_ERROR', 'ENCOUNTER_CANCEL', 'OTHER')",
    )


def downgrade():
    op.drop_constraint(op.f("ck_reconciliation_issues_kind"), "reconciliation_issues", type_="check")
    op.drop_column("reconciliation_issues", "kind")
