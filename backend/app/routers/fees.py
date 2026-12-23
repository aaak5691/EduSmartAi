"""US-4.1 fee structures, US-4.2 dues for a class, US-4.6 day's collection and outstanding list."""

import uuid
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record_change
from app.csv_files import csv_response
from app.database import Db
from app.deps import CurrentUser, require
from app.fees import (
    ZERO,
    Due,
    add_concession_lines,
    balances,
    load_dues,
    load_payments,
    lock_students,
)
from app.models import (
    AcademicYear,
    Concession,
    Enrolment,
    FeeInstalment,
    FeeItem,
    FeeStructure,
    Invoice,
    Payment,
    PaymentMethod,
    SchoolClass,
    Section,
    Student,
)
from app.permissions import Permission
from app.school_records import current_year, flush_or_conflict, natural_key, school_today
from app.schemas import (
    CollectionEntry,
    DayCollection,
    DuesCreate,
    DuesResult,
    FeeInstalmentOut,
    FeeItemOut,
    FeeStructureOut,
    FeeStructureSave,
    MethodTotal,
    Outstanding,
    OutstandingClass,
    OutstandingStudent,
)

router = APIRouter(prefix="/fees", tags=["fees"])

Viewer = Annotated[CurrentUser, Depends(require(Permission.FEES_VIEW))]
Manager = Annotated[CurrentUser, Depends(require(Permission.FEES_MANAGE))]

STRUCTURE_CHANGED = "This fee structure has changed. Reload the page."
# Some fees, such as admission, are due before the year starts.
EARLIEST_DUE = timedelta(days=180)


def _today(current: CurrentUser) -> date:
    assert current.school
    return school_today(current.school)


async def _find_open_year(
    db: AsyncSession, school_id: uuid.UUID, year_id: uuid.UUID
) -> AcademicYear:
    year = await db.scalar(
        select(AcademicYear).where(AcademicYear.id == year_id, AcademicYear.school_id == school_id)
    )
    if year is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Year not found.")
    current = await current_year(db, school_id)
    if current and year.starts_on < current.starts_on:
        raise HTTPException(status.HTTP_409_CONFLICT, "Past years cannot be changed.")
    return year


# US-4.1


@router.get("/structures")
async def list_structures(
    current: Viewer, db: Db, year_id: uuid.UUID | None = None
) -> list[FeeStructureOut]:
    """The current year's, unless another year is asked for. Replaced versions come last."""
    school_id = current.school_id
    if year_id is None:
        year = await current_year(db, school_id)
        if year is None:
            return []
        year_id = year.id
    structures = (
        await db.execute(
            select(FeeStructure, SchoolClass.name)
            .join(SchoolClass, SchoolClass.id == FeeStructure.class_id)
            .where(FeeStructure.school_id == school_id, FeeStructure.academic_year_id == year_id)
        )
    ).all()
    instalments: dict[uuid.UUID, list[FeeInstalment]] = {}
    for instalment in await db.scalars(
        select(FeeInstalment)
        .where(FeeInstalment.school_id == school_id, FeeInstalment.academic_year_id == year_id)
        .order_by(FeeInstalment.number)
    ):
        instalments.setdefault(instalment.structure_id, []).append(instalment)
    items: dict[uuid.UUID, list[FeeItem]] = {}
    for item in await db.scalars(
        select(FeeItem)
        .join(FeeInstalment, FeeInstalment.id == FeeItem.instalment_id)
        .where(FeeItem.school_id == school_id, FeeInstalment.academic_year_id == year_id)
        .order_by(FeeItem.position)
    ):
        items.setdefault(item.instalment_id, []).append(item)
    used = set(
        await db.scalars(
            select(FeeInstalment.structure_id)
            .join(Invoice, Invoice.instalment_id == FeeInstalment.id)
            .where(FeeInstalment.school_id == school_id, FeeInstalment.academic_year_id == year_id)
            .distinct()
        )
    )
    enrolled = (
        select(Section.class_id, Enrolment.student_id)
        .join(Section, Section.id == Enrolment.section_id)
        .where(Enrolment.school_id == school_id, Enrolment.academic_year_id == year_id)
        .subquery()
    )
    class_sizes = Counter(list(await db.scalars(select(enrolled.c.class_id))))
    charged: dict[tuple[uuid.UUID, int], int] = {
        (class_id, number): count
        for class_id, number, count in await db.execute(
            select(enrolled.c.class_id, Invoice.instalment_number, func.count())
            .join(Invoice, Invoice.student_id == enrolled.c.student_id)
            .where(Invoice.academic_year_id == year_id)
            .group_by(enrolled.c.class_id, Invoice.instalment_number)
        )
    }

    def output(structure: FeeStructure, class_name: str) -> FeeStructureOut:
        parts = [
            FeeInstalmentOut(
                id=part.id,
                number=part.number,
                name=part.name,
                due_on=part.due_on,
                total=sum((item.amount for item in items[part.id]), ZERO),
                items=[FeeItemOut.model_validate(item) for item in items[part.id]],
                not_charged=class_sizes[structure.class_id]
                - charged.get((structure.class_id, part.number), 0),
            )
            for part in instalments[structure.id]
        ]
        return FeeStructureOut(
            id=structure.id,
            class_id=structure.class_id,
            class_name=class_name,
            in_use=structure.id in used,
            replaced_at=structure.replaced_at,
            total=sum((part.total for part in parts), ZERO),
            instalments=parts,
        )

    outputs = [output(structure, class_name) for structure, class_name in structures]
    return sorted(
        outputs,
        key=lambda item: (
            item.replaced_at is not None,
            natural_key(item.class_name),
            -(item.replaced_at.timestamp() if item.replaced_at else 0),
        ),
    )


@router.post("/structures", status_code=status.HTTP_201_CREATED)
async def save_structure(payload: FeeStructureSave, current: Manager, db: Db) -> None:
    """Adds the structure or a new version of it. The old version is kept once it has dues."""
    school_id = current.school_id
    year = await _find_open_year(db, school_id, payload.academic_year_id)
    school_class = await db.scalar(
        select(SchoolClass).where(
            SchoolClass.id == payload.class_id, SchoolClass.school_id == school_id
        )
    )
    if school_class is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Class not found.")
    for part in payload.instalments:
        if not year.starts_on - EARLIEST_DUE <= part.due_on <= year.ends_on:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"The due date of {part.name} is outside the year {year.name}.",
            )

    # Creating dues takes the same lock, so a version is not removed while it is being used.
    previous = await db.scalar(
        select(FeeStructure)
        .where(
            FeeStructure.school_id == school_id,
            FeeStructure.academic_year_id == year.id,
            FeeStructure.class_id == school_class.id,
            FeeStructure.replaced_at.is_(None),
        )
        .with_for_update()
    )
    if (previous.id if previous else None) != payload.replaces_id:
        raise HTTPException(status.HTTP_409_CONFLICT, STRUCTURE_CHANGED)
    if previous:
        await _retire(db, previous)

    structure = FeeStructure(
        id=uuid.uuid4(),
        school_id=school_id,
        academic_year_id=year.id,
        class_id=school_class.id,
        created_by_email=current.user.email,
    )
    db.add(structure)
    await flush_or_conflict(db, STRUCTURE_CHANGED)
    items = []
    total = ZERO
    for number, part in enumerate(payload.instalments, start=1):
        instalment = FeeInstalment(
            id=uuid.uuid4(),
            school_id=school_id,
            academic_year_id=year.id,
            structure_id=structure.id,
            number=number,
            name=part.name,
            due_on=part.due_on,
        )
        db.add(instalment)
        for position, item in enumerate(part.items, start=1):
            total += item.amount
            items.append(
                FeeItem(
                    school_id=school_id,
                    instalment_id=instalment.id,
                    position=position,
                    name=item.name,
                    amount=item.amount,
                )
            )
    await db.flush()
    db.add_all(items)
    await db.flush()
    await record_change(
        db,
        current,
        "fees.structure_changed" if previous else "fees.structure_created",
        {"class": school_class.name, "year": year.name, "total": f"{total:.2f}"},
    )
    await db.commit()


async def _retire(db: AsyncSession, structure: FeeStructure) -> None:
    parts = select(FeeInstalment.id).where(FeeInstalment.structure_id == structure.id)
    in_use = await db.scalar(select(Invoice.id).where(Invoice.instalment_id.in_(parts)).limit(1))
    if in_use:
        await db.execute(
            update(FeeStructure)
            .where(FeeStructure.id == structure.id)
            .values(replaced_at=func.now())
        )
        return
    await db.execute(delete(FeeItem).where(FeeItem.instalment_id.in_(parts)))
    await db.execute(delete(FeeInstalment).where(FeeInstalment.structure_id == structure.id))
    await db.execute(delete(FeeStructure).where(FeeStructure.id == structure.id))


# US-4.2


@router.post("/dues")
async def create_dues(payload: DuesCreate, current: Manager, db: Db) -> DuesResult:
    """Charges every student of the class who does not have this instalment yet."""
    school_id = current.school_id
    row = (
        await db.execute(
            select(FeeStructure, FeeInstalment)
            .join(FeeInstalment, FeeInstalment.structure_id == FeeStructure.id)
            .where(FeeInstalment.id == payload.instalment_id, FeeStructure.school_id == school_id)
            .with_for_update(of=FeeStructure)
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Instalment not found.")
    structure, instalment = row
    if structure.replaced_at:
        raise HTTPException(status.HTTP_409_CONFLICT, STRUCTURE_CHANGED)
    year = await _find_open_year(db, school_id, structure.academic_year_id)
    school_class = await db.get_one(SchoolClass, structure.class_id)
    amount = await db.scalar(
        select(func.sum(FeeItem.amount)).where(FeeItem.instalment_id == instalment.id)
    )
    assert amount

    in_class = (
        select(Enrolment.student_id)
        .join(Section, Section.id == Enrolment.section_id)
        .where(
            Enrolment.school_id == school_id,
            Enrolment.academic_year_id == year.id,
            Section.class_id == structure.class_id,
        )
    )
    students = await lock_students(db, school_id, Student.id.in_(in_class))
    if not students:
        raise HTTPException(status.HTTP_409_CONFLICT, "This class has no students yet.")
    already = set(
        await db.scalars(
            select(Invoice.student_id).where(
                Invoice.student_id.in_(in_class),
                Invoice.academic_year_id == year.id,
                Invoice.instalment_number == instalment.number,
            )
        )
    )
    new = {
        student.id: Due(
            id=uuid.uuid4(),
            student_id=student.id,
            academic_year_id=year.id,
            year=year.name,
            class_name=school_class.name,
            instalment=instalment.name,
            due_on=instalment.due_on,
            amount=amount,
            concession=ZERO,
            paid=ZERO,
        )
        for student in students
        if student.id not in already
    }
    db.add_all(
        Invoice(
            id=due.id,
            school_id=school_id,
            student_id=due.student_id,
            academic_year_id=year.id,
            instalment_number=instalment.number,
            instalment_id=instalment.id,
            amount=amount,
        )
        for due in new.values()
    )
    await db.flush()
    for concession in await db.scalars(
        select(Concession)
        .where(
            Concession.school_id == school_id,
            Concession.student_id.in_(new),
            Concession.academic_year_id == year.id,
            Concession.invoice_id.is_(None),
            Concession.withdrawn_at.is_(None),
        )
        .order_by(Concession.created_at, Concession.id)
    ):
        add_concession_lines(db, concession, [new[concession.student_id]])
    await db.flush()
    if new:
        await record_change(
            db,
            current,
            "fees.dues_created",
            {
                "class": school_class.name,
                "year": year.name,
                "instalment": instalment.name,
                "amount": f"{amount:.2f}",
                "count": len(new),
            },
        )
    await db.commit()
    return DuesResult(created=len(new), already_charged=len(students) - len(new))


# US-4.6


async def _collection(db: AsyncSession, current: CurrentUser, day: date | None) -> DayCollection:
    today = _today(current)
    day = day or today
    entries = [
        CollectionEntry(
            **entry.model_dump(),
            student_id=student.id,
            full_name=student.full_name,
            admission_number=student.admission_number,
        )
        for entry, student in await load_payments(
            db, current.school_id, Payment.received_on == day
        )
    ]

    def total(method: PaymentMethod, kind: str) -> Decimal:
        return sum(
            (entry.amount for entry in entries if entry.method == method and entry.kind == kind),
            ZERO,
        )

    totals = [
        MethodTotal(
            method=method,
            received=(received := total(method, "payment")),
            reversed=(taken_back := -total(method, "reversal")),
            net=received - taken_back,
        )
        for method in PaymentMethod
    ]
    return DayCollection(
        day=day,
        today=today,
        totals=totals,
        net=sum((item.net for item in totals), ZERO),
        entries=entries,
    )


@router.get("/collection")
async def get_collection(current: Viewer, db: Db, day: date | None = None) -> DayCollection:
    """A reversal counts on the day it is made, because that is when the money goes back."""
    return await _collection(db, current, day)


@router.get("/collection/export")
async def export_collection(current: Viewer, db: Db, day: date | None = None) -> Response:
    """Each entry, then a total row for each method."""
    collection = await _collection(db, current, day)
    rows: list[list[object]] = [
        [
            entry.kind,
            entry.receipt,
            entry.admission_number,
            entry.full_name,
            entry.method.value,
            entry.reference,
            entry.amount,
            entry.reason,
            entry.recorded_by_email,
        ]
        for entry in collection.entries
    ]
    rows += [
        ["total", "", "", "", item.method.value, "", item.net, "", ""]
        for item in collection.totals
    ]
    return csv_response(
        f"collection-{collection.day}",
        [
            "entry",
            "receipt",
            "admission_number",
            "full_name",
            "method",
            "reference",
            "amount",
            "reason",
            "recorded_by",
        ],
        rows,
    )


async def _outstanding(db: AsyncSession, current: CurrentUser) -> Outstanding:
    school_id, today = current.school_id, _today(current)
    dues: dict[uuid.UUID, list[Due]] = {}
    for due in await load_dues(db, school_id):
        if due.balance > 0:
            dues.setdefault(due.student_id, []).append(due)
    rows = await db.execute(
        select(Student, SchoolClass.name, Section.name)
        .select_from(Student)
        .outerjoin(
            AcademicYear, (AcademicYear.school_id == Student.school_id) & AcademicYear.is_current
        )
        .outerjoin(
            Enrolment,
            (Enrolment.student_id == Student.id)
            & (Enrolment.academic_year_id == AcademicYear.id),
        )
        .outerjoin(Section, Section.id == Enrolment.section_id)
        .outerjoin(SchoolClass, SchoolClass.id == Section.class_id)
        .where(Student.school_id == school_id)
        .order_by(func.lower(Student.full_name), Student.id)
    )
    classes: dict[str | None, list[OutstandingStudent]] = {}
    for student, class_name, section_name in rows:
        if student.id not in dues:
            continue
        balance, overdue = balances(dues[student.id], today)
        classes.setdefault(class_name, []).append(
            OutstandingStudent(
                student_id=student.id,
                full_name=student.full_name,
                admission_number=student.admission_number,
                section=section_name,
                balance=balance,
                overdue=overdue,
            )
        )
    groups = [
        OutstandingClass(
            class_name=name,
            balance=sum((student.balance for student in classes[name]), ZERO),
            overdue=sum((student.overdue for student in classes[name]), ZERO),
            students=classes[name],
        )
        for name in sorted(classes, key=lambda name: (name is None, natural_key(name or "")))
    ]
    return Outstanding(
        balance=sum((group.balance for group in groups), ZERO),
        overdue=sum((group.overdue for group in groups), ZERO),
        classes=groups,
    )


@router.get("/outstanding")
async def get_outstanding(current: Viewer, db: Db) -> Outstanding:
    """Students with something left to pay, from any year, under their class of this year."""
    return await _outstanding(db, current)


@router.get("/outstanding/export")
async def export_outstanding(current: Viewer, db: Db) -> Response:
    outstanding = await _outstanding(db, current)
    return csv_response(
        f"outstanding-{_today(current)}",
        ["class", "section", "admission_number", "full_name", "balance", "overdue"],
        (
            [
                group.class_name,
                student.section,
                student.admission_number,
                student.full_name,
                student.balance,
                student.overdue,
            ]
            for group in outstanding.classes
            for student in group.students
        ),
    )
