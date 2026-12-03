"""Store clinical draft details without inventing findings for historic records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None
TABLE = "medical_record_versions"


def upgrade():
    op.add_column(TABLE, sa.Column("vitals", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column(TABLE, sa.Column("allergy_status", sa.String(20), nullable=False, server_default="UNKNOWN"))
    op.add_column(TABLE, sa.Column("allergy_notes", sa.String(1000)))
    op.add_column(TABLE, sa.Column("conclusion", sa.Text(), nullable=False, server_default=""))
    op.add_column(TABLE, sa.Column("disposition", sa.String(20)))
    op.add_column(TABLE, sa.Column("follow_up", sa.String(1000)))
    op.add_column(TABLE, sa.Column("no_diagnosis_reason", sa.String(500)))
    op.add_column(TABLE, sa.Column("supersedes_id", sa.BigInteger(), sa.ForeignKey(f"{TABLE}.id")))
    op.create_check_constraint("allergy_status", TABLE, "allergy_status IN ('UNKNOWN', 'NONE_KNOWN', 'HAS_ALLERGIES')")
    op.create_check_constraint("disposition", TABLE, "disposition IN ('COMPLETED', 'LEFT_EARLY', 'REFERRED')")


def downgrade():
    op.drop_constraint(op.f("ck_medical_record_versions_disposition"), TABLE, type_="check")
    op.drop_constraint(op.f("ck_medical_record_versions_allergy_status"), TABLE, type_="check")
    for field in ("supersedes_id", "no_diagnosis_reason", "follow_up", "disposition", "conclusion", "allergy_notes", "allergy_status", "vitals"):
        op.drop_column(TABLE, field)
