"""Keep attachment history and record the upload actor."""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None
TABLE = "result_attachments"


def upgrade():
    op.add_column(TABLE, sa.Column("uploaded_by", sa.BigInteger()))
    op.add_column(TABLE, sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.create_foreign_key(None, TABLE, "users", ["uploaded_by"], ["id"])


def downgrade():
    op.drop_constraint(op.f("fk_result_attachments_uploaded_by_users"), TABLE, type_="foreignkey")
    op.drop_column(TABLE, "deleted_at")
    op.drop_column(TABLE, "uploaded_by")
