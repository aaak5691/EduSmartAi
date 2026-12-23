import ipaddress
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.config import settings
from app.database import Db, set_context
from app.identity import active_schools
from app.models import Membership, Role, School, User, UserSession
from app.permissions import (
    PLATFORM_PERMISSIONS,
    ROLE_PERMISSIONS,
    ROLES_NEEDING_SECOND_STEP,
    Permission,
)
from app.security import now, read_jwt

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class CurrentUser:
    user: User
    session: UserSession
    membership: Membership | None
    school: School | None
    schools: list[School]
    ip_address: str | None

    @property
    def school_id(self) -> uuid.UUID:
        if self.school is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Open a school first.")
        return self.school.id

    @property
    def permissions(self) -> frozenset[Permission]:
        granted: frozenset[Permission] = frozenset()
        if self.membership:
            granted |= ROLE_PERMISSIONS[Role(self.membership.role)]
        if self.user.is_platform_admin:
            granted |= PLATFORM_PERMISSIONS
        return granted


def client_ip(request: Request) -> str | None:
    """Counted from the end of X-Forwarded-For, because visitors can send the start of it."""
    if settings.trusted_proxies:
        header = ",".join(request.headers.getlist("x-forwarded-for"))
        addresses = [part.strip() for part in header.split(",")]
        if len(addresses) >= settings.trusted_proxies:
            try:
                return str(ipaddress.ip_address(addresses[-settings.trusted_proxies]))
            except ValueError:
                return None
    return request.client.host if request.client else None


ClientIp = Annotated[str | None, Depends(client_ip)]


async def get_current_user(
    db: Db,
    ip_address: ClientIp,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    """Read the session and role from the database every time, so removals apply at once."""
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Please sign in again.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    session_id = read_jwt("access", credentials.credentials) if credentials else None
    if session_id is None:
        raise unauthorized

    await set_context(db, "auth")
    row = (
        await db.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(
                UserSession.id == session_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now(),
            )
        )
    ).one_or_none()
    if row is None:
        raise unauthorized
    session, user = row

    await set_context(db, "auth", user_id=user.id)
    memberships = await active_schools(db, user.id)
    membership, school = next(
        ((m, s) for m, s in memberships if s.id == session.school_id), (None, None)
    )
    if membership is None and not user.is_platform_admin:
        raise unauthorized

    needs_second_step = user.is_platform_admin or (
        membership is not None and membership.role in ROLES_NEEDING_SECOND_STEP
    )
    if needs_second_step and not session.second_step_passed:
        raise unauthorized

    # From here on the request can reach only this school's rows.
    await set_context(db, "school", school_id=school.id if school else None, user_id=user.id)
    return CurrentUser(user, session, membership, school, [s for _, s in memberships], ip_address)


SignedInUser = Annotated[CurrentUser, Depends(get_current_user)]


def require(permission: Permission) -> Callable[[SignedInUser], Awaitable[CurrentUser]]:
    async def check(current: SignedInUser) -> CurrentUser:
        if permission not in current.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not have access to this.")
        return current

    return check
