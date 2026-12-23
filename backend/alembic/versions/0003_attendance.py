"""Holidays, daily attendance and the school's attendance threshold

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels = None
depends_on = None

APP_ROLE = "edusmart_app"
SCHOOL = "nullif(current_setting('app.school_id', true), '')::uuid"
SCHOOL_SCOPE = "current_setting('app.scope', true) = 'school'"

# Table name to the rights the web app has besides SELECT and INSERT.
TABLES = {
    "holidays": "DELETE",
    "holiday_classes": "DELETE",
    "attendance_sessions": "UPDATE",
    "attendance_records": "UPDATE",
}


def _keys() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("school_id", sa.Uuid(), sa.ForeignKey("schools.id"), nullable=False),
    )


def _column(name: str, kind: type[sa.types.TypeEngine]) -> sa.Column:
    return sa.Column(name, kind(), nullable=False)


def _school_fk(table: str, *columns: str, targets: tuple[str, ...] = ("id",)) -> sa.Constraint:
    return sa.ForeignKeyConstraint(
        ["school_id", *columns], [f"{table}.school_id", *(f"{table}.{name}" for name in targets)]
    )


def upgrade() -> None:
    op.add_column(
        "schools",
        sa.Column("attendance_threshold", sa.Integer(), server_default="75", nullable=False),
    )
    op.create_check_constraint(
        "ck_schools_attendance_threshold", "schools", "attendance_threshold BETWEEN 0 AND 100"
    )
    op.execute(f"GRANT UPDATE (attendance_threshold) ON schools TO {APP_ROLE}")
    own_school = f"{SCHOOL_SCOPE} AND id = {SCHOOL}"
    op.execute(
        f"CREATE POLICY schools_update ON schools FOR UPDATE TO {APP_ROLE}"
        f" USING ({own_school}) WITH CHECK ({own_school})"
    )

    op.create_table(
        "holidays",
        *_keys(),
        _column("name", sa.String),
        _column("starts_on", sa.Date),
        _column("ends_on", sa.Date),
        _column("whole_school", sa.Boolean),
        sa.UniqueConstraint("school_id", "id", name="uq_holidays_school_id"),
        sa.CheckConstraint("ends_on >= starts_on", name="ck_holidays_dates"),
    )
    op.create_index("ix_holidays_school_id_starts_on", "holidays", ["school_id", "starts_on"])
    op.create_table(
        "holiday_classes",
        *_keys(),
        _column("holiday_id", sa.Uuid),
        _column("class_id", sa.Uuid),
        sa.UniqueConstraint("holiday_id", "class_id", name="uq_holiday_classes"),
        _school_fk("holidays", "holiday_id"),
        _school_fk("classes", "class_id"),
    )
    op.create_table(
        "attendance_sessions",
        *_keys(),
        _column("section_id", sa.Uuid),
        _column("day", sa.Date),
        _column("saved_by_email", sa.String),
        sa.Column(
            "saved_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("section_id", "day", name="uq_attendance_sessions_section_day"),
        sa.UniqueConstraint("school_id", "day", "id", name="uq_attendance_sessions_school_day_id"),
        _school_fk("sections", "section_id"),
    )
    op.create_table(
        "attendance_records",
        *_keys(),
        _column("session_id", sa.Uuid),
        _column("student_id", sa.Uuid),
        _column("day", sa.Date),
        _column("status", sa.String),
        sa.UniqueConstraint("student_id", "day", name="uq_attendance_records_student_day"),
        sa.CheckConstraint(
            "status IN ('present', 'absent', 'late')", name="ck_attendance_records_status"
        ),
        _school_fk("attendance_sessions", "day", "session_id", targets=("day", "id")),
        _school_fk("students", "student_id"),
    )
    op.create_index("ix_attendance_records_session_id", "attendance_records", ["session_id"])

    in_school = f"{SCHOOL_SCOPE} AND school_id = {SCHOOL}"
    for table, extra in TABLES.items():
        op.execute(f"GRANT SELECT, INSERT, {extra} ON {table} TO {APP_ROLE}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_in_school ON {table} TO {APP_ROLE}"
            f" USING ({in_school}) WITH CHECK ({in_school})"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
    op.execute("DROP POLICY schools_update ON schools")
    op.execute(f"REVOKE UPDATE (attendance_threshold) ON schools FROM {APP_ROLE}")
    op.drop_constraint("ck_schools_attendance_threshold", "schools")
    op.drop_column("schools", "attendance_threshold")
