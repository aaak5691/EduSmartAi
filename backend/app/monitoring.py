"""Notices trouble and emails the platform owner (US-7.2).

Counted in memory, so each API process reports what it saw itself. An app that is down cannot
report that. An uptime service must watch /api/v1/health for it, see docs/operations.md.
"""

import asyncio
import enum
import logging
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, text

from app import mailer
from app.config import settings
from app.database import engine, session_factory, set_context
from app.models import MaintenanceKind, MaintenanceRun
from app.security import now

logger = logging.getLogger("uvicorn.error")

CHECK_SECONDS = 60
LISTED = 10


class Trouble(enum.StrEnum):
    ERROR = "error"
    WORK = "work"
    EMAIL = "email"
    AI = "ai"
    BACKUP = "backup"
    RESTORE_TEST = "restore_test"


@dataclass(frozen=True)
class Rule:
    """Sends an alert when it happened this often in this time, then stays quiet for a while."""

    title: str
    times: int
    within: timedelta
    quiet: timedelta


RULES = {
    Trouble.ERROR: Rule("Errors in the app", 5, timedelta(minutes=10), timedelta(hours=1)),
    Trouble.WORK: Rule("Background work failed", 1, timedelta(hours=1), timedelta(hours=1)),
    Trouble.EMAIL: Rule("Emails could not be sent", 1, timedelta(days=1), timedelta(days=1)),
    # One request is tried five times in its first 20 minutes.
    Trouble.AI: Rule("The AI service is not answering", 5, timedelta(hours=1), timedelta(hours=6)),
}

# A daily backup and a monthly restore test, with some time to spare.
OVERDUE_AFTER = {
    MaintenanceKind.BACKUP: timedelta(hours=26),
    MaintenanceKind.RESTORE_TEST: timedelta(days=32),
}
OVERDUE_TITLES = {
    MaintenanceKind.BACKUP: "No backup in the last day",
    MaintenanceKind.RESTORE_TEST: "No restore test in the last month",
}

# Both workers look for work every 20 seconds. Longer silence than this means one is stuck.
SILENCE = timedelta(minutes=10)
MAIL_FAILURES = 3

_events: dict[Trouble, deque[tuple[datetime, str]]] = {kind: deque(maxlen=1000) for kind in RULES}
_quiet_until: dict[str, datetime] = {}
_beats: dict[str, datetime] = {}


def note(kind: Trouble, what: str) -> None:
    """`what` goes into an email, so it must not name a person."""
    _events[kind].append((now(), what))


def beat(worker: str) -> None:
    _beats[worker] = now()


def forget() -> None:
    """At the start, and between tests."""
    _quiet_until.clear()
    _beats.clear()
    for events in _events.values():
        events.clear()


async def check_health() -> dict[str, bool]:
    """Whether each part works."""
    try:
        async with asyncio.timeout(5):
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        database = True
    except Exception:
        database = False
    return {
        "database": database,
        "background_work": all(beat > now() - SILENCE for beat in _beats.values()),
        "email": mailer.failures_in_a_row < MAIL_FAILURES,
    }


async def last_runs() -> dict[MaintenanceKind, datetime]:
    async with session_factory() as db:
        await set_context(db, "platform")
        rows = await db.execute(
            select(MaintenanceRun.kind, func.max(MaintenanceRun.finished_at)).group_by(
                MaintenanceRun.kind
            )
        )
        return {MaintenanceKind(kind): finished_at for kind, finished_at in rows}


def is_overdue(kind: MaintenanceKind, last: datetime | None) -> bool:
    return last is None or last < now() - OVERDUE_AFTER[kind]


async def run_forever() -> None:
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        try:
            await check_once()
        except Exception:
            logger.exception("The app could not be checked. It is tried again shortly.")


async def check_once() -> None:
    for kind, rule in RULES.items():
        events = [what for at, what in _events[kind] if at > now() - rule.within]
        if len(events) < rule.times:
            continue
        kinds = Counter(events).most_common()
        counted = "\n".join(f"{times} x {what}" for what, times in kinds[:LISTED])
        if len(kinds) > LISTED:
            counted += f"\nand {len(kinds) - LISTED} more like these"
        if await _alert(kind, rule.title, counted, rule.quiet):
            _events[kind].clear()
    if settings.environment == "production":
        last = await last_runs()
        for overdue, title in OVERDUE_TITLES.items():
            if is_overdue(overdue, last.get(overdue)):
                at = last.get(overdue)
                await _alert(
                    overdue,
                    title,
                    f"The last one finished at {at:%Y-%m-%d %H:%M} UTC." if at else "None yet.",
                    timedelta(days=1),
                )


async def _alert(kind: str, title: str, details: str, quiet: timedelta) -> bool:
    if _quiet_until.get(kind, now()) > now():
        return False
    logger.warning("%s\n%s", title, details)
    if settings.alert_email and not await mailer.send_email(
        settings.alert_email,
        f"EduSmart AI: {title}",
        f"{details}\n\nThe API log has more about it. Hours until the next email about this,"
        f" if it goes on: {quiet // timedelta(hours=1)}.\n{settings.app_url}",
    ):
        return False  # Tried again at the next check.
    _quiet_until[kind] = now() + quiet
    return True
