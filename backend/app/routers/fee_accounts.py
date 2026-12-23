"""US-4.3 concessions, US-4.4 payments and receipts, US-4.5 reversals."""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select, update

from app.audit import record_change
from app.database import Db
from app.deps import CurrentUser, require
from app.fees import (
    ZERO,
    add_concession_lines,
    balances,
    load_dues,
    load_payments,
    load_receipt,
    lock_student,
    receipt_name,
    too_much,
)
from app.models import (
    AcademicYear,
    Concession,
    ConcessionKind,
    ConcessionLine,
    FeeInstalment,
    Invoice,
    Payment,
    PaymentLine,
    Student,
)
from app.permissions import Permission
from app.receipts import receipt_response
from app.school_records import current_year, flush_or_conflict, school_today
from app.schemas import (
    ConcessionCreate,
    ConcessionOut,
    PaymentCreate,
    PaymentSaved,
    ReasonInput,
    StaffFeeAccount,
)

router = APIRouter(prefix="/fees", tags=["fees"])

Viewer = Annotated[CurrentUser, Depends(require(Permission.FEES_VIEW))]
Cashier = Annotated[CurrentUser, Depends(require(Permission.FEES_RECORD_PAYMENT))]
ConcessionGiver = Annotated[CurrentUser, Depends(require(Permission.FEES_GIVE_CONCESSION))]

NO_YEAR = "Set the current academic year first."


def _today(current: CurrentUser) -> date:
    assert current.school
    return school_today(current.school)


@router.get("/students/{student_id}")
async def get_account(student_id: uuid.UUID, current: Viewer, db: Db) -> StaffFeeAccount:
    school_id, today = current.school_id, _today(current)
    student = await db.scalar(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    )
    if student is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Student not found.")
    dues = await load_dues(db, school_id, Invoice.student_id == student_id)
    balance, overdue = balances(dues, today)
    taken_off = (
        select(func.coalesce(func.sum(ConcessionLine.amount), 0))
        .where(ConcessionLine.concession_id == Concession.id)
        .scalar_subquery()
    )
    concessions = await db.execute(
        select(Concession, AcademicYear.name, FeeInstalment.name, taken_off)
        .select_from(Concession)
        .join(AcademicYear, AcademicYear.id == Concession.academic_year_id)
        .outerjoin(Invoice, Invoice.id == Concession.invoice_id)
        .outerjoin(FeeInstalment, FeeInstalment.id == Invoice.instalment_id)
        .where(Concession.student_id == student_id, Concession.school_id == school_id)
        .order_by(Concession.created_at.desc(), Concession.id)
    )
    return StaffFeeAccount(
        full_name=student.full_name,
        admission_number=student.admission_number,
        balance=balance,
        overdue=overdue,
        dues=[due.output(today) for due in dues],
        concessions=[
            ConcessionOut(
                id=concession.id,
                year=year,
                instalment=instalment,
                kind=concession.kind,
                value=concession.value,
                total=total,
                reason=concession.reason,
                created_by_email=concession.created_by_email,
                created_at=concession.created_at,
                withdrawn_at=concession.withdrawn_at,
                withdrawn_reason=concession.withdrawn_reason,
            )
            for concession, year, instalment, total in concessions
        ],
        payments=[
            entry
            for entry, _ in await load_payments(db, school_id, Payment.student_id == student_id)
        ],
    )


# US-4.3


@router.post("/students/{student_id}/concessions", status_code=status.HTTP_201_CREATED)
async def give_concession(
    student_id: uuid.UUID, payload: ConcessionCreate, current: ConcessionGiver, db: Db
) -> None:
    school_id = current.school_id
    student = await lock_student(db, school_id, student_id)
    if payload.invoice_id:
        dues = await load_dues(
            db, school_id, Invoice.student_id == student_id, Invoice.id == payload.invoice_id
        )
        if not dues:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Instalment not found.")
        balance = dues[0].balance
        if balance <= 0 or (payload.kind == ConcessionKind.AMOUNT and payload.value > balance):
            raise too_much(balance)
        year_id = dues[0].academic_year_id
    else:
        year = await current_year(db, school_id)
        if year is None:
            raise HTTPException(status.HTTP_409_CONFLICT, NO_YEAR)
        year_id = year.id
        dues = await load_dues(
            db, school_id, Invoice.student_id == student_id, Invoice.academic_year_id == year_id
        )
    concession = Concession(
        id=uuid.uuid4(),
        school_id=school_id,
        student_id=student_id,
        academic_year_id=year_id,
        invoice_id=payload.invoice_id,
        kind=payload.kind,
        value=payload.value,
        reason=payload.reason,
        created_by_email=current.user.email,
    )
    db.add(concession)
    await db.flush()
    total = add_concession_lines(db, concession, dues)
    await db.flush()
    await record_change(
        db,
        current,
        "fees.concession_given",
        {
            "admission_number": student.admission_number,
            "kind": payload.kind,
            "value": f"{payload.value:.2f}",
            "applies_to": dues[0].instalment if payload.invoice_id else "every instalment",
            "total": f"{total:.2f}",
            "reason": payload.reason,
        },
    )
    await db.commit()


@router.post("/concessions/{concession_id}/withdraw", status_code=status.HTTP_204_NO_CONTENT)
async def withdraw_concession(
    concession_id: uuid.UUID, payload: ReasonInput, current: ConcessionGiver, db: Db
) -> None:
    """For a concession given by mistake. What it took off is due again."""
    school_id = current.school_id
    concession = await db.scalar(
        select(Concession).where(Concession.id == concession_id, Concession.school_id == school_id)
    )
    if concession is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Concession not found.")
    student = await lock_student(db, school_id, concession.student_id)
    withdrawn = await db.scalar(
        update(Concession)
        .where(Concession.id == concession_id, Concession.withdrawn_at.is_(None))
        .values(
            withdrawn_at=func.now(),
            withdrawn_by_email=current.user.email,
            withdrawn_reason=payload.reason,
        )
        .returning(Concession.id)
    )
    if withdrawn is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This concession is already withdrawn.")
    await record_change(
        db,
        current,
        "fees.concession_withdrawn",
        {
            "admission_number": student.admission_number,
            "kind": concession.kind,
            "value": f"{concession.value:.2f}",
            "reason": payload.reason,
        },
    )
    await db.commit()


# US-4.4


@router.post("/students/{student_id}/payments", status_code=status.HTTP_201_CREATED)
async def record_payment(
    student_id: uuid.UUID, payload: PaymentCreate, current: Cashier, db: Db
) -> PaymentSaved:
    """Pays the oldest dues first. Sending the same form again returns the first receipt."""
    school_id = current.school_id
    student = await lock_student(db, school_id, student_id)
    reference = payload.reference or None
    earlier = (
        await db.execute(
            select(Payment, AcademicYear.name)
            .join(AcademicYear, AcademicYear.id == Payment.academic_year_id)
            .where(Payment.school_id == school_id, Payment.request_key == payload.request_key)
        )
    ).one_or_none()
    if earlier:
        saved, year_name = earlier
        same = (saved.student_id, saved.amount, saved.method, saved.reference) == (
            student_id,
            payload.amount,
            payload.method,
            reference,
        )
        if not same:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This form was already used. Reload the page."
            )
        return PaymentSaved(id=saved.id, receipt=receipt_name(year_name, saved.receipt_number))

    dues = await load_dues(db, school_id, Invoice.student_id == student_id)
    balance, _ = balances(dues, _today(current))
    if payload.amount > balance:
        raise too_much(balance)

    # Receipts of a school take turns on the year's row. The number is taken in the same
    # transaction as the payment, so a payment that fails leaves no gap.
    year = await db.scalar(
        select(AcademicYear)
        .where(AcademicYear.school_id == school_id, AcademicYear.is_current)
        .with_for_update(key_share=True)
    )
    if year is None:
        raise HTTPException(status.HTTP_409_CONFLICT, NO_YEAR)
    last = await db.scalar(
        select(func.max(Payment.receipt_number)).where(Payment.academic_year_id == year.id)
    )
    number = (last or 0) + 1
    payment = Payment(
        id=uuid.uuid4(),
        school_id=school_id,
        student_id=student_id,
        academic_year_id=year.id,
        receipt_number=number,
        request_key=payload.request_key,
        method=payload.method,
        amount=payload.amount,
        reference=reference,
        received_on=_today(current),
        recorded_by_email=current.user.email,
    )
    db.add(payment)
    await flush_or_conflict(db, "This form was already used. Reload the page.")
    left = payload.amount
    for due in dues:
        part = min(left, due.balance)
        if part > 0:
            left -= part
            db.add(
                PaymentLine(
                    school_id=school_id, payment_id=payment.id, invoice_id=due.id, amount=part
                )
            )
    assert left == ZERO
    await db.flush()
    receipt = receipt_name(year.name, number)
    await record_change(
        db,
        current,
        "fees.payment_recorded",
        {
            "receipt": receipt,
            "admission_number": student.admission_number,
            "amount": f"{payload.amount:.2f}",
            "method": payload.method,
        },
    )
    await db.commit()
    return PaymentSaved(id=payment.id, receipt=receipt)


@router.get("/payments/{payment_id}/receipt")
async def get_receipt(payment_id: uuid.UUID, current: Viewer, db: Db) -> Response:
    assert current.school
    return await receipt_response(await load_receipt(db, current.school, payment_id))


# US-4.5


@router.post("/payments/{payment_id}/reverse", status_code=status.HTTP_204_NO_CONTENT)
async def reverse_payment(
    payment_id: uuid.UUID, payload: ReasonInput, current: Cashier, db: Db
) -> None:
    school_id = current.school_id
    row = (
        await db.execute(
            select(Payment, AcademicYear.name)
            .join(AcademicYear, AcademicYear.id == Payment.academic_year_id)
            .where(
                Payment.id == payment_id,
                Payment.school_id == school_id,
                Payment.reverses_id.is_(None),
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Payment not found.")
    payment, year_name = row
    student = await lock_student(db, school_id, payment.student_id)
    reversal = Payment(
        id=uuid.uuid4(),
        school_id=school_id,
        student_id=payment.student_id,
        academic_year_id=payment.academic_year_id,
        reverses_id=payment.id,
        method=payment.method,
        amount=-payment.amount,
        reference=payment.reference,
        reason=payload.reason,
        received_on=_today(current),
        recorded_by_email=current.user.email,
    )
    db.add(reversal)
    await flush_or_conflict(db, "This payment is already reversed.")
    lines = await db.scalars(select(PaymentLine).where(PaymentLine.payment_id == payment.id))
    db.add_all(
        PaymentLine(
            school_id=school_id,
            payment_id=reversal.id,
            invoice_id=line.invoice_id,
            amount=-line.amount,
        )
        for line in lines.all()
    )
    await db.flush()
    await record_change(
        db,
        current,
        "fees.payment_reversed",
        {
            "receipt": receipt_name(year_name, payment.receipt_number),
            "admission_number": student.admission_number,
            "amount": f"{payment.amount:.2f}",
            "method": payment.method,
            "reason": payload.reason,
        },
    )
    await db.commit()
