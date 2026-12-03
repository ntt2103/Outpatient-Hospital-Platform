"""Snapshot catalog units and persist a separate result interpretation."""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("services", sa.Column("default_unit", sa.String(40)))
    op.add_column("service_order_items", sa.Column("unit_snapshot", sa.String(40)))
    op.add_column("service_results", sa.Column("interpretation", sa.Text(), nullable=False, server_default=""))


def downgrade():
    op.drop_column("service_results", "interpretation")
    op.drop_column("service_order_items", "unit_snapshot")
    op.drop_column("services", "default_unit")
