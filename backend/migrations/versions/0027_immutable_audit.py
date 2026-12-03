"""Reject direct updates, deletes and truncation of audit and status history."""

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None
TABLES = ("audit_logs", "status_history")


def upgrade():
    op.execute("""
        CREATE FUNCTION clinic_block_history_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'History entries are append-only' USING ERRCODE = '23514';
        END;
        $$
    """)
    for table in TABLES:
        op.execute(f"CREATE TRIGGER history_append_only BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION clinic_block_history_change()")
        op.execute(f"CREATE TRIGGER history_no_truncate BEFORE TRUNCATE ON {table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION clinic_block_history_change()")


def downgrade():
    for table in TABLES:
        op.execute(f"DROP TRIGGER history_no_truncate ON {table}")
        op.execute(f"DROP TRIGGER history_append_only ON {table}")
    op.execute("DROP FUNCTION clinic_block_history_change()")
