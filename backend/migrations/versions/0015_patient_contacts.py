"""Store the optional contact person without requiring backfill for old patients."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("patients", sa.Column("contact_name", sa.String(120)))
    op.add_column("patients", sa.Column("contact_phone", sa.String(16)))
    op.add_column("patients", sa.Column("contact_relationship", sa.String(40)))


def downgrade():
    op.drop_column("patients", "contact_relationship")
    op.drop_column("patients", "contact_phone")
    op.drop_column("patients", "contact_name")
