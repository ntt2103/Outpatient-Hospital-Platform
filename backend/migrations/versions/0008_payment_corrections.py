"""Track corrections separately from cash flows and enforce append-only records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None
LEDGERS = ("payments", "refunds", "charge_adjustments", "payment_corrections")


def upgrade():
    op.create_table(
        "payment_corrections",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("encounter_id", sa.BigInteger(), sa.ForeignKey("encounters.id"), nullable=False, index=True),
        sa.Column("issue_id", sa.BigInteger(), sa.ForeignKey("reconciliation_issues.id"), nullable=False, index=True),
        sa.Column("root_payment_id", sa.BigInteger(), sa.ForeignKey("payments.id"), nullable=False, index=True),
        sa.Column("code", sa.String(32), nullable=False, unique=True),
        sa.Column("target_type", sa.String(16), nullable=False),
        sa.Column("target_id", sa.BigInteger(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("delta_amount", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(1000), nullable=False),
        sa.Column("evidence_note", sa.String(1000), nullable=False),
        sa.Column("approved_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("document_snapshot", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("target_type IN ('PAYMENT', 'REFUND', 'CORRECTION')", name="target_type"),
        sa.CheckConstraint("amount BETWEEN 1 AND 1000000000000", name="amount"),
        sa.CheckConstraint("delta_amount IN (amount, -amount)", name="delta"),
    )
    op.create_index("ix_payment_corrections_target", "payment_corrections", ["target_type", "target_id"])
    op.execute("""
        CREATE FUNCTION clinic_block_ledger_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Financial ledger entries are append-only' USING ERRCODE = '23514';
        END;
        $$
    """)
    for table in LEDGERS:
        op.execute(f"CREATE TRIGGER ledger_append_only BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION clinic_block_ledger_change()")


def downgrade():
    for table in LEDGERS:
        op.execute(f"DROP TRIGGER ledger_append_only ON {table}")
    op.execute("DROP FUNCTION clinic_block_ledger_change()")
    op.drop_table("payment_corrections")
