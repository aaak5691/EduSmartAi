"""Balances, concessions and receipts, shared by the staff and parent fee screens."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models import (
    AcademicYear,
    Concession,
    ConcessionKind,
    ConcessionLine,
    FeeInstalment,
    FeeStructure,
    Invoice,
    Payment,
    PaymentLine,
    School,
    SchoolClass,
    Student,
)
from app.receipts import Receipt, ReceiptLine, money
from app.schemas import DueOut, StaffPaymentEntry

ZERO = Decimal("0.00")


@dataclass
class Due:
    id: uuid.UUID
    student_id: uuid.UUID
    academic_year_id: uuid.UUID
    year: str
    class_name: str
    instalment: str
    due_on: date
    amount: Decimal
    concession: Decimal
    paid: Decimal

    @property
    def balance(self) -> Decimal:
        return self.amount - self.concession - self.paid

    def is_overdue(self, today: date) -> bool:
        return self.balance > 0 and self.due_on < today

    def output(self, today: date) -> DueOut:
        return DueOut(
            id=self.id,
            year=self.year,
            class_name=self.class_name,
            instalment=self.instalment,
            due_on=self.due_on,
            amount=self.amount,
            concession=self.concession,
            paid=self.paid,
            balance=self.balance,
            overdue=self.is_overdue(today),
        )


def balances(dues: Iterable[Due], today: date) -> tuple[Decimal, Decimal]:
    """What is left to pay, and the part of it past its due date."""
    dues = list(dues)
    return (
        sum((due.balance for due in dues), ZERO),
        sum((due.balance for due in dues if due.is_overdue(today)), ZERO),
    )


# For one invoice of a query. Withdrawn concessions do not count, and reversals are negative.
CONCEDED = (
    select(func.coalesce(func.sum(ConcessionLine.amount), 0))
    .join(Concession, Concession.id == ConcessionLine.concession_id)
    .where(ConcessionLine.invoice_id == Invoice.id, Concession.withdrawn_at.is_(None))
    .scalar_subquery()
)
PAID = (
    select(func.coalesce(func.sum(PaymentLine.amount), 0))
    .where(PaymentLine.invoice_id == Invoice.id)
    .scalar_subquery()
)
HAS_BALANCE = Invoice.amount > CONCEDED + PAID


async def load_dues(
    db: AsyncSession, school_id: uuid.UUID, *filters: ColumnElement[bool]
) -> list[Due]:
    """Oldest due date first, which is also the order payments fill them."""
    rows = await db.execute(
        select(
            Invoice.id,
            Invoice.student_id,
            Invoice.academic_year_id,
            AcademicYear.name,
            SchoolClass.name,
            FeeInstalment.name,
            FeeInstalment.due_on,
            Invoice.amount,
            CONCEDED,
            PAID,
        )
        .select_from(Invoice)
        .join(FeeInstalment, FeeInstalment.id == Invoice.instalment_id)
        .join(FeeStructure, FeeStructure.id == FeeInstalment.structure_id)
        .join(SchoolClass, SchoolClass.id == FeeStructure.class_id)
        .join(AcademicYear, AcademicYear.id == Invoice.academic_year_id)
        .where(Invoice.school_id == school_id, *filters)
        .order_by(FeeInstalment.due_on, AcademicYear.starts_on, Invoice.instalment_number)
    )
    return [Due(*row) for row in rows]


async def lock_students(
    db: AsyncSession, school_id: uuid.UUID, *filters: ColumnElement[bool]
) -> list[Student]:
    """Charges, concessions and payments of one student take turns, so a balance that was read
    is still right when it is used. The fixed order prevents deadlocks."""
    students = await db.scalars(
        select(Student)
        .where(Student.school_id == school_id, *filters)
        .order_by(Student.id)
        .with_for_update(key_share=True)
    )
    return list(students)


async def lock_student(db: AsyncSession, school_id: uuid.UUID, student_id: uuid.UUID) -> Student:
    students = await lock_students(db, school_id, Student.id == student_id)
    if not students:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Student not found.")
    return students[0]


def add_concession_lines(db: AsyncSession, concession: Concession, dues: Iterable[Due]) -> Decimal:
    """Takes the concession off each due, at most down to zero. Returns the total taken off."""
    total = ZERO
    for due in dues:
        reduction = concession.value
        if concession.kind == ConcessionKind.PERCENTAGE:
            reduction = (due.amount * concession.value / 100).quantize(ZERO, ROUND_HALF_UP)
        reduction = min(reduction, due.balance)
        if reduction <= 0:
            continue
        due.concession += reduction
        total += reduction
        db.add(
            ConcessionLine(
                school_id=concession.school_id,
                concession_id=concession.id,
                invoice_id=due.id,
                amount=reduction,
            )
        )
    return total


def receipt_name(year: str, number: int) -> str:
    return f"{year}/{number:05}"


async def load_payments(
    db: AsyncSession, school_id: uuid.UUID, *filters: ColumnElement[bool]
) -> list[tuple[StaffPaymentEntry, Student]]:
    """Newest first. A reversal is listed on its own and also marks the payment it reverses."""
    original, original_year, reversal = aliased(Payment), aliased(AcademicYear), aliased(Payment)
    rows = await db.execute(
        select(
            Payment,
            Student,
            func.coalesce(original_year.name, AcademicYear.name),
            func.coalesce(original.receipt_number, Payment.receipt_number),
            reversal.id,
        )
        .select_from(Payment)
        .join(Student, Student.id == Payment.student_id)
        .join(AcademicYear, AcademicYear.id == Payment.academic_year_id)
        .outerjoin(original, original.id == Payment.reverses_id)
        .outerjoin(original_year, original_year.id == original.academic_year_id)
        .outerjoin(reversal, reversal.reverses_id == Payment.id)
        .where(Payment.school_id == school_id, *filters)
        .order_by(Payment.created_at.desc(), Payment.id)
    )
    return [
        (
            StaffPaymentEntry(
                id=payment.id,
                kind="reversal" if payment.reverses_id else "payment",
                receipt=receipt_name(year, number),
                method=payment.method,
                amount=payment.amount,
                reference=payment.reference,
                received_on=payment.received_on,
                reversed=reversal_id is not None,
                reason=payment.reason,
                recorded_by_email=payment.recorded_by_email,
            ),
            student,
        )
        for payment, student, year, number, reversal_id in rows
    ]


async def load_receipt(
    db: AsyncSession, school: School, payment_id: uuid.UUID, *filters: ColumnElement[bool]
) -> Receipt:
    row = (
        await db.execute(
            select(Payment, Student, AcademicYear.name)
            .join(Student, Student.id == Payment.student_id)
            .join(AcademicYear, AcademicYear.id == Payment.academic_year_id)
            .where(
                Payment.id == payment_id,
                Payment.school_id == school.id,
                Payment.reverses_id.is_(None),
                *filters,
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Receipt not found.")
    payment, student, year = row
    lines = await db.execute(
        select(SchoolClass.name, FeeInstalment.name, AcademicYear.name, PaymentLine.amount)
        .select_from(PaymentLine)
        .join(Invoice, Invoice.id == PaymentLine.invoice_id)
        .join(FeeInstalment, FeeInstalment.id == Invoice.instalment_id)
        .join(FeeStructure, FeeStructure.id == FeeInstalment.structure_id)
        .join(SchoolClass, SchoolClass.id == FeeStructure.class_id)
        .join(AcademicYear, AcademicYear.id == Invoice.academic_year_id)
        .where(PaymentLine.payment_id == payment.id)
        .order_by(FeeInstalment.due_on, AcademicYear.starts_on, Invoice.instalment_number)
    )
    return Receipt(
        school=school.name,
        name=receipt_name(year, payment.receipt_number),
        received_on=payment.received_on,
        student=student.full_name,
        admission_number=student.admission_number,
        method=payment.method,
        reference=payment.reference,
        lines=[
            ReceiptLine(f"{class_name}, {instalment}, {line_year}", amount)
            for class_name, instalment, line_year, amount in lines
        ],
        total=payment.amount,
        reversed_on=await db.scalar(
            select(Payment.received_on).where(Payment.reverses_id == payment.id)
        ),
    )


def too_much(balance: Decimal) -> HTTPException:
    message = f"Only {money(balance)} is left to pay." if balance > 0 else "Nothing is left to pay."
    return HTTPException(status.HTTP_409_CONFLICT, message)
