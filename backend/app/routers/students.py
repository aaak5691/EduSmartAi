"""US-2.3 students and guardians, US-2.5 consent, US-2.6 moving up, US-2.7 parent invites."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import Select, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import identity, mailer
from app.audit import record_change
from app.database import Db
from app.deps import CurrentUser, require
from app.models import (
    AcademicYear,
    Consent,
    Enrolment,
    Guardian,
    Membership,
    MembershipStatus,
    Role,
    SchoolClass,
    Section,
    Student,
    StudentGuardian,
)
from app.permissions import Permission
from app.school_records import (
    GuardianBook,
    find_duplicates,
    find_open_section,
    find_section,
    flush_or_conflict,
    link_guardians,
    school_today,
)
from app.schemas import (
    ConsentCreate,
    ConsentOut,
    ConsentWithdraw,
    EnrolmentOut,
    GuardianInput,
    GuardianOut,
    InviteSent,
    PromotionRequest,
    PromotionResult,
    SectionChange,
    StudentCreate,
    StudentCreated,
    StudentDetail,
    StudentDetailsInput,
    StudentListItem,
    StudentPage,
)

router = APIRouter(tags=["students"])

Viewer = Annotated[CurrentUser, Depends(require(Permission.STUDENTS_VIEW))]
Manager = Annotated[CurrentUser, Depends(require(Permission.STUDENTS_MANAGE))]

ADMISSION_NUMBER_TAKEN = "Another student has this admission number."


async def _find_student(db: AsyncSession, school_id: uuid.UUID, student_id: uuid.UUID) -> Student:
    student = await db.scalar(
        select(Student)
        .where(Student.id == student_id, Student.school_id == school_id)
        .with_for_update()
    )
    if student is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Student not found.")
    return student


async def _find_guardian(
    db: AsyncSession, school_id: uuid.UUID, student_id: uuid.UUID, guardian_id: uuid.UUID
) -> tuple[Student, Guardian, StudentGuardian]:
    student = await _find_student(db, school_id, student_id)
    row = (
        await db.execute(
            select(Guardian, StudentGuardian)
            .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
            .where(
                Guardian.id == guardian_id,
                Guardian.school_id == school_id,
                StudentGuardian.student_id == student_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Guardian not found.")
    return student, *row


def _listing(school_id: uuid.UUID) -> Select[tuple[Student, str, str]]:
    """Students with their class in the current year, if they have one."""
    return (
        select(Student, SchoolClass.name, Section.name)
        .select_from(Student)
        .outerjoin(
            AcademicYear, (AcademicYear.school_id == school_id) & AcademicYear.is_current
        )
        .outerjoin(
            Enrolment,
            (Enrolment.student_id == Student.id)
            & (Enrolment.academic_year_id == AcademicYear.id),
        )
        .outerjoin(Section, Section.id == Enrolment.section_id)
        .outerjoin(SchoolClass, SchoolClass.id == Section.class_id)
        .where(Student.school_id == school_id)
    )


def _list_item(student: Student, class_name: str | None, section_name: str | None) -> StudentListItem:
    return StudentListItem(
        id=student.id,
        admission_number=student.admission_number,
        full_name=student.full_name,
        date_of_birth=student.date_of_birth,
        class_name=class_name,
        section_name=section_name,
    )


@router.get("/students")
async def list_students(
    current: Viewer,
    db: Db,
    search: Annotated[str, Query(max_length=100)] = "",
    section_id: uuid.UUID | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> StudentPage:
    query = _listing(current.school_id)
    if search.strip():
        query = query.where(
            or_(
                Student.full_name.icontains(search.strip(), autoescape=True),
                Student.admission_number.icontains(search.strip(), autoescape=True),
            )
        )
    if section_id:
        # Any year's section, so last year's class can be listed to move it up.
        in_section = select(Enrolment.student_id).where(
            Enrolment.school_id == current.school_id, Enrolment.section_id == section_id
        )
        query = query.where(Student.id.in_(in_section))
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.execute(
        query.order_by(func.lower(Student.full_name), Student.id).offset(offset).limit(limit)
    )
    return StudentPage(total=total or 0, students=[_list_item(*row) for row in rows])


@router.post("/students", status_code=status.HTTP_201_CREATED)
async def create_student(payload: StudentCreate, current: Manager, db: Db) -> StudentCreated:
    school_id = current.school_id
    section, _, year = await find_open_section(db, school_id, payload.section_id)
    key = (payload.full_name.lower(), payload.date_of_birth)
    if not payload.allow_duplicate:
        match = (await find_duplicates(db, school_id, {key})).get(key)
        if match:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "code": "possible_duplicate",
                    "message": f"{match.full_name}, admission number {match.admission_number},"
                    " has the same name and date of birth.",
                },
            )
    student = Student(
        id=uuid.uuid4(),
        school_id=school_id,
        admission_number=payload.admission_number,
        full_name=payload.full_name,
        date_of_birth=payload.date_of_birth,
    )
    book = await GuardianBook.load(db, school_id, payload.guardians)
    db.add(student)
    links = link_guardians(db, book, student, payload.guardians)
    await flush_or_conflict(db, ADMISSION_NUMBER_TAKEN)
    db.add_all(links)
    db.add(
        Enrolment(
            school_id=school_id,
            student_id=student.id,
            academic_year_id=year.id,
            section_id=section.id,
        )
    )
    await db.flush()
    await record_change(
        db, current, "student.created", {"admission_number": student.admission_number}
    )
    await db.commit()
    return StudentCreated(id=student.id)


@router.get("/students/{student_id}")
async def get_student(student_id: uuid.UUID, current: Viewer, db: Db) -> StudentDetail:
    school_id = current.school_id
    row = (
        await db.execute(_listing(school_id).where(Student.id == student_id))
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Student not found.")

    guardians = await db.execute(
        select(Guardian, StudentGuardian.relationship, Membership.status)
        .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
        .outerjoin(Membership, Membership.id == Guardian.membership_id)
        .where(StudentGuardian.student_id == student_id, StudentGuardian.school_id == school_id)
        .order_by(Guardian.full_name, Guardian.id)
    )
    enrolments = await db.execute(
        select(AcademicYear, SchoolClass.name, Section.name)
        .join(Section, Section.academic_year_id == AcademicYear.id)
        .join(Enrolment, Enrolment.section_id == Section.id)
        .join(SchoolClass, SchoolClass.id == Section.class_id)
        .where(Enrolment.student_id == student_id, Enrolment.school_id == school_id)
        .order_by(AcademicYear.starts_on.desc())
    )
    consents = (
        await db.execute(
            select(Consent, Guardian.full_name)
            .join(Guardian, Guardian.id == Consent.guardian_id)
            .where(Consent.student_id == student_id, Consent.school_id == school_id)
            .order_by(Consent.id.desc())
        )
    ).all()
    latest: dict[tuple[uuid.UUID, str], int] = {}
    for consent, _ in consents:
        latest.setdefault((consent.guardian_id, consent.purpose), consent.id)

    return StudentDetail(
        **_list_item(*row).model_dump(),
        guardians=[
            GuardianOut(
                id=guardian.id,
                full_name=guardian.full_name,
                relationship=relationship,
                phone=guardian.phone,
                email=guardian.email,
                access=access if access in ("invited", "active") else "none",
            )
            for guardian, relationship, access in guardians
        ],
        enrolments=[
            EnrolmentOut(
                year=year.name,
                is_current=year.is_current,
                class_name=class_name,
                section_name=section_name,
            )
            for year, class_name, section_name in enrolments
        ],
        consents=[
            ConsentOut(
                id=consent.id,
                guardian_name=guardian_name,
                purpose=consent.purpose,
                version=consent.version,
                action=consent.action,
                decided_on=consent.decided_on,
                recorded_by_email=consent.recorded_by_email,
                created_at=consent.created_at,
                can_withdraw=consent.action == "given"
                and latest[consent.guardian_id, consent.purpose] == consent.id,
            )
            for consent, guardian_name in consents
        ],
    )


@router.put("/students/{student_id}", status_code=status.HTTP_204_NO_CONTENT)
async def update_student(
    student_id: uuid.UUID, payload: StudentDetailsInput, current: Manager, db: Db
) -> None:
    student = await _find_student(db, current.school_id, student_id)
    changed = [
        name for name, value in payload.model_dump().items() if getattr(student, name) != value
    ]
    for name in changed:
        setattr(student, name, getattr(payload, name))
    await flush_or_conflict(db, ADMISSION_NUMBER_TAKEN)
    await record_change(
        db,
        current,
        "student.updated",
        {"admission_number": student.admission_number, "changed": ", ".join(changed)},
    )
    await db.commit()


@router.put("/students/{student_id}/section", status_code=status.HTTP_204_NO_CONTENT)
async def change_section(
    student_id: uuid.UUID, payload: SectionChange, current: Manager, db: Db
) -> None:
    student = await _find_student(db, current.school_id, student_id)
    section, school_class, year = await find_open_section(
        db, current.school_id, payload.section_id
    )
    await db.execute(
        insert(Enrolment)
        .values(
            id=uuid.uuid4(),
            school_id=current.school_id,
            student_id=student.id,
            academic_year_id=year.id,
            section_id=section.id,
        )
        .on_conflict_do_update(
            constraint="uq_enrolments_student_year", set_={"section_id": section.id}
        )
    )
    await record_change(
        db,
        current,
        "student.section_changed",
        {
            "admission_number": student.admission_number,
            "section": f"{school_class.name} {section.name}",
            "year": year.name,
        },
    )
    await db.commit()


async def _check_contact_left(db: AsyncSession, student: Student) -> None:
    reachable = await db.scalar(
        select(
            exists().where(
                StudentGuardian.student_id == student.id,
                StudentGuardian.school_id == student.school_id,
                Guardian.id == StudentGuardian.guardian_id,
                or_(Guardian.phone.is_not(None), Guardian.email.is_not(None)),
            )
        )
    )
    if not reachable:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "At least one guardian needs a phone number or email."
        )


async def _close_account_if_unused(
    db: AsyncSession, school_id: uuid.UUID, membership_id: uuid.UUID
) -> None:
    """A parent account with no guardian left behind it stops working. Staff keep theirs."""
    await db.execute(
        update(Membership)
        .where(
            Membership.id == membership_id,
            Membership.school_id == school_id,
            Membership.role == Role.PARENT,
            ~exists().where(
                Guardian.school_id == school_id, Guardian.membership_id == membership_id
            ),
        )
        .values(status=MembershipStatus.REMOVED)
    )


@router.post("/students/{student_id}/guardians", status_code=status.HTTP_201_CREATED)
async def add_guardian(
    student_id: uuid.UUID, payload: GuardianInput, current: Manager, db: Db
) -> StudentCreated:
    student = await _find_student(db, current.school_id, student_id)
    book = await GuardianBook.load(db, current.school_id, [payload])
    [link] = link_guardians(db, book, student, [payload])
    await db.flush()
    db.add(link)
    await flush_or_conflict(db, "This guardian is already on the student's record.")
    await record_change(
        db, current, "guardian.added", {"admission_number": student.admission_number}
    )
    await db.commit()
    return StudentCreated(id=link.guardian_id)


@router.put(
    "/students/{student_id}/guardians/{guardian_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def update_guardian(
    student_id: uuid.UUID, guardian_id: uuid.UUID, payload: GuardianInput, current: Manager, db: Db
) -> None:
    """The contact details are shared with the guardian's other children."""
    student, guardian, link = await _find_guardian(
        db, current.school_id, student_id, guardian_id
    )
    account = guardian.membership_id
    email_changed = guardian.email != payload.email
    guardian.full_name = payload.full_name
    guardian.phone = payload.phone
    guardian.email = payload.email
    link.relationship = payload.relationship
    if email_changed:
        # The account belongs to the old address, which may have been someone else's.
        guardian.membership_id = None
    await db.flush()
    await _check_contact_left(db, student)
    if email_changed and account:
        await _close_account_if_unused(db, current.school_id, account)
    await record_change(
        db, current, "guardian.updated", {"admission_number": student.admission_number}
    )
    await db.commit()


@router.delete(
    "/students/{student_id}/guardians/{guardian_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_guardian(
    student_id: uuid.UUID, guardian_id: uuid.UUID, current: Manager, db: Db
) -> None:
    student, guardian, link = await _find_guardian(
        db, current.school_id, student_id, guardian_id
    )
    await db.delete(link)
    await db.flush()
    await _check_contact_left(db, student)
    has_other_children = await db.scalar(
        select(exists().where(StudentGuardian.guardian_id == guardian.id))
    )
    if guardian.membership_id and not has_other_children:
        account, guardian.membership_id = guardian.membership_id, None
        await db.flush()
        await _close_account_if_unused(db, current.school_id, account)
    await record_change(
        db, current, "guardian.removed", {"admission_number": student.admission_number}
    )
    await db.commit()


@router.post("/students/{student_id}/guardians/{guardian_id}/invite")
async def invite_guardian(
    student_id: uuid.UUID, guardian_id: uuid.UUID, current: Manager, db: Db
) -> InviteSent:
    student, guardian, _ = await _find_guardian(db, current.school_id, student_id, guardian_id)
    if guardian.email is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Add an email for this guardian first.")
    membership, token = await identity.invite(
        db,
        scope="school",
        actor_id=current.user.id,
        school_id=current.school_id,
        email=guardian.email,
        full_name=guardian.full_name,
        role=Role.PARENT,
    )
    # One address is one account, so a parent sees all their children together.
    await db.execute(
        update(Guardian)
        .where(Guardian.school_id == current.school_id, Guardian.email == guardian.email)
        .values(membership_id=membership.id)
    )
    await record_change(
        db,
        current,
        "guardian.invited",
        {"admission_number": student.admission_number, "email": guardian.email},
    )
    await db.commit()
    assert current.school
    return InviteSent(
        email_sent=token is None
        or await mailer.send_invite(guardian.email, current.school.name, token)
    )


@router.delete(
    "/students/{student_id}/guardians/{guardian_id}/access",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def stop_guardian_access(
    student_id: uuid.UUID, guardian_id: uuid.UUID, current: Manager, db: Db
) -> None:
    student, guardian, _ = await _find_guardian(db, current.school_id, student_id, guardian_id)
    if guardian.membership_id is None:
        return
    account = guardian.membership_id
    await db.execute(
        update(Guardian)
        .where(Guardian.school_id == current.school_id, Guardian.membership_id == account)
        .values(membership_id=None)
    )
    await _close_account_if_unused(db, current.school_id, account)
    await record_change(
        db,
        current,
        "guardian.access_stopped",
        {"admission_number": student.admission_number, "email": guardian.email},
    )
    await db.commit()


async def _latest_consent(
    db: AsyncSession, school_id: uuid.UUID, student_id: uuid.UUID, guardian_id: uuid.UUID, purpose: str
) -> Consent | None:
    return await db.scalar(
        select(Consent)
        .where(
            Consent.school_id == school_id,
            Consent.student_id == student_id,
            Consent.guardian_id == guardian_id,
            Consent.purpose == purpose,
        )
        .order_by(Consent.id.desc())
        .limit(1)
    )


@router.post("/students/{student_id}/consents", status_code=status.HTTP_201_CREATED)
async def record_consent(
    student_id: uuid.UUID, payload: ConsentCreate, current: Manager, db: Db
) -> None:
    student, guardian, _ = await _find_guardian(
        db, current.school_id, student_id, payload.guardian_id
    )
    assert current.school
    if payload.decided_on > school_today(current.school):
        raise HTTPException(status.HTTP_409_CONFLICT, "The date cannot be in the future.")
    latest = await _latest_consent(
        db, current.school_id, student.id, guardian.id, payload.purpose
    )
    if latest and latest.action == "given" and latest.version == payload.version:
        raise HTTPException(status.HTTP_409_CONFLICT, "This consent is already recorded.")
    db.add(
        Consent(
            school_id=current.school_id,
            student_id=student.id,
            guardian_id=guardian.id,
            purpose=payload.purpose,
            version=payload.version,
            action="given",
            decided_on=payload.decided_on,
            recorded_by_user_id=current.user.id,
            recorded_by_email=current.user.email,
        )
    )
    await db.flush()
    await record_change(
        db,
        current,
        "consent.given",
        {"admission_number": student.admission_number, "purpose": payload.purpose},
    )
    await db.commit()


@router.post(
    "/students/{student_id}/consents/{consent_id}/withdraw", status_code=status.HTTP_201_CREATED
)
async def withdraw_consent(
    student_id: uuid.UUID, consent_id: int, payload: ConsentWithdraw, current: Manager, db: Db
) -> None:
    # Locking the student keeps two withdrawals from being recorded at once.
    student = await _find_student(db, current.school_id, student_id)
    given = await db.scalar(
        select(Consent).where(
            Consent.id == consent_id,
            Consent.student_id == student_id,
            Consent.school_id == current.school_id,
        )
    )
    if given is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Consent not found.")
    latest = await _latest_consent(
        db, current.school_id, student_id, given.guardian_id, given.purpose
    )
    if given.action != "given" or latest is None or latest.id != given.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "This consent is no longer in force.")
    assert current.school
    if not given.decided_on <= payload.decided_on <= school_today(current.school):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "The date must be between the day consent was given and today.",
        )
    db.add(
        Consent(
            school_id=current.school_id,
            student_id=student_id,
            guardian_id=given.guardian_id,
            purpose=given.purpose,
            version=given.version,
            action="withdrawn",
            decided_on=payload.decided_on,
            recorded_by_user_id=current.user.id,
            recorded_by_email=current.user.email,
        )
    )
    await db.flush()
    await record_change(
        db,
        current,
        "consent.withdrawn",
        {"admission_number": student.admission_number, "purpose": given.purpose},
    )
    await db.commit()


@router.post("/promotions")
async def move_students_up(
    payload: PromotionRequest, current: Manager, db: Db
) -> PromotionResult:
    """Adds an enrolment for the later year. The earlier one is never touched."""
    school_id = current.school_id
    origin, origin_class, origin_year = await find_section(db, school_id, payload.from_section_id)
    target, target_class, target_year = await find_open_section(
        db, school_id, payload.to_section_id
    )
    if target_year.starts_on <= origin_year.starts_on:
        raise HTTPException(status.HTTP_409_CONFLICT, "Choose a section in a later year.")
    chosen = set(payload.student_ids)
    enrolled = set(
        await db.scalars(
            select(Enrolment.student_id).where(
                Enrolment.school_id == school_id,
                Enrolment.section_id == origin.id,
                Enrolment.student_id.in_(chosen),
            )
        )
    )
    if enrolled != chosen:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Some students are not in that section. Reload the list."
        )
    moved = (
        await db.scalars(
            insert(Enrolment)
            .values(
                [
                    {
                        "id": uuid.uuid4(),
                        "school_id": school_id,
                        "student_id": student_id,
                        "academic_year_id": target_year.id,
                        "section_id": target.id,
                    }
                    for student_id in chosen
                ]
            )
            .on_conflict_do_nothing(constraint="uq_enrolments_student_year")
            .returning(Enrolment.id)
        )
    ).all()
    await record_change(
        db,
        current,
        "students.moved_up",
        {
            "count": len(moved),
            "from": f"{origin_class.name} {origin.name}, {origin_year.name}",
            "to": f"{target_class.name} {target.name}, {target_year.name}",
        },
    )
    await db.commit()
    return PromotionResult(moved=len(moved), already_enrolled=len(chosen) - len(moved))
