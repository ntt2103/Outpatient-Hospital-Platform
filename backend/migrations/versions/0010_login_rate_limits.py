"""Track the remaining lockout independently from the failure window."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("login_buckets", sa.Column("blocked_until", sa.DateTime(timezone=True)))
    # The preceding implementation counted successful logins as well as failures.
    op.execute("DELETE FROM login_buckets")


def downgrade():
    op.drop_column("login_buckets", "blocked_until")
