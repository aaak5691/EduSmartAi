"""Fee structures, dues, concessions and payments

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels = None
depends_on = None

APP_ROLE = "edusmart_app"
SCHOOL = "nullif(current_setting('app.school_id', true), '')::uuid"
SCHOOL_SCOPE = "current_setting('app.scope', true) = 'school'"

# Table name to the rights the web app has besides SELECT and INSERT. Money that was charged,
# reduced or received can never be changed or deleted, only followed by a new row.
TABLES = {
    "fee_structures": ", UPDATE (replaced_at), DELETE",
    "fee_instalments": ", DELETE",
    "fee_items": ", DELETE",
    "invoices": "",
    "concessions": ", UPDATE (withdrawn_at, withdrawn_by_email, withdrawn_reason)",
    "concession_lines": "",
    "payments": "",
    "payment_lines": "",
}


def _keys() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("school_id", sa.Uuid(), sa.ForeignKey("schools.id"), nullable=False),
    )


def _column(name: str, kind: type[sa.types.TypeEngine], nullable: bool = False) -> sa.Column:
    return sa.Column(name, kind(), nullable=nullable)


def _money(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric(12, 2), nullable=False)


def _time(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _school_fk(table: str, *columns: str, targets: tuple[str, ...] = ("id",)) -> sa.Constraint:
    return sa.ForeignKeyConstraint(
        ["school_id", *columns], [f"{table}.school_id", *(f"{table}.{name}" for name in targets)]
    )


def upgrade() -> None:
    op.create_table(
        "fee_structures",
        *_keys(),
        _column("academic_year_id", sa.Uuid),
        _column("class_id", sa.Uuid),
        _column("created_by_email", sa.String),
        _created_at(),
        _time("replaced_at"),
        sa.UniqueConstraint(
            "school_id", "academic_year_id", "id", name="uq_fee_structures_year_id"
        ),
        _school_fk("academic_years", "academic_year_id"),
        _school_fk("classes", "class_id"),
    )
    op.create_index(
        "uq_fee_structures_active",
        "fee_structures",
        ["academic_year_id", "class_id"],
        unique=True,
        postgresql_where=sa.text("replaced_at IS NULL"),
    )
    op.create_table(
        "fee_instalments",
        *_keys(),
        _column("academic_year_id", sa.Uuid),
        _column("structure_id", sa.Uuid),
        _column("number", sa.Integer),
        _column("name", sa.String),
        _column("due_on", sa.Date),
        sa.UniqueConstraint("structure_id", "number", name="uq_fee_instalments_number"),
        sa.UniqueConstraint("school_id", "id", name="uq_fee_instalments_school_id"),
        sa.UniqueConstraint(
            "school_id", "academic_year_id", "number", "id", name="uq_fee_instalments_year_number"
        ),
        _school_fk(
            "fee_structures",
            "academic_year_id",
            "structure_id",
            targets=("academic_year_id", "id"),
        ),
    )
    op.create_table(
        "fee_items",
        *_keys(),
        _column("instalment_id", sa.Uuid),
        _column("position", sa.Integer),
        _column("name", sa.String),
        _money("amount"),
        sa.UniqueConstraint("instalment_id", "position", name="uq_fee_items_position"),
        sa.CheckConstraint("amount > 0", name="ck_fee_items_amount"),
        _school_fk("fee_instalments", "instalment_id"),
    )
    op.create_table(
        "invoices",
        *_keys(),
        _column("student_id", sa.Uuid),
        _column("academic_year_id", sa.Uuid),
        _column("instalment_number", sa.Integer),
        _column("instalment_id", sa.Uuid),
        _money("amount"),
        _created_at(),
        sa.UniqueConstraint("school_id", "id", name="uq_invoices_school_id"),
        sa.UniqueConstraint(
            "student_id",
            "academic_year_id",
            "instalment_number",
            name="uq_invoices_student_instalment",
        ),
        sa.CheckConstraint("amount > 0", name="ck_invoices_amount"),
        _school_fk("students", "student_id"),
        _school_fk(
            "fee_instalments",
            "academic_year_id",
            "instalment_number",
            "instalment_id",
            targets=("academic_year_id", "number", "id"),
        ),
    )
    op.create_index("ix_invoices_instalment_id", "invoices", ["instalment_id"])
    op.create_table(
        "concessions",
        *_keys(),
        _column("student_id", sa.Uuid),
        _column("academic_year_id", sa.Uuid),
        _column("invoice_id", sa.Uuid, nullable=True),
        _column("kind", sa.String),
        _money("value"),
        _column("reason", sa.String),
        _column("created_by_email", sa.String),
        _created_at(),
        _time("withdrawn_at"),
        _column("withdrawn_by_email", sa.String, nullable=True),
        _column("withdrawn_reason", sa.String, nullable=True),
        sa.UniqueConstraint("school_id", "id", name="uq_concessions_school_id"),
        sa.CheckConstraint(
            "value > 0 AND (kind = 'amount' OR (kind = 'percentage' AND value <= 100))",
            name="ck_concessions_value",
        ),
        sa.CheckConstraint(
            "num_nulls(withdrawn_at, withdrawn_by_email, withdrawn_reason) IN (0, 3)",
            name="ck_concessions_withdrawn",
        ),
        _school_fk("students", "student_id"),
        _school_fk("academic_years", "academic_year_id"),
        _school_fk("invoices", "invoice_id"),
    )
    op.create_index("ix_concessions_student_id", "concessions", ["student_id"])
    op.create_table(
        "concession_lines",
        *_keys(),
        _column("concession_id", sa.Uuid),
        _column("invoice_id", sa.Uuid),
        _money("amount"),
        sa.UniqueConstraint("concession_id", "invoice_id", name="uq_concession_lines"),
        sa.CheckConstraint("amount > 0", name="ck_concession_lines_amount"),
        _school_fk("concessions", "concession_id"),
        _school_fk("invoices", "invoice_id"),
    )
    op.create_index("ix_concession_lines_invoice_id", "concession_lines", ["invoice_id"])
    op.create_table(
        "payments",
        *_keys(),
        _column("student_id", sa.Uuid),
        _column("academic_year_id", sa.Uuid),
        _column("receipt_number", sa.Integer, nullable=True),
        _column("request_key", sa.Uuid, nullable=True),
        _column("reverses_id", sa.Uuid, nullable=True),
        _column("method", sa.String),
        _money("amount"),
        _column("reference", sa.String, nullable=True),
        _column("reason", sa.String, nullable=True),
        _column("received_on", sa.Date),
        _column("recorded_by_email", sa.String),
        _created_at(),
        sa.UniqueConstraint("school_id", "id", name="uq_payments_school_id"),
        sa.UniqueConstraint(
            "academic_year_id", "receipt_number", name="uq_payments_receipt_number"
        ),
        sa.UniqueConstraint("school_id", "request_key", name="uq_payments_request_key"),
        sa.UniqueConstraint("reverses_id", name="uq_payments_reverses_id"),
        sa.CheckConstraint(
            "method IN ('cash', 'upi', 'cheque', 'bank_transfer')", name="ck_payments_method"
        ),
        sa.CheckConstraint(
            "(reverses_id IS NULL AND amount > 0 AND receipt_number > 0"
            " AND receipt_number IS NOT NULL AND request_key IS NOT NULL)"
            " OR (reverses_id IS NOT NULL AND amount < 0 AND receipt_number IS NULL"
            " AND reason IS NOT NULL)",
            name="ck_payments_kind",
        ),
        _school_fk("students", "student_id"),
        _school_fk("academic_years", "academic_year_id"),
        _school_fk("payments", "reverses_id"),
    )
    op.create_index("ix_payments_student_id", "payments", ["student_id"])
    op.create_index("ix_payments_school_id_received_on", "payments", ["school_id", "received_on"])
    op.create_table(
        "payment_lines",
        *_keys(),
        _column("payment_id", sa.Uuid),
        _column("invoice_id", sa.Uuid),
        _money("amount"),
        sa.UniqueConstraint("payment_id", "invoice_id", name="uq_payment_lines"),
        sa.CheckConstraint("amount <> 0", name="ck_payment_lines_amount"),
        _school_fk("payments", "payment_id"),
        _school_fk("invoices", "invoice_id"),
    )
    op.create_index("ix_payment_lines_invoice_id", "payment_lines", ["invoice_id"])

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
