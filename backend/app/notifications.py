"""Who gets a notice, and putting messages in people's inboxes. Emails go out in app/worker.py."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, exists, func, select, union
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AcademicYear,
    EmailStatus,
    Enrolment,
    Guardian,
    Membership,
    MembershipStatus,
    Notice,
    NoticeFile,
    Notification,
    NotificationKind,
    Role,
    Section,
    StudentGuardian,
    TeacherAssignment,
)
from app.schemas import NoticeFileOut


def in_inbox(membership: Membership) -> tuple[ColumnElement[bool], ...]:
    """A message that was cancelled is no longer true, so it is not shown."""
    return (
        Notification.school_id == membership.school_id,
        Notification.membership_id == membership.id,
        Notification.email_status != EmailStatus.CANCELLED,
    )


def _sections(
    school_id: uuid.UUID, class_id: uuid.UUID | None, section_id: uuid.UUID | None
) -> Select[tuple[uuid.UUID]]:
    sections = (
        select(Section.id)
        .join(AcademicYear, AcademicYear.id == Section.academic_year_id)
        .where(Section.school_id == school_id, AcademicYear.is_current)
    )
    if class_id:
        sections = sections.where(Section.class_id == class_id)
    if section_id:
        sections = sections.where(Section.id == section_id)
    return sections


def audience(
    school_id: uuid.UUID, class_id: uuid.UUID | None, section_id: uuid.UUID | None
) -> Select[tuple[uuid.UUID, bool]]:
    """Active accounts, each once: parents of the students, and their teachers. A notice to the
    whole school also goes to all other staff."""
    sections = _sections(school_id, class_id, section_id)
    parents = (
        select(Guardian.membership_id)
        .join(StudentGuardian, StudentGuardian.guardian_id == Guardian.id)
        .join(Enrolment, Enrolment.student_id == StudentGuardian.student_id)
        .where(
            Guardian.school_id == school_id,
            Guardian.membership_id.is_not(None),
            Enrolment.section_id.in_(sections),
        )
    )
    if class_id or section_id:
        staff = select(TeacherAssignment.membership_id).where(
            TeacherAssignment.school_id == school_id,
            TeacherAssignment.section_id.in_(sections),
        )
    else:
        staff = select(Membership.id).where(
            Membership.school_id == school_id, Membership.role != Role.PARENT
        )
    people = union(parents, staff).subquery()
    return select(Membership.id, Membership.email_alerts).where(
        Membership.school_id == school_id,
        Membership.status == MembershipStatus.ACTIVE,
        Membership.id.in_(select(people)),
    )


async def count_unreached_students(
    db: AsyncSession,
    school_id: uuid.UUID,
    class_id: uuid.UUID | None,
    section_id: uuid.UUID | None,
) -> int:
    """Students without any parent who has accepted an invitation."""
    has_parent = exists().where(
        StudentGuardian.student_id == Enrolment.student_id,
        Guardian.id == StudentGuardian.guardian_id,
        Membership.id == Guardian.membership_id,
        Membership.status == MembershipStatus.ACTIVE,
    )
    count = await db.scalar(
        select(func.count())
        .select_from(Enrolment)
        .where(
            Enrolment.school_id == school_id,
            Enrolment.section_id.in_(_sections(school_id, class_id, section_id)),
            ~has_parent,
        )
    )
    return count or 0


def email_status(wants_email: bool) -> EmailStatus:
    return EmailStatus.QUEUED if wants_email else EmailStatus.OFF


async def publish(db: AsyncSession, notice: Notice, at: datetime) -> None:
    """Gives the notice to everyone in its audience now. The caller holds or made the row."""
    people = (
        await db.execute(audience(notice.school_id, notice.class_id, notice.section_id))
    ).all()
    rows: list[dict[str, Any]] = [
        {
            "id": uuid.uuid4(),
            "school_id": notice.school_id,
            "membership_id": membership_id,
            "kind": NotificationKind.NOTICE,
            "notice_id": notice.id,
            "email_status": email_status(notice.is_important or email_alerts),
            "next_attempt_at": at,
        }
        for membership_id, email_alerts in people
    ]
    if rows:
        await db.execute(insert(Notification), rows)
    notice.published_at = at
    await db.flush()


async def files_of(
    db: AsyncSession, school_id: uuid.UUID, notice_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[NoticeFileOut]]:
    files: dict[uuid.UUID, list[NoticeFileOut]] = {}
    for file in await db.scalars(
        select(NoticeFile)
        .where(NoticeFile.school_id == school_id, NoticeFile.notice_id.in_(notice_ids))
        .order_by(NoticeFile.created_at, NoticeFile.id)
    ):
        assert file.notice_id
        files.setdefault(file.notice_id, []).append(NoticeFileOut.model_validate(file))
    return files
