"""Notices, their files, notifications with email delivery, and email choices

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels = None
depends_on = None

APP_ROLE = "edusmart_app"
SCHOOL = "nullif(current_setting('app.school_id', true), '')::uuid"
SCHOOL_SCOPE = "current_setting('app.scope', true) = 'school'"

# Table name to the rights the web app has besides SELECT and INSERT.
TABLES = {
    "notices": ", UPDATE (published_at), DELETE",
    "notice_files": ", UPDATE (notice_id), DELETE",
    "notifications": (
        ", UPDATE (title, body, read_at, email_status, email_attempts, next_attempt_at, emailed_at)"
    ),
}


def _keys() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("school_id", sa.Uuid(), sa.ForeignKey("schools.id"), nullable=False),
    )


def _column(name: str, kind: type[sa.types.TypeEngine], nullable: bool = False) -> sa.Column:
    return sa.Column(name, kind(), nullable=nullable)


def _time(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.func.now(),
        nullable=False,
    )


def _school_fk(table: str, column: str) -> sa.Constraint:
    return sa.ForeignKeyConstraint(["school_id", column], [f"{table}.school_id", f"{table}.id"])


def upgrade() -> None:
    op.add_column(
        "schools",
        sa.Column("fee_reminder_days", sa.Integer(), server_default="7", nullable=False),
    )
    op.create_check_constraint(
        "ck_schools_fee_reminder_days", "schools", "fee_reminder_days BETWEEN 0 AND 60"
    )
    op.execute(f"GRANT UPDATE (fee_reminder_days) ON schools TO {APP_ROLE}")
    op.add_column(
        "memberships",
        sa.Column("email_alerts", sa.Boolean(), server_default=sa.true(), nullable=False),
    )

    op.create_table(
        "notices",
        *_keys(),
        _column("title", sa.String),
        _column("body", sa.String),
        _column("class_id", sa.Uuid, nullable=True),
        _column("section_id", sa.Uuid, nullable=True),
        _column("is_important", sa.Boolean),
        _time("publish_at"),
        _time("published_at", nullable=True),
        _column("created_by_email", sa.String),
        _created_at(),
        sa.UniqueConstraint("school_id", "id", name="uq_notices_school_id"),
        sa.CheckConstraint("num_nonnulls(class_id, section_id) <= 1", name="ck_notices_audience"),
        _school_fk("classes", "class_id"),
        _school_fk("sections", "section_id"),
    )
    op.create_index("ix_notices_school_id_publish_at", "notices", ["school_id", "publish_at"])
    op.create_table(
        "notice_files",
        *_keys(),
        _column("notice_id", sa.Uuid, nullable=True),
        sa.Column("uploaded_by_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        _column("name", sa.String),
        _column("content_type", sa.String),
        _column("size", sa.Integer),
        _column("content", sa.LargeBinary),
        _created_at(),
        sa.CheckConstraint(
            "content_type IN ('application/pdf', 'image/jpeg', 'image/png')",
            name="ck_notice_files_content_type",
        ),
        _school_fk("notices", "notice_id"),
    )
    op.create_index("ix_notice_files_notice_id", "notice_files", ["notice_id"])
    op.create_table(
        "notifications",
        *_keys(),
        _column("membership_id", sa.Uuid),
        _column("kind", sa.String),
        _column("notice_id", sa.Uuid, nullable=True),
        _column("student_id", sa.Uuid, nullable=True),
        _column("day", sa.Date, nullable=True),
        _column("invoice_id", sa.Uuid, nullable=True),
        _column("title", sa.String, nullable=True),
        _column("body", sa.String, nullable=True),
        _time("read_at", nullable=True),
        _column("email_status", sa.String),
        sa.Column("email_attempts", sa.Integer(), server_default="0", nullable=False),
        _time("next_attempt_at"),
        _time("emailed_at", nullable=True),
        _created_at(),
        sa.UniqueConstraint("notice_id", "membership_id", name="uq_notifications_notice"),
        sa.UniqueConstraint("student_id", "day", "membership_id", name="uq_notifications_absence"),
        sa.UniqueConstraint("invoice_id", "kind", "membership_id", name="uq_notifications_fee"),
        sa.CheckConstraint(
            "(kind = 'notice' AND notice_id IS NOT NULL AND title IS NULL AND body IS NULL"
            " AND num_nonnulls(student_id, day, invoice_id) = 0)"
            " OR (kind <> 'notice' AND notice_id IS NULL AND title IS NOT NULL"
            " AND body IS NOT NULL AND student_id IS NOT NULL"
            " AND (kind = 'absence' AND day IS NOT NULL AND invoice_id IS NULL"
            " OR kind IN ('fee_due', 'fee_overdue') AND day IS NULL AND invoice_id IS NOT NULL))",
            name="ck_notifications_kind",
        ),
        sa.CheckConstraint(
            "email_status IN ('queued', 'sent', 'failed', 'off', 'cancelled')",
            name="ck_notifications_email_status",
        ),
        _school_fk("memberships", "membership_id"),
        _school_fk("notices", "notice_id"),
        _school_fk("students", "student_id"),
        _school_fk("invoices", "invoice_id"),
    )
    op.create_index(
        "ix_notifications_membership_id_created_at",
        "notifications",
        ["membership_id", "created_at"],
    )
    op.create_index(
        "ix_notifications_school_id_created_at",
        "notifications",
        ["school_id", "created_at"],
    )
    op.create_index(
        "ix_notifications_queue",
        "notifications",
        ["school_id", "next_attempt_at"],
        postgresql_where=sa.text("email_status = 'queued'"),
    )

    in_school = f"{SCHOOL_SCOPE} AND school_id = {SCHOOL}"
    for table, extra in TABLES.items():
        op.execute(f"GRANT SELECT, INSERT{extra} ON {table} TO {APP_ROLE}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_in_school ON {table} TO {APP_ROLE}"
            f" USING ({in_school}) WITH CHECK ({in_school})"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
    op.drop_column("memberships", "email_alerts")
    op.execute(f"REVOKE UPDATE (fee_reminder_days) ON schools FROM {APP_ROLE}")
    op.drop_constraint("ck_schools_fee_reminder_days", "schools")
    op.drop_column("schools", "fee_reminder_days")
