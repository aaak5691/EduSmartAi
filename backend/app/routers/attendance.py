"""US-3.1 holidays, US-3.2 and 3.3 marking, US-3.4 unmarked sections, US-3.5 monthly summary."""

import csv
import io
import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record_change
from app.calendar_months import HolidayCalendar, Month, MonthQuery, totals
from app.database import Db
from app.deps import CurrentUser, SignedInUser, require
from app.models import (
    AttendanceRecord,
    AttendanceSession,
    Enrolment,
    Holiday,
    HolidayClass,
    Membership,
    School,
    SchoolClass,
    Section,
    Student,
    TeacherAssignment,
)
from app.permissions import Permission
from app.school_records import (
    SectionRow,
    current_year,
    find_section,
    flush_or_conflict,
    natural_key,
    school_today,
)
from app.schemas import (
    AttendanceSave,
    AttendanceSettings,
    AttendanceSheet,
    HolidayCreate,
    HolidayOut,
    SectionMonth,
    SheetStudent,
    StudentMonth,
    TodayOverview,
    UnmarkedSection,
)

router = APIRouter(prefix="/attendance", tags=["attendance"])

LIST_CHANGED = "The list of students has changed. Reload the page."

Manager = Annotated[CurrentUser, Depends(require(Permission.ATTENDANCE_MANAGE))]


async def _marker(current: SignedInUser) -> CurrentUser:
    if not current.permissions & {
        Permission.ATTENDANCE_MANAGE,
        Permission.ATTENDANCE_MARK_ASSIGNED,
    }:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not have access to this.")
    return current


Marker = Annotated[CurrentUser, Depends(_marker)]


def _today(current: CurrentUser) -> date:
    assert current.school
    return school_today(current.school)


def _is_manager(current: CurrentUser) -> bool:
    return Permission.ATTENDANCE_MANAGE in current.permissions


async def _open_section(
    db: AsyncSession, current: CurrentUser, section_id: uuid.UUID
) -> SectionRow:
    """Any section for an admin. For a teacher, only this year's assigned ones."""
    row = await find_section(db, current.school_id, section_id)
    if _is_manager(current):
        return row
    assert current.membership
    assigned = await db.scalar(
        select(TeacherAssignment.id)
        .where(
            TeacherAssignment.school_id == current.school_id,
            TeacherAssignment.section_id == section_id,
            TeacherAssignment.membership_id == current.membership.id,
        )
        .limit(1)
    )
    if assigned is None or not row.year.is_current:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Section not found.")
    return row


def _title(row: SectionRow) -> str:
    return f"{row.school_class.name} {row.section.name}"


# US-3.1


@router.get("/holidays")
async def list_holidays(current: Manager, db: Db) -> list[HolidayOut]:
    school_id = current.school_id
    names: dict[uuid.UUID, list[str]] = {}
    for holiday_id, name in await db.execute(
        select(HolidayClass.holiday_id, SchoolClass.name)
        .join(SchoolClass, SchoolClass.id == HolidayClass.class_id)
        .where(HolidayClass.school_id == school_id)
    ):
        names.setdefault(holiday_id, []).append(name)
    holidays = await db.scalars(
        select(Holiday)
        .where(Holiday.school_id == school_id)
        .order_by(Holiday.starts_on.desc(), Holiday.name)
    )
    return [
        HolidayOut(
            id=holiday.id,
            name=holiday.name,
            starts_on=holiday.starts_on,
            ends_on=holiday.ends_on,
            whole_school=holiday.whole_school,
            classes=sorted(names.get(holiday.id, []), key=natural_key),
        )
        for holiday in holidays
    ]


@router.post("/holidays", status_code=status.HTTP_201_CREATED)
async def create_holiday(payload: HolidayCreate, current: Manager, db: Db) -> None:
    """Attendance already saved for these days is kept, but no longer counts."""
    school_id = current.school_id
    classes = (
        await db.scalars(
            select(SchoolClass).where(
                SchoolClass.school_id == school_id, SchoolClass.id.in_(payload.class_ids)
            )
        )
    ).all()
    if len(classes) != len(payload.class_ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Class not found.")
    holiday = Holiday(
        id=uuid.uuid4(),
        school_id=school_id,
        name=payload.name,
        starts_on=payload.starts_on,
        ends_on=payload.ends_on,
        whole_school=not classes,
    )
    db.add(holiday)
    await db.flush()
    db.add_all(
        HolidayClass(school_id=school_id, holiday_id=holiday.id, class_id=item.id)
        for item in classes
    )
    await db.flush()
    await record_change(db, current, "holiday.created", _holiday_details(holiday))
    await db.commit()


def _holiday_details(holiday: Holiday) -> dict[str, str]:
    return {
        "name": holiday.name,
        "from": holiday.starts_on.isoformat(),
        "to": holiday.ends_on.isoformat(),
    }


@router.delete("/holidays/{holiday_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_holiday(holiday_id: uuid.UUID, current: Manager, db: Db) -> None:
    holiday = await db.scalar(
        select(Holiday).where(Holiday.id == holiday_id, Holiday.school_id == current.school_id)
    )
    if holiday is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Holiday not found.")
    await db.execute(
        delete(HolidayClass).where(
            HolidayClass.holiday_id == holiday_id, HolidayClass.school_id == current.school_id
        )
    )
    await db.delete(holiday)
    await db.flush()
    await record_change(db, current, "holiday.deleted", _holiday_details(holiday))
    await db.commit()


@router.get("/settings")
async def get_settings(current: Manager) -> AttendanceSettings:
    assert current.school
    return AttendanceSettings(threshold=current.school.attendance_threshold)


@router.put("/settings", status_code=status.HTTP_204_NO_CONTENT)
async def change_settings(payload: AttendanceSettings, current: Manager, db: Db) -> None:
    assert current.school
    previous = current.school.attendance_threshold
    await db.execute(
        update(School)
        .where(School.id == current.school_id)
        .values(attendance_threshold=payload.threshold)
    )
    await record_change(
        db,
        current,
        "attendance.threshold_changed",
        {"from": previous, "to": payload.threshold},
    )
    await db.commit()


# US-3.4


@router.get("/today")
async def sections_today(current: Manager, db: Db) -> TodayOverview:
    """Sections without students are left out, because there is nobody to mark."""
    school_id, today = current.school_id, _today(current)
    overview = TodayOverview(day=today, marked=0, on_holiday=0, unmarked=[])
    year = await current_year(db, school_id)
    if year is None or not year.starts_on <= today <= year.ends_on:
        return overview
    holidays = await HolidayCalendar.load(db, school_id, today, today)
    has_students = select(Enrolment.section_id).where(
        Enrolment.school_id == school_id, Enrolment.academic_year_id == year.id
    )
    rows = (
        await db.execute(
            select(Section, SchoolClass, AttendanceSession.id)
            .join(SchoolClass, SchoolClass.id == Section.class_id)
            .outerjoin(
                AttendanceSession,
                (AttendanceSession.section_id == Section.id) & (AttendanceSession.day == today),
            )
            .where(
                Section.school_id == school_id,
                Section.academic_year_id == year.id,
                Section.id.in_(has_students),
            )
        )
    ).all()
    teachers: dict[uuid.UUID, set[str]] = {}
    for section_id, name in await db.execute(
        select(TeacherAssignment.section_id, Membership.full_name)
        .join(Membership, Membership.id == TeacherAssignment.membership_id)
        .where(TeacherAssignment.school_id == school_id)
    ):
        teachers.setdefault(section_id, set()).add(name)
    for section, school_class, session_id in sorted(
        rows, key=lambda row: (natural_key(row[1].name), natural_key(row[0].name))
    ):
        if holidays.name(today, school_class.id):
            overview.on_holiday += 1
        elif session_id:
            overview.marked += 1
        else:
            overview.unmarked.append(
                UnmarkedSection(
                    id=section.id,
                    section=f"{school_class.name} {section.name}",
                    teachers=sorted(teachers.get(section.id, set())),
                )
            )
    return overview


# US-3.2 and US-3.3


async def _sheet_students(
    db: AsyncSession, school_id: uuid.UUID, section_id: uuid.UUID, day: date
) -> list[tuple[Student, AttendanceRecord | None]]:
    """The section's students, each with the record saved in this section that day.

    A student who has since moved stays on the days saved here, and does not appear on days
    saved in another section.
    """
    rows = await db.execute(
        select(Student, AttendanceRecord)
        .select_from(Student)
        .outerjoin(
            Enrolment,
            (Enrolment.student_id == Student.id) & (Enrolment.section_id == section_id),
        )
        .outerjoin(
            AttendanceRecord,
            (AttendanceRecord.student_id == Student.id) & (AttendanceRecord.day == day),
        )
        .outerjoin(AttendanceSession, AttendanceSession.id == AttendanceRecord.session_id)
        .where(
            Student.school_id == school_id,
            (AttendanceSession.section_id == section_id)
            | (Enrolment.id.is_not(None) & AttendanceRecord.id.is_(None)),
        )
        .order_by(func.lower(Student.full_name), Student.id)
    )
    return [(student, record) for student, record in rows]


@router.get("/sections/{section_id}/day")
async def get_day(
    section_id: uuid.UUID, current: Marker, db: Db, day: date | None = None
) -> AttendanceSheet:
    row = await _open_section(db, current, section_id)
    today = _today(current)
    day = day or today
    holidays = await HolidayCalendar.load(db, current.school_id, day, day)
    holiday = holidays.name(day, row.school_class.id)
    session = await db.scalar(
        select(AttendanceSession).where(
            AttendanceSession.section_id == section_id, AttendanceSession.day == day
        )
    )
    in_year = row.year.starts_on <= day <= row.year.ends_on
    return AttendanceSheet(
        section=_title(row),
        day=day,
        today=today,
        holiday=holiday,
        can_edit=in_year
        and holiday is None
        and (day == today or (day < today and _is_manager(current))),
        needs_reason=day < today,
        saved_at=session.saved_at if session else None,
        saved_by_email=session.saved_by_email if session else None,
        students=[
            SheetStudent(
                id=student.id,
                admission_number=student.admission_number,
                full_name=student.full_name,
                status=record.status if record else None,
            )
            for student, record in await _sheet_students(db, current.school_id, section_id, day)
        ],
    )


async def _check_day(
    db: AsyncSession, current: CurrentUser, row: SectionRow, payload: AttendanceSave
) -> None:
    today = _today(current)
    problem = None
    if payload.day > today:
        problem = "Attendance cannot be marked for a future day."
    elif not row.year.starts_on <= payload.day <= row.year.ends_on:
        problem = f"This day is outside the year {row.year.name}."
    elif payload.day < today and not _is_manager(current):
        problem = "Only a school admin can change an earlier day."
    elif payload.day < today and not payload.reason:
        problem = "Give a reason for changing an earlier day."
    else:
        holidays = await HolidayCalendar.load(db, current.school_id, payload.day, payload.day)
        holiday = holidays.name(payload.day, row.school_class.id)
        if holiday:
            problem = f"This day is a holiday: {holiday}."
    if problem:
        raise HTTPException(status.HTTP_409_CONFLICT, problem)


@router.put("/sections/{section_id}/day", status_code=status.HTTP_204_NO_CONTENT)
async def save_day(
    section_id: uuid.UUID, payload: AttendanceSave, current: Marker, db: Db
) -> None:
    row = await _open_section(db, current, section_id)
    await _check_day(db, current, row, payload)
    school_id = current.school_id

    # The first save creates the day and later ones lock it, so two people take turns.
    session_id = await db.scalar(
        insert(AttendanceSession)
        .values(
            id=uuid.uuid4(),
            school_id=school_id,
            section_id=section_id,
            day=payload.day,
            saved_by_email=current.user.email,
        )
        .on_conflict_do_nothing(constraint="uq_attendance_sessions_section_day")
        .returning(AttendanceSession.id)
    )
    is_first = session_id is not None
    if not is_first:
        session_id = await db.scalar(
            select(AttendanceSession.id)
            .where(
                AttendanceSession.section_id == section_id, AttendanceSession.day == payload.day
            )
            .with_for_update()
        )
    assert session_id

    students = await _sheet_students(db, school_id, section_id, payload.day)
    marks = {mark.student_id: mark.status for mark in payload.marks}
    if len(marks) != len(payload.marks) or marks.keys() != {student.id for student, _ in students}:
        raise HTTPException(status.HTTP_409_CONFLICT, LIST_CHANGED)

    corrections = []
    for student, record in students:
        new_status = marks[student.id]
        previous = record.status if record else None
        if previous == new_status:
            continue
        if record:
            record.status = new_status
        else:
            db.add(
                AttendanceRecord(
                    school_id=school_id,
                    session_id=session_id,
                    student_id=student.id,
                    day=payload.day,
                    status=new_status,
                )
            )
        corrections.append(
            {
                "admission_number": student.admission_number,
                "day": payload.day.isoformat(),
                "from": previous,
                "to": new_status,
            }
        )
    if not corrections:
        return
    await flush_or_conflict(db, LIST_CHANGED)

    reason = {"reason": payload.reason} if payload.reason else {}
    if is_first:
        count = totals(marks.values())
        await record_change(
            db,
            current,
            "attendance.marked",
            {
                "section": _title(row),
                "day": payload.day.isoformat(),
                "present": count.present,
                "absent": count.absent,
                "late": count.late,
            }
            | reason,
        )
    else:
        await db.execute(
            update(AttendanceSession)
            .where(AttendanceSession.id == session_id)
            .values(saved_by_email=current.user.email, saved_at=func.now())
        )
        for correction in corrections:
            await record_change(db, current, "attendance.corrected", correction | reason)
    await db.commit()


# US-3.5


async def _section_month(
    db: AsyncSession, current: CurrentUser, section_id: uuid.UUID, month_name: str | None
) -> SectionMonth:
    """This section's students, with all their records of the year, so moving section mid-month
    loses nothing."""
    row = await _open_section(db, current, section_id)
    assert current.school
    school_id, threshold = current.school_id, current.school.attendance_threshold
    month = Month.parse(month_name, _today(current))
    holidays = await HolidayCalendar.load(db, school_id, month.first, month.last)
    enrolled = select(Enrolment.student_id).where(
        Enrolment.school_id == school_id, Enrolment.section_id == section_id
    )
    students = (
        await db.scalars(
            select(Student)
            .where(Student.school_id == school_id, Student.id.in_(enrolled))
            .order_by(func.lower(Student.full_name), Student.id)
        )
    ).all()
    statuses: dict[uuid.UUID, list[str]] = {student.id: [] for student in students}
    for student_id, day, saved, class_id in await db.execute(
        select(
            AttendanceRecord.student_id,
            AttendanceRecord.day,
            AttendanceRecord.status,
            Section.class_id,
        )
        .join(AttendanceSession, AttendanceSession.id == AttendanceRecord.session_id)
        .join(Section, Section.id == AttendanceSession.section_id)
        .where(
            AttendanceRecord.school_id == school_id,
            AttendanceRecord.student_id.in_(enrolled),
            AttendanceRecord.day.between(month.first, month.last),
            Section.academic_year_id == row.year.id,
        )
    ):
        if holidays.name(day, class_id) is None:
            statuses[student_id].append(saved)

    summary = []
    for student in students:
        count = totals(statuses[student.id])
        summary.append(
            StudentMonth(
                id=student.id,
                admission_number=student.admission_number,
                full_name=student.full_name,
                below_threshold=count.percentage is not None and count.percentage < threshold,
                **count.model_dump(),
            )
        )
    return SectionMonth(
        section=_title(row), month=month.name, threshold=threshold, students=summary
    )


@router.get("/sections/{section_id}/month")
async def get_month(
    section_id: uuid.UUID, current: Marker, db: Db, month: MonthQuery = None
) -> SectionMonth:
    return await _section_month(db, current, section_id, month)


def _csv_text(value: str) -> str:
    """Stops a spreadsheet from running a name as a formula."""
    return f"'{value}" if value.startswith(("=", "+", "-", "@")) else value


@router.get("/sections/{section_id}/month/export")
async def export_month(
    section_id: uuid.UUID, current: Marker, db: Db, month: MonthQuery = None
) -> Response:
    summary = await _section_month(db, current, section_id, month)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        ["admission_number", "full_name", "present", "absent", "late", "percentage", "below_limit"]
    )
    for student in summary.students:
        writer.writerow(
            [
                _csv_text(student.admission_number),
                _csv_text(student.full_name),
                student.present,
                student.absent,
                student.late,
                "" if student.percentage is None else student.percentage,
                "yes" if student.below_threshold else "no",
            ]
        )
    return Response(
        # The mark at the start lets Excel read names in every script.
        output.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="attendance-{summary.month}.csv"'
        },
    )
