import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, identity, mailer, monitoring
from app.config import settings
from app.database import Db, set_context
from app.deps import CurrentUser, require
from app.models import (
    MaintenanceKind,
    MaintenanceRun,
    Membership,
    MembershipStatus,
    Role,
    School,
)
from app.permissions import Permission
from app.schemas import (
    AdminInvite,
    AiLimit,
    InviteSent,
    MaintenanceRunOut,
    SchoolCreate,
    SchoolCreated,
    SchoolListItem,
    SchoolOut,
    SystemStatus,
)
from app.security import now

router = APIRouter(prefix="/platform", tags=["platform"])

PlatformAdmin = Annotated[CurrentUser, Depends(require(Permission.PLATFORM_MANAGE_SCHOOLS))]

_ACTIVE_ADMIN = exists().where(
    Membership.school_id == School.id,
    Membership.role == Role.SCHOOL_ADMIN,
    Membership.status == MembershipStatus.ACTIVE,
)


async def _invite_admin(
    db: AsyncSession, current: CurrentUser, school: School, email: str, full_name: str
) -> bool:
    if email == current.user.email:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "A platform admin cannot be the admin of a school."
        )
    _, token = await identity.invite(
        db,
        scope="platform",
        actor_id=current.user.id,
        school_id=school.id,
        email=email,
        full_name=full_name,
        role=Role.SCHOOL_ADMIN,
    )
    if token is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This person is already in the school.")
    await audit.record(
        db,
        current.user,
        "staff.invited",
        school_id=school.id,
        ip_address=current.ip_address,
        details={"email": email, "role": Role.SCHOOL_ADMIN},
    )
    await db.commit()
    return await mailer.send_invite(email, school.name, token)


@router.get("/schools")
async def list_schools(current: PlatformAdmin, db: Db) -> list[SchoolListItem]:
    await set_context(db, "platform", user_id=current.user.id)
    rows = await db.execute(select(School, _ACTIVE_ADMIN).order_by(School.name, School.id))
    return [
        SchoolListItem(
            **SchoolOut.model_validate(school).model_dump(),
            has_admin=has_admin,
            ai_monthly_limit=school.ai_monthly_limit,
        )
        for school, has_admin in rows
    ]


@router.post("/schools", status_code=status.HTTP_201_CREATED)
async def create_school(payload: SchoolCreate, current: PlatformAdmin, db: Db) -> SchoolCreated:
    school = School(
        id=uuid.uuid4(),
        name=payload.name,
        board=payload.board,
        timezone=payload.timezone,
        created_at=now(),
    )
    await set_context(db, "platform", school_id=school.id, user_id=current.user.id)
    db.add(school)
    await db.flush()
    await audit.record(
        db,
        current.user,
        "school.created",
        school_id=school.id,
        ip_address=current.ip_address,
        details={"name": school.name, "board": school.board, "timezone": school.timezone},
    )
    email_sent = await _invite_admin(db, current, school, payload.admin_email, payload.admin_name)
    return SchoolCreated(school=SchoolOut.model_validate(school), email_sent=email_sent)


@router.put("/schools/{school_id}/ai-limit", status_code=status.HTTP_204_NO_CONTENT)
async def set_ai_limit(
    school_id: uuid.UUID, payload: AiLimit, current: PlatformAdmin, db: Db
) -> None:
    await set_context(db, "platform", school_id=school_id, user_id=current.user.id)
    school = await db.get(School, school_id, with_for_update=True, populate_existing=True)
    if school is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "School not found.")
    details = {"from": str(school.ai_monthly_limit), "to": str(payload.ai_monthly_limit)}
    school.ai_monthly_limit = payload.ai_monthly_limit
    await audit.record(
        db,
        current.user,
        "ai_limit.changed",
        school_id=school.id,
        ip_address=current.ip_address,
        details=details,
    )
    await db.commit()


@router.post("/schools/{school_id}/admin-invites", status_code=status.HTTP_201_CREATED)
async def invite_first_admin(
    school_id: uuid.UUID, payload: AdminInvite, current: PlatformAdmin, db: Db
) -> InviteSent:
    """Only for a school with no active admin. After that, the school manages its own staff."""
    await set_context(db, "platform", school_id=school_id, user_id=current.user.id)
    row = (
        await db.execute(select(School, _ACTIVE_ADMIN).where(School.id == school_id))
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "School not found.")
    school, has_admin = row
    if has_admin:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This school has an admin, who invites the other staff."
        )
    return InviteSent(
        email_sent=await _invite_admin(db, current, school, payload.email, payload.full_name)
    )


# US-7.1 and US-7.2


@router.get("/system")
async def get_system_status(current: PlatformAdmin, db: Db) -> SystemStatus:
    parts = await monitoring.check_health()
    last = await monitoring.last_runs()
    await set_context(db, "platform", user_id=current.user.id)
    runs = await db.scalars(
        select(MaintenanceRun).order_by(MaintenanceRun.finished_at.desc()).limit(10)
    )
    return SystemStatus(
        **parts,
        alert_email=settings.alert_email,
        backup_overdue=monitoring.is_overdue(
            MaintenanceKind.BACKUP, last.get(MaintenanceKind.BACKUP)
        ),
        restore_test_overdue=monitoring.is_overdue(
            MaintenanceKind.RESTORE_TEST, last.get(MaintenanceKind.RESTORE_TEST)
        ),
        runs=[MaintenanceRunOut.model_validate(run) for run in runs],
    )
