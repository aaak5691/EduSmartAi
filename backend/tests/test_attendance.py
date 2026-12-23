"""US-3.1 to US-3.6 holidays, daily attendance, summaries and the parent calendar."""

import asyncio
import csv
import io
from datetime import date, timedelta
from typing import Any

import pytest

from app.routers import attendance, mine
from tests.conftest import (
    GUARDIAN,
    Person,
    Records,
    SchoolFixture,
    World,
    call,
    link_token,
    new_client,
    set_up_records,
)

TODAY = date(2026, 9, 15)
YESTERDAY = TODAY - timedelta(days=1)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (attendance, mine):
        monkeypatch.setattr(module, "school_today", lambda school: TODAY)


@pytest.fixture
async def school(world: World) -> SchoolFixture:
    return await world.make_school()


@pytest.fixture
async def records(school: SchoolFixture) -> Records:
    return await set_up_records(school)


@pytest.fixture
async def teacher(world: World, school: SchoolFixture, records: Records) -> Person:
    member = await world.hire(school, "teacher")
    await records.assign(member)
    return member


def day_path(section: str) -> str:
    return f"/attendance/sections/{section}/day"


def body(day: date, reason: str = "", **statuses: str) -> dict[str, Any]:
    return {
        "day": str(day),
        "marks": [{"student_id": key, "status": value} for key, value in statuses.items()],
        "reason": reason,
    }


async def mark(records: Records, day: date, **statuses: str) -> None:
    await call(
        records.client,
        "PUT",
        day_path(records.section),
        **body(day, "From the paper register", **statuses),
    )


async def add_holiday(records: Records, first: date, last: date, *classes: str) -> None:
    await call(
        records.client,
        "POST",
        "/attendance/holidays",
        name="Festival",
        starts_on=str(first),
        ends_on=str(last),
        class_ids=list(classes),
    )


async def log(records: Records, action: str) -> list[dict[str, Any]]:
    events = await call(records.client, "GET", "/audit-events?limit=100")
    return [event["details"] for event in events if event["action"] == action]


# US-3.1


async def test_attendance_cannot_be_marked_on_a_holiday(
    records: Records, teacher: Person
) -> None:
    student = await records.add_student("1")
    await add_holiday(records, YESTERDAY, TODAY)
    sheet = await call(teacher.client, "GET", day_path(records.section))
    assert (sheet["holiday"], sheet["can_edit"]) == ("Festival", False)
    path = day_path(records.section)
    for client in (teacher.client, records.client):
        refused = await client.put(path, json=body(TODAY, "x", **{student: "present"}))
        assert refused.status_code == 409
        assert "holiday" in refused.json()["detail"]

    [holiday] = await call(records.client, "GET", "/attendance/holidays")
    assert (holiday["whole_school"], holiday["classes"]) == (True, [])
    await call(records.client, "DELETE", f"/attendance/holidays/{holiday['id']}")
    await call(teacher.client, "PUT", path, **body(TODAY, **{student: "present"}))


async def test_a_holiday_can_be_for_chosen_classes(records: Records) -> None:
    other_class = await call(records.client, "POST", "/academics/classes", name="Class 6")
    other = await call(
        records.client,
        "POST",
        "/academics/sections",
        academic_year_id=records.year,
        class_id=other_class["id"],
        name="A",
    )
    await add_holiday(records, TODAY, TODAY, other_class["id"])
    [holiday] = await call(records.client, "GET", "/attendance/holidays")
    assert (holiday["whole_school"], holiday["classes"]) == (False, ["Class 6"])
    assert (await call(records.client, "GET", day_path(other["id"])))["holiday"] == "Festival"
    assert (await call(records.client, "GET", day_path(records.section)))["holiday"] is None


async def test_a_holiday_must_end_after_it_starts(records: Records) -> None:
    holiday = {"name": "x", "starts_on": str(TODAY), "ends_on": str(YESTERDAY)}
    response = await records.client.post("/attendance/holidays", json=holiday)
    assert response.status_code == 422


# US-3.2


async def test_a_teacher_marks_the_day_and_saving_twice_keeps_one_record(
    records: Records, teacher: Person
) -> None:
    first, second = await records.add_student("1"), await records.add_student("2")
    path = day_path(records.section)
    sheet = await call(teacher.client, "GET", path)
    assert (sheet["day"], sheet["can_edit"], sheet["saved_at"]) == (str(TODAY), True, None)
    assert [student["status"] for student in sheet["students"]] == [None, None]

    marks = body(TODAY, **{first: "present", second: "absent"})
    await asyncio.gather(*(call(teacher.client, "PUT", path, **marks) for _ in range(4)))
    sheet = await call(teacher.client, "GET", path)
    assert [student["status"] for student in sheet["students"]] == ["present", "absent"]
    assert sheet["saved_by_email"] == teacher.email
    assert await log(records, "attendance.marked") == [
        {"section": "Class 5 A", "day": str(TODAY), "present": 1, "absent": 1, "late": 0}
    ]
    assert await log(records, "attendance.corrected") == []


async def test_only_assigned_sections_can_be_marked(
    world: World, school: SchoolFixture, records: Records, teacher: Person
) -> None:
    other = await records.add_section("B")
    student = await records.add_student("1", section_id=other)
    theirs = await set_up_records(await world.make_school())
    their_student = await theirs.add_student("1")
    for client, section, person in (
        (teacher.client, other, student),
        (teacher.client, theirs.section, their_student),
        (records.client, theirs.section, their_student),
    ):
        path = day_path(section)
        assert (await client.get(path)).status_code == 404
        saved = await client.put(path, json=body(TODAY, "x", **{person: "absent"}))
        assert saved.status_code == 404
        month = f"/attendance/sections/{section}/month"
        assert (await client.get(month)).status_code == 404
        assert (await client.get(f"{month}/export")).status_code == 404


async def test_other_roles_cannot_open_attendance(
    world: World, school: SchoolFixture, records: Records, teacher: Person
) -> None:
    accountant = await world.hire(school, "accountant")
    month = f"/attendance/sections/{records.section}/month"
    for path in (day_path(records.section), month, "/attendance/today"):
        assert (await accountant.client.get(path)).status_code == 403
    for path in ("/attendance/today", "/attendance/holidays", "/attendance/settings"):
        assert (await teacher.client.get(path)).status_code == 403
    changed = await teacher.client.put("/attendance/settings", json={"threshold": 10})
    assert changed.status_code == 403


async def test_the_whole_section_must_be_sent(records: Records, teacher: Person) -> None:
    first = await records.add_student("1")
    path = day_path(records.section)
    other = await records.add_student("2", section_id=await records.add_section("B"))
    late_joiner = await records.add_student("3")
    for students in ([first], [first, late_joiner, other]):
        marks = body(TODAY, **dict.fromkeys(students, "present"))
        assert (await teacher.client.put(path, json=marks)).status_code == 409
    twice = body(TODAY, **{first: "present", late_joiner: "present"})
    twice["marks"].append(twice["marks"][0])
    assert (await teacher.client.put(path, json=twice)).status_code == 409
    assert (await call(teacher.client, "GET", path))["saved_at"] is None


@pytest.mark.parametrize("day", [TODAY + timedelta(days=1), date(2026, 3, 31)])
async def test_days_that_cannot_be_marked(records: Records, day: date) -> None:
    student = await records.add_student("1")
    response = await records.client.put(
        day_path(records.section), json=body(day, "x", **{student: "present"})
    )
    assert response.status_code == 409


async def test_a_student_who_moves_section_has_one_record_that_day(records: Records) -> None:
    moving, staying = await records.add_student("1"), await records.add_student("2")
    other = await records.add_section("B")
    await mark(records, TODAY, **{moving: "late", staying: "present"})
    await call(records.client, "PUT", f"/students/{moving}/section", section_id=other)
    assert (await call(records.client, "GET", day_path(other)))["students"] == []
    old = await call(records.client, "GET", day_path(records.section))
    assert [student["status"] for student in old["students"]] == ["late", "present"]
    month = await call(records.client, "GET", f"/attendance/sections/{other}/month")
    assert [(s["id"], s["late"]) for s in month["students"]] == [(moving, 1)]


# US-3.3


async def test_teachers_correct_today_and_admins_earlier_days_with_a_reason(
    records: Records, teacher: Person
) -> None:
    student = await records.add_student("ADM-1")
    path = day_path(records.section)
    await call(teacher.client, "PUT", path, **body(TODAY, **{student: "absent"}))
    await call(teacher.client, "PUT", path, **body(TODAY, **{student: "late"}))
    assert await log(records, "attendance.corrected") == [
        {"admission_number": "ADM-1", "day": str(TODAY), "from": "absent", "to": "late"}
    ]

    await mark(records, YESTERDAY, **{student: "absent"})
    earlier = await call(teacher.client, "GET", f"{path}?day={YESTERDAY}")
    assert (earlier["can_edit"], earlier["students"][0]["status"]) == (False, "absent")
    fix = body(YESTERDAY, "Was at the sports meet", **{student: "present"})
    assert (await teacher.client.put(path, json=fix)).status_code == 409
    no_reason = await records.client.put(path, json=fix | {"reason": "  "})
    assert no_reason.status_code == 409
    await call(records.client, "PUT", path, **fix)
    assert (await log(records, "attendance.corrected"))[0] == {
        "admission_number": "ADM-1",
        "day": str(YESTERDAY),
        "from": "absent",
        "to": "present",
        "reason": "Was at the sports meet",
    }


# US-3.4


async def test_admin_sees_unmarked_sections_and_their_teachers(
    records: Records, teacher: Person
) -> None:
    student = await records.add_student("1")
    await records.add_section("Empty")
    path = "/attendance/today"
    assert await call(records.client, "GET", path) == {
        "day": str(TODAY),
        "marked": 0,
        "on_holiday": 0,
        "unmarked": [
            {"id": records.section, "section": "Class 5 A", "teachers": ["Test teacher"]}
        ],
    }
    await mark(records, YESTERDAY, **{student: "present"})
    assert len((await call(records.client, "GET", path))["unmarked"]) == 1
    await mark(records, TODAY, **{student: "present"})
    overview = await call(records.client, "GET", path)
    assert (overview["marked"], overview["unmarked"]) == (1, [])
    await add_holiday(records, TODAY, TODAY)
    overview = await call(records.client, "GET", path)
    assert (overview["marked"], overview["on_holiday"], overview["unmarked"]) == (0, 1, [])


# US-3.5


async def test_monthly_summary_and_threshold(records: Records, teacher: Person) -> None:
    often, rarely = await records.add_student("1"), await records.add_student("2")
    await records.add_student("3", section_id=await records.add_section("B"))
    days = [date(2026, 9, number) for number in (1, 2, 3, 4)]
    for day, status in zip(days, ("present", "late", "present", "absent"), strict=True):
        await mark(records, day, **{often: status, rarely: "absent"})
    await mark(records, date(2026, 8, 31), **{often: "absent", rarely: "present"})
    path = f"/attendance/sections/{records.section}/month"
    summary = await call(teacher.client, "GET", path)
    assert (summary["month"], summary["threshold"]) == ("2026-09", 75)
    columns = ("present", "absent", "late", "percentage", "below_threshold")
    assert [[student[key] for key in columns] for student in summary["students"]] == [
        [2, 1, 1, 75.0, False],
        [0, 4, 0, 0.0, True],
    ]

    await call(records.client, "PUT", "/attendance/settings", threshold=80)
    # A holiday added afterwards takes the day out of the count.
    await add_holiday(records, days[0], days[0])
    summary = await call(teacher.client, "GET", f"{path}?month=2026-09")
    assert [[student[key] for key in columns] for student in summary["students"]] == [
        [1, 1, 1, 66.7, True],
        [0, 3, 0, 0.0, True],
    ]
    empty = await call(teacher.client, "GET", f"{path}?month=2026-07")
    assert [s["percentage"] for s in empty["students"]] == [None, None]
    assert not any(student["below_threshold"] for student in empty["students"])
    assert (await teacher.client.get(f"{path}?month=2026-13")).status_code == 422
    too_high = await records.client.put("/attendance/settings", json={"threshold": 101})
    assert too_high.status_code == 422


async def test_the_export_matches_and_is_safe_in_a_spreadsheet(records: Records) -> None:
    student = await records.add_student("1", full_name="=HYPERLINK(1)")
    await mark(records, TODAY, **{student: "late"})
    response = await records.client.get(f"/attendance/sections/{records.section}/month/export")
    assert "attendance-2026-09.csv" in response.headers["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows[1:] == [["1", "'=HYPERLINK(1)", "0", "0", "1", "100.0", "no"]]


# US-3.6


async def test_a_parent_sees_their_childs_month(
    world: World, records: Records, teacher: Person
) -> None:
    guardian = GUARDIAN | {"email": f"p{records.year[:8]}@example.com"}
    child = await records.add_student("1", guardians=[guardian])
    stranger = await records.add_student("2", guardians=[GUARDIAN | {"full_name": "Other"}])
    [linked] = (await records.student(child))["guardians"]
    await call(records.client, "POST", f"/students/{child}/guardians/{linked['id']}/invite")
    parent = Person(guardian["email"], new_client())
    await parent.accept(link_token(world.outbox[-1][1]))
    await parent.sign_in()

    for number, status in ((1, "present"), (2, "late"), (3, "absent"), (4, "present")):
        day = date(2026, 9, number)
        await mark(records, day, **{child: status, stranger: "present"})
    await add_holiday(records, date(2026, 9, 4), date(2026, 9, 5), records.class_id)
    path = f"/my/children/{child}/attendance"
    month = await call(parent.client, "GET", path)
    assert [(day["day"][-2:], day["status"], day["holiday"]) for day in month["days"]] == [
        ("01", "present", None),
        ("02", "late", None),
        ("03", "absent", None),
        ("04", "holiday", "Festival"),
        ("05", "holiday", "Festival"),
    ]
    assert [month[key] for key in ("present", "absent", "late", "percentage")] == [1, 1, 1, 66.7]
    assert (await call(parent.client, "GET", f"{path}?month=2026-08"))["days"] == []

    not_mine = f"/my/children/{stranger}/attendance"
    assert (await parent.client.get(not_mine)).status_code == 404
    for client in (teacher.client, records.client, world.platform.client):
        assert (await client.get(path)).status_code == 404
    assert (await parent.client.get(day_path(records.section))).status_code == 403


async def test_moving_up_leaves_last_years_attendance_alone(records: Records) -> None:
    student = await records.add_student("1")
    await mark(records, YESTERDAY, **{student: "late"})
    path = f"/attendance/sections/{records.section}/month?month=2026-09"
    before = await call(records.client, "GET", path)
    year = await call(
        records.client,
        "POST",
        "/academics/years",
        name="2027-28",
        starts_on="2027-04-01",
        ends_on="2028-03-31",
    )
    move = {
        "from_section_id": records.section,
        "to_section_id": await records.add_section("A", year["id"]),
        "student_ids": [student],
    }
    await call(records.client, "POST", "/promotions", **move)
    await call(records.client, "POST", f"/academics/years/{year['id']}/make-current")
    assert await call(records.client, "GET", path) == before
