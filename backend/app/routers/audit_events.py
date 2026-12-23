from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.database import Db
from app.deps import CurrentUser, require
from app.models import AuditEvent
from app.permissions import Permission
from app.schemas import AuditEventOut

router = APIRouter(prefix="/audit-events", tags=["audit"])


@router.get("")
async def list_audit_events(
    current: Annotated[CurrentUser, Depends(require(Permission.AUDIT_VIEW))],
    db: Db,
    before: int | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[AuditEventOut]:
    """Newest first. Pass the last id as `before` to get the next page."""
    assert current.school
    query = select(AuditEvent).where(AuditEvent.school_id == current.school.id)
    if before is not None:
        query = query.where(AuditEvent.id < before)
    events = await db.scalars(query.order_by(AuditEvent.id.desc()).limit(limit))
    return [AuditEventOut.model_validate(event) for event in events]
