"""US-2.2 a teacher's own sections, US-2.7 a parent's own children, US-3.6 their attendance
and US-4.7 their fees."""

import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from app.calendar_months import HolidayCalendar, Month, MonthQuery, totals
from app.database import Db
from app.deps import CurrentUser, SignedInUser, require
from app.fees import balances, load_dues, load_payments, load_receipt
from app.models import (
    AcademicYear,
    AttendanceRecord,
    Enrolment,
    Guardian,
    Invoice,
    Payment,
    SchoolClass,
    Section,
    Student,
    StudentGuardian,
    Subject,
    TeacherAssignment,
)
from app.permissions import Permission
from app.receipts import receipt_response
from app.school_records import natural_key, school_today
from app.schemas import (
    AssignedSection,
    Child,
    ChildDay,
    ChildFeeAccount,
    ChildMonth,
    PaymentEntry,
    SectionStudent,
)

router = APIRouter(prefix="/my", tags=["mine"])

Teacher = Annotated[CurrentUser, Depends(require(Permission.SECTIONS_VIEW_ASSIGNED))]


@router.get("/sections")
async def list_my_sections(current: Teacher, db: Db) -> list[AssignedSection]:
    assert current.membership
    students = (
        select(func.count())
        .select_from(Enrolment)
        .where(Enrolment.section_id == Section.id)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(
            Section.id,
            Section.name,
            SchoolClass.name,
            func.array_agg(aggregate_order_by(Subject.name, Subject.name)),
            students,
        )
        .join(AcademicYear, AcademicYear.id == Section.academic_year_id)
        .join(SchoolClass, SchoolClass.id == Section.class_id)
        .join(TeacherAssignment, TeacherAssignment.section_id == Section.id)
        .join(Subject, Subject.id == TeacherAssignment.subject_id)
        .where(
            TeacherAssignment.membership_id == current.membership.id,
            TeacherAssignment.school_id == current.school_id,
            AcademicYear.is_current,
        )
        .group_by(Section.id, Section.name, SchoolClass.name)
    )
    return [
        AssignedSection(
            id=section_id,
            section_name=section_name,
            class_name=class_name,
            subjects=subjects,
            student_count=count,
        )
        for section_id, section_name, class_name, subjects, count in sorted(
            rows, key=lambda row: (natural_key(row[2]), natural_key(row[1]))
        )
    ]


@router.get("/sections/{section_id}/students")
async def list_my_students(
    section_id: uuid.UUID, current: Teacher, db: Db
) -> list[SectionStudent]:
    assert current.membership
    assigned = await db.scalar(
        select(TeacherAssignment.id)
        .join(Section, Section.id == TeacherAssignment.section_id)
        .join(AcademicYear, AcademicYear.id == Section.academic_year_id)
        .where(
            TeacherAssignment.section_id == section_id,
            TeacherAssignment.membership_id == current.membership.id,
            TeacherAssignment.school_id == current.school_id,
            AcademicYear.is_current,
        )
        .limit(1)
    )
    if assigned is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Section not found.")
    students = await db.scalars(
        select(Student)
        .join(Enrolment, Enrolment.student_id == Student.id)
        .where(Enrolment.section_id == section_id, Enrolment.school_id == current.school_id)
        .order_by(func.lower(Student.full_name), Student.id)
    )
    return [SectionStudent.model_validate(student) for student in students]


def _linked_children(current: CurrentUser) -> Select[tuple[uuid.UUID]]:
    assert current.membership
    return (
        select(StudentGuardian.student_id)
        .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
        .where(
            Guardian.membership_id == current.membership.id,
            Guardian.school_id == current.school_id,
        )
    )


@router.get("/children")
async def list_my_children(current: SignedInUser, db: Db) -> list[Child]:
    """Open to every role, because staff can be parents too. Only linked children are listed."""
    if current.membership is None:
        return []
    rows = await db.execute(
        select(Student, AcademicYear.name, SchoolClass.name, Section.name)
        .select_from(Student)
        .outerjoin(
            AcademicYear,
            (AcademicYear.school_id == Student.school_id) & AcademicYear.is_current,
        )
        .outerjoin(
            Enrolment,
            (Enrolment.student_id == Student.id)
            & (Enrolment.academic_year_id == AcademicYear.id),
        )
        .outerjoin(Section, Section.id == Enrolment.section_id)
        .outerjoin(SchoolClass, SchoolClass.id == Section.class_id)
        .where(Student.id.in_(_linked_children(current)), Student.school_id == current.school_id)
        .order_by(func.lower(Student.full_name), Student.id)
    )
    return [
        Child(
            id=student.id,
            full_name=student.full_name,
            admission_number=student.admission_number,
            year=year,
            class_name=class_name,
            section_name=section_name,
        )
        for student, year, class_name, section_name in rows
    ]


async def _find_child(db: AsyncSession, current: CurrentUser, student_id: uuid.UUID) -> Student:
    child = None
    if current.membership:
        child = await db.scalar(
            select(Student).where(
                Student.id == student_id,
                Student.school_id == current.school_id,
                Student.id.in_(_linked_children(current)),
            )
        )
    if child is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Student not found.")
    return child


@router.get("/children/{student_id}/attendance")
async def get_child_month(
    student_id: uuid.UUID, current: SignedInUser, db: Db, month: MonthQuery = None
) -> ChildMonth:
    """Days that are neither marked nor a holiday are left out."""
    child = await _find_child(db, current, student_id)
    assert current.school
    period = Month.parse(month, school_today(current.school))
    holidays = await HolidayCalendar.load(db, current.school_id, period.first, period.last)
    saved = {
        record.day: record.status
        for record in await db.scalars(
            select(AttendanceRecord).where(
                AttendanceRecord.school_id == current.school_id,
                AttendanceRecord.student_id == student_id,
                AttendanceRecord.day.between(period.first, period.last),
            )
        )
    }
    years = (
        await db.execute(
            select(AcademicYear.starts_on, AcademicYear.ends_on, Section.class_id)
            .join(Section, Section.academic_year_id == AcademicYear.id)
            .join(Enrolment, Enrolment.section_id == Section.id)
            .where(
                Enrolment.student_id == student_id,
                Enrolment.school_id == current.school_id,
                AcademicYear.starts_on <= period.last,
                AcademicYear.ends_on >= period.first,
            )
        )
    ).all()

    days = []
    for number in range(period.last.day):
        day = period.first + timedelta(days=number)
        holiday = next(
            (
                name
                for starts_on, ends_on, class_id in years
                if starts_on <= day <= ends_on and (name := holidays.name(day, class_id))
            ),
            None,
        )
        if holiday:
            days.append(ChildDay(day=day, status="holiday", holiday=holiday))
        elif day in saved:
            days.append(ChildDay(day=day, status=saved[day], holiday=None))
    count = totals(day.status for day in days)
    return ChildMonth(
        full_name=child.full_name, month=period.name, days=days, **count.model_dump()
    )


@router.get("/children/{student_id}/fees")
async def get_child_fees(student_id: uuid.UUID, current: SignedInUser, db: Db) -> ChildFeeAccount:
    """Leaves out staff names and the reasons they wrote."""
    child = await _find_child(db, current, student_id)
    assert current.school
    today = school_today(current.school)
    dues = await load_dues(db, current.school_id, Invoice.student_id == student_id)
    balance, overdue = balances(dues, today)
    payments = await load_payments(db, current.school_id, Payment.student_id == student_id)
    return ChildFeeAccount(
        full_name=child.full_name,
        admission_number=child.admission_number,
        balance=balance,
        overdue=overdue,
        dues=[due.output(today) for due in dues],
        payments=[
            PaymentEntry(**entry.model_dump(include=set(PaymentEntry.model_fields)))
            for entry, _ in payments
        ],
    )


@router.get("/children/{student_id}/receipts/{payment_id}")
async def get_child_receipt(
    student_id: uuid.UUID, payment_id: uuid.UUID, current: SignedInUser, db: Db
) -> Response:
    await _find_child(db, current, student_id)
    assert current.school
    return await receipt_response(
        await load_receipt(db, current.school, payment_id, Payment.student_id == student_id)
    )
