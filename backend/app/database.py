import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings

Scope = Literal["auth", "school", "platform"]

# Values stay out of errors, and so out of the log: they can be a child's name.
engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
session_factory = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        yield session


Db = Annotated[AsyncSession, Depends(get_db)]


async def set_context(
    db: AsyncSession,
    scope: Scope,
    *,
    school_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
) -> None:
    """Row-level security reads these. They last until the transaction ends, so a commit clears them."""
    await db.execute(
        text(
            "SELECT set_config('app.scope', :scope, true),"
            " set_config('app.school_id', :school_id, true),"
            " set_config('app.user_id', :user_id, true)"
        ),
        {
            "scope": scope,
            "school_id": str(school_id) if school_id else "",
            "user_id": str(user_id) if user_id else "",
        },
    )


async def check_database_role() -> None:
    """Refuse to run with a role that row-level security would not apply to."""
    async with engine.connect() as connection:
        unsafe = await connection.scalar(
            text(
                "SELECT r.rolsuper OR r.rolbypassrls OR EXISTS ("
                "  SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                "  WHERE n.nspname = 'public' AND c.relkind = 'r'"
                "  AND pg_has_role(current_user, c.relowner, 'MEMBER'))"
                " FROM pg_roles r WHERE r.rolname = current_user"
            )
        )
    if unsafe:
        raise RuntimeError(
            "EDUSMART_DATABASE_URL uses a role that bypasses row-level security. Use edusmart_app."
        )
