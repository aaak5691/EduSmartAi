"""US-2.4 students from a spreadsheet."""

import pytest
from httpx import Response

from app.routers import student_import
from tests.conftest import Records, World, call, set_up_records

HEADER = ",".join(student_import.COLUMNS)


@pytest.fixture
async def records(world: World) -> Records:
    return await set_up_records(await world.make_school())


def row(number: str, name: str = "", born: str = "2015-06-01", place: str = "Class 5,A") -> str:
    return f"{number},{name or f'Student {number}'},{born},{place},Meena Rao,Mother,9876543210,,,,,"


async def send(records: Records, path: str, *rows: str, header: str = HEADER) -> Response:
    content = "\r\n".join([header, *rows]).encode("utf-8-sig")
    return await records.client.post(path, content=content, headers={"Content-Type": "text/csv"})


async def count(records: Records) -> int:
    return (await call(records.client, "GET", "/students"))["total"]


async def test_the_template_is_accepted_back(records: Records) -> None:
    template = await records.client.get("/students/import/template")
    assert "students.csv" in template.headers["Content-Disposition"]
    report = await send(records, "/students/import/check", row("1"), header=template.text.strip())
    assert report.json() == {"student_count": 1, "errors": [], "warnings": []}


async def test_checking_saves_nothing_and_importing_saves_all(records: Records) -> None:
    rows = [
        row("1", "Zoë", "01/06/2015", "class 5,a"),
        "2,Anil,2014-01-31,Class 5,A,Meena Rao,Mother,98765 43210,,Hari,Father,,H@example.com",
        "",
    ]
    checked = await send(records, "/students/import/check", *rows)
    assert checked.json() == {"student_count": 2, "errors": [], "warnings": []}
    assert await count(records) == 0

    assert (await send(records, "/students/import", *rows)).status_code == 201
    listed = (await call(records.client, "GET", "/students"))["students"]
    assert [(s["full_name"], s["date_of_birth"], s["section_name"]) for s in listed] == [
        ("Anil", "2014-01-31", "A"),
        ("Zoë", "2015-06-01", "A"),
    ]
    anil, zoe = [await records.student(student["id"]) for student in listed]
    assert [g["email"] for g in anil["guardians"]] == ["h@example.com", None]
    assert zoe["guardians"][0]["id"] == anil["guardians"][1]["id"]
    [event] = [
        event
        for event in await call(records.client, "GET", "/audit-events")
        if event["action"] == "students.imported"
    ]
    assert event["details"] == {"count": 2}


async def test_every_problem_is_listed_by_row_and_nothing_is_saved(records: Records) -> None:
    await records.add_student("7")
    rows = [
        row("1"),
        row("7"),
        row("1", "Copy"),
        row("3", born="31/02/2015"),
        row("4", place="Class 9,A"),
        ",No Number,,Class 5,A,Meena,Mother,,not-an-email,,,,",
        row("5"),
        "6,No Contact,2015-06-01,Class 5,A,Meena,Mother,,,,,,",
    ]
    response = await send(records, "/students/import", *rows)
    assert response.status_code == 422
    errors = [(issue["row"], issue["message"]) for issue in response.json()["errors"]]
    assert [number for number, _ in errors] == [3, 4, 5, 6, 7, 7, 7, 9]
    text = "\n".join(message for _, message in errors)
    for expected in (
        "Admission number 7 is already in the school.",
        "Admission number 1 is also in row 2.",
        "date_of_birth: is not a date",
        'no class "Class 9" section "A" in 2026-27',
        "admission_number: is missing",
        "guardian1_email: is not valid",
        "At least one guardian needs a phone number or email",
    ):
        assert expected in text
    assert await count(records) == 1


async def test_possible_duplicates_are_warnings(records: Records) -> None:
    await records.add_student("1", full_name="Ravi Rao")
    rows = [row("2", "ravi rao"), row("3", "New"), row("4", "New")]
    report = (await send(records, "/students/import/check", *rows)).json()
    assert report["errors"] == []
    assert [(w["row"], w["message"].rstrip(".")[-18:]) for w in report["warnings"]] == [
        (2, "admission number 1"),
        (4, "date of birth as row 3"[-18:]),
    ]
    assert (await send(records, "/students/import", *rows)).status_code == 201


async def test_rows_follow_the_spreadsheet_when_a_cell_has_a_line_break(records: Records) -> None:
    report = await send(records, "/students/import/check", row("1", '"Two\r\nLines"'), row(""))
    assert [issue["row"] for issue in report.json()["errors"]] == [3]


async def test_two_thousand_rows_is_the_limit(records: Records) -> None:
    rows = [row(str(number)) for number in range(2000)]
    too_many = await send(records, "/students/import/check", *rows, row("2000"))
    assert "limit is 2000" in too_many.json()["errors"][0]["message"]
    response = await send(records, "/students/import", *rows)
    assert (response.status_code, response.json()["student_count"]) == (201, 2000)
    assert await count(records) == 2000


@pytest.mark.parametrize(
    ("content", "status"),
    [
        (b"a" * 2_000_001, 413),
        ("é".encode("latin-1"), 422),
        (f'{HEADER}\n"open'.encode(), 422),
    ],
)
async def test_unreadable_files(records: Records, content: bytes, status: int) -> None:
    response = await records.client.post("/students/import/check", content=content)
    assert response.status_code == status


async def test_wrong_columns_and_empty_files(records: Records) -> None:
    for header, rows in (("", []), (HEADER, []), ("full_name", ["x"]), (f"{HEADER},x", ["x"])):
        report = await send(records, "/students/import/check", *rows, header=header)
        assert [issue["row"] for issue in report.json()["errors"]] == [1]
