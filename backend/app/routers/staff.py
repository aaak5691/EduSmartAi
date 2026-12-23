import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, identity, mailer
from app.database import Db
from app.deps import CurrentUser, require
from app.models import Membership, MembershipStatus, Role, User
from app.permissions import Permission
from app.schemas import StaffInvite, StaffInvited, StaffOut, StaffUpdate

router = APIRouter(prefix="/staff", tags=["staff"])

StaffManager = Annotated[CurrentUser, Depends(require(Permission.STAFF_MANAGE))]


def _out(membership: Membership, email: str) -> StaffOut:
    return StaffOut(
        id=membership.id,
        full_name=membership.full_name,
        email=email,
        role=Role(membership.role),
        status=MembershipStatus(membership.status),
    )


async def _load_for_change(
    db: AsyncSession, school_id: uuid.UUID, staff_id: uuid.UUID
) -> tuple[Membership, str]:
    """Lock the admins too, so two admins cannot remove each other at the same moment."""
    active_admins = (
        await db.scalars(
            select(Membership.id)
            .where(
                Membership.school_id == school_id,
                Membership.role == Role.SCHOOL_ADMIN,
                Membership.status == MembershipStatus.ACTIVE,
            )
            .order_by(Membership.id)
            .with_for_update()
        )
    ).all()
    row = (
        await db.execute(
            select(Membership, User.email)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.id == staff_id,
                Membership.school_id == school_id,
                Membership.status != MembershipStatus.REMOVED,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Staff member not found.")
    if list(active_admins) == [staff_id]:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "A school needs at least one admin. Add another one first."
        )
    membership, email = row
    return membership, email


@router.get("")
async def list_staff(current: StaffManager, db: Db) -> list[StaffOut]:
    assert current.school
    rows = await db.execute(
        select(Membership, User.email)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.school_id == current.school.id,
            Membership.status != MembershipStatus.REMOVED,
        )
        .order_by(Membership.full_name, Membership.id)
    )
    return [_out(membership, email) for membership, email in rows]


@router.post("", status_code=status.HTTP_201_CREATED)
async def invite_staff(payload: StaffInvite, current: StaffManager, db: Db) -> StaffInvited:
    assert current.school
    invited = await identity.invite(
        db,
        scope="school",
        actor_id=current.user.id,
        school_id=current.school.id,
        email=payload.email,
        full_name=payload.full_name,
        role=payload.role,
    )
    if invited is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This person is already in your school.")
    membership, token = invited
    await audit.record(
        db,
        current.user,
        "staff.invited",
        school_id=current.school.id,
        ip_address=current.ip_address,
        details={"email": payload.email, "role": payload.role},
    )
    await db.commit()
    email_sent = await mailer.send_invite(payload.email, current.school.name, token)
    return StaffInvited(staff=_out(membership, payload.email), email_sent=email_sent)


@router.patch("/{staff_id}")
async def change_role(
    staff_id: uuid.UUID, payload: StaffUpdate, current: StaffManager, db: Db
) -> StaffOut:
    assert current.school
    membership, email = await _load_for_change(db, current.school.id, staff_id)
    previous, membership.role = membership.role, payload.role
    await db.flush()
    await audit.record(
        db,
        current.user,
        "staff.role_changed",
        school_id=current.school.id,
        ip_address=current.ip_address,
        details={"email": email, "from": previous, "to": payload.role},
    )
    await db.commit()
    return _out(membership, email)


@router.delete("/{staff_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_staff(staff_id: uuid.UUID, current: StaffManager, db: Db) -> None:
    assert current.school
    membership, email = await _load_for_change(db, current.school.id, staff_id)
    membership.status = MembershipStatus.REMOVED
    await db.flush()
    await audit.record(
        db,
        current.user,
        "staff.removed",
        school_id=current.school.id,
        ip_address=current.ip_address,
        details={"email": email, "role": membership.role},
    )
    await db.commit()
