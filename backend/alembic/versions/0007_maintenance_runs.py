"""Backups and restore tests that worked

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels = None
depends_on = None

APP_ROLE = "edusmart_app"


def upgrade() -> None:
    op.create_table(
        "maintenance_runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seconds", sa.Integer(), nullable=False),
        sa.Column("details", JSONB(), nullable=False),
        sa.CheckConstraint("kind IN ('backup', 'restore_test')", name="ck_maintenance_runs_kind"),
    )
    op.create_index(
        "ix_maintenance_runs_kind_finished_at", "maintenance_runs", ["kind", "finished_at"]
    )
    # Not one school's data, so only the platform's screens see it.
    op.execute(f"GRANT SELECT ON maintenance_runs TO {APP_ROLE}")
    op.execute("ALTER TABLE maintenance_runs ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY maintenance_runs_select ON maintenance_runs FOR SELECT TO {APP_ROLE}"
        " USING (current_setting('app.scope', true) = 'platform')"
    )


def downgrade() -> None:
    op.drop_table("maintenance_runs")
