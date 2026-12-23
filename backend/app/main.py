from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from app.database import check_database_role, engine
from app.routers import (
    academics,
    attendance,
    audit_events,
    auth,
    fee_accounts,
    fees,
    mine,
    platform,
    staff,
    student_import,
    students,
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await check_database_role()
    yield
    await engine.dispose()


app = FastAPI(title="EduSmart AI", lifespan=lifespan)

api = APIRouter(prefix="/api/v1")
for module in (
    auth,
    platform,
    staff,
    academics,
    student_import,
    students,
    attendance,
    fees,
    fee_accounts,
    mine,
    audit_events,
):
    api.include_router(module.router)
app.include_router(api)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
