"""US-7.2 alerts, US-7.3 the school's export, US-7.4 fixes from the security review, US-7.5 guide."""

import csv
import io
import os
import re
import subprocess
import sys
import uuid
import zipfile
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import mailer, monitoring, sign_in_limit, worker
from app.config import settings
from app.database import session_factory, set_context
from app.main import app
from app.middleware import MAX_BODY
from app.models import AttendanceSession
from app.monitoring import Trouble
from app.routers import staff
from app.security import now
from tests.conftest import BACKEND, World, call, new_client, set_up_records
from tests.test_schools import fill_every_table

OWNER = "owner@example.com"


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "alert_email", OWNER)
    monitoring.forget()
    sign_in_limit._failures.clear()


def alerts(world: World) -> list[str]:
    return [body for to, body in world.outbox if to == OWNER]


# US-7.2


async def test_an_error_spike_sends_one_alert_without_personal_data(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    school = await world.make_school()

    async def broken(*_: object) -> None:
        raise KeyError("Asha Secret")

    monkeypatch.setattr(staff, "_load_for_change", broken)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    path = f"/staff/{uuid.uuid4()}"
    async with AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        client.headers = school.admin.client.headers
        for _ in range(4):
            assert (await client.delete(path)).status_code == 500
        await monitoring.check_once()
        assert alerts(world) == []
        await client.delete(path)
        await monitoring.check_once()
        for _ in range(5):
            await client.delete(path)
        await monitoring.check_once()
    [alert] = alerts(world)
    assert "5 x DELETE /api/v1/staff/{staff_id}: KeyError" in alert
    assert "Asha" not in alert


async def test_a_refused_request_is_not_an_error(world: World) -> None:
    for _ in range(9):
        await world.platform.client.get("/staff")
    await monitoring.check_once()
    assert alerts(world) == []


async def test_failed_work_sends_an_alert(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await world.make_school()

    async def broken(_: object) -> None:
        raise ValueError("x")

    monkeypatch.setattr(worker, "_publish_scheduled", broken)
    await worker.run_once()
    await monitoring.check_once()
    [alert] = alerts(world)
    assert re.search(r"1 x Preparing messages for school [0-9a-f-]{36}: ValueError", alert)


async def test_a_long_alert_says_what_it_leaves_out(world: World) -> None:
    for number in range(12):
        monitoring.note(Trouble.EMAIL, f"school {number}")
    await monitoring.check_once()
    [alert] = alerts(world)
    assert "1 x school 9\nand 2 more like these" in alert


async def test_an_alert_that_cannot_be_sent_is_tried_again(
    owner: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = [False, True, True]
    sent = []

    async def send(to: str, subject: str, body: str) -> bool:
        sent.append(subject)
        return answers[len(sent) - 1]

    monkeypatch.setattr(mailer, "send_email", send)
    monitoring.note(Trouble.EMAIL, "school 1")
    for _ in range(3):
        await monitoring.check_once()
    assert sent == ["EduSmart AI: Emails could not be sent"] * 2


async def test_health_says_which_part_is_not_working(
    owner: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with new_client() as client:
        good = await client.get("/health")
        assert (good.status_code, set(good.json().values())) == (200, {True})

        monitoring.beat("messages")
        monkeypatch.setitem(monitoring._beats, "messages", now() - timedelta(minutes=11))
        stuck = await client.get("/health")
        assert (stuck.status_code, stuck.json()["background_work"]) == (503, False)
        monitoring.beat("messages")

        monkeypatch.setattr(mailer, "failures_in_a_row", 3)
        assert (await client.get("/health")).json()["email"] is False
        monkeypatch.setattr(mailer, "failures_in_a_row", 0)

        class Down:
            def connect(self) -> None:
                raise OSError

        monkeypatch.setattr(monitoring, "engine", Down())
        down = await client.get("/health")
        assert (down.status_code, down.json()["database"]) == (503, False)


# US-7.3


def read(archive: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig"))))


async def test_export_has_every_record_of_this_school_only(world: World) -> None:
    ours, theirs = await world.make_school(), await world.make_school()
    await fill_every_table(world, ours)
    records = await set_up_records(theirs)
    await records.add_student("9", full_name="Someone Else")
    client = ours.admin.client
    file = await client.post("/notices/files?name=../../evil name.pdf", content=b"%PDF-1")
    assert file.status_code == 201, file.text
    await call(client, "POST", "/notices", title="Trip", body="Go", file_ids=[file.json()["id"]])

    response = await client.get("/export")
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.testzip() is None
    assert b"Someone Else" not in b"".join(archive.read(name) for name in archive.namelist())

    [student] = read(archive, "students.csv")
    assert (student["admission_number"], student["full_name"]) == ("1", "Student 1")
    assert read(archive, "guardians.csv")[0]["admission_number"] == "1"
    assert read(archive, "enrolments.csv")[0]["class"] == "Class 5"
    [mark] = read(archive, "attendance.csv")
    assert (mark["day"], mark["admission_number"], mark["status"]) == ("2026-04-01", "1", "present")
    assert read(archive, "holidays.csv")[0]["classes"] == "Class 5"
    [due] = read(archive, "fee_dues.csv")
    assert [due[name] for name in ("amount", "concession", "paid", "balance")] == [
        "1000.00",
        "100.00",
        "50.00",
        "850.00",
    ]
    [payment] = read(archive, "fee_payments.csv")
    assert (payment["receipt"], payment["paid_for"]) == ("2026-27/00001", "Term 1: 50.00")
    assert read(archive, "fee_structures.csv")[0]["item"] == "Tuition"
    assert read(archive, "fee_concessions.csv")[0]["reason"] == "Sibling"
    assert read(archive, "consents.csv")[0]["purpose"] == "Photos"
    assert {row["title"] for row in read(archive, "notices.csv")} == {"Welcome", "Trip"}
    assert {row["role"] for row in read(archive, "staff.csv")} == {"school_admin", "teacher"}
    assert read(archive, "teachers.csv")[0]["subject"] == "Maths"
    assert read(archive, "activity_log.csv")[-1]["action"] == "school.exported"
    [attached] = read(archive, "notice_files.csv")
    assert archive.read(attached["file"]) == b"%PDF-1"
    assert all(".." not in name.split("/") for name in archive.namelist())
    assert attached["file"].count("/") == 1

    events = (await client.get("/audit-events")).json()
    assert events[0]["action"] == "school.exported"


async def test_export_covers_a_reversed_payment_and_a_new_school(world: World) -> None:
    school = await world.make_school()
    client = school.admin.client
    empty = zipfile.ZipFile(io.BytesIO((await client.get("/export")).content))
    assert read(empty, "students.csv") == []

    records = await set_up_records(school)
    student = await records.add_student("1", full_name="=1+1")
    await records.charge([("Term 1", "2026-04-10", "1000")])
    paid = {"request_key": str(uuid.uuid4()), "amount": "50", "method": "cash"}
    await call(client, "POST", f"/fees/students/{student}/payments", **paid)
    account = await call(client, "GET", f"/fees/students/{student}")
    payment = account["payments"][0]["id"]
    await call(client, "POST", f"/fees/payments/{payment}/reverse", reason="Wrong child")
    archive = zipfile.ZipFile(io.BytesIO((await client.get("/export")).content))
    rows = read(archive, "fee_payments.csv")
    assert [(row["receipt"], row["is_reversal"], row["amount"]) for row in rows] == [
        ("2026-27/00001", "no", "50.00"),
        ("2026-27/00001", "yes", "-50.00"),
    ]
    # A spreadsheet must not run a name as a formula, but phone numbers stay as they are.
    assert read(archive, "students.csv")[0]["full_name"] == "'=1+1"


# US-7.4


async def test_one_address_cannot_try_many_accounts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sign_in_limit, "MAX_FAILURES", 3)
    monkeypatch.setattr(settings, "trusted_proxies", 1)
    school = await world.make_school()

    async def attempt(address: str, email: str, password: str = "wrong password") -> int:
        async with new_client() as client:
            response = await client.post(
                "/auth/sign-in",
                json={"email": email, "password": password},
                headers={"X-Forwarded-For": address},
            )
        return response.status_code

    for number in range(3):
        assert await attempt("8.8.8.8", f"nobody{number}@example.com") == 401
    # The start of the header is what the visitor sent, so changing it does not help.
    assert await attempt("1.1.1.1, 8.8.8.8", school.admin.email) == 429
    assert await attempt("9.9.9.9", school.admin.email, "correct horse battery") == 200
    # The hosting's own proxy is never limited, because that would lock everyone out.
    for number in range(4):
        assert await attempt("10.0.0.1", f"nobody{number}@example.com") == 401


async def test_the_log_shows_the_address_the_proxy_saw(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "trusted_proxies", 2)
    school = await world.make_school()
    await school.admin.client.post(
        "/staff",
        json={"full_name": "A", "email": f"a-{school.id}@example.com", "role": "teacher"},
        headers={"X-Forwarded-For": "6.6.6.6, 8.8.8.8, 10.0.0.1"},
    )
    [event, *_] = (await school.admin.client.get("/audit-events")).json()
    assert event["ip_address"] == "8.8.8.8"


async def test_answers_are_not_kept_or_framed(world: World) -> None:
    headers = (await world.platform.client.get("/auth/me")).headers
    assert headers["cache-control"] == "no-store"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in headers["content-security-policy"]


async def test_a_huge_request_is_refused_before_signing_in() -> None:
    async with new_client() as client:
        response = await client.post("/auth/sign-in", content=b"x" * (MAX_BODY + 1))
        assert response.status_code == 413

        async def pieces():  # type: ignore[no-untyped-def]
            for _ in range(10):
                yield b"x" * 1_000_000

        response = await client.post("/auth/sign-in", content=pieces())
        assert response.status_code in (400, 413)


async def test_database_errors_do_not_show_values() -> None:
    async with session_factory() as db:
        with pytest.raises(DBAPIError) as error:
            await db.execute(text("SELECT 1/0, cast(:name AS text)"), {"name": "Asha Secret"})
    assert "Asha" not in str(error.value)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"EDUSMART_ENVIRONMENT": "production"}, "EDUSMART_SMTP_HOST is required"),
        (
            {"EDUSMART_ENVIRONMENT": "production", "EDUSMART_SMTP_HOST": "mail.example.com"},
            "EDUSMART_ALERT_EMAIL is required",
        ),
        ({"EDUSMART_JWT_SECRET": "too-short-secret"}, "at least 32 characters"),
        ({"EDUSMART_BACKUP_KEY": "dG9vIHNob3J0"}, "EDUSMART_BACKUP_KEY must be"),
    ],
)
def test_wrong_settings_stop_the_start_without_showing_secrets(
    changes: dict[str, str], message: str
) -> None:
    environment = os.environ | changes
    result = subprocess.run(
        [sys.executable, "-c", "import app.config"],
        cwd=BACKEND,
        env=environment,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert message in result.stderr
    for name in ("EDUSMART_JWT_SECRET", "EDUSMART_ENCRYPTION_KEY", "EDUSMART_BACKUP_KEY"):
        if name in environment:
            assert environment[name][-12:] not in result.stderr


# US-7.5


async def test_guide_ticks_each_step_as_it_is_done(world: World) -> None:
    school = await world.make_school()
    client = school.admin.client

    async def done() -> set[str]:
        steps = await call(client, "GET", "/guide")
        return {name for name, is_done in steps.items() if is_done}

    assert await done() == set()
    assert (await call(client, "GET", "/auth/me"))["is_new_school"] is True
    records = await set_up_records(school)
    assert await done() == {"year", "classes"}
    teacher = await world.hire(school, "teacher")
    assert await done() == {"year", "classes", "staff"}
    await records.assign(teacher)
    assert "teachers" in await done()
    second = await records.add_section("B")
    assert "teachers" not in await done()
    await records.assign(teacher, second)
    await records.add_student("1")
    assert await done() == {"year", "classes", "staff", "teachers", "students"}

    async with session_factory() as db:
        await set_context(db, "school", school_id=uuid.UUID(school.id))
        db.add(
            AttendanceSession(
                school_id=uuid.UUID(school.id),
                section_id=uuid.UUID(records.section),
                day=now().date(),
                saved_by_email="x",
            )
        )
        await db.commit()
    assert "attendance" in await done()
    assert (await call(client, "GET", "/auth/me"))["is_new_school"] is False
    assert (await call(teacher.client, "GET", "/auth/me"))["is_new_school"] is False
