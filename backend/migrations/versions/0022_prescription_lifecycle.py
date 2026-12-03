"""Distinguish superseded prescriptions, discarded drafts and cancelled documents."""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None
TABLE = "prescriptions"
CONSTRAINT = "ck_prescriptions_status"


def upgrade():
    op.add_column(TABLE, sa.Column("terminal_reason", sa.String(500)))
    op.drop_constraint(op.f(CONSTRAINT), TABLE, type_="check")
    op.execute("UPDATE prescriptions SET status = 'SUPERSEDED' WHERE status = 'REPLACED'")
    op.execute("UPDATE prescriptions SET status = 'DISCARDED', terminal_reason = reason "
               "WHERE status = 'CANCELLED' AND confirmed_at IS NULL")
    op.create_check_constraint("status", TABLE, "status IN ('DRAFT','CONFIRMED','HANDED_OVER','SUPERSEDED','CANCELLED','DISCARDED')")


def downgrade():
    op.drop_constraint(op.f(CONSTRAINT), TABLE, type_="check")
    op.execute("UPDATE prescriptions SET status = 'REPLACED' WHERE status = 'SUPERSEDED'")
    op.execute("UPDATE prescriptions SET status = 'CANCELLED' WHERE status = 'DISCARDED'")
    op.create_check_constraint("status", TABLE, "status IN ('DRAFT','CONFIRMED','HANDED_OVER','REPLACED','CANCELLED')")
    op.drop_column(TABLE, "terminal_reason")
