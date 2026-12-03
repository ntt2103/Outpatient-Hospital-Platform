"""Index transfer references for duplicate warnings while keeping payment history."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("payments", sa.Column("reference_key", sa.String(240)))
    op.add_column("payments", sa.Column("override_reason", sa.String(1000)))
    payments = sa.table(
        "payments", sa.column("id"), sa.column("method"), sa.column("reference"), sa.column("reference_key"),
    )
    db = op.get_bind()
    existing = db.execute(sa.select(payments.c.id, payments.c.reference).where(
        payments.c.method == "TRANSFER", payments.c.reference.is_not(None),
    )).all()
    if existing:
        db.execute(
            payments.update().where(payments.c.id == sa.bindparam("payment_id")).values(reference_key=sa.bindparam("normalized")),
            [{"payment_id": row.id, "normalized": " ".join(row.reference.split()).upper() or None} for row in existing],
        )
    op.create_index("ix_payments_transfer_reference", "payments", ["reference_key"], postgresql_where=sa.text("method = 'TRANSFER'"))


def downgrade():
    op.drop_index("ix_payments_transfer_reference", table_name="payments")
    op.drop_column("payments", "override_reason")
    op.drop_column("payments", "reference_key")
