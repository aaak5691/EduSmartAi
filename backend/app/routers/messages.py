"""US-5.1 to US-5.3 as the recipient sees them, and US-5.5 turning email off.

Open to every role in a school: staff get notices, and staff can be parents too.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import undefer

from app.database import Db
from app.deps import SignedInUser
from app.models import Membership, Notice, NoticeFile, Notification
from app.notifications import files_of, in_inbox
from app.routers.notices import file_response
from app.schemas import EmailAlerts, MessageOut, MessagePage
from app.security import now

router = APIRouter(prefix="/my/messages", tags=["messages"])


async def _my_membership(current: SignedInUser) -> Membership:
    if current.membership is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Open a school first.")
    return current.membership


Mine = Annotated[Membership, Depends(_my_membership)]


@router.get("")
async def list_messages(
    mine: Mine,
    db: Db,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> MessagePage:
    rows = (
        await db.execute(
            select(Notification, Notice)
            .outerjoin(Notice, Notice.id == Notification.notice_id)
            .where(*in_inbox(mine))
            .order_by(Notification.created_at.desc(), Notification.id)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    files = await files_of(db, mine.school_id, [notice.id for _, notice in rows if notice])
    total, unread = (
        await db.execute(
            select(func.count(), func.count().filter(Notification.read_at.is_(None))).where(
                *in_inbox(mine)
            )
        )
    ).one()
    return MessagePage(
        total=total,
        unread=unread,
        email_alerts=mine.email_alerts,
        messages=[
            MessageOut(
                id=message.id,
                kind=message.kind,
                title=notice.title if notice else message.title,
                body=notice.body if notice else message.body,
                is_important=notice is not None and notice.is_important,
                created_at=message.created_at,
                read=message.read_at is not None,
                files=files.get(notice.id, []) if notice else [],
            )
            for message, notice in rows
        ],
    )


@router.post("/{message_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_read(message_id: uuid.UUID, mine: Mine, db: Db) -> None:
    """The first time counts. Someone else's message is left alone and looks the same."""
    await db.execute(
        update(Notification)
        .where(
            Notification.id == message_id,
            *in_inbox(mine),
            Notification.read_at.is_(None),
        )
        .values(read_at=now())
    )
    await db.commit()


@router.get("/files/{file_id}")
async def get_file(file_id: uuid.UUID, mine: Mine, db: Db) -> Response:
    """Only for people who got the notice."""
    file = await db.scalar(
        select(NoticeFile)
        .join(Notification, Notification.notice_id == NoticeFile.notice_id)
        .where(NoticeFile.id == file_id, *in_inbox(mine))
        .options(undefer(NoticeFile.content))
    )
    if file is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.")
    return file_response(file)


@router.put("/email", status_code=status.HTTP_204_NO_CONTENT)
async def change_email_alerts(payload: EmailAlerts, mine: Mine, db: Db) -> None:
    await db.execute(
        update(Membership).where(Membership.id == mine.id).values(email_alerts=payload.email_alerts)
    )
    await db.commit()
