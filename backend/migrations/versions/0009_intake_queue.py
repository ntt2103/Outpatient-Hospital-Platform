"""Preserve first completion and serialize new active visits per patient and room."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("encounters", sa.Column("first_completed_at", sa.DateTime(timezone=True)))
    op.add_column("encounters", sa.Column("intake_guard", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.execute("""
        UPDATE encounters e SET first_completed_at = coalesce(
            (SELECT min(h.created_at) FROM status_history h WHERE h.encounter_id = e.id AND h.to_status = 'COMPLETED'),
            e.completed_at
        )
    """)
    # Existing duplicate active visits retain their state. Application checks still see every active visit.
    op.execute("""
        WITH ranked AS (
            SELECT id, row_number() OVER (PARTITION BY patient_id, room_id ORDER BY checked_in_at, id) AS slot
            FROM encounters WHERE first_completed_at IS NULL
                AND status IN ('RECEIVED','WAITING','IN_EXAM','WAITING_CLS','CLINICAL_DONE')
        )
        UPDATE encounters e SET intake_guard = false FROM ranked r WHERE r.id = e.id AND r.slot > 1
    """)
    op.create_index(
        "uq_encounters_first_active_room", "encounters", ["patient_id", "room_id"], unique=True,
        postgresql_where=sa.text("intake_guard AND first_completed_at IS NULL "
                                 "AND status IN ('RECEIVED','WAITING','IN_EXAM','WAITING_CLS','CLINICAL_DONE')"),
    )


def downgrade():
    op.drop_index("uq_encounters_first_active_room", table_name="encounters")
    op.drop_column("encounters", "intake_guard")
    op.drop_column("encounters", "first_completed_at")
