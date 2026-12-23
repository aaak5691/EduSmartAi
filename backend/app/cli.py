"""Create a platform admin: python -m app.cli person@example.com

Uses the table owner's connection, because the web app's role is not allowed to do this.
"""

import argparse
import asyncio
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import settings
from app.identity import find_or_create_user, issue_token
from app.models import TokenPurpose, User


async def create_platform_admin(email: str) -> str:
    if not settings.migration_database_url:
        raise SystemExit("Set EDUSMART_MIGRATION_DATABASE_URL first.")
    engine = create_async_engine(settings.migration_database_url)
    async with AsyncSession(engine) as db:
        user = await find_or_create_user(db, email.strip().lower())
        await db.execute(update(User).where(User.id == user.id).values(is_platform_admin=True))
        token = await issue_token(
            db, user.id, TokenPurpose.INVITE, timedelta(days=settings.invite_days)
        )
        await db.commit()
    await engine.dispose()
    return f"{settings.app_url}/accept-invite#{token}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create a platform admin")
    parser.add_argument("email")
    link = asyncio.run(create_platform_admin(parser.parse_args().email))
    print(f"Open this link once to set the password:\n{link}")
