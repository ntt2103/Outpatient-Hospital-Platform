"""Distinguish idle and absolute expiry and bind CSRF cookies to new sessions."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("sessions", "expires_at", new_column_name="absolute_expires_at")
    op.execute("ALTER INDEX ix_sessions_expires_at RENAME TO ix_sessions_absolute_expires_at")
    op.add_column("sessions", sa.Column("last_seen_at", sa.DateTime(timezone=True)))
    op.add_column("sessions", sa.Column("idle_expires_at", sa.DateTime(timezone=True)))
    op.add_column("sessions", sa.Column("csrf_hash", sa.String(64)))
    op.execute("""
        UPDATE sessions SET last_seen_at = created_at,
            idle_expires_at = least(absolute_expires_at, created_at + interval '30 minutes'),
            revoked_at = coalesce(revoked_at, now())
    """)
    op.alter_column("sessions", "last_seen_at", nullable=False)
    op.alter_column("sessions", "idle_expires_at", nullable=False)
    op.create_check_constraint("live_csrf", "sessions", "revoked_at IS NOT NULL OR csrf_hash IS NOT NULL")


def downgrade():
    op.drop_constraint(op.f("ck_sessions_live_csrf"), "sessions", type_="check")
    op.drop_column("sessions", "csrf_hash")
    op.drop_column("sessions", "idle_expires_at")
    op.drop_column("sessions", "last_seen_at")
    op.execute("ALTER INDEX ix_sessions_absolute_expires_at RENAME TO ix_sessions_expires_at")
    op.alter_column("sessions", "absolute_expires_at", new_column_name="expires_at")
