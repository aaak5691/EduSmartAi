"""Lookups shared by the school record routers. All need the school scope."""

import re
import uuid
from datetime import date, datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AcademicYear,
    Guardian,
    School,
    SchoolClass,
    Section,
    Student,
    StudentGuardian,
)
from app.schemas import GuardianInput


async def flush_or_conflict(db: AsyncSession, message: str) -> None:
    try:
        await db.flush()
    except IntegrityError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, message) from error


def natural_key(name: str) -> list[tuple[int, int, str]]:
    """Sorts Class 2 before Class 10."""
    return [
        (0, int(part), "") if part.isdecimal() else (1, 0, part.casefold())
        for part in re.split(r"([0-9]+)", name)
        if part
    ]


def school_today(school: School) -> date:
    return datetime.now(ZoneInfo(school.timezone)).date()


async def current_year(db: AsyncSession, school_id: uuid.UUID) -> AcademicYear | None:
    return await db.scalar(
        select(AcademicYear).where(AcademicYear.school_id == school_id, AcademicYear.is_current)
    )


class SectionRow(NamedTuple):
    section: Section
    school_class: SchoolClass
    year: AcademicYear


async def find_section(
    db: AsyncSession, school_id: uuid.UUID, section_id: uuid.UUID
) -> SectionRow:
    row = (
        await db.execute(
            select(Section, SchoolClass, AcademicYear)
            .join(SchoolClass, SchoolClass.id == Section.class_id)
            .join(AcademicYear, AcademicYear.id == Section.academic_year_id)
            .where(Section.id == section_id, Section.school_id == school_id)
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Section not found.")
    return SectionRow(*row)


async def find_open_section(
    db: AsyncSession, school_id: uuid.UUID, section_id: uuid.UUID
) -> SectionRow:
    """A section of this year or a later one. Past years stay as they were."""
    row = await find_section(db, school_id, section_id)
    current = await current_year(db, school_id)
    if current and row.year.starts_on < current.starts_on:
        raise HTTPException(status.HTTP_409_CONFLICT, "Past years cannot be changed.")
    return row


async def find_duplicates(
    db: AsyncSession, school_id: uuid.UUID, people: set[tuple[str, date]]
) -> dict[tuple[str, date], Student]:
    """Existing students with the same name and date of birth, keyed by lower-case name."""
    if not people:
        return {}
    rows = await db.scalars(
        select(Student).where(
            Student.school_id == school_id,
            func.lower(Student.full_name).in_({name for name, _ in people}),
            Student.date_of_birth.in_({born for _, born in people}),
        )
    )
    found = {(student.full_name.lower(), student.date_of_birth): student for student in rows}
    return {key: student for key, student in found.items() if key in people}


class GuardianBook:
    """Reuses a guardian already on record, so brothers and sisters share one parent."""

    def __init__(self, school_id: uuid.UUID, known: list[Guardian]) -> None:
        self._school_id = school_id
        self._people: dict[tuple[str, str], Guardian] = {}
        self._accounts: dict[str, uuid.UUID] = {}
        for guardian in known:
            self._remember(guardian)

    @classmethod
    async def load(
        cls, db: AsyncSession, school_id: uuid.UUID, inputs: list[GuardianInput]
    ) -> "GuardianBook":
        known = await db.scalars(
            select(Guardian).where(
                Guardian.school_id == school_id,
                or_(
                    func.lower(Guardian.full_name).in_({g.full_name.lower() for g in inputs}),
                    Guardian.email.in_({g.email for g in inputs if g.email}),
                ),
            )
        )
        return cls(school_id, list(known))

    def _remember(self, guardian: Guardian) -> None:
        for contact in (guardian.email, guardian.phone):
            if contact:
                self._people.setdefault((guardian.full_name.lower(), contact), guardian)
        if guardian.email and guardian.membership_id:
            self._accounts[guardian.email] = guardian.membership_id

    def find_or_add(self, db: AsyncSession, person: GuardianInput) -> Guardian:
        """The same name with the same email or phone is the same person."""
        name = person.full_name.lower()
        for contact in (person.email, person.phone):
            guardian = self._people.get((name, contact)) if contact else None
            if guardian is None:
                continue
            # The same phone with another email may be someone else, so it is not merged.
            if person.email and guardian.email and person.email != guardian.email:
                continue
            guardian.phone = guardian.phone or person.phone
            if guardian.email is None and person.email:
                guardian.email = person.email
                guardian.membership_id = self._accounts.get(person.email)
            self._remember(guardian)
            return guardian
        guardian = Guardian(
            id=uuid.uuid4(),
            school_id=self._school_id,
            full_name=person.full_name,
            phone=person.phone,
            email=person.email,
            membership_id=self._accounts.get(person.email) if person.email else None,
        )
        db.add(guardian)
        self._remember(guardian)
        return guardian


def link_guardians(
    db: AsyncSession, book: GuardianBook, student: Student, people: list[GuardianInput]
) -> list[StudentGuardian]:
    """Returns the links, to be added once the guardians themselves are saved."""
    links: dict[uuid.UUID, StudentGuardian] = {}
    for person in people:
        guardian = book.find_or_add(db, person)
        links.setdefault(
            guardian.id,
            StudentGuardian(
                school_id=student.school_id,
                student_id=student.id,
                guardian_id=guardian.id,
                relationship=person.relationship,
            ),
        )
    return list(links.values())
