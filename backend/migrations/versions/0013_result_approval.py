"""Add a distinct review queue and a file-only result kind."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None
ITEMS = "service_order_items"


def upgrade():
    # Keep the column type used by the existing warehouse view. The API exposes AWAITING_APPROVAL.
    op.drop_constraint(op.f("ck_service_order_items_status"), ITEMS, type_="check")
    op.create_check_constraint(
        "status", ITEMS, "status IN ('DRAFT','PENDING','NEEDS_INFO','IN_PROGRESS','RESULT_DRAFT',"
        "'AWAITING_REVIEW','CONFIRMED','CANCELLED')",
    )
    op.drop_constraint(op.f("ck_services_result_kind"), "services", type_="check")
    op.create_check_constraint("result_kind", "services", "result_kind IN ('ANY','TEXT','NUMERIC','FILE')")
    op.add_column("service_results", sa.Column("return_reason", sa.String(500)))


def downgrade():
    op.drop_column("service_results", "return_reason")
    op.execute("UPDATE services SET result_kind = 'ANY' WHERE result_kind = 'FILE'")
    op.drop_constraint(op.f("ck_services_result_kind"), "services", type_="check")
    op.create_check_constraint("result_kind", "services", "result_kind IN ('ANY','TEXT','NUMERIC')")
    op.execute("UPDATE service_order_items SET status = 'RESULT_DRAFT' WHERE status = 'AWAITING_REVIEW'")
    op.drop_constraint(op.f("ck_service_order_items_status"), ITEMS, type_="check")
    op.create_check_constraint(
        "status", ITEMS, "status IN ('DRAFT','PENDING','NEEDS_INFO','IN_PROGRESS','RESULT_DRAFT','CONFIRMED','CANCELLED')",
    )
