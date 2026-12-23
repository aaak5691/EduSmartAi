import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Response, status

from app import ai_worker, monitoring, worker
from app.config import settings
from app.database import check_database_role, engine
from app.middleware import Guard
from app.routers import (
    academics,
    attendance,
    audit_events,
    auth,
    export,
    fee_accounts,
    fees,
    guide,
    messages,
    mine,
    notices,
    papers,
    platform,
    staff,
    student_import,
    students,
)


logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await check_database_role()
    if settings.environment == "development" and "localhost" not in settings.app_url:
        logger.warning(
            "EDUSMART_ENVIRONMENT is development: emails with their links are written to this log."
            " Set it to production before any real school uses the app."
        )
    monitoring.forget()
    tasks = [
        asyncio.create_task(worker.run_forever()),
        asyncio.create_task(ai_worker.run_forever()),
        asyncio.create_task(monitoring.run_forever()),
    ]
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await engine.dispose()


app = FastAPI(
    title="EduSmart AI",
    lifespan=lifespan,
    # The list of addresses helps developers, and also anyone looking for a way in.
    openapi_url=None if settings.environment == "production" else "/openapi.json",
)
app.add_middleware(Guard)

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
    export,
    guide,
):
    api.include_router(module.router)


@api.get("/health", tags=["health"])
async def check_health(response: Response) -> dict[str, bool]:
    """For an uptime service. Answers 503 when a part is not working."""
    parts = await monitoring.check_health()
    if not all(parts.values()):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return parts


app.include_router(api)


@app.get("/health")
async def health() -> dict[str, str]:
    """For the hosting, which restarts the process when this does not answer. A restart does not
    repair the database or the mail server, so they are not checked here."""
    return {"status": "ok"}
