"""Commands for the platform operator. They use the table owner's connection, because the web
app's role is not allowed to do these things.

python -m app.cli create-platform-admin person@example.com
python -m app.cli reset-second-step person@example.com
"""

import argparse
import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app import audit
from app.config import settings
from app.identity import active_schools, find_or_create_user, find_user, issue_token, revoke_sessions
from app.models import RecoveryCode, TokenPurpose, User


@asynccontextmanager
async def _owner_session() -> AsyncIterator[AsyncSession]:
    if not settings.migration_database_url:
        raise SystemExit("Set EDUSMART_MIGRATION_DATABASE_URL first.")
    engine = create_async_engine(settings.migration_database_url)
    async with AsyncSession(engine) as db:
        yield db
    await engine.dispose()


async def create_platform_admin(email: str) -> str:
    async with _owner_session() as db:
        user = await find_or_create_user(db, email.strip().lower())
        await db.execute(update(User).where(User.id == user.id).values(is_platform_admin=True))
        token = await issue_token(
            db, user.id, TokenPurpose.INVITE, timedelta(days=settings.invite_days)
        )
        await db.commit()
    return (
        "Open this link once to set the password:\n"
        f"{settings.app_url}/accept-invite#{token}"
    )


async def reset_second_step(email: str) -> str:
    """The next sign-in sets up a new authenticator, so check who is asking first."""
    async with _owner_session() as db:
        user = await find_user(db, email.strip().lower(), lock=True)
        if user is None:
            raise SystemExit("No account has this email.")
        user.totp_secret_encrypted = None
        user.totp_confirmed_at = None
        user.totp_last_step = None
        await db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
        await revoke_sessions(db, user.id)
        await db.flush()
        schools = [school.id for _, school in await active_schools(db, user.id)]
        for school_id in schools or [None]:
            await audit.record(
                db,
                user,
                "auth.second_step_reset",
                school_id=school_id,
                ip_address=None,
                details={"by": "platform operator"},
            )
        await db.commit()
    return f"{email} is signed out everywhere and sets up a new second step at the next sign-in."


COMMANDS = {
    "create-platform-admin": create_platform_admin,
    "reset-second-step": reset_second_step,
}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="EduSmart AI operator commands")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("email")
    arguments = parser.parse_args()
    print(asyncio.run(COMMANDS[arguments.command](arguments.email)))
