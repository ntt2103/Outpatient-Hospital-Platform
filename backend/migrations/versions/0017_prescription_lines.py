"""Add validated day counts and catalog snapshots for new prescription lines."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None
LINES = "prescription_items"


def upgrade():
    op.add_column("medications", sa.Column("dispensing_unit", sa.String(40)))
    op.add_column(LINES, sa.Column("form", sa.String(80)))
    op.add_column(LINES, sa.Column("dispensing_unit", sa.String(40)))
    op.add_column(LINES, sa.Column("duration_days", sa.Integer()))
    op.add_column(LINES, sa.Column("line_note", sa.String(500)))
    op.create_check_constraint("duration_days", LINES, "duration_days BETWEEN 1 AND 365")
    op.add_column("prescriptions", sa.Column("unique_lifecycle_guard", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.execute("""
        WITH ranked AS (
            SELECT id, row_number() OVER (
                PARTITION BY encounter_id, (status = 'DRAFT') ORDER BY created_at, id
            ) AS slot
            FROM prescriptions WHERE status IN ('DRAFT','CONFIRMED','HANDED_OVER')
        )
        UPDATE prescriptions p SET unique_lifecycle_guard = false FROM ranked r WHERE r.id = p.id AND r.slot > 1
    """)
    op.create_index("uq_prescriptions_draft", "prescriptions", ["encounter_id"], unique=True,
                    postgresql_where=sa.text("unique_lifecycle_guard AND status = 'DRAFT'"))
    op.create_index("uq_prescriptions_effective", "prescriptions", ["encounter_id"], unique=True,
                    postgresql_where=sa.text("unique_lifecycle_guard AND status IN ('CONFIRMED','HANDED_OVER')"))


def downgrade():
    op.drop_index("uq_prescriptions_draft", table_name="prescriptions")
    op.drop_index("uq_prescriptions_effective", table_name="prescriptions")
    op.drop_column("prescriptions", "unique_lifecycle_guard")
    op.drop_constraint(op.f("ck_prescription_items_duration_days"), LINES, type_="check")
    for field in ("line_note", "duration_days", "dispensing_unit", "form"):
        op.drop_column(LINES, field)
    op.drop_column("medications", "dispensing_unit")
