"""US-7.3 everything a school has, as CSV files. Rows are read and written a few at a time, so
years of attendance do not have to fit in memory."""

import csv
import io
import re
import time
import uuid
import zipfile
from collections.abc import Iterable
from datetime import date, datetime
from typing import IO, Any, NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.csv_files import safe
from app.fees import CONCEDED, PAID, receipt_name
from app.models import (
    AcademicYear,
    AttendanceRecord,
    AttendanceSession,
    AuditEvent,
    Concession,
    Consent,
    Enrolment,
    FeeInstalment,
    FeeItem,
    FeeStructure,
    Guardian,
    Holiday,
    HolidayClass,
    Invoice,
    Membership,
    Notice,
    NoticeFile,
    Payment,
    PaymentLine,
    Role,
    School,
    SchoolClass,
    Section,
    Student,
    StudentGuardian,
    Subject,
    TeacherAssignment,
    User,
)

ROWS_AT_ONCE = 1000


class Table(NamedTuple):
    """The columns are named as in the file."""

    name: str
    query: Select[Any]


def _tables(school_id: uuid.UUID) -> Iterable[Table]:
    student = (Student.admission_number, Student.full_name)
    yield Table(
        "students",
        select(*student, Student.date_of_birth, Student.created_at.label("added_at"))
        .where(Student.school_id == school_id)
        .order_by(Student.admission_number),
    )
    yield Table(
        "guardians",
        select(
            Student.admission_number,
            Student.full_name.label("student"),
            Guardian.full_name.label("guardian"),
            StudentGuardian.relationship,
            Guardian.phone,
            Guardian.email,
        )
        .join(StudentGuardian, StudentGuardian.student_id == Student.id)
        .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
        .where(Student.school_id == school_id)
        .order_by(Student.admission_number, Guardian.full_name, Guardian.id),
    )
    yield Table(
        "enrolments",
        select(
            AcademicYear.name.label("year"),
            SchoolClass.name.label("class"),
            Section.name.label("section"),
            *student,
        )
        .select_from(Enrolment)
        .join(Student, Student.id == Enrolment.student_id)
        .join(Section, Section.id == Enrolment.section_id)
        .join(SchoolClass, SchoolClass.id == Section.class_id)
        .join(AcademicYear, AcademicYear.id == Enrolment.academic_year_id)
        .where(Enrolment.school_id == school_id)
        .order_by(AcademicYear.starts_on, SchoolClass.name, Section.name, Student.admission_number),
    )
    yield Table(
        "consents",
        select(
            *student,
            Guardian.full_name.label("guardian"),
            Consent.purpose,
            Consent.version,
            Consent.action,
            Consent.decided_on,
            Consent.recorded_by_email.label("recorded_by"),
            Consent.created_at.label("recorded_at"),
        )
        .join(Student, Student.id == Consent.student_id)
        .join(Guardian, Guardian.id == Consent.guardian_id)
        .where(Consent.school_id == school_id)
        .order_by(Consent.id),
    )
    yield Table(
        "attendance",
        select(
            AttendanceRecord.day,
            SchoolClass.name.label("class"),
            Section.name.label("section"),
            *student,
            AttendanceRecord.status,
        )
        .select_from(AttendanceRecord)
        .join(AttendanceSession, AttendanceSession.id == AttendanceRecord.session_id)
        .join(Student, Student.id == AttendanceRecord.student_id)
        .join(Section, Section.id == AttendanceSession.section_id)
        .join(SchoolClass, SchoolClass.id == Section.class_id)
        .where(AttendanceRecord.school_id == school_id)
        .order_by(AttendanceRecord.day, SchoolClass.name, Section.name, Student.admission_number),
    )
    classes = (
        select(func.string_agg(SchoolClass.name, "; "))
        .join(HolidayClass, HolidayClass.class_id == SchoolClass.id)
        .where(HolidayClass.holiday_id == Holiday.id)
        .scalar_subquery()
    )
    yield Table(
        "holidays",
        select(
            Holiday.name,
            Holiday.starts_on,
            Holiday.ends_on,
            Holiday.whole_school,
            classes.label("classes"),
        )
        .where(Holiday.school_id == school_id)
        .order_by(Holiday.starts_on, Holiday.name),
    )
    yield Table(
        "fee_structures",
        select(
            AcademicYear.name.label("year"),
            SchoolClass.name.label("class"),
            FeeInstalment.number,
            FeeInstalment.name.label("instalment"),
            FeeInstalment.due_on,
            FeeItem.name.label("item"),
            FeeItem.amount,
            FeeStructure.replaced_at,
        )
        .select_from(FeeItem)
        .join(FeeInstalment, FeeInstalment.id == FeeItem.instalment_id)
        .join(FeeStructure, FeeStructure.id == FeeInstalment.structure_id)
        .join(SchoolClass, SchoolClass.id == FeeStructure.class_id)
        .join(AcademicYear, AcademicYear.id == FeeStructure.academic_year_id)
        .where(FeeItem.school_id == school_id)
        .order_by(
            AcademicYear.starts_on,
            SchoolClass.name,
            FeeStructure.created_at,
            FeeInstalment.number,
            FeeItem.position,
        ),
    )
    yield Table(
        "fee_dues",
        select(
            *student,
            AcademicYear.name.label("year"),
            SchoolClass.name.label("class"),
            FeeInstalment.name.label("instalment"),
            FeeInstalment.due_on,
            Invoice.amount,
            CONCEDED.label("concession"),
            PAID.label("paid"),
            (Invoice.amount - CONCEDED - PAID).label("balance"),
        )
        .select_from(Invoice)
        .join(Student, Student.id == Invoice.student_id)
        .join(FeeInstalment, FeeInstalment.id == Invoice.instalment_id)
        .join(FeeStructure, FeeStructure.id == FeeInstalment.structure_id)
        .join(SchoolClass, SchoolClass.id == FeeStructure.class_id)
        .join(AcademicYear, AcademicYear.id == Invoice.academic_year_id)
        .where(Invoice.school_id == school_id)
        .order_by(Student.admission_number, FeeInstalment.due_on, Invoice.id),
    )
    yield Table(
        "fee_concessions",
        select(
            *student,
            AcademicYear.name.label("year"),
            FeeInstalment.name.label("only_for_instalment"),
            Concession.kind,
            Concession.value,
            Concession.reason,
            Concession.created_by_email.label("given_by"),
            Concession.created_at.label("given_at"),
            Concession.withdrawn_at,
            Concession.withdrawn_by_email.label("withdrawn_by"),
            Concession.withdrawn_reason,
        )
        .select_from(Concession)
        .join(Student, Student.id == Concession.student_id)
        .join(AcademicYear, AcademicYear.id == Concession.academic_year_id)
        .outerjoin(Invoice, Invoice.id == Concession.invoice_id)
        .outerjoin(FeeInstalment, FeeInstalment.id == Invoice.instalment_id)
        .where(Concession.school_id == school_id)
        .order_by(Concession.created_at, Concession.id),
    )
    # A reversal shows the receipt it reverses.
    original, original_year = aliased(Payment), aliased(AcademicYear)
    paid_for = (
        select(func.string_agg(func.concat(FeeInstalment.name, ": ", PaymentLine.amount), "; "))
        .select_from(PaymentLine)
        .join(Invoice, Invoice.id == PaymentLine.invoice_id)
        .join(FeeInstalment, FeeInstalment.id == Invoice.instalment_id)
        .where(PaymentLine.payment_id == Payment.id)
        .correlate(Payment)
        .scalar_subquery()
    )
    yield Table(
        "fee_payments",
        select(
            Payment.received_on,
            func.coalesce(original_year.name, AcademicYear.name).label("receipt_year"),
            func.coalesce(original.receipt_number, Payment.receipt_number).label("receipt"),
            *student,
            Payment.reverses_id.is_not(None).label("is_reversal"),
            Payment.amount,
            Payment.method,
            Payment.reference,
            Payment.reason,
            paid_for.label("paid_for"),
            Payment.recorded_by_email.label("recorded_by"),
            Payment.created_at.label("recorded_at"),
        )
        .select_from(Payment)
        .join(Student, Student.id == Payment.student_id)
        .join(AcademicYear, AcademicYear.id == Payment.academic_year_id)
        .outerjoin(original, original.id == Payment.reverses_id)
        .outerjoin(original_year, original_year.id == original.academic_year_id)
        .where(Payment.school_id == school_id)
        .order_by(Payment.created_at, Payment.id),
    )
    yield Table(
        "notices",
        select(
            Notice.title,
            Notice.body,
            func.coalesce(SchoolClass.name, "").label("class"),
            func.coalesce(Section.name, "").label("section"),
            Notice.is_important,
            Notice.publish_at,
            Notice.published_at,
            Notice.created_by_email.label("created_by"),
        )
        .select_from(Notice)
        .outerjoin(Section, Section.id == Notice.section_id)
        .outerjoin(SchoolClass, SchoolClass.id == func.coalesce(Notice.class_id, Section.class_id))
        .where(Notice.school_id == school_id)
        .order_by(Notice.publish_at, Notice.id),
    )
    yield Table(
        "staff",
        select(Membership.full_name, User.email, Membership.role, Membership.status)
        .join(User, User.id == Membership.user_id)
        .where(Membership.school_id == school_id, Membership.role != Role.PARENT)
        .order_by(Membership.full_name, Membership.id),
    )
    yield Table(
        "teachers",
        select(
            AcademicYear.name.label("year"),
            SchoolClass.name.label("class"),
            Section.name.label("section"),
            Subject.name.label("subject"),
            Membership.full_name.label("teacher"),
        )
        .select_from(TeacherAssignment)
        .join(Section, Section.id == TeacherAssignment.section_id)
        .join(SchoolClass, SchoolClass.id == Section.class_id)
        .join(AcademicYear, AcademicYear.id == Section.academic_year_id)
        .join(Subject, Subject.id == TeacherAssignment.subject_id)
        .join(Membership, Membership.id == TeacherAssignment.membership_id)
        .where(TeacherAssignment.school_id == school_id)
        .order_by(AcademicYear.starts_on, SchoolClass.name, Section.name, Subject.name),
    )
    yield Table(
        "activity_log",
        select(
            AuditEvent.created_at.label("at"),
            AuditEvent.actor_email.label("by"),
            AuditEvent.action,
            AuditEvent.details,
        )
        .where(AuditEvent.school_id == school_id)
        .order_by(AuditEvent.id),
    )


def _cell(value: object, zone: ZoneInfo) -> object:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, datetime):
        return f"{value.astimezone(zone):%Y-%m-%d %H:%M}"
    if isinstance(value, dict):
        return "; ".join(f"{name}: {part}" for name, part in value.items())
    return safe(value)


async def write_export(db: AsyncSession, school: School, file: IO[bytes]) -> None:
    """Needs the school scope, in one snapshot so the files agree with each other."""
    zone = ZoneInfo(school.timezone)
    with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as archive:
        for table in _tables(school.id):
            result = await db.stream(table.query, execution_options={"yield_per": ROWS_AT_ONCE})
            names = list(result.keys())
            # A receipt is written as on the paper: its year, then its number.
            receipt = names.index("receipt") if "receipt" in names else None
            header = [name for name in names if name != "receipt_year"]
            # The size is not known at the start, and years of attendance can pass 2 GB.
            entry = zipfile.ZipInfo(f"{table.name}.csv", time.localtime()[:6])
            entry.compress_type = zipfile.ZIP_DEFLATED
            with archive.open(entry, "w", force_zip64=True) as output:
                # The mark at the start lets Excel read names in every script.
                output.write(_lines([header]).encode("utf-8-sig"))
                async for rows in result.partitions():
                    cells = []
                    for row in rows:
                        values = [_cell(value, zone) for value in row]
                        if receipt is not None:
                            year = values.pop(receipt - 1)
                            values[receipt - 1] = receipt_name(str(year), row[receipt])
                        cells.append(values)
                    output.write(_lines(cells).encode())
        await _write_files(db, school, archive)


def _lines(rows: Iterable[Iterable[object]]) -> str:
    output = io.StringIO()
    csv.writer(output).writerows(rows)
    return output.getvalue()


def _file_name(day: date, file_id: uuid.UUID, name: str) -> str:
    """Safe to unpack on any computer, whatever the person who uploaded the file called it."""
    plain = re.sub(r"[^\w. -]", "_", name).strip(". ")[-100:]
    return f"notice_files/{day}-{file_id.hex[:8]}-{plain or 'file'}"


async def _write_files(db: AsyncSession, school: School, archive: zipfile.ZipFile) -> None:
    files = (
        await db.execute(
            select(NoticeFile.id, NoticeFile.name, Notice.title, Notice.publish_at)
            .join(Notice, Notice.id == NoticeFile.notice_id)
            .where(NoticeFile.school_id == school.id)
            .order_by(Notice.publish_at, NoticeFile.created_at, NoticeFile.id)
        )
    ).all()
    rows: list[list[object]] = [["notice", "publish_at", "file"]]
    for file_id, name, title, publish_at in files:
        path = _file_name(publish_at.astimezone(ZoneInfo(school.timezone)).date(), file_id, name)
        content = await db.scalar(select(NoticeFile.content).where(NoticeFile.id == file_id))
        assert content is not None
        # Already compressed: PDF, JPEG or PNG.
        archive.writestr(path, content, zipfile.ZIP_STORED)
        rows.append([safe(title), _cell(publish_at, ZoneInfo(school.timezone)), path])
    archive.writestr("notice_files.csv", _lines(rows).encode("utf-8-sig"))
