"""US-7.5 which steps of the setup guide a school has done."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import exists, select
from sqlalchemy.sql.elements import ColumnElement

from app.database import Db
from app.deps import CurrentUser, require
from app.models import (
    AcademicYear,
    AttendanceSession,
    Enrolment,
    FeeStructure,
    Guardian,
    Membership,
    MembershipStatus,
    Notice,
    Role,
    SchoolClass,
    Section,
    Subject,
    TeacherAssignment,
)
from app.permissions import Permission
from app.schemas import GuideProgress

router = APIRouter(prefix="/guide", tags=["guide"])


@router.get("")
async def get_progress(
    current: Annotated[CurrentUser, Depends(require(Permission.ACADEMICS_MANAGE))], db: Db
) -> GuideProgress:
    school_id = current.school_id
    this_year = (
        select(AcademicYear.id)
        .where(AcademicYear.school_id == school_id, AcademicYear.is_current)
        .scalar_subquery()
    )
    sections = exists().where(Section.school_id == school_id, Section.academic_year_id == this_year)
    without_teacher = sections.where(
        ~exists().where(TeacherAssignment.section_id == Section.id).correlate(Section)
    )
    steps: dict[str, ColumnElement[bool]] = {
        "year": exists().where(AcademicYear.school_id == school_id, AcademicYear.is_current),
        "classes": exists().where(SchoolClass.school_id == school_id)
        & exists().where(Subject.school_id == school_id)
        & sections,
        "staff": exists().where(
            Membership.school_id == school_id,
            Membership.role == Role.TEACHER,
            Membership.status != MembershipStatus.REMOVED,
        ),
        "teachers": sections & ~without_teacher,
        "students": exists().where(
            Enrolment.school_id == school_id, Enrolment.academic_year_id == this_year
        ),
        "attendance": exists().where(AttendanceSession.school_id == school_id),
        "parents": exists().where(
            Guardian.school_id == school_id, Guardian.membership_id.is_not(None)
        ),
        "fees": exists().where(FeeStructure.school_id == school_id),
        "notices": exists().where(Notice.school_id == school_id),
    }
    row = (await db.execute(select(*(step.label(name) for name, step in steps.items())))).one()
    return GuideProgress.model_validate(row)
