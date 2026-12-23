import uuid
from typing import Any

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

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
