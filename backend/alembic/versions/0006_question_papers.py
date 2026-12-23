"""Question papers, their versions, AI requests, AI usage and each school's monthly limit

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels = None
depends_on = None

APP_ROLE = "edusmart_app"
SCHOOL = "nullif(current_setting('app.school_id', true), '')::uuid"
SCOPE = "current_setting('app.scope', true)"
OPEN = "status IN ('queued', 'running')"

# Table name to the rights the web app has besides SELECT and INSERT.
TABLES = {
    "question_papers": ", UPDATE (title, approved_at, approved_version)",
    "ai_jobs": ", UPDATE (status, attempts, rejections, problem, next_attempt_at)",
    "paper_versions": "",
    "ai_usage": "",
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
        sa.Column("ai_monthly_limit", sa.Numeric(12, 2), server_default="5", nullable=False),
    )
    op.create_check_constraint("ck_schools_ai_monthly_limit", "schools", "ai_monthly_limit >= 0")
    op.execute(f"GRANT UPDATE (ai_monthly_limit) ON schools TO {APP_ROLE}")
    one_school = f"{SCOPE} = 'platform' AND id = {SCHOOL}"
    op.execute(
        f"CREATE POLICY schools_update_by_platform ON schools FOR UPDATE TO {APP_ROLE}"
        f" USING ({one_school}) WITH CHECK ({one_school})"
    )

    op.create_table(
        "question_papers",
        *_keys(),
        _column("membership_id", sa.Uuid),
        _column("class_id", sa.Uuid),
        _column("subject_id", sa.Uuid),
        _column("title", sa.String),
        _column("request", JSONB),
        _time("approved_at", nullable=True),
        _column("approved_version", sa.Integer, nullable=True),
        _created_at(),
        sa.UniqueConstraint("school_id", "id", name="uq_question_papers_school_id"),
        sa.CheckConstraint(
            "num_nonnulls(approved_at, approved_version) <> 1", name="ck_question_papers_approval"
        ),
        _school_fk("memberships", "membership_id"),
        _school_fk("classes", "class_id"),
        _school_fk("subjects", "subject_id"),
    )
    op.create_index(
        "ix_question_papers_membership_id_created_at",
        "question_papers",
        ["membership_id", "created_at"],
    )
    op.create_table(
        "ai_jobs",
        *_keys(),
        _column("paper_id", sa.Uuid),
        _column("membership_id", sa.Uuid),
        _column("kind", sa.String),
        _column("details", JSONB),
        _column("status", sa.String),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("rejections", sa.Integer(), server_default="0", nullable=False),
        _column("problem", sa.String, nullable=True),
        _time("next_attempt_at"),
        _created_at(),
        sa.UniqueConstraint("school_id", "id", name="uq_ai_jobs_school_id"),
        sa.CheckConstraint("kind IN ('paper', 'question')", name="ck_ai_jobs_kind"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')", name="ck_ai_jobs_status"
        ),
        _school_fk("question_papers", "paper_id"),
        _school_fk("memberships", "membership_id"),
    )
    op.create_index("ix_ai_jobs_paper_id_created_at", "ai_jobs", ["paper_id", "created_at"])
    op.create_index(
        "uq_ai_jobs_open", "ai_jobs", ["paper_id"], unique=True, postgresql_where=sa.text(OPEN)
    )
    op.create_index(
        "ix_ai_jobs_queue",
        "ai_jobs",
        ["school_id", "next_attempt_at"],
        postgresql_where=sa.text(OPEN),
    )
    op.create_table(
        "paper_versions",
        *_keys(),
        _column("paper_id", sa.Uuid),
        _column("number", sa.Integer),
        _column("content", JSONB),
        _column("job_id", sa.Uuid, nullable=True),
        _created_at(),
        sa.UniqueConstraint("paper_id", "number", name="uq_paper_versions_number"),
        _school_fk("question_papers", "paper_id"),
        _school_fk("ai_jobs", "job_id"),
    )
    op.create_table(
        "ai_usage",
        *_keys(),
        _column("job_id", sa.Uuid),
        _column("membership_id", sa.Uuid),
        _column("model", sa.String),
        _column("input_tokens", sa.Integer),
        _column("output_tokens", sa.Integer),
        sa.Column("cost", sa.Numeric(12, 6), nullable=False),
        _created_at(),
        _school_fk("ai_jobs", "job_id"),
        _school_fk("memberships", "membership_id"),
    )
    op.create_index("ix_ai_usage_school_id_created_at", "ai_usage", ["school_id", "created_at"])

    in_school = f"{SCOPE} = 'school' AND school_id = {SCHOOL}"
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
    op.execute("DROP POLICY schools_update_by_platform ON schools")
    op.execute(f"REVOKE UPDATE (ai_monthly_limit) ON schools FROM {APP_ROLE}")
    op.drop_constraint("ck_schools_ai_monthly_limit", "schools")
    op.drop_column("schools", "ai_monthly_limit")
