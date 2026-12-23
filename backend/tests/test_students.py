"""US-2.3 students, US-2.5 consent, US-2.6 moving up, US-2.7 parents."""

import uuid
from datetime import date, timedelta
from typing import Any

import pytest

from app import cli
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

NEXT_YEAR = {"name": "2027-28", "starts_on": "2027-04-01", "ends_on": "2028-03-31"}


@pytest.fixture
async def school(world: World) -> SchoolFixture:
    return await world.make_school()


@pytest.fixture
async def records(school: SchoolFixture) -> Records:
    return await set_up_records(school)


def draft(records: Records, **changes: Any) -> dict[str, Any]:
    return {
        "admission_number": "1",
        "full_name": "Ravi Rao",
        "date_of_birth": "2015-06-01",
        "section_id": records.section,
        "guardians": [GUARDIAN],
    } | changes


async def test_admin_adds_a_student(records: Records) -> None:
    student = await records.student(await records.add_student("A/1", full_name=" Ravi   Rao "))
    assert student["full_name"] == "Ravi Rao"
    assert (student["class_name"], student["section_name"]) == ("Class 5", "A")
    [guardian] = student["guardians"]
    assert (guardian["phone"], guardian["access"]) == ("9876543210", "none")


@pytest.mark.parametrize(
    "changes",
    [
        {"date_of_birth": None},
        {"date_of_birth": "2999-01-01"},
        {"admission_number": " "},
        {"guardians": []},
        {"guardians": [GUARDIAN | {"phone": None}]},
        {"guardians": [GUARDIAN | {"phone": "12"}]},
    ],
)
async def test_required_details(records: Records, changes: dict[str, Any]) -> None:
    response = await records.client.post("/students", json=draft(records, **changes))
    assert response.status_code == 422


async def test_admission_number_is_unique_in_one_school_only(
    world: World, records: Records
) -> None:
    first = await records.add_student("1")
    second = await records.add_student("2")
    taken = await records.client.post("/students", json=draft(records))
    assert taken.status_code == 409
    details = {"admission_number": "1", "full_name": "X", "date_of_birth": "2015-06-01"}
    renamed = await records.client.put(f"/students/{second}", json=details)
    assert renamed.status_code == 409
    await call(records.client, "PUT", f"/students/{first}", **details)
    await (await set_up_records(await world.make_school())).add_student("1")


async def test_same_name_and_birth_date_gives_a_warning(records: Records) -> None:
    await records.add_student("1", full_name="Ravi Rao")
    twin = draft(records, admission_number="2", full_name="ravi rao")
    warned = await records.client.post("/students", json=twin)
    assert warned.status_code == 409
    assert warned.json()["detail"]["code"] == "possible_duplicate"
    assert "admission number 1" in warned.json()["detail"]["message"]
    await call(records.client, "POST", "/students", **twin, allow_duplicate=True)


async def test_search_filter_and_pages(records: Records) -> None:
    other = await records.add_section("B")
    await records.add_student("10", full_name="Asha 100%")
    await records.add_student("20", full_name="Bala", section_id=other)
    await records.add_student("30", full_name="Chitra")

    async def names(**params: Any) -> list[str]:
        response = await records.client.get("/students", params=params)
        return [student["full_name"] for student in response.json()["students"]]

    assert await names() == ["Asha 100%", "Bala", "Chitra"]
    assert await names(search="%") == ["Asha 100%"]
    assert await names(search="20") == ["Bala"]
    assert await names(section_id=other) == ["Bala"]
    assert await names(offset=1, limit=1) == ["Bala"]
    assert (await call(records.client, "GET", "/students?limit=1"))["total"] == 3


async def test_brothers_and_sisters_share_a_guardian(records: Records) -> None:
    first = await records.student(await records.add_student("1"))
    second = await records.student(await records.add_student("2"))
    assert first["guardians"][0]["id"] == second["guardians"][0]["id"]
    third = await records.add_student("3", guardians=[GUARDIAN | {"full_name": "Someone Else"}])
    assert (await records.student(third))["guardians"][0]["id"] != first["guardians"][0]["id"]


async def test_a_student_always_keeps_a_way_to_reach_a_guardian(records: Records) -> None:
    student = await records.add_student("1")
    path = f"/students/{student}/guardians"
    [mother] = (await records.student(student))["guardians"]
    father = GUARDIAN | {"full_name": "Hari Rao", "relationship": "Father", "phone": None}
    await call(records.client, "POST", path, **father)
    assert (await records.client.delete(f"{path}/{mother['id']}")).status_code == 409
    unreachable = await records.client.put(
        f"{path}/{mother['id']}", json=GUARDIAN | {"phone": None}
    )
    assert unreachable.status_code == 409
    assert len((await records.student(student))["guardians"]) == 2


async def test_changing_section_this_year(records: Records) -> None:
    other = await records.add_section("B")
    student = await records.add_student("1")
    await call(records.client, "PUT", f"/students/{student}/section", section_id=other)
    detail = await records.student(student)
    assert detail["section_name"] == "B"
    assert len(detail["enrolments"]) == 1


async def test_accountant_reads_students_but_changes_nothing(
    world: World, school: SchoolFixture, records: Records
) -> None:
    student = await records.add_student("1")
    client = (await world.hire(school, "accountant")).client
    assert (await client.get(f"/students/{student}")).status_code == 200
    assert (await client.get("/students")).json()["total"] == 1
    refused = [
        await client.post("/students", json=draft(records)),
        await client.post("/students/import/check", content="x"),
        await client.post("/students/import", content="x"),
        await client.delete(f"/students/{student}/guardians/{uuid.uuid4()}"),
    ]
    assert [response.status_code for response in refused] == [403] * 4


async def test_platform_admin_cannot_read_students(world: World, records: Records) -> None:
    student = await records.add_student("1")
    for path in ("/students", f"/students/{student}", "/academics"):
        assert (await world.platform.client.get(path)).status_code == 403


# US-2.5


async def test_consent_is_kept_and_withdrawal_is_a_new_entry(
    school: SchoolFixture, records: Records
) -> None:
    student = await records.add_student("1")
    [guardian] = (await records.student(student))["guardians"]
    path = f"/students/{student}/consents"
    consent = {
        "guardian_id": guardian["id"],
        "purpose": "Photos",
        "version": "2026-1",
        "decided_on": "2026-06-01",
    }
    await call(records.client, "POST", path, **consent)
    assert (await records.client.post(path, json=consent)).status_code == 409
    [given] = (await records.student(student))["consents"]
    assert given["can_withdraw"]
    assert given["recorded_by_email"] == school.admin.email

    withdraw = f"{path}/{given['id']}/withdraw"
    early = await records.client.post(withdraw, json={"decided_on": "2026-05-01"})
    assert early.status_code == 409
    await call(records.client, "POST", withdraw, decided_on="2026-07-01")
    again = await records.client.post(withdraw, json={"decided_on": "2026-07-01"})
    assert again.status_code == 409

    history = (await records.student(student))["consents"]
    assert history[1] == given | {"can_withdraw": False}
    assert (history[0]["action"], history[0]["version"]) == ("withdrawn", "2026-1")
    await call(records.client, "POST", path, **consent)


async def test_consent_cannot_be_dated_in_the_future(records: Records) -> None:
    student = await records.add_student("1")
    [guardian] = (await records.student(student))["guardians"]
    response = await records.client.post(
        f"/students/{student}/consents",
        json={
            "guardian_id": guardian["id"],
            "purpose": "Photos",
            "version": "1",
            "decided_on": str(date.today() + timedelta(days=3)),
        },
    )
    assert response.status_code == 409


# US-2.6


async def test_moving_up_adds_an_enrolment_and_keeps_the_old_one(records: Records) -> None:
    moving, staying = await records.add_student("1"), await records.add_student("2")
    year = await call(records.client, "POST", "/academics/years", **NEXT_YEAR)
    target = await records.add_section("A", year["id"])
    before = (await records.student(moving))["enrolments"]

    move = {
        "from_section_id": records.section,
        "to_section_id": target,
        "student_ids": [moving],
    }
    assert await call(records.client, "POST", "/promotions", **move) == {
        "moved": 1,
        "already_enrolled": 0,
    }
    move["student_ids"] = [moving, staying]
    assert await call(records.client, "POST", "/promotions", **move) == {
        "moved": 1,
        "already_enrolled": 1,
    }
    enrolments = (await records.student(moving))["enrolments"]
    assert [e["year"] for e in enrolments] == ["2027-28", "2026-27"]
    assert enrolments[1:] == before

    # Once the new year is current, the old one can no longer be edited.
    await call(records.client, "POST", f"/academics/years/{year['id']}/make-current")
    late = await records.client.put(
        f"/students/{moving}/section", json={"section_id": records.section}
    )
    assert late.status_code == 409
    backwards = {
        "from_section_id": target,
        "to_section_id": records.section,
        "student_ids": [moving],
    }
    assert (await records.client.post("/promotions", json=backwards)).status_code == 409


async def test_moving_up_needs_a_later_year_and_students_from_that_section(
    records: Records,
) -> None:
    other = await records.add_section("B")
    student = await records.add_student("1")
    same_year = {
        "from_section_id": records.section,
        "to_section_id": other,
        "student_ids": [student],
    }
    assert (await records.client.post("/promotions", json=same_year)).status_code == 409
    year = await call(records.client, "POST", "/academics/years", **NEXT_YEAR)
    wrong_section = {
        "from_section_id": other,
        "to_section_id": await records.add_section("A", year["id"]),
        "student_ids": [student],
    }
    assert (await records.client.post("/promotions", json=wrong_section)).status_code == 409


# US-2.7


async def invite_parent(world: World, records: Records, student: str) -> Person:
    [guardian] = (await records.student(student))["guardians"]
    await call(
        records.client, "POST", f"/students/{student}/guardians/{guardian['id']}/invite"
    )
    parent = Person(guardian["email"], new_client())
    await parent.accept(link_token(world.outbox[-1][1]))
    await parent.sign_in()
    return parent


def guardian_with_email() -> dict[str, Any]:
    return GUARDIAN | {"email": f"parent-{uuid.uuid4().hex[:8]}@example.com"}


async def children(parent: Person) -> list[str]:
    listed = await call(parent.client, "GET", "/my/children")
    return [child["admission_number"] for child in listed]


async def test_parent_sees_both_children_and_no_one_else(world: World, records: Records) -> None:
    guardian = guardian_with_email()
    first = await records.add_student("1", guardians=[guardian])
    await records.add_student("2", guardians=[guardian])
    stranger = await records.add_student("3", guardians=[GUARDIAN | {"full_name": "Other"}])
    parent = await invite_parent(world, records, first)
    me = await call(parent.client, "GET", "/auth/me")
    assert (me["role"], me["permissions"], me["has_children"]) == ("parent", [], True)
    assert await children(parent) == ["1", "2"]
    [child, _] = await call(parent.client, "GET", "/my/children")
    assert (child["class_name"], child["section_name"], child["year"]) == (
        "Class 5",
        "A",
        "2026-27",
    )
    for path in (
        "/students",
        f"/students/{first}",
        f"/students/{stranger}",
        "/academics",
        "/my/sections",
        f"/my/sections/{records.section}/students",
        "/staff",
        "/audit-events",
    ):
        assert (await parent.client.get(path)).status_code == 403, path

    # A child added later under the same address appears without another invite.
    await records.add_student("4", guardians=[guardian])
    assert await children(parent) == ["1", "2", "4"]


async def test_unlinking_and_stopping_access_apply_at_once(
    world: World, records: Records
) -> None:
    guardian = guardian_with_email()
    first = await records.add_student("1", guardians=[guardian, GUARDIAN | {"full_name": "B"}])
    second = await records.add_student("2", guardians=[guardian])
    parent = await invite_parent(world, records, second)
    [linked] = (await records.student(second))["guardians"]
    await call(records.client, "DELETE", f"/students/{first}/guardians/{linked['id']}")
    assert await children(parent) == ["2"]
    await call(records.client, "DELETE", f"/students/{second}/guardians/{linked['id']}/access")
    assert (await parent.client.get("/my/children")).status_code == 401
    assert (await records.student(second))["guardians"][0]["access"] == "none"


async def test_unlinking_the_last_child_closes_the_account(
    world: World, records: Records
) -> None:
    student = await records.add_student("1", guardians=[guardian_with_email()])
    parent = await invite_parent(world, records, student)
    [linked] = (await records.student(student))["guardians"]
    path = f"/students/{student}/guardians"
    await call(records.client, "POST", path, **GUARDIAN | {"full_name": "B", "phone": "5550100"})
    await call(records.client, "DELETE", f"{path}/{linked['id']}")
    assert (await parent.client.get("/auth/me")).status_code == 401


async def test_a_changed_email_does_not_keep_the_old_account(
    world: World, records: Records
) -> None:
    student = await records.add_student("1", guardians=[guardian_with_email()])
    parent = await invite_parent(world, records, student)
    [linked] = (await records.student(student))["guardians"]
    path = f"/students/{student}/guardians/{linked['id']}"
    await call(records.client, "PUT", path, **guardian_with_email())
    assert (await parent.client.get("/my/children")).status_code == 401


async def test_an_unused_invite_stops_with_the_access(world: World, records: Records) -> None:
    student = await records.add_student("1", guardians=[guardian_with_email()])
    [guardian] = (await records.student(student))["guardians"]
    path = f"/students/{student}/guardians/{guardian['id']}"
    await call(records.client, "POST", f"{path}/invite")
    token = link_token(world.outbox[-1][1])
    assert (await records.student(student))["guardians"][0]["access"] == "invited"
    await call(records.client, "DELETE", f"{path}/access")
    async with new_client() as client:
        response = await client.post("/auth/invites/lookup", json={"token": token})
        assert response.status_code == 400


async def test_an_invite_needs_an_email(records: Records) -> None:
    student = await records.add_student("1")
    [guardian] = (await records.student(student))["guardians"]
    response = await records.client.post(
        f"/students/{student}/guardians/{guardian['id']}/invite"
    )
    assert response.status_code == 409


async def test_a_teacher_can_also_be_a_parent(
    world: World, school: SchoolFixture, records: Records
) -> None:
    teacher = await world.hire(school, "teacher")
    student = await records.add_student("1", guardians=[GUARDIAN | {"email": teacher.email}])
    await records.add_student("2", guardians=[GUARDIAN | {"full_name": "Other"}])
    [guardian] = (await records.student(student))["guardians"]
    path = f"/students/{student}/guardians/{guardian['id']}"
    sent = len(world.outbox)
    await call(records.client, "POST", f"{path}/invite")
    assert len(world.outbox) == sent, "someone with an account needs no link"
    assert await children(teacher) == ["1"]
    assert (await call(teacher.client, "GET", "/auth/me"))["role"] == "teacher"

    # Leaving the staff keeps the child. Stopping parent access then closes the account.
    await call(records.client, "DELETE", f"/staff/{await records.staff_id(teacher.email)}")
    assert (await call(teacher.client, "GET", "/auth/me"))["role"] == "parent"
    assert await children(teacher) == ["1"]
    await call(records.client, "DELETE", f"{path}/access")
    assert (await teacher.client.get("/auth/me")).status_code == 401


async def test_a_parent_can_join_the_staff(world: World, records: Records) -> None:
    student = await records.add_student("1", guardians=[guardian_with_email()])
    parent = await invite_parent(world, records, student)
    staff = await call(records.client, "GET", "/staff")
    assert parent.email not in {member["email"] for member in staff}
    await call(
        records.client, "POST", "/staff", full_name="Meena", email=parent.email, role="teacher"
    )
    assert (await call(parent.client, "GET", "/auth/me"))["role"] == "teacher"
    assert await children(parent) == ["1"]


async def test_a_parent_in_two_schools_sees_one_school_at_a_time(
    world: World, records: Records
) -> None:
    other_school = await world.make_school()
    other = await set_up_records(other_school)
    guardian = guardian_with_email()
    parent = await invite_parent(
        world, records, await records.add_student("1", guardians=[guardian])
    )
    child = await other.add_student("9", guardians=[guardian])
    assert await children(parent) == ["1"]
    [linked] = (await other.student(child))["guardians"]
    await call(other.client, "POST", f"/students/{child}/guardians/{linked['id']}/invite")
    await parent.client.post(
        "/auth/invites/accept", json={"token": link_token(world.outbox[-1][1])}
    )
    await call(parent.client, "POST", "/auth/open-school", school_id=other_school.id)
    assert await children(parent) == ["9"]


async def test_students_belong_to_one_school(world: World, records: Records) -> None:
    other = await set_up_records(await world.make_school())
    theirs = await other.add_student("9", guardians=[guardian_with_email()])
    ours = await records.add_student("1")
    [guardian] = (await other.student(theirs))["guardians"]
    client = records.client
    details = {"admission_number": "9", "full_name": "X", "date_of_birth": "2015-06-01"}
    consent = {
        "guardian_id": guardian["id"],
        "purpose": "Photos",
        "version": "1",
        "decided_on": "2026-01-01",
    }
    move = {"from_section_id": other.section, "to_section_id": records.section}
    path = f"/students/{theirs}"
    attempts = [
        client.get(path),
        client.put(path, json=details),
        client.put(f"{path}/section", json={"section_id": records.section}),
        client.put(f"/students/{ours}/section", json={"section_id": other.section}),
        client.post("/students", json=draft(records, section_id=other.section)),
        client.post(f"{path}/guardians", json=GUARDIAN),
        client.put(f"{path}/guardians/{guardian['id']}", json=GUARDIAN),
        client.delete(f"{path}/guardians/{guardian['id']}"),
        client.post(f"{path}/guardians/{guardian['id']}/invite"),
        client.post(f"/students/{ours}/guardians/{guardian['id']}/invite"),
        client.delete(f"{path}/guardians/{guardian['id']}/access"),
        client.post(f"{path}/consents", json=consent),
        client.post(f"/students/{ours}/consents", json=consent),
        client.post("/promotions", json=move | {"student_ids": [theirs]}),
    ]
    assert [(await attempt).status_code for attempt in attempts] == [404] * len(attempts)
    listed = await client.get("/students", params={"section_id": other.section})
    assert listed.json()["total"] == 0


async def test_the_log_never_names_a_student(records: Records) -> None:
    await records.add_student("ADM-1", full_name="Very Private")
    events = await call(records.client, "GET", "/audit-events")
    assert events[0]["action"] == "student.created"
    assert events[0]["details"] == {"admission_number": "ADM-1"}
    assert "Very Private" not in str(events)


async def test_operator_resets_a_lost_second_step(school: SchoolFixture) -> None:
    old_secret = school.admin.secret
    await cli.reset_second_step(school.admin.email.upper())
    assert (await school.admin.client.get("/auth/me")).status_code == 401
    assert (await school.admin.submit_password()).json()["status"] == "setup_required"
    await school.admin.sign_in()
    assert school.admin.secret != old_secret
    events = await call(school.admin.client, "GET", "/audit-events")
    assert "auth.second_step_reset" in {event["action"] for event in events}
