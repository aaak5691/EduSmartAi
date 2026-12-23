"""US-2.1 years, classes, sections and subjects. US-2.2 teacher assignments."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select, update

from app.audit import record_change
from app.database import Db
from app.deps import CurrentUser, require
from app.models import (
    AcademicYear,
    Enrolment,
    Membership,
    MembershipStatus,
    Role,
    SchoolClass,
    Section,
    Subject,
    TeacherAssignment,
)
from app.permissions import Permission
from app.school_records import find_section, flush_or_conflict, natural_key
from app.schemas import (
    Academics,
    AssignmentCreate,
    AssignmentOut,
    NamedOut,
    NameInput,
    SectionCreate,
    SectionOut,
    YearCreate,
    YearInput,
    YearOut,
)

router = APIRouter(prefix="/academics", tags=["academics"])

Manager = Annotated[CurrentUser, Depends(require(Permission.ACADEMICS_MANAGE))]
# Anyone who may list students can filter them by class.
Viewer = Annotated[CurrentUser, Depends(require(Permission.STUDENTS_VIEW))]

Kind = Literal["classes", "subjects"]
MODELS: dict[Kind, type[SchoolClass] | type[Subject]] = {
    "classes": SchoolClass,
    "subjects": Subject,
}
SINGULAR: dict[Kind, str] = {"classes": "class", "subjects": "subject"}
NAME_TAKEN = "This name is already used."


async def _find_year(db: Db, school_id: uuid.UUID, year_id: uuid.UUID) -> AcademicYear:
    year = await db.scalar(
        select(AcademicYear).where(AcademicYear.id == year_id, AcademicYear.school_id == school_id)
    )
    if year is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Academic year not found.")
    return year


@router.get("")
async def get_academics(current: Viewer, db: Db) -> Academics:
    school_id = current.school_id
    years = await db.scalars(
        select(AcademicYear)
        .where(AcademicYear.school_id == school_id)
        .order_by(AcademicYear.starts_on.desc(), AcademicYear.name)
    )
    classes = await db.scalars(select(SchoolClass).where(SchoolClass.school_id == school_id))
    subjects = await db.scalars(select(Subject).where(Subject.school_id == school_id))
    return Academics(
        years=[YearOut.model_validate(year) for year in years],
        classes=[
            NamedOut.model_validate(item)
            for item in sorted(classes, key=lambda item: natural_key(item.name))
        ],
        subjects=[
            NamedOut.model_validate(item)
            for item in sorted(subjects, key=lambda item: natural_key(item.name))
        ],
    )


@router.post("/years", status_code=status.HTTP_201_CREATED)
async def create_year(payload: YearCreate, current: Manager, db: Db) -> YearOut:
    school_id = current.school_id
    is_first = not await db.scalar(
        select(func.count()).select_from(AcademicYear).where(AcademicYear.school_id == school_id)
    )
    year = AcademicYear(
        id=uuid.uuid4(),
        school_id=school_id,
        name=payload.name,
        starts_on=payload.starts_on,
        ends_on=payload.ends_on,
        is_current=is_first,
    )
    db.add(year)
    await flush_or_conflict(db, NAME_TAKEN)
    if payload.copy_sections_from:
        source = await _find_year(db, school_id, payload.copy_sections_from)
        sections = await db.scalars(
            select(Section).where(
                Section.school_id == school_id, Section.academic_year_id == source.id
            )
        )
        db.add_all(
            Section(
                school_id=school_id,
                academic_year_id=year.id,
                class_id=section.class_id,
                name=section.name,
            )
            for section in sections.all()
        )
        await db.flush()
    await record_change(db, current, "year.created", {"name": year.name})
    await db.commit()
    return YearOut.model_validate(year)


@router.put("/years/{year_id}")
async def update_year(
    year_id: uuid.UUID, payload: YearInput, current: Manager, db: Db
) -> YearOut:
    year = await _find_year(db, current.school_id, year_id)
    year.name, year.starts_on, year.ends_on = payload.name, payload.starts_on, payload.ends_on
    await flush_or_conflict(db, NAME_TAKEN)
    await record_change(db, current, "year.updated", {"name": year.name})
    await db.commit()
    return YearOut.model_validate(year)


@router.post("/years/{year_id}/make-current")
async def make_year_current(year_id: uuid.UUID, current: Manager, db: Db) -> YearOut:
    year = await _find_year(db, current.school_id, year_id)
    await db.execute(
        update(AcademicYear)
        .where(AcademicYear.school_id == current.school_id, AcademicYear.is_current)
        .values(is_current=False)
    )
    await db.refresh(year)
    year.is_current = True
    await flush_or_conflict(db, "Someone else just changed the current year. Try again.")
    await record_change(db, current, "year.made_current", {"name": year.name})
    await db.commit()
    return YearOut.model_validate(year)


@router.get("/years/{year_id}/sections")
async def list_sections(year_id: uuid.UUID, current: Viewer, db: Db) -> list[SectionOut]:
    school_id = current.school_id
    await _find_year(db, school_id, year_id)
    counts = (
        select(Enrolment.section_id, func.count().label("students"))
        .where(Enrolment.school_id == school_id, Enrolment.academic_year_id == year_id)
        .group_by(Enrolment.section_id)
        .subquery()
    )
    rows = (
        await db.execute(
            select(Section, SchoolClass.name, func.coalesce(counts.c.students, 0))
            .join(SchoolClass, SchoolClass.id == Section.class_id)
            .outerjoin(counts, counts.c.section_id == Section.id)
            .where(Section.school_id == school_id, Section.academic_year_id == year_id)
        )
    ).all()
    assignments: dict[uuid.UUID, list[AssignmentOut]] = {}
    for section_id, assignment_id, subject, teacher in await db.execute(
        select(
            TeacherAssignment.section_id,
            TeacherAssignment.id,
            Subject.name,
            Membership.full_name,
        )
        .join(Section, Section.id == TeacherAssignment.section_id)
        .join(Subject, Subject.id == TeacherAssignment.subject_id)
        .join(Membership, Membership.id == TeacherAssignment.membership_id)
        .where(TeacherAssignment.school_id == school_id, Section.academic_year_id == year_id)
        .order_by(Subject.name, Membership.full_name)
    ):
        assignments.setdefault(section_id, []).append(
            AssignmentOut(id=assignment_id, subject=subject, teacher=teacher)
        )
    return [
        SectionOut(
            id=section.id,
            name=section.name,
            class_name=class_name,
            student_count=count,
            assignments=assignments.get(section.id, []),
        )
        for section, class_name, count in sorted(
            rows, key=lambda row: (natural_key(row[1]), natural_key(row[0].name))
        )
    ]


@router.post("/sections", status_code=status.HTTP_201_CREATED)
async def create_section(payload: SectionCreate, current: Manager, db: Db) -> NamedOut:
    school_id = current.school_id
    year = await _find_year(db, school_id, payload.academic_year_id)
    school_class = await db.scalar(
        select(SchoolClass).where(
            SchoolClass.id == payload.class_id, SchoolClass.school_id == school_id
        )
    )
    if school_class is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Class not found.")
    section = Section(
        id=uuid.uuid4(),
        school_id=school_id,
        academic_year_id=year.id,
        class_id=school_class.id,
        name=payload.name,
    )
    db.add(section)
    await flush_or_conflict(db, "This class already has a section with that name.")
    await record_change(
        db,
        current,
        "section.created",
        {"name": f"{school_class.name} {section.name}", "year": year.name},
    )
    await db.commit()
    return NamedOut.model_validate(section)


@router.patch("/sections/{section_id}")
async def rename_section(
    section_id: uuid.UUID, payload: NameInput, current: Manager, db: Db
) -> NamedOut:
    section, school_class, _ = await find_section(db, current.school_id, section_id)
    previous, section.name = section.name, payload.name
    await flush_or_conflict(db, "This class already has a section with that name.")
    await record_change(
        db,
        current,
        "section.renamed",
        {"from": f"{school_class.name} {previous}", "to": f"{school_class.name} {section.name}"},
    )
    await db.commit()
    return NamedOut.model_validate(section)


@router.delete("/sections/{section_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_section(section_id: uuid.UUID, current: Manager, db: Db) -> None:
    section, school_class, year = await find_section(db, current.school_id, section_id)
    await db.delete(section)
    await flush_or_conflict(db, "This section has students or teachers, so it cannot be deleted.")
    await record_change(
        db,
        current,
        "section.deleted",
        {"name": f"{school_class.name} {section.name}", "year": year.name},
    )
    await db.commit()


@router.post("/sections/{section_id}/assignments", status_code=status.HTTP_201_CREATED)
async def assign_teacher(
    section_id: uuid.UUID, payload: AssignmentCreate, current: Manager, db: Db
) -> AssignmentOut:
    school_id = current.school_id
    section, school_class, _ = await find_section(db, school_id, section_id)
    subject = await db.scalar(
        select(Subject).where(Subject.id == payload.subject_id, Subject.school_id == school_id)
    )
    # Locked, so the role cannot change while the assignment is saved.
    teacher = await db.scalar(
        select(Membership)
        .where(
            Membership.id == payload.staff_id,
            Membership.school_id == school_id,
            Membership.role == Role.TEACHER,
            Membership.status != MembershipStatus.REMOVED,
        )
        .with_for_update()
    )
    if subject is None or teacher is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Subject or teacher not found.")
    assignment = TeacherAssignment(
        id=uuid.uuid4(),
        school_id=school_id,
        section_id=section.id,
        subject_id=subject.id,
        membership_id=teacher.id,
    )
    db.add(assignment)
    await flush_or_conflict(db, "This teacher already has that subject in this section.")
    await record_change(
        db,
        current,
        "teacher.assigned",
        {
            "teacher": teacher.full_name,
            "subject": subject.name,
            "section": f"{school_class.name} {section.name}",
        },
    )
    await db.commit()
    return AssignmentOut(id=assignment.id, subject=subject.name, teacher=teacher.full_name)


@router.delete("/assignments/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unassign_teacher(assignment_id: uuid.UUID, current: Manager, db: Db) -> None:
    row = (
        await db.execute(
            select(TeacherAssignment, Membership.full_name, Subject.name)
            .join(Membership, Membership.id == TeacherAssignment.membership_id)
            .join(Subject, Subject.id == TeacherAssignment.subject_id)
            .where(
                TeacherAssignment.id == assignment_id,
                TeacherAssignment.school_id == current.school_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Assignment not found.")
    assignment, teacher, subject = row
    section, school_class, _ = await find_section(db, current.school_id, assignment.section_id)
    await db.delete(assignment)
    await db.flush()
    await record_change(
        db,
        current,
        "teacher.unassigned",
        {
            "teacher": teacher,
            "subject": subject,
            "section": f"{school_class.name} {section.name}",
        },
    )
    await db.commit()


@router.post("/{kind}", status_code=status.HTTP_201_CREATED)
async def create_named(kind: Kind, payload: NameInput, current: Manager, db: Db) -> NamedOut:
    item = MODELS[kind](id=uuid.uuid4(), school_id=current.school_id, name=payload.name)
    db.add(item)
    await flush_or_conflict(db, NAME_TAKEN)
    await record_change(db, current, f"{SINGULAR[kind]}.created", {"name": item.name})
    await db.commit()
    return NamedOut.model_validate(item)


async def _find_named(
    db: Db, kind: Kind, school_id: uuid.UUID, item_id: uuid.UUID
) -> SchoolClass | Subject:
    model = MODELS[kind]
    item = await db.scalar(
        select(model).where(model.id == item_id, model.school_id == school_id)
    )
    if item is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"{SINGULAR[kind].capitalize()} not found."
        )
    return item


@router.patch("/{kind}/{item_id}")
async def rename_named(
    kind: Kind, item_id: uuid.UUID, payload: NameInput, current: Manager, db: Db
) -> NamedOut:
    item = await _find_named(db, kind, current.school_id, item_id)
    previous, item.name = item.name, payload.name
    await flush_or_conflict(db, NAME_TAKEN)
    await record_change(
        db, current, f"{SINGULAR[kind]}.renamed", {"from": previous, "to": item.name}
    )
    await db.commit()
    return NamedOut.model_validate(item)


@router.delete("/{kind}/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_named(kind: Kind, item_id: uuid.UUID, current: Manager, db: Db) -> None:
    item = await _find_named(db, kind, current.school_id, item_id)
    await db.delete(item)
    await flush_or_conflict(db, f"This {SINGULAR[kind]} is in use, so it cannot be deleted.")
    await record_change(db, current, f"{SINGULAR[kind]}.deleted", {"name": item.name})
    await db.commit()
