"""Distinguish automatic transitions from user commands in status history."""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("status_history", sa.Column("actor_type", sa.String(12), nullable=False, server_default="LEGACY"))
    op.alter_column("status_history", "actor_type", server_default="USER")
    op.create_check_constraint(op.f("ck_status_history_actor_type"), "status_history", "actor_type IN ('USER', 'SYSTEM', 'LEGACY')")


def downgrade():
    op.drop_constraint(op.f("ck_status_history_actor_type"), "status_history", type_="check")
    op.drop_column("status_history", "actor_type")
