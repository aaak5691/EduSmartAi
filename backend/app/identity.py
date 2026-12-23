"""Accounts, one-time links and sessions. Callers must be in the auth scope unless noted."""

import uuid
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import Scope, set_context
from app.models import (
    Membership,
    MembershipStatus,
    Role,
    School,
    TokenPurpose,
    User,
    UserSession,
    UserToken,
)
from app.security import hash_token, new_token, now


async def find_user(db: AsyncSession, email: str, *, lock: bool = False) -> User | None:
    query = select(User).where(User.email == email)
    return await db.scalar(query.with_for_update() if lock else query)


async def find_or_create_user(db: AsyncSession, email: str) -> User:
    await db.execute(
        insert(User)
        .values(id=uuid.uuid4(), email=email)
        .on_conflict_do_nothing(index_elements=[User.email])
    )
    user = await find_user(db, email)
    assert user is not None
    return user


async def active_schools(db: AsyncSession, user_id: uuid.UUID) -> list[tuple[Membership, School]]:
    """Needs the auth scope with this user as the context user."""
    rows = await db.execute(
        select(Membership, School)
        .join(School, School.id == Membership.school_id)
        .where(Membership.user_id == user_id, Membership.status == MembershipStatus.ACTIVE)
        .order_by(School.name, School.id)
    )
    return [(membership, school) for membership, school in rows]


async def issue_token(
    db: AsyncSession,
    user_id: uuid.UUID,
    purpose: TokenPurpose,
    lifetime: timedelta,
    school_id: uuid.UUID | None = None,
) -> str:
    """Create a single-use link token. Earlier unused links of the same kind stop working."""
    await db.execute(
        update(UserToken)
        .where(
            UserToken.user_id == user_id,
            UserToken.purpose == purpose,
            UserToken.school_id.is_not_distinct_from(school_id),
            UserToken.used_at.is_(None),
        )
        .values(used_at=func.now())
    )
    token = new_token()
    db.add(
        UserToken(
            user_id=user_id,
            school_id=school_id,
            purpose=purpose,
            token_hash=hash_token(token),
            expires_at=now() + lifetime,
        )
    )
    await db.flush()
    return token


async def find_token(db: AsyncSession, token: str, purpose: TokenPurpose) -> UserToken | None:
    """The row is locked, so the same link cannot be used twice at the same moment."""
    return await db.scalar(
        select(UserToken)
        .where(
            UserToken.token_hash == hash_token(token),
            UserToken.purpose == purpose,
            UserToken.used_at.is_(None),
            UserToken.expires_at > now(),
        )
        .with_for_update()
    )


async def invite(
    db: AsyncSession,
    *,
    scope: Scope,
    actor_id: uuid.UUID,
    school_id: uuid.UUID,
    email: str,
    full_name: str,
    role: str,
) -> tuple[Membership, str | None]:
    """Invite someone to a school, or send a fresh link if they have not accepted yet.

    The token is None when they are already an active member, who then stays unchanged except
    that a parent takes the staff role offered. Leaves the given scope in place.
    """
    await set_context(db, "auth", school_id=school_id, user_id=actor_id)
    user = await find_or_create_user(db, email)
    membership = await db.scalar(
        select(Membership)
        .where(Membership.school_id == school_id, Membership.user_id == user.id)
        .with_for_update()
    )
    if membership is None:
        membership = Membership(school_id=school_id, user_id=user.id)
        db.add(membership)
    elif membership.status == MembershipStatus.ACTIVE:
        if membership.role == Role.PARENT:
            membership.role = role
        await db.flush()
        await set_context(db, scope, school_id=school_id, user_id=actor_id)
        return membership, None
    keeps_staff_role = role == Role.PARENT and membership.status == MembershipStatus.INVITED
    if not keeps_staff_role:
        membership.full_name = full_name
        membership.role = role
    membership.status = MembershipStatus.INVITED
    token = await issue_token(
        db, user.id, TokenPurpose.INVITE, timedelta(days=settings.invite_days), school_id
    )
    await set_context(db, scope, school_id=school_id, user_id=actor_id)
    return membership, token


async def revoke_sessions(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )
