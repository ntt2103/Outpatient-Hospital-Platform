"""Store the immutable print snapshot on newly recorded payments."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("payments", sa.Column("request_key", sa.String(128)))
    op.add_column("payments", sa.Column("document_snapshot", postgresql.JSONB()))
    op.create_check_constraint("snapshot_pair", "payments", "(request_key IS NULL) = (document_snapshot IS NULL)")


def downgrade():
    op.drop_constraint(op.f("ck_payments_snapshot_pair"), "payments", type_="check")
    op.drop_column("payments", "document_snapshot")
    op.drop_column("payments", "request_key")
