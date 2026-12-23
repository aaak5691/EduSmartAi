"""US-5.1 notices, US-5.3 the reminder setting and US-5.4 delivery status."""

import uuid
from collections.abc import Iterable
from datetime import timedelta
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.audit import record_change
from app.database import Db
from app.deps import CurrentUser, require
from app.models import (
    AcademicYear,
    EmailStatus,
    Membership,
    Notice,
    NoticeFile,
    Notification,
    School,
    SchoolClass,
    Section,
    User,
)
from app.notifications import audience, count_unreached_students, files_of, publish
from app.permissions import Permission
from app.schemas import (
    AudienceReach,
    Delivery,
    DeliveryPage,
    NoticeCreate,
    NoticeFileOut,
    NoticeOut,
    NoticePage,
    ReminderSettings,
)
from app.security import now

router = APIRouter(prefix="/notices", tags=["notices"])

Manager = Annotated[CurrentUser, Depends(require(Permission.NOTICES_MANAGE))]
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]

MAX_FILE_BYTES = 5_000_000
# The first bytes decide the type, because a file's name can say anything.
FILE_TYPES = {
    b"%PDF-": "application/pdf",
    b"\xff\xd8\xff": "image/jpeg",
    b"\x89PNG\r\n\x1a\n": "image/png",
}
FURTHEST_AHEAD = timedelta(days=366)


async def _audience_name(
    db: AsyncSession,
    school_id: uuid.UUID,
    class_id: uuid.UUID | None,
    section_id: uuid.UUID | None,
) -> str:
    """Also checks that the class or section can get a notice."""
    if class_id:
        name = await db.scalar(
            select(SchoolClass.name).where(
                SchoolClass.id == class_id, SchoolClass.school_id == school_id
            )
        )
        if name is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Class not found.")
        return name
    if section_id:
        row = (
            await db.execute(
                select(SchoolClass.name, Section.name)
                .join(Section, Section.class_id == SchoolClass.id)
                .join(AcademicYear, AcademicYear.id == Section.academic_year_id)
                .where(
                    Section.id == section_id,
                    Section.school_id == school_id,
                    AcademicYear.is_current,
                )
            )
        ).one_or_none()
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Section not found.")
        return " ".join(row)
    return "Whole school"


# US-5.1


@router.post("/files", status_code=status.HTTP_201_CREATED)
async def upload_file(
    request: Request,
    current: Manager,
    db: Db,
    name: Annotated[str, Query(min_length=1, max_length=200)],
) -> NoticeFileOut:
    """The body is the file itself. It is attached when the notice is created."""
    content = bytearray()
    async for chunk in request.stream():
        content += chunk
        if len(content) > MAX_FILE_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The file is larger than 5 MB.")
    content_type = next(
        (kind for start, kind in FILE_TYPES.items() if content.startswith(start)), None
    )
    if content_type is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Attach a PDF, JPEG or PNG file."
        )
    file = NoticeFile(
        id=uuid.uuid4(),
        school_id=current.school_id,
        uploaded_by_user_id=current.user.id,
        name=name,
        content_type=content_type,
        size=len(content),
        content=bytes(content),
    )
    db.add(file)
    await db.commit()
    return NoticeFileOut(id=file.id, name=name, size=len(content))


@router.get("/reach")
async def get_reach(
    current: Manager,
    db: Db,
    class_id: uuid.UUID | None = None,
    section_id: uuid.UUID | None = None,
) -> AudienceReach:
    """Shown before posting, so a school knows whom it cannot reach."""
    school_id = current.school_id
    people = audience(school_id, class_id, section_id).subquery()
    return AudienceReach(
        people=await db.scalar(select(func.count()).select_from(people)) or 0,
        students_without_parent=await count_unreached_students(db, school_id, class_id, section_id),
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_notice(payload: NoticeCreate, current: Manager, db: Db) -> None:
    school_id, at = current.school_id, now()
    audience_name = await _audience_name(db, school_id, payload.class_id, payload.section_id)
    if payload.publish_at and not at < payload.publish_at <= at + FURTHEST_AHEAD:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Choose a time in the future, at most a year ahead.",
        )
    notice = Notice(
        id=uuid.uuid4(),
        school_id=school_id,
        title=payload.title,
        body=payload.body,
        class_id=payload.class_id,
        section_id=payload.section_id,
        is_important=payload.is_important,
        publish_at=payload.publish_at or at,
        created_by_email=current.user.email,
    )
    db.add(notice)
    await db.flush()
    if payload.file_ids:
        attached = await db.scalars(
            update(NoticeFile)
            .where(
                NoticeFile.id.in_(payload.file_ids),
                NoticeFile.school_id == school_id,
                NoticeFile.uploaded_by_user_id == current.user.id,
                NoticeFile.notice_id.is_(None),
            )
            .values(notice_id=notice.id)
            .returning(NoticeFile.id)
        )
        if len(attached.all()) != len(payload.file_ids):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "An attachment is missing. Add the files again.",
            )
    if payload.publish_at is None:
        await publish(db, notice, at)
    await record_change(
        db,
        current,
        "notice.scheduled" if payload.publish_at else "notice.posted",
        {"title": notice.title, "audience": audience_name}
        | ({"at": payload.publish_at.isoformat()} if payload.publish_at else {}),
    )
    await db.commit()


async def _output(db: AsyncSession, school_id: uuid.UUID, rows: Iterable[Any]) -> list[NoticeOut]:
    rows = list(rows)
    ids = [notice.id for notice, _, _, _ in rows]
    files = await files_of(db, school_id, ids)
    emails: dict[uuid.UUID, dict[EmailStatus, int]] = {}
    for notice_id, email_status, count in await db.execute(
        select(Notification.notice_id, Notification.email_status, func.count())
        .where(Notification.school_id == school_id, Notification.notice_id.in_(ids))
        .group_by(Notification.notice_id, Notification.email_status)
    ):
        emails.setdefault(notice_id, {})[EmailStatus(email_status)] = count
    return [
        NoticeOut(
            id=notice.id,
            title=notice.title,
            body=notice.body,
            audience=class_name or (f"{section_class} {section}" if section else "Whole school"),
            is_important=notice.is_important,
            publish_at=notice.publish_at,
            published_at=notice.published_at,
            created_by_email=notice.created_by_email,
            files=files.get(notice.id, []),
            recipients=sum(emails.get(notice.id, {}).values()),
            emails=emails.get(notice.id, {}),
        )
        for notice, class_name, section_class, section in rows
    ]


@router.get("")
async def list_notices(
    current: Manager, db: Db, offset: Offset = 0, limit: Limit = 20
) -> NoticePage:
    """Newest first, so scheduled ones are at the top."""
    school_id = current.school_id
    section_class = select(SchoolClass.id, SchoolClass.name).subquery()
    rows = await db.execute(
        select(Notice, SchoolClass.name, section_class.c.name, Section.name)
        .select_from(Notice)
        .outerjoin(SchoolClass, SchoolClass.id == Notice.class_id)
        .outerjoin(Section, Section.id == Notice.section_id)
        .outerjoin(section_class, section_class.c.id == Section.class_id)
        .where(Notice.school_id == school_id)
        .order_by(Notice.publish_at.desc(), Notice.created_at.desc(), Notice.id)
        .offset(offset)
        .limit(limit)
    )
    total = await db.scalar(select(func.count()).where(Notice.school_id == school_id))
    return NoticePage(total=total or 0, notices=await _output(db, school_id, rows))


@router.delete("/{notice_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_notice(notice_id: uuid.UUID, current: Manager, db: Db) -> None:
    """Only before it goes out. The lock keeps it from going out at the same moment."""
    notice = await db.scalar(
        select(Notice)
        .where(Notice.id == notice_id, Notice.school_id == current.school_id)
        .with_for_update()
    )
    if notice is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notice not found.")
    if notice.published_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "This notice has already gone out.")
    await db.execute(delete(NoticeFile).where(NoticeFile.notice_id == notice_id))
    await db.delete(notice)
    await db.flush()
    await record_change(db, current, "notice.cancelled", {"title": notice.title})
    await db.commit()


def file_response(file: NoticeFile) -> Response:
    return Response(
        file.content,
        media_type=file.content_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(file.name, safe='')}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/files/{file_id}")
async def get_file(file_id: uuid.UUID, current: Manager, db: Db) -> Response:
    file = await db.scalar(
        select(NoticeFile)
        .where(NoticeFile.id == file_id, NoticeFile.school_id == current.school_id)
        .options(undefer(NoticeFile.content))
    )
    if file is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.")
    return file_response(file)


# US-5.3


@router.get("/settings")
async def get_settings(current: Manager) -> ReminderSettings:
    assert current.school
    return ReminderSettings(fee_reminder_days=current.school.fee_reminder_days)


@router.put("/settings", status_code=status.HTTP_204_NO_CONTENT)
async def change_settings(payload: ReminderSettings, current: Manager, db: Db) -> None:
    assert current.school
    previous = current.school.fee_reminder_days
    await db.execute(
        update(School)
        .where(School.id == current.school_id)
        .values(fee_reminder_days=payload.fee_reminder_days)
    )
    await record_change(
        db,
        current,
        "fees.reminder_days_changed",
        {"from": previous, "to": payload.fee_reminder_days},
    )
    await db.commit()


# US-5.4


@router.get("/deliveries")
async def list_deliveries(
    current: Manager,
    db: Db,
    notice_id: uuid.UUID | None = None,
    email_status: Annotated[EmailStatus | None, Query(alias="status")] = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> DeliveryPage:
    """Notices, absence alerts and fee reminders, one row for each person."""
    wanted = [Notification.school_id == current.school_id]
    if notice_id:
        wanted.append(Notification.notice_id == notice_id)
    if email_status:
        wanted.append(Notification.email_status == email_status)
    rows = await db.execute(
        select(
            Notification,
            func.coalesce(Notification.title, Notice.title),
            Membership.full_name,
            User.email,
        )
        .join(Membership, Membership.id == Notification.membership_id)
        .join(User, User.id == Membership.user_id)
        .outerjoin(Notice, Notice.id == Notification.notice_id)
        .where(*wanted)
        .order_by(Notification.created_at.desc(), Membership.full_name, Notification.id)
        .offset(offset)
        .limit(limit)
    )
    return DeliveryPage(
        total=await db.scalar(select(func.count()).where(*wanted)) or 0,
        deliveries=[
            Delivery(
                id=notification.id,
                kind=notification.kind,
                title=title,
                full_name=full_name,
                email=email,
                status=notification.email_status,
                attempts=notification.email_attempts,
                created_at=notification.created_at,
                emailed_at=notification.emailed_at,
                read=notification.read_at is not None,
            )
            for notification, title, full_name, email in rows
        ],
    )
