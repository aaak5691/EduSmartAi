import re
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Cookie, HTTPException, Response, status
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, identity, mailer, sign_in_limit
from app.config import settings
from app.database import Db, session_factory, set_context
from app.deps import ClientIp, SignedInUser
from app.models import (
    AttendanceSession,
    Guardian,
    Membership,
    MembershipStatus,
    Notification,
    RecoveryCode,
    Role,
    School,
    TokenPurpose,
    User,
    UserSession,
    UserToken,
)
from app.notifications import in_inbox
from app.permissions import ROLES_NEEDING_SECOND_STEP
from app.schemas import (
    ChallengeRequest,
    ForgotPasswordRequest,
    InviteAcceptRequest,
    InviteDetails,
    InviteLookupRequest,
    Me,
    Message,
    OpenSchoolRequest,
    ResetPasswordRequest,
    SchoolSummary,
    SecondStepConfirmed,
    SecondStepNeeded,
    SecondStepRequest,
    SecondStepSetup,
    SignedIn,
    SignInRequest,
    SignInResponse,
)
from app.security import (
    create_jwt,
    hash_password,
    hash_recovery_code,
    hash_token,
    match_totp_step,
    new_recovery_codes,
    new_token,
    new_totp_secret,
    now,
    read_jwt,
    totp_uri,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "edusmart_session"
COOKIE_PATH = "/api/v1/auth"
# Two tabs can refresh at the same moment, so the previous token stays usable for a few seconds.
ROTATION_GRACE = timedelta(seconds=30)
RESET_COOLDOWN = timedelta(seconds=60)

SessionCookie = Annotated[str | None, Cookie(alias=REFRESH_COOKIE)]

INVALID_LINK = HTTPException(
    status.HTTP_400_BAD_REQUEST, "This link has expired or was already used. Ask for a new one."
)
SIGN_IN_FAILED = HTTPException(
    status.HTTP_401_UNAUTHORIZED,
    "The details are wrong, or sign-in is locked for"
    f" {settings.lock_minutes} minutes after {settings.max_failed_sign_ins} wrong attempts.",
)
CHALLENGE_EXPIRED = HTTPException(
    status.HTTP_401_UNAUTHORIZED, "This sign-in took too long. Start again."
)


def _set_cookie(response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        token,
        max_age=max_age,
        path=COOKIE_PATH,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="strict",
    )


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        path=COOKIE_PATH,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="strict",
    )


def _access_token(session: UserSession) -> str:
    return create_jwt("access", session.id, timedelta(minutes=settings.access_token_minutes))


def _is_locked(user: User) -> bool:
    return user.locked_until is not None and user.locked_until > now()


async def _record_in_each_school(
    db: AsyncSession,
    user: User,
    memberships: list[tuple[Membership, School]],
    action: str,
    ip_address: str | None,
) -> None:
    for school_id in [school.id for _, school in memberships] or [None]:
        await set_context(db, "auth", school_id=school_id, user_id=user.id)
        await audit.record(db, user, action, school_id=school_id, ip_address=ip_address)


async def _fail_sign_in(
    db: AsyncSession,
    user: User,
    memberships: list[tuple[Membership, School]],
    ip_address: str | None,
) -> None:
    """Count the attempt and commit, because the caller then raises."""
    sign_in_limit.count(ip_address)
    if not _is_locked(user):
        if user.locked_until is not None:
            user.locked_until = None
            user.failed_sign_ins = 0
        user.failed_sign_ins += 1
        if user.failed_sign_ins >= settings.max_failed_sign_ins:
            user.locked_until = now() + timedelta(minutes=settings.lock_minutes)
    await db.flush()
    await _record_in_each_school(db, user, memberships, "auth.sign_in_failed", ip_address)
    await db.commit()


async def _start_session(
    db: AsyncSession,
    response: Response,
    user: User,
    memberships: list[tuple[Membership, School]],
    ip_address: str | None,
    *,
    second_step_passed: bool,
) -> str:
    user.failed_sign_ins = 0
    user.locked_until = None
    school_id = memberships[0][1].id if memberships else None
    token = new_token()
    lifetime = timedelta(days=settings.session_days)
    session = UserSession(
        user_id=user.id,
        school_id=school_id,
        second_step_passed=second_step_passed,
        token_hash=hash_token(token),
        expires_at=now() + lifetime,
    )
    db.add(session)
    await db.flush()
    await set_context(db, "auth", school_id=school_id, user_id=user.id)
    await audit.record(db, user, "auth.signed_in", school_id=school_id, ip_address=ip_address)
    await db.commit()
    _set_cookie(response, token, int(lifetime.total_seconds()))
    return _access_token(session)


async def _load_challenge(
    db: AsyncSession, challenge: str
) -> tuple[User, list[tuple[Membership, School]]]:
    user_id = read_jwt("second_step", challenge)
    if user_id is None:
        raise CHALLENGE_EXPIRED
    await set_context(db, "auth", user_id=user_id)
    user = await db.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise CHALLENGE_EXPIRED
    return user, await identity.active_schools(db, user.id)


@router.post("/sign-in")
async def sign_in(
    payload: SignInRequest, response: Response, db: Db, ip_address: ClientIp
) -> SignInResponse:
    sign_in_limit.check(ip_address)
    await set_context(db, "auth")
    user = await identity.find_user(db, payload.email)
    password_hash = user.password_hash if user else None
    # Checking a password is slow, so no database connection is held meanwhile.
    await db.rollback()
    password_ok = await verify_password(payload.password, password_hash)
    await set_context(db, "auth")
    user = await identity.find_user(db, payload.email, lock=True)
    if user is None:
        sign_in_limit.count(ip_address)
        raise SIGN_IN_FAILED
    # A password changed in between makes the old one wrong.
    password_ok = password_ok and user.password_hash == password_hash

    await set_context(db, "auth", user_id=user.id)
    memberships = await identity.active_schools(db, user.id)
    if _is_locked(user) or not password_ok:
        await _fail_sign_in(db, user, memberships, ip_address)
        raise SIGN_IN_FAILED
    if not memberships and not user.is_platform_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your account is not active in any school.")

    needs_second_step = (
        user.is_platform_admin
        or user.totp_confirmed_at is not None
        or any(membership.role in ROLES_NEEDING_SECOND_STEP for membership, _ in memberships)
    )
    if needs_second_step:
        return SecondStepNeeded(
            status="code_required" if user.totp_confirmed_at else "setup_required",
            challenge=create_jwt(
                "second_step", user.id, timedelta(minutes=settings.challenge_minutes)
            ),
        )
    return SignedIn(
        access_token=await _start_session(
            db, response, user, memberships, ip_address, second_step_passed=False
        )
    )


@router.post("/second-step/setup")
async def set_up_second_step(payload: ChallengeRequest, db: Db) -> SecondStepSetup:
    user, _ = await _load_challenge(db, payload.challenge)
    if user.totp_confirmed_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "The second step is already set up.")
    secret, user.totp_secret_encrypted = new_totp_secret()
    await db.commit()
    return SecondStepSetup(secret=secret, uri=totp_uri(secret, user.email))


@router.post("/second-step/confirm")
async def confirm_second_step(
    payload: SecondStepRequest, response: Response, db: Db, ip_address: ClientIp
) -> SecondStepConfirmed:
    sign_in_limit.check(ip_address)
    user, memberships = await _load_challenge(db, payload.challenge)
    if user.totp_confirmed_at is not None or user.totp_secret_encrypted is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Start the second step setup again.")
    step = match_totp_step(user.totp_secret_encrypted, payload.code, None)
    if _is_locked(user) or step is None:
        await _fail_sign_in(db, user, memberships, ip_address)
        raise SIGN_IN_FAILED

    user.totp_confirmed_at = now()
    user.totp_last_step = step
    codes = new_recovery_codes()
    db.add_all(RecoveryCode(user_id=user.id, code_hash=hash_recovery_code(code)) for code in codes)
    await db.flush()
    await _record_in_each_school(db, user, memberships, "auth.second_step_enabled", ip_address)
    access_token = await _start_session(
        db, response, user, memberships, ip_address, second_step_passed=True
    )
    return SecondStepConfirmed(access_token=access_token, recovery_codes=codes)


@router.post("/second-step/verify")
async def verify_second_step(
    payload: SecondStepRequest, response: Response, db: Db, ip_address: ClientIp
) -> SignedIn:
    sign_in_limit.check(ip_address)
    user, memberships = await _load_challenge(db, payload.challenge)
    if user.totp_confirmed_at is None or user.totp_secret_encrypted is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Set up the second step first.")

    accepted = False
    if not _is_locked(user):
        if re.fullmatch(r"[0-9]{6}", payload.code):
            step = match_totp_step(user.totp_secret_encrypted, payload.code, user.totp_last_step)
            if step is not None:
                user.totp_last_step = step
                accepted = True
        else:
            used = await db.scalar(
                update(RecoveryCode)
                .where(
                    RecoveryCode.user_id == user.id,
                    RecoveryCode.code_hash == hash_recovery_code(payload.code),
                    RecoveryCode.used_at.is_(None),
                )
                .values(used_at=func.now())
                .returning(RecoveryCode.id)
            )
            if used is not None:
                accepted = True
                await _record_in_each_school(
                    db, user, memberships, "auth.recovery_code_used", ip_address
                )
    if not accepted:
        await _fail_sign_in(db, user, memberships, ip_address)
        raise SIGN_IN_FAILED
    return SignedIn(
        access_token=await _start_session(
            db, response, user, memberships, ip_address, second_step_passed=True
        )
    )


@router.post("/refresh")
async def refresh(response: Response, db: Db, cookie: SessionCookie = None) -> SignedIn:
    expired = HTTPException(status.HTTP_401_UNAUTHORIZED, "Please sign in again.")
    if not cookie:
        raise expired
    await set_context(db, "auth")
    token_hash = hash_token(cookie)
    session = await db.scalar(
        select(UserSession)
        .where(
            or_(
                UserSession.token_hash == token_hash,
                UserSession.previous_token_hash == token_hash,
            ),
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now(),
        )
        .with_for_update()
    )
    if session is None:
        raise expired

    if session.token_hash == token_hash:
        token = new_token()
        session.previous_token_hash = token_hash
        session.token_hash = hash_token(token)
        session.rotated_at = now()
        await db.commit()
        _set_cookie(response, token, int((session.expires_at - now()).total_seconds()))
    elif session.rotated_at is None or now() - session.rotated_at > ROTATION_GRACE:
        # An old token used again means it was copied, so the whole session ends.
        session.revoked_at = now()
        await db.commit()
        raise expired
    return SignedIn(access_token=_access_token(session))


@router.post("/sign-out", status_code=status.HTTP_204_NO_CONTENT)
async def sign_out(
    response: Response, db: Db, ip_address: ClientIp, cookie: SessionCookie = None
) -> None:
    _clear_cookie(response)
    if not cookie:
        return
    await set_context(db, "auth")
    row = (
        await db.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(
                or_(
                    UserSession.token_hash == hash_token(cookie),
                    UserSession.previous_token_hash == hash_token(cookie),
                ),
                UserSession.revoked_at.is_(None),
            )
        )
    ).one_or_none()
    if row is None:
        return
    session, user = row
    session.revoked_at = now()
    await db.flush()
    await set_context(db, "auth", school_id=session.school_id, user_id=user.id)
    await audit.record(
        db, user, "auth.signed_out", school_id=session.school_id, ip_address=ip_address
    )
    await db.commit()


@router.get("/me")
async def me(current: SignedInUser, db: Db) -> Me:
    has_children = current.membership is not None and await db.scalar(
        select(
            exists().where(
                Guardian.school_id == current.school_id,
                Guardian.membership_id == current.membership.id,
            )
        )
    )
    unread = current.membership and await db.scalar(
        select(func.count()).where(*in_inbox(current.membership), Notification.read_at.is_(None))
    )
    is_new_school = current.membership is not None and (
        current.membership.role == Role.SCHOOL_ADMIN
        and not await db.scalar(
            select(exists().where(AttendanceSession.school_id == current.school_id))
        )
    )
    return Me(
        email=current.user.email,
        is_platform_admin=current.user.is_platform_admin,
        school=SchoolSummary.model_validate(current.school) if current.school else None,
        role=current.membership.role if current.membership else None,
        permissions=sorted(current.permissions),
        has_children=bool(has_children),
        unread_messages=unread or 0,
        is_new_school=is_new_school,
        schools=[SchoolSummary.model_validate(school) for school in current.schools],
    )


@router.post("/open-school", status_code=status.HTTP_204_NO_CONTENT)
async def open_school(payload: OpenSchoolRequest, current: SignedInUser, db: Db) -> None:
    if payload.school_id not in {school.id for school in current.schools}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "School not found.")
    await set_context(db, "auth", school_id=payload.school_id, user_id=current.user.id)
    current.session.school_id = payload.school_id
    await db.flush()
    await audit.record(
        db,
        current.user,
        "auth.school_opened",
        school_id=payload.school_id,
        ip_address=current.ip_address,
    )
    await db.commit()


async def _load_invite(db: AsyncSession, token: str) -> tuple[UserToken, User, Membership | None]:
    await set_context(db, "auth")
    link = await identity.find_token(db, token, TokenPurpose.INVITE)
    if link is None:
        raise INVALID_LINK
    await set_context(db, "auth", school_id=link.school_id, user_id=link.user_id)
    user = await db.scalar(select(User).where(User.id == link.user_id).with_for_update())
    assert user is not None
    if link.school_id is None:
        return link, user, None
    membership = await db.scalar(
        select(Membership).where(
            Membership.school_id == link.school_id,
            Membership.user_id == link.user_id,
            Membership.status == MembershipStatus.INVITED,
        )
    )
    if membership is None:
        raise INVALID_LINK
    return link, user, membership


@router.post("/invites/lookup")
async def look_up_invite(payload: InviteLookupRequest, db: Db) -> InviteDetails:
    link, user, _ = await _load_invite(db, payload.token)
    school = await db.get(School, link.school_id) if link.school_id else None
    return InviteDetails(
        email=user.email,
        school_name=school.name if school else None,
        needs_password=user.password_hash is None,
    )


@router.post("/invites/accept")
async def accept_invite(payload: InviteAcceptRequest, db: Db, ip_address: ClientIp) -> Message:
    link, user, membership = await _load_invite(db, payload.token)
    if user.password_hash is None:
        if payload.password is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Choose a password.")
        user.password_hash = await hash_password(payload.password)
    if membership:
        membership.status = MembershipStatus.ACTIVE
    link.used_at = now()
    await db.flush()
    await audit.record(
        db, user, "auth.invite_accepted", school_id=link.school_id, ip_address=ip_address
    )
    await db.commit()
    return Message(message="Invitation accepted. You can sign in now.")


async def _send_reset_link(email: str) -> None:
    async with session_factory() as db:
        await set_context(db, "auth")
        user = await identity.find_user(db, email, lock=True)
        if user is None or user.password_hash is None:
            return
        recent = await db.scalar(
            select(UserToken.id)
            .where(
                UserToken.user_id == user.id,
                UserToken.purpose == TokenPurpose.RESET,
                UserToken.created_at > now() - RESET_COOLDOWN,
            )
            .limit(1)
        )
        if recent is not None:
            return
        token = await identity.issue_token(
            db, user.id, TokenPurpose.RESET, timedelta(minutes=settings.reset_minutes)
        )
        await db.commit()
    await mailer.send_password_reset(email, token)


@router.post("/forgot-password")
async def forgot_password(
    payload: ForgotPasswordRequest, background: BackgroundTasks, ip_address: ClientIp
) -> Message:
    sign_in_limit.check(ip_address)
    sign_in_limit.count(ip_address)
    # The lookup runs after the reply, so neither the text nor the timing shows if the email exists.
    background.add_task(_send_reset_link, payload.email)
    return Message(message="If that email has an account, a reset link is on its way.")


@router.post("/reset-password")
async def reset_password(payload: ResetPasswordRequest, db: Db, ip_address: ClientIp) -> Message:
    await set_context(db, "auth")
    link = await identity.find_token(db, payload.token, TokenPurpose.RESET)
    if link is None:
        raise INVALID_LINK
    await set_context(db, "auth", user_id=link.user_id)
    user = await db.scalar(select(User).where(User.id == link.user_id).with_for_update())
    assert user is not None
    user.password_hash = await hash_password(payload.password)
    user.failed_sign_ins = 0
    user.locked_until = None
    link.used_at = now()
    await identity.revoke_sessions(db, user.id)
    memberships = await identity.active_schools(db, user.id)
    await _record_in_each_school(db, user, memberships, "auth.password_reset", ip_address)
    await db.commit()
    return Message(message="Password changed. You can sign in now.")
