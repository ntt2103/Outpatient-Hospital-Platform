"""Preserve discarded medical drafts and their reason."""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None
TABLE = "medical_record_versions"


def upgrade():
    op.add_column(TABLE, sa.Column("discard_reason", sa.String(500)))
    op.drop_constraint(op.f("ck_medical_record_versions_status"), TABLE, type_="check")
    op.create_check_constraint("status", TABLE, "status IN ('DRAFT', 'CONFIRMED', 'SUPERSEDED', 'DISCARDED')")


def downgrade():
    op.execute("UPDATE medical_record_versions SET status = 'SUPERSEDED' WHERE status = 'DISCARDED'")
    op.drop_constraint(op.f("ck_medical_record_versions_status"), TABLE, type_="check")
    op.create_check_constraint("status", TABLE, "status IN ('DRAFT', 'CONFIRMED', 'SUPERSEDED')")
    op.drop_column(TABLE, "discard_reason")
