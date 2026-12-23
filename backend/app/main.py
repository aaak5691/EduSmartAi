import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from app import ai_worker, worker
from app.database import check_database_role, engine
from app.routers import (
    academics,
    attendance,
    audit_events,
    auth,
    fee_accounts,
    fees,
    messages,
    mine,
    notices,
    papers,
    platform,
    staff,
    student_import,
    students,
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await check_database_role()
    tasks = [
        asyncio.create_task(worker.run_forever()),
        asyncio.create_task(ai_worker.run_forever()),
    ]
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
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
    notices,
    messages,
    papers,
    audit_events,
):
    api.include_router(module.router)
app.include_router(api)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
