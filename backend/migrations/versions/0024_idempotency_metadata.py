"""Keep replay status and completion time alongside the committed response."""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None
TABLE = "idempotency_requests"


def upgrade():
    op.add_column(TABLE, sa.Column("response_status", sa.SmallInteger()))
    op.add_column(TABLE, sa.Column("completed_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column(TABLE, "completed_at")
    op.drop_column(TABLE, "response_status")
