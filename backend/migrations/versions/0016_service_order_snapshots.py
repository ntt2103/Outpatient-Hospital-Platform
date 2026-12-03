"""Preserve the requested service configuration and prevent new duplicates within an order."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None
TABLE = "service_order_items"


def upgrade():
    op.add_column(TABLE, sa.Column("unique_service_guard", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column(TABLE, sa.Column("repeat_reason", sa.String(500)))
    op.add_column(TABLE, sa.Column("service_name_snapshot", sa.String(120)))
    op.add_column(TABLE, sa.Column("result_kind_snapshot", sa.String(12)))
    op.add_column(TABLE, sa.Column("department_snapshot_id", sa.BigInteger(), sa.ForeignKey("departments.id")))
    op.create_index("ix_service_order_items_department_snapshot_id", TABLE, ["department_snapshot_id"])
    op.execute("""
        WITH ranked AS (
            SELECT id, row_number() OVER (PARTITION BY order_id, service_id ORDER BY id) AS slot
            FROM service_order_items
        )
        UPDATE service_order_items i SET unique_service_guard = false FROM ranked r WHERE r.id = i.id AND r.slot > 1
    """)
    op.create_index("uq_service_order_item_service", TABLE, ["order_id", "service_id"], unique=True,
                    postgresql_where=sa.text("unique_service_guard"))


def downgrade():
    op.drop_index("uq_service_order_item_service", table_name=TABLE)
    op.drop_index("ix_service_order_items_department_snapshot_id", table_name=TABLE)
    for field in ("department_snapshot_id", "result_kind_snapshot", "service_name_snapshot", "repeat_reason", "unique_service_guard"):
        op.drop_column(TABLE, field)
