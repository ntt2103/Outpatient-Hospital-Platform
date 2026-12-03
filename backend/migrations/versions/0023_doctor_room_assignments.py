"""Persist doctor–room assignments that were previously based on departments."""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "doctor_rooms",
        sa.Column("doctor_id", sa.BigInteger(), sa.ForeignKey("doctors.id"), primary_key=True),
        sa.Column("room_id", sa.BigInteger(), sa.ForeignKey("rooms.id"), primary_key=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_index("ix_doctor_rooms_room_id", "doctor_rooms", ["room_id"])
    op.execute("""
        INSERT INTO doctor_rooms (doctor_id, room_id)
        SELECT d.id, r.id FROM doctors d JOIN users u ON u.id = d.user_id
        JOIN rooms r ON r.department_id = u.department_id
    """)


def downgrade():
    op.drop_table("doctor_rooms")
