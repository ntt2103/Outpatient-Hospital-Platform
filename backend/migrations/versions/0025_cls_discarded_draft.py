"""Keep discarded laboratory drafts separate from revoked results."""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None
TABLE = "service_results"
CONSTRAINT = "ck_service_results_status"


def upgrade():
    op.add_column(TABLE, sa.Column("discard_reason", sa.String(500)))
    op.drop_constraint(op.f(CONSTRAINT), TABLE, type_="check")
    op.execute("UPDATE service_results SET status = 'DISCARDED', discard_reason = withdrawal_reason "
               "WHERE status = 'WITHDRAWN' AND confirmed_at IS NULL")
    op.create_check_constraint("status", TABLE, "status IN ('DRAFT','CONFIRMED','SUPERSEDED','WITHDRAWN','DISCARDED')")


def downgrade():
    op.drop_constraint(op.f(CONSTRAINT), TABLE, type_="check")
    op.execute("UPDATE service_results SET status = 'WITHDRAWN', withdrawal_reason = discard_reason WHERE status = 'DISCARDED'")
    op.create_check_constraint("status", TABLE, "status IN ('DRAFT','CONFIRMED','SUPERSEDED','WITHDRAWN')")
    op.drop_column(TABLE, "discard_reason")
