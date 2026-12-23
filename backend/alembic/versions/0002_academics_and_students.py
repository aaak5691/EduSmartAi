"""Academic setup, students, guardians, enrolments and consent

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels = None
depends_on = None

APP_ROLE = "edusmart_app"
IN_SCHOOL = (
    "current_setting('app.scope', true) = 'school'"
    " AND school_id = nullif(current_setting('app.school_id', true), '')::uuid"
)

# Table name to the rights the web app has besides SELECT and INSERT.
TABLES = {
    "academic_years": ("UPDATE",),
    "classes": ("UPDATE", "DELETE"),
    "subjects": ("UPDATE", "DELETE"),
    "sections": ("UPDATE", "DELETE"),
    "teacher_assignments": ("DELETE",),
    "students": ("UPDATE",),
    "guardians": ("UPDATE",),
    "student_guardians": ("UPDATE", "DELETE"),
    "enrolments": ("UPDATE",),
    "consents": (),
}


def _uuid(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.Uuid(), nullable=nullable)


def _text(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.String(), nullable=nullable)


def _keys() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("school_id", sa.Uuid(), sa.ForeignKey("schools.id"), nullable=False),
    )


def _school_unique(table: str) -> sa.UniqueConstraint:
    return sa.UniqueConstraint("school_id", "id", name=f"uq_{table}_school_id")


def _school_fk(table: str, *columns: str, targets: tuple[str, ...] = ("id",)) -> sa.Constraint:
    return sa.ForeignKeyConstraint(
        ["school_id", *columns], [f"{table}.school_id", *(f"{table}.{name}" for name in targets)]
    )


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.drop_constraint("ck_memberships_role", "memberships")
    op.create_check_constraint(
        "ck_memberships_role",
        "memberships",
        "role IN ('school_admin', 'accountant', 'teacher', 'parent')",
    )
    op.create_unique_constraint("uq_memberships_school_id", "memberships", ["school_id", "id"])

    op.create_table(
        "academic_years",
        *_keys(),
        _text("name"),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        _school_unique("academic_years"),
        sa.UniqueConstraint("school_id", "name", name="uq_academic_years_name"),
        sa.CheckConstraint("ends_on > starts_on", name="ck_academic_years_dates"),
    )
    op.create_index(
        "uq_academic_years_current",
        "academic_years",
        ["school_id"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )
    for table in ("classes", "subjects"):
        op.create_table(
            table,
            *_keys(),
            _text("name"),
            _school_unique(table),
            sa.UniqueConstraint("school_id", "name", name=f"uq_{table}_name"),
        )
    op.create_table(
        "sections",
        *_keys(),
        _uuid("academic_year_id"),
        _uuid("class_id"),
        _text("name"),
        _school_unique("sections"),
        sa.UniqueConstraint(
            "school_id", "academic_year_id", "id", name="uq_sections_school_year_id"
        ),
        sa.UniqueConstraint("academic_year_id", "class_id", "name", name="uq_sections_name"),
        _school_fk("academic_years", "academic_year_id"),
        _school_fk("classes", "class_id"),
    )
    op.create_table(
        "teacher_assignments",
        *_keys(),
        _uuid("section_id"),
        _uuid("subject_id"),
        _uuid("membership_id"),
        sa.UniqueConstraint(
            "section_id", "subject_id", "membership_id", name="uq_teacher_assignments"
        ),
        _school_fk("sections", "section_id"),
        _school_fk("subjects", "subject_id"),
        _school_fk("memberships", "membership_id"),
    )
    op.create_index(
        "ix_teacher_assignments_membership_id", "teacher_assignments", ["membership_id"]
    )
    op.create_table(
        "students",
        *_keys(),
        _text("admission_number"),
        _text("full_name"),
        sa.Column("date_of_birth", sa.Date(), nullable=False),
        _created_at(),
        _school_unique("students"),
        sa.UniqueConstraint("school_id", "admission_number", name="uq_students_admission_number"),
    )
    op.create_index("ix_students_school_id_full_name", "students", ["school_id", "full_name"])
    op.create_table(
        "guardians",
        *_keys(),
        _text("full_name"),
        _text("phone", nullable=True),
        _text("email", nullable=True),
        _uuid("membership_id", nullable=True),
        _school_unique("guardians"),
        _school_fk("memberships", "membership_id"),
    )
    op.create_index("ix_guardians_school_id_email", "guardians", ["school_id", "email"])
    op.create_index("ix_guardians_membership_id", "guardians", ["membership_id"])
    op.create_table(
        "student_guardians",
        *_keys(),
        _uuid("student_id"),
        _uuid("guardian_id"),
        _text("relationship"),
        sa.UniqueConstraint("student_id", "guardian_id", name="uq_student_guardians"),
        sa.UniqueConstraint(
            "school_id", "student_id", "guardian_id", name="uq_student_guardians_school"
        ),
        _school_fk("students", "student_id"),
        _school_fk("guardians", "guardian_id"),
    )
    op.create_index("ix_student_guardians_guardian_id", "student_guardians", ["guardian_id"])
    op.create_table(
        "enrolments",
        *_keys(),
        _uuid("student_id"),
        _uuid("academic_year_id"),
        _uuid("section_id"),
        sa.UniqueConstraint("student_id", "academic_year_id", name="uq_enrolments_student_year"),
        _school_fk("students", "student_id"),
        _school_fk(
            "sections", "academic_year_id", "section_id", targets=("academic_year_id", "id")
        ),
    )
    op.create_index("ix_enrolments_section_id", "enrolments", ["section_id"])
    op.create_table(
        "consents",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("school_id", sa.Uuid(), sa.ForeignKey("schools.id"), nullable=False),
        _uuid("student_id"),
        _uuid("guardian_id"),
        _text("purpose"),
        _text("version"),
        _text("action"),
        sa.Column("decided_on", sa.Date(), nullable=False),
        sa.Column("recorded_by_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        _text("recorded_by_email"),
        _created_at(),
        sa.CheckConstraint("action IN ('given', 'withdrawn')", name="ck_consents_action"),
        _school_fk("students", "student_id"),
        _school_fk("guardians", "guardian_id"),
    )
    op.create_index("ix_consents_student_id", "consents", ["student_id"])

    for table, extra in TABLES.items():
        op.execute(f"GRANT {', '.join(('SELECT', 'INSERT', *extra))} ON {table} TO {APP_ROLE}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_in_school ON {table} TO {APP_ROLE}"
            f" USING ({IN_SCHOOL}) WITH CHECK ({IN_SCHOOL})"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
    op.drop_constraint("uq_memberships_school_id", "memberships")
    op.drop_constraint("ck_memberships_role", "memberships")
    op.create_check_constraint(
        "ck_memberships_role", "memberships", "role IN ('school_admin', 'accountant', 'teacher')"
    )
