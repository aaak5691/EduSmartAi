import uuid
from typing import Any

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import CurrentUser
from app.models import AuditEvent, User


async def record(
    db: AsyncSession,
    actor: User,
    action: str,
    *,
    school_id: uuid.UUID | None,
    ip_address: str | None,
    details: dict[str, Any] | None = None,
) -> None:
    """Joins the caller's transaction, so a change and its log entry are saved together."""
    await db.execute(
        insert(AuditEvent)
        .values(
            school_id=school_id,
            actor_user_id=actor.id,
            actor_email=actor.email,
            action=action,
            details=details or {},
            ip_address=ip_address,
        )
        .inline()
    )


async def record_change(
    db: AsyncSession, current: CurrentUser, action: str, details: dict[str, Any]
) -> None:
    """For changes to school records. Name students by admission number, never by name:
    the log cannot be erased."""
    await record(
        db,
        current.user,
        action,
        school_id=current.school_id,
        ip_address=current.ip_address,
        details=details,
    )
