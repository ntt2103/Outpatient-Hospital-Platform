"""Keep the exact result versions acknowledged by the clinician and track reopened reviews."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None
TASKS = "clinical_review_tasks"


def upgrade():
    op.add_column("encounters", sa.Column("needs_clinical_review", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("medical_record_versions", sa.Column("review_note", sa.String(1000)))
    op.create_table(
        "medical_record_result_refs",
        sa.Column("record_version_id", sa.BigInteger(), sa.ForeignKey("medical_record_versions.id"), primary_key=True),
        sa.Column("result_version_id", sa.BigInteger(), sa.ForeignKey("service_results.id"), primary_key=True, index=True),
    )
    op.create_table(
        TASKS,
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("encounter_id", sa.BigInteger(), sa.ForeignKey("encounters.id"), nullable=False, index=True),
        sa.Column("item_id", sa.BigInteger(), sa.ForeignKey("service_order_items.id")),
        sa.Column("cause_type", sa.String(32), nullable=False),
        sa.Column("target_result_id", sa.BigInteger(), sa.ForeignKey("service_results.id")),
        sa.Column("status", sa.String(16), nullable=False, server_default="OPEN"),
        sa.Column("opened_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("resolved_by", sa.BigInteger(), sa.ForeignKey("users.id")),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("resolution_note", sa.String(1000)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('OPEN', 'RESOLVED', 'SUPERSEDED')", name="status"),
    )
    op.create_index("uq_clinical_review_item", TASKS, ["encounter_id", "item_id"], unique=True,
                    postgresql_where=sa.text("item_id IS NOT NULL AND status = 'OPEN'"))
    op.create_index("uq_clinical_review_cause", TASKS, ["encounter_id", "cause_type"], unique=True,
                    postgresql_where=sa.text("item_id IS NULL AND status = 'OPEN'"))


def downgrade():
    op.drop_table(TASKS)
    op.drop_table("medical_record_result_refs")
    op.drop_column("medical_record_versions", "review_note")
    op.drop_column("encounters", "needs_clinical_review")
