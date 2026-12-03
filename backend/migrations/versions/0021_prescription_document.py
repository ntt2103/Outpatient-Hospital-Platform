"""Number the prescriptions and store their original print identity."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None
TABLE = "prescriptions"


def upgrade():
    op.add_column(TABLE, sa.Column("revision_no", sa.Integer()))
    op.add_column(TABLE, sa.Column("confirmed_by", sa.BigInteger()))
    op.add_column(TABLE, sa.Column("handed_over_by", sa.BigInteger()))
    op.add_column(TABLE, sa.Column("document_snapshot", JSONB()))
    op.execute("""
        WITH numbered AS (
            SELECT id, row_number() OVER (PARTITION BY encounter_id ORDER BY created_at, id) AS revision_no
            FROM prescriptions
        )
        UPDATE prescriptions p SET revision_no = n.revision_no FROM numbered n WHERE n.id = p.id
    """)
    op.alter_column(TABLE, "revision_no", nullable=False)
    op.create_unique_constraint(None, TABLE, ["encounter_id", "revision_no"])
    for field in ("confirmed_by", "handed_over_by"):
        op.create_foreign_key(None, TABLE, "users", [field], ["id"])


def downgrade():
    for field in ("confirmed_by", "handed_over_by"):
        op.drop_constraint(op.f(f"fk_prescriptions_{field}_users"), TABLE, type_="foreignkey")
        op.drop_column(TABLE, field)
    op.drop_constraint(op.f("uq_prescriptions_encounter_id"), TABLE, type_="unique")
    op.drop_column(TABLE, "document_snapshot")
    op.drop_column(TABLE, "revision_no")
