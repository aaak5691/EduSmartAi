"""US-2.1 years, classes, sections and subjects. US-2.2 teacher assignments."""

import asyncio
import uuid

import pytest

from tests.conftest import World, call, set_up_records

NEXT_YEAR = {"name": "2027-28", "starts_on": "2027-04-01", "ends_on": "2028-03-31"}


async def test_only_one_year_is_current(world: World) -> None:
    records = await set_up_records(await world.make_school())
    created = await call(records.client, "POST", "/academics/years", **NEXT_YEAR)
    assert not created["is_current"]

    async def current() -> list[str]:
        years = (await call(records.client, "GET", "/academics"))["years"]
        return [year["id"] for year in years if year["is_current"]]

    assert await current() == [records.year]
    await call(records.client, "POST", f"/academics/years/{created['id']}/make-current")
    assert await current() == [created["id"]]
    # Asking twice changes nothing, and two requests at once still leave one.
    await call(records.client, "POST", f"/academics/years/{created['id']}/make-current")
    await asyncio.gather(
        *(
            records.client.post(f"/academics/years/{year}/make-current")
            for year in (records.year, created["id"])
        )
    )
    assert len(await current()) == 1


async def test_a_year_must_end_after_it_starts(world: World) -> None:
    school = await world.make_school()
    response = await school.admin.client.post(
        "/academics/years", json=NEXT_YEAR | {"ends_on": "2027-01-01"}
    )
    assert response.status_code == 422


async def test_a_new_year_can_copy_the_sections(world: World) -> None:
    records = await set_up_records(await world.make_school())
    await records.add_section("B")
    await records.add_student("1")
    year = await call(
        records.client, "POST", "/academics/years", **NEXT_YEAR, copy_sections_from=records.year
    )
    sections = await call(records.client, "GET", f"/academics/years/{year['id']}/sections")
    assert [(s["class_name"], s["name"], s["student_count"]) for s in sections] == [
        ("Class 5", "A", 0),
        ("Class 5", "B", 0),
    ]


@pytest.mark.parametrize("kind", ["classes", "subjects"])
async def test_names_are_free_text_and_unique(world: World, kind: str) -> None:
    client = (await world.make_school()).admin.client
    ids = {}
    for name in ("Form 10", "Form 2", "Año uno"):
        ids[name] = (await call(client, "POST", f"/academics/{kind}", name=name))["id"]
    names = [item["name"] for item in (await call(client, "GET", "/academics"))[kind]]
    assert names == ["Año uno", "Form 2", "Form 10"]

    assert (await client.post(f"/academics/{kind}", json={"name": " Form  2 "})).status_code == 409
    path = f"/academics/{kind}/{ids['Form 10']}"
    assert (await client.patch(path, json={"name": "Form 2"})).status_code == 409
    await call(client, "PATCH", path, name="Form 11")
    await call(client, "DELETE", path)
    assert (await client.delete(path)).status_code == 404


async def test_a_section_name_is_unique_in_its_class_and_year(world: World) -> None:
    records = await set_up_records(await world.make_school())
    again = {"academic_year_id": records.year, "class_id": records.class_id, "name": "A"}
    assert (await records.client.post("/academics/sections", json=again)).status_code == 409
    other_class = await call(records.client, "POST", "/academics/classes", name="Class 6")
    await call(
        records.client, "POST", "/academics/sections", **again | {"class_id": other_class["id"]}
    )
    year = await call(records.client, "POST", "/academics/years", **NEXT_YEAR)
    await records.add_section("A", year["id"])


async def test_records_in_use_cannot_be_deleted(world: World) -> None:
    school = await world.make_school()
    records = await set_up_records(school)
    await records.add_student("1")
    await records.assign(await world.hire(school, "teacher"))
    for path in (
        f"classes/{records.class_id}",
        f"subjects/{records.subject}",
        f"sections/{records.section}",
    ):
        assert (await records.client.delete(f"/academics/{path}")).status_code == 409
    empty = await records.add_section("B")
    await call(records.client, "DELETE", f"/academics/sections/{empty}")


async def test_a_teacher_sees_only_assigned_sections(world: World) -> None:
    school = await world.make_school()
    records = await set_up_records(school)
    other = await records.add_section("B")
    student = await records.add_student("1")
    await records.add_student("2", section_id=other)
    teacher = await world.hire(school, "teacher")
    assert await call(teacher.client, "GET", "/my/sections") == []

    first = await records.assign(teacher)
    [section] = await call(teacher.client, "GET", "/my/sections")
    assert section == {
        "id": records.section,
        "class_name": "Class 5",
        "section_name": "A",
        "subjects": ["Maths"],
        "student_count": 1,
    }
    students = await call(teacher.client, "GET", f"/my/sections/{records.section}/students")
    assert students == [{"id": student, "admission_number": "1", "full_name": "Student 1"}]
    assert (await teacher.client.get(f"/my/sections/{other}/students")).status_code == 404
    for path in ("/students", f"/students/{student}", "/academics"):
        assert (await teacher.client.get(path)).status_code == 403

    # The change counts from the very next request.
    await records.assign(teacher, other)
    await call(records.client, "DELETE", f"/academics/assignments/{first}")
    assert [s["id"] for s in await call(teacher.client, "GET", "/my/sections")] == [other]
    closed = await teacher.client.get(f"/my/sections/{records.section}/students")
    assert closed.status_code == 404


async def test_a_teacher_does_not_keep_last_years_section(world: World) -> None:
    school = await world.make_school()
    records = await set_up_records(school)
    teacher = await world.hire(school, "teacher")
    await records.assign(teacher)
    year = await call(records.client, "POST", "/academics/years", **NEXT_YEAR)
    await call(records.client, "POST", f"/academics/years/{year['id']}/make-current")
    assert await call(teacher.client, "GET", "/my/sections") == []
    path = f"/my/sections/{records.section}/students"
    assert (await teacher.client.get(path)).status_code == 404


async def test_only_teachers_are_assigned_and_leaving_the_role_ends_it(world: World) -> None:
    school = await world.make_school()
    records = await set_up_records(school)
    path = f"/academics/sections/{records.section}/assignments"
    accountant = await records.staff_id((await world.hire(school, "accountant")).email)
    body = {"subject_id": records.subject, "staff_id": accountant}
    assert (await records.client.post(path, json=body)).status_code == 404

    teacher = await world.hire(school, "teacher")
    await records.assign(teacher)
    staff = await records.staff_id(teacher.email)
    twice = {"subject_id": records.subject, "staff_id": staff}
    assert (await records.client.post(path, json=twice)).status_code == 409
    await call(records.client, "PATCH", f"/staff/{staff}", role="accountant")
    await call(records.client, "PATCH", f"/staff/{staff}", role="teacher")
    assert await call(teacher.client, "GET", "/my/sections") == []


async def test_setup_belongs_to_one_school(world: World) -> None:
    ours, theirs = await world.make_school(), await world.make_school()
    mine, other = await set_up_records(ours), await set_up_records(theirs)
    teacher = await world.hire(theirs, "teacher")
    their_staff = await other.staff_id(teacher.email)
    client = mine.client
    name = {"name": "x"}
    attempts = [
        client.get(f"/academics/years/{other.year}/sections"),
        client.put(f"/academics/years/{other.year}", json=NEXT_YEAR),
        client.post(f"/academics/years/{other.year}/make-current"),
        client.post("/academics/years", json=NEXT_YEAR | {"copy_sections_from": other.year}),
        client.patch(f"/academics/classes/{other.class_id}", json=name),
        client.delete(f"/academics/subjects/{other.subject}"),
        client.patch(f"/academics/sections/{other.section}", json=name),
        client.delete(f"/academics/sections/{other.section}"),
        client.post(
            "/academics/sections",
            json={"academic_year_id": mine.year, "class_id": other.class_id} | name,
        ),
        client.post(
            f"/academics/sections/{mine.section}/assignments",
            json={"subject_id": mine.subject, "staff_id": their_staff},
        ),
        client.delete(f"/academics/assignments/{await other.assign(teacher)}"),
        client.delete(f"/academics/assignments/{uuid.uuid4()}"),
    ]
    assert [(await attempt).status_code for attempt in attempts] == [404] * len(attempts)


@pytest.mark.parametrize("role", ["accountant", "teacher"])
async def test_only_admins_change_the_setup(world: World, role: str) -> None:
    school = await world.make_school()
    member = await world.hire(school, role)
    response = await member.client.post("/academics/classes", json={"name": "x"})
    assert response.status_code == 403
