"""Months, holidays and attendance totals, shared by staff and parent screens."""

import uuid
from calendar import monthrange
from collections import Counter
from collections.abc import Iterable
from datetime import date, timedelta
from typing import Annotated, NamedTuple

from fastapi import Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AttendanceStatus, Holiday, HolidayClass
from app.schemas import AttendanceTotals

# Without a month, the current one in the school's timezone is used.
MonthQuery = Annotated[str | None, Query(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")]


class Month(NamedTuple):
    name: str
    first: date
    last: date

    @classmethod
    def parse(cls, name: str | None, today: date) -> "Month":
        name = name or f"{today:%Y-%m}"
        year, month = map(int, name.split("-"))
        return cls(name, date(year, month, 1), date(year, month, monthrange(year, month)[1]))


class HolidayCalendar:
    def __init__(self, first: date, last: date) -> None:
        self._first = first
        self._last = last
        # The class is None for whole-school holidays.
        self._names: dict[tuple[date, uuid.UUID | None], str] = {}

    @classmethod
    async def load(
        cls, db: AsyncSession, school_id: uuid.UUID, first: date, last: date
    ) -> "HolidayCalendar":
        calendar = cls(first, last)
        rows = await db.execute(
            select(Holiday, HolidayClass.class_id)
            .outerjoin(HolidayClass, HolidayClass.holiday_id == Holiday.id)
            .where(
                Holiday.school_id == school_id, Holiday.starts_on <= last, Holiday.ends_on >= first
            )
            .order_by(Holiday.name, Holiday.id)
        )
        for holiday, class_id in rows:
            if class_id is not None or holiday.whole_school:
                calendar._add(holiday, class_id)
        return calendar

    def _add(self, holiday: Holiday, class_id: uuid.UUID | None) -> None:
        day = max(holiday.starts_on, self._first)
        while day <= min(holiday.ends_on, self._last):
            self._names.setdefault((day, class_id), holiday.name)
            day += timedelta(days=1)

    def name(self, day: date, class_id: uuid.UUID) -> str | None:
        return self._names.get((day, None)) or self._names.get((day, class_id))


def totals(statuses: Iterable[str]) -> AttendanceTotals:
    """Late counts as attended. Days without a record do not count at all."""
    count = Counter(statuses)
    present, absent, late = (
        count[status]
        for status in (AttendanceStatus.PRESENT, AttendanceStatus.ABSENT, AttendanceStatus.LATE)
    )
    marked = present + absent + late
    return AttendanceTotals(
        present=present,
        absent=absent,
        late=late,
        percentage=round(100 * (present + late) / marked, 1) if marked else None,
    )
