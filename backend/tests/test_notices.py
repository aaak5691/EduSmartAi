"""US-5.1 to US-5.5 notices, absence alerts, fee reminders, delivery status and email choices."""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app import mailer, worker
from app.routers import attendance, fee_accounts, fees, notices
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
PDF = b"%PDF-1.7 test"


class Clock:
    """The time for the worker, notices, attendance and fees. Starts at 11:30 in the school."""

    def __init__(self) -> None:
        self.at = datetime(2026, 9, 15, 6, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at

    def forward(self, **amount: float) -> None:
        self.at += timedelta(**amount)

    def today(self) -> date:
        return (self.at + timedelta(hours=5, minutes=30)).date()


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    for module in (worker, notices):
        monkeypatch.setattr(module, "now", clock.now)
    for module in (attendance, fees, fee_accounts):
        monkeypatch.setattr(module, "school_today", lambda school: clock.today())
    return clock


class MailServer:
    """Remembers what was sent. Other tests' schools share the database, so look by address."""

    def __init__(self, outbox: list[tuple[str, str]]) -> None:
        # Invitations are read from here.
        self.outbox = outbox
        self.sent: list[tuple[str, str, str]] = []
        self.works = True

    async def send(self, to: str, subject: str, body: str) -> bool:
        self.outbox.append((to, body))
        if self.works and "/accept-invite" not in body:
            self.sent.append((to, subject, body))
        return self.works

    def to(self, person: Person) -> list[str]:
        return [subject.split(": ", 1)[1] for to, subject, _ in self.sent if to == person.email]


@pytest.fixture
async def school(world: World) -> SchoolFixture:
    return await world.make_school()


@pytest.fixture
async def records(school: SchoolFixture) -> Records:
    return await set_up_records(school)


Family = tuple[str, Person]


async def add_family(world: World, records: Records, number: str, **changes: Any) -> Family:
    """A student with one parent who has accepted the invitation."""
    email = f"parent-{uuid.uuid4().hex[:8]}@example.com"
    guardian = GUARDIAN | {"full_name": f"Parent {number}", "email": email}
    student = await records.add_student(number, guardians=[guardian], **changes)
    guardian_id = (await records.student(student))["guardians"][0]["id"]
    await call(records.client, "POST", f"/students/{student}/guardians/{guardian_id}/invite")
    parent = Person(email, new_client())
    await parent.accept(link_token(world.outbox[-1][1]))
    await parent.sign_in()
    return student, parent


@pytest.fixture
async def family(world: World, records: Records) -> Family:
    return await add_family(world, records, "1")


@pytest.fixture
def mail(world: World, family: Family, monkeypatch: pytest.MonkeyPatch) -> MailServer:
    server = MailServer(world.outbox)
    monkeypatch.setattr(mailer, "send_email", server.send)
    return server


async def post(records: Records, title: str = "Sports day", **changes: Any) -> None:
    await call(records.client, "POST", "/notices", title=title, body="On Friday.", **changes)


async def upload(records: Records, content: bytes = PDF, name: str = "plan.pdf") -> str:
    response = await records.client.post("/notices/files", params={"name": name}, content=content)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def inbox(person: Person) -> list[str]:
    page = await call(person.client, "GET", "/my/messages")
    return [message["title"] for message in page["messages"]]


async def first_notice(records: Records) -> dict[str, Any]:
    return (await call(records.client, "GET", "/notices"))["notices"][0]


async def deliveries(records: Records, query: str = "") -> list[dict[str, Any]]:
    return (await call(records.client, "GET", f"/notices/deliveries?{query}"))["deliveries"]


# US-5.1


async def test_a_school_notice_reaches_parents_and_staff_once(
    world: World, school: SchoolFixture, records: Records, family: Family, mail: MailServer
) -> None:
    _, parent = family
    accountant = await world.hire(school, "accountant")
    await post(records)
    await worker.run_once()
    await worker.run_once()
    for person in (parent, accountant, school.admin):
        assert await inbox(person) == ["Sports day"]
        assert mail.to(person) == ["Sports day"]
    notice = await first_notice(records)
    assert (notice["audience"], notice["recipients"]) == ("Whole school", 3)
    assert notice["emails"] == {"sent": 3}


async def test_a_section_or_class_notice_reaches_only_its_people(
    world: World, school: SchoolFixture, records: Records, family: Family
) -> None:
    _, parent = family
    other_section = await records.add_section("B")
    _, other_parent = await add_family(world, records, "2", section_id=other_section)
    teacher, other_teacher = [await world.hire(school, "teacher") for _ in range(2)]
    await records.assign(teacher)
    await records.assign(other_teacher, other_section)

    await post(records, "Section A", section_id=records.section)
    assert (await first_notice(records))["audience"] == "Class 5 A"
    for person, expected in (
        (parent, ["Section A"]),
        (teacher, ["Section A"]),
        (other_parent, []),
        (other_teacher, []),
        (school.admin, []),
    ):
        assert await inbox(person) == expected

    await post(records, "All of class 5", class_id=records.class_id)
    assert (await first_notice(records))["audience"] == "Class 5"
    for person in (parent, teacher, other_parent, other_teacher):
        assert (await inbox(person))[0] == "All of class 5"
    assert await inbox(school.admin) == []


async def test_the_admin_sees_who_cannot_be_reached(records: Records, family: Family) -> None:
    await records.add_student("2")
    path = "/notices/reach"
    reach = await call(records.client, "GET", path)
    assert reach == {"people": 2, "students_without_parent": 1}
    reach = await call(records.client, "GET", f"{path}?section_id={records.section}")
    assert reach == {"people": 1, "students_without_parent": 1}


async def test_a_scheduled_notice_waits_for_its_time(
    records: Records, family: Family, mail: MailServer, clock: Clock
) -> None:
    _, parent = family
    await post(records, publish_at=(clock.at + timedelta(hours=2)).isoformat())
    clock.forward(hours=1)
    await worker.run_once()
    assert await inbox(parent) == mail.to(parent) == []
    clock.forward(hours=1)
    await asyncio.gather(worker.run_once(), worker.run_once())
    assert await inbox(parent) == mail.to(parent) == ["Sports day"]


async def test_only_a_waiting_notice_can_be_cancelled(
    records: Records, family: Family, clock: Clock
) -> None:
    await post(
        records,
        publish_at=(clock.at + timedelta(hours=1)).isoformat(),
        file_ids=[await upload(records)],
    )
    path = f"/notices/{(await first_notice(records))['id']}"
    await call(records.client, "DELETE", path)
    clock.forward(hours=2)
    await worker.run_once()
    assert await inbox(family[1]) == []
    assert (await records.client.delete(path)).status_code == 404

    await post(records)
    path = f"/notices/{(await first_notice(records))['id']}"
    assert (await records.client.delete(path)).status_code == 409


async def test_a_notice_needs_a_future_time_and_one_audience(
    records: Records, clock: Clock
) -> None:
    notice = {"title": "x", "body": "x"}
    for changes, expected in (
        ({"publish_at": (clock.at - timedelta(minutes=1)).isoformat()}, 409),
        ({"publish_at": (clock.at + timedelta(days=400)).isoformat()}, 409),
        ({"publish_at": "2026-09-16T09:00:00"}, 422),
        ({"class_id": records.class_id, "section_id": records.section}, 422),
        ({"class_id": str(uuid.uuid4())}, 404),
        ({"section_id": str(uuid.uuid4())}, 404),
        ({"file_ids": [str(uuid.uuid4())]}, 409),
        ({"title": " "}, 422),
    ):
        response = await records.client.post("/notices", json=notice | changes)
        assert response.status_code == expected, changes
    assert (await call(records.client, "GET", "/notices"))["total"] == 0


async def test_recipients_can_open_attachments_and_others_cannot(
    world: World, school: SchoolFixture, records: Records, family: Family, mail: MailServer
) -> None:
    _, parent = family
    outsider = await world.hire(school, "accountant")
    file_id = await upload(records, name='Plan "A"\r\nरिपोर्ट.pdf')
    path = f"/my/messages/files/{file_id}"
    assert (await parent.client.get(path)).status_code == 404

    await post(records, section_id=records.section, file_ids=[file_id])
    [message] = (await call(parent.client, "GET", "/my/messages"))["messages"]
    assert [file["id"] for file in message["files"]] == [file_id]
    response = await parent.client.get(path)
    assert response.content == PDF
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert (await outsider.client.get(path)).status_code == 404
    assert (await records.client.get(f"/notices/files/{file_id}")).content == PDF

    await worker.run_once()
    [body] = [body for to, _, body in mail.sent if to == parent.email]
    assert "attachments" in body
    # A file belongs to one notice.
    again = {"title": "x", "body": "x", "file_ids": [file_id]}
    assert (await records.client.post("/notices", json=again)).status_code == 409


async def test_only_small_pdf_and_image_files_are_accepted(records: Records) -> None:
    for content, expected in (
        (PDF, 201),
        (b"\x89PNG\r\n\x1a\n...", 201),
        (b"\xff\xd8\xff...", 201),
        (b"<html><script>", 422),
        (b"", 422),
        (PDF + b"0" * notices.MAX_FILE_BYTES, 413),
    ):
        response = await records.client.post("/notices/files?name=a.pdf", content=content)
        assert response.status_code == expected


async def test_files_never_attached_are_deleted(
    records: Records, clock: Clock, owner: AsyncEngine
) -> None:
    unused, attached = await upload(records), await upload(records)
    await post(records, file_ids=[attached])
    async with owner.begin() as db:
        await db.execute(text("UPDATE notice_files SET created_at = '2026-09-13'"))
    await worker.run_once()
    assert (await records.client.get(f"/notices/files/{unused}")).status_code == 404
    assert (await records.client.get(f"/notices/files/{attached}")).status_code == 200


@pytest.mark.parametrize("role", ["teacher", "accountant", "parent"])
async def test_only_admins_manage_notices(
    world: World, school: SchoolFixture, records: Records, family: Family, role: str
) -> None:
    person = family[1] if role == "parent" else await world.hire(school, role)
    notice = {"title": "x", "body": "x"}
    for method, path, body in (
        ("GET", "/notices", None),
        ("POST", "/notices", notice),
        ("DELETE", f"/notices/{uuid.uuid4()}", None),
        ("GET", "/notices/reach", None),
        ("GET", "/notices/deliveries", None),
        ("POST", "/notices/files?name=a.pdf", None),
        ("GET", f"/notices/files/{uuid.uuid4()}", None),
        ("GET", "/notices/settings", None),
        ("PUT", "/notices/settings", {"fee_reminder_days": 1}),
    ):
        response = await person.client.request(method, path, json=body)
        assert response.status_code == 403, path


async def test_another_school_gets_nothing(
    world: World, records: Records, family: Family, mail: MailServer
) -> None:
    other = await world.make_school()
    file_id = await upload(records)
    await post(records, file_ids=[file_id])
    await worker.run_once()
    assert await inbox(other.admin) == mail.to(other.admin) == []
    client = other.admin.client
    notice_id = (await first_notice(records))["id"]
    assert (await client.get(f"/notices/files/{file_id}")).status_code == 404
    assert (await client.get(f"/my/messages/files/{file_id}")).status_code == 404
    assert (await client.delete(f"/notices/{notice_id}")).status_code == 404
    assert (await call(client, "GET", f"/notices/deliveries?notice_id={notice_id}"))["total"] == 0


async def test_reading_a_message_counts_once_and_only_for_its_owner(
    school: SchoolFixture, records: Records, family: Family
) -> None:
    _, parent = family
    await post(records)
    [message] = (await call(parent.client, "GET", "/my/messages"))["messages"]
    path = f"/my/messages/{message['id']}/read"
    await call(school.admin.client, "POST", path)
    assert (await call(parent.client, "GET", "/auth/me"))["unread_messages"] == 1
    await call(parent.client, "POST", path)
    assert (await call(parent.client, "GET", "/auth/me"))["unread_messages"] == 0
    assert (await call(school.admin.client, "GET", "/auth/me"))["unread_messages"] == 1


# US-5.2


async def mark(
    records: Records, owner: AsyncEngine, clock: Clock, student: str, status: str
) -> None:
    """Saves today's attendance, with the test's clock as the time of saving."""
    await call(
        records.client,
        "PUT",
        f"/attendance/sections/{records.section}/day",
        day=str(clock.today()),
        marks=[{"student_id": student, "status": status}],
        reason="Test",
    )
    async with owner.begin() as db:
        await db.execute(
            text("UPDATE attendance_sessions SET saved_at = :at WHERE section_id = :section"),
            {"at": clock.at, "section": records.section},
        )


ABSENT = "Student 1 was marked absent on 15 Sep 2026"


async def test_parents_hear_of_an_absence_once_on_the_same_day(
    records: Records, family: Family, mail: MailServer, clock: Clock, owner: AsyncEngine
) -> None:
    student, parent = family
    await mark(records, owner, clock, student, "absent")
    await worker.run_once()
    assert mail.to(parent) == []
    clock.forward(minutes=16)
    await asyncio.gather(worker.run_once(), worker.run_once())
    # Saved again: still one alert for the day.
    await mark(records, owner, clock, student, "absent")
    clock.forward(minutes=16)
    await worker.run_once()
    assert await inbox(parent) == mail.to(parent) == [ABSENT]
    [delivery] = await deliveries(records)
    assert (delivery["kind"], delivery["status"]) == ("absence", "sent")


@pytest.mark.parametrize("status", ["present", "late"])
async def test_other_marks_send_nothing(
    records: Records,
    family: Family,
    mail: MailServer,
    clock: Clock,
    owner: AsyncEngine,
    status: str,
) -> None:
    student, parent = family
    await mark(records, owner, clock, student, status)
    clock.forward(minutes=16)
    await worker.run_once()
    assert await inbox(parent) == mail.to(parent) == []


async def test_an_absence_corrected_before_sending_is_not_sent(
    records: Records, family: Family, mail: MailServer, clock: Clock, owner: AsyncEngine
) -> None:
    student, parent = family
    await mark(records, owner, clock, student, "absent")
    await mark(records, owner, clock, student, "present")
    clock.forward(minutes=16)
    await worker.run_once()
    assert await inbox(parent) == []

    # The mail server is down, so the alert waits, and the correction comes first.
    mail.works = False
    await mark(records, owner, clock, student, "absent")
    clock.forward(minutes=16)
    await worker.run_once()
    assert [delivery["status"] for delivery in await deliveries(records)] == ["queued"]
    await mark(records, owner, clock, student, "present")
    mail.works = True
    clock.forward(minutes=16)
    await worker.run_once()
    assert await inbox(parent) == mail.to(parent) == []
    assert [delivery["status"] for delivery in await deliveries(records)] == ["cancelled"]

    # Absent after all.
    await mark(records, owner, clock, student, "absent")
    clock.forward(minutes=16)
    await worker.run_once()
    assert await inbox(parent) == mail.to(parent) == [ABSENT]


async def test_an_earlier_day_or_a_holiday_sends_nothing(
    records: Records, family: Family, mail: MailServer, clock: Clock, owner: AsyncEngine
) -> None:
    student, parent = family
    await mark(records, owner, clock, student, "absent")
    async with owner.begin() as db:
        await db.execute(
            text("UPDATE attendance_sessions SET saved_at = :at WHERE section_id = :section"),
            {"at": clock.at + timedelta(days=1), "section": records.section},
        )
    clock.forward(days=1, minutes=16)
    await worker.run_once()
    assert await inbox(parent) == []

    await mark(records, owner, clock, student, "absent")
    await call(
        records.client,
        "POST",
        "/attendance/holidays",
        name="Rain",
        starts_on=str(clock.today()),
        ends_on=str(clock.today()),
        class_ids=[],
    )
    clock.forward(minutes=16)
    await worker.run_once()
    assert await inbox(parent) == mail.to(parent) == []


async def test_marks_saved_just_before_midnight_still_send(
    records: Records, family: Family, mail: MailServer, clock: Clock, owner: AsyncEngine
) -> None:
    clock.forward(hours=12, minutes=20)
    assert clock.today() == TODAY
    await mark(records, owner, clock, family[0], "absent")
    clock.forward(minutes=16)
    assert clock.today() > TODAY
    await worker.run_once()
    assert mail.to(family[1]) == [ABSENT]


# US-5.3


async def test_a_reminder_comes_before_and_after_the_due_date(
    records: Records, family: Family, mail: MailServer, clock: Clock
) -> None:
    _, parent = family
    await records.charge([("Term 2", "2026-09-25", "4000")])
    await call(records.client, "PUT", "/notices/settings", fee_reminder_days=5)
    assert await call(records.client, "GET", "/notices/settings") == {"fee_reminder_days": 5}
    clock.forward(days=4)
    await worker.run_once()
    assert mail.to(parent) == []

    due = "Fee due on 25 Sep 2026: Term 2, Student 1"
    clock.forward(days=1)
    await asyncio.gather(worker.run_once(), worker.run_once())
    clock.forward(days=5)
    await worker.run_once()
    assert mail.to(parent) == [due]

    overdue = "Fee overdue since 25 Sep 2026: Term 2, Student 1"
    for _ in range(2):
        clock.forward(days=1)
        await worker.run_once()
    assert mail.to(parent) == [due, overdue]
    assert await inbox(parent) == [overdue, due]


async def pay(records: Records, student: str, amount: str) -> None:
    await call(
        records.client,
        "POST",
        f"/fees/students/{student}/payments",
        request_key=str(uuid.uuid4()),
        amount=amount,
        method="cash",
    )


async def test_a_paid_fee_is_not_reminded(
    records: Records, family: Family, mail: MailServer, clock: Clock
) -> None:
    student, parent = family
    await records.charge([("Term 1", "2026-09-01", "1000"), ("Term 2", "2026-09-20", "4000")])
    await pay(records, student, "1000")
    mail.works = False
    await worker.run_once()
    # Term 1 is paid. The reminder for term 2 is waiting when it is paid too.
    assert await inbox(parent) == ["Fee due on 20 Sep 2026: Term 2, Student 1"]
    await pay(records, student, "4000")
    mail.works = True
    clock.forward(days=10)
    await worker.run_once()
    assert await inbox(parent) == mail.to(parent) == []


async def test_a_large_school_is_saved_in_parts(
    world: World,
    records: Records,
    family: Family,
    mail: MailServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker, "ROWS_AT_ONCE", 2)
    parents = [family[1]] + [
        (await add_family(world, records, number))[1] for number in ("2", "3", "4", "5")
    ]
    await records.charge([("Term 2", "2026-09-20", "4000")])
    await worker.run_once()
    for parent in parents:
        assert len(mail.to(parent)) == 1


async def test_a_part_payment_shows_what_is_left(
    records: Records, family: Family, mail: MailServer
) -> None:
    student, _ = family
    await records.charge([("Term 2", "2026-09-20", "4000")])
    await pay(records, student, "1500")
    await worker.run_once()
    assert "2,500.00 is left to pay" in mail.sent[-1][2]


async def test_reminders_wait_for_the_morning(
    records: Records, family: Family, mail: MailServer, clock: Clock
) -> None:
    await records.charge([("Term 2", "2026-09-20", "4000")])
    clock.forward(hours=-3)
    await worker.run_once()
    assert mail.to(family[1]) == []
    clock.forward(hours=1)
    await worker.run_once()
    assert len(mail.to(family[1])) == 1


async def test_the_reminder_setting_has_limits(records: Records) -> None:
    for days in (-1, 61):
        response = await records.client.put("/notices/settings", json={"fee_reminder_days": days})
        assert response.status_code == 422


# US-5.4


async def test_a_failed_email_is_tried_three_more_times(
    records: Records, family: Family, mail: MailServer, clock: Clock
) -> None:
    mail.works = False
    await post(records, section_id=records.section)
    for attempt, wait in enumerate((1, 5, 30), start=1):
        await worker.run_once()
        [delivery] = await deliveries(records)
        assert (delivery["status"], delivery["attempts"]) == ("queued", attempt)
        # Not before its time.
        await worker.run_once()
        assert (await deliveries(records))[0]["attempts"] == attempt
        clock.forward(minutes=wait)
    await worker.run_once()
    clock.forward(days=1)
    await worker.run_once()
    [delivery] = await deliveries(records, "status=failed")
    assert (delivery["attempts"], delivery["email"]) == (4, family[1].email)
    assert await deliveries(records, "status=sent") == []
    # The notice is still in the app.
    assert await inbox(family[1]) == ["Sports day"]


async def test_a_retry_that_works_is_shown_as_sent(
    records: Records, family: Family, mail: MailServer, clock: Clock
) -> None:
    mail.works = False
    await post(records, section_id=records.section)
    await worker.run_once()
    mail.works = True
    clock.forward(minutes=1)
    await worker.run_once()
    [delivery] = await deliveries(records)
    assert (delivery["status"], delivery["attempts"]) == ("sent", 2)
    assert mail.to(family[1]) == ["Sports day"]


async def test_an_email_interrupted_by_a_restart_is_sent_later(
    records: Records,
    family: Family,
    mail: MailServer,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stop(to: str, subject: str, body: str) -> bool:
        raise RuntimeError("the server stopped")

    await post(records, section_id=records.section)
    with monkeypatch.context() as patch:
        patch.setattr(mailer, "send_email", stop)
        await worker.run_once()
    assert (await deliveries(records))[0]["status"] == "queued"
    await worker.run_once()
    assert mail.to(family[1]) == []
    clock.forward(minutes=5)
    await worker.run_once()
    assert mail.to(family[1]) == ["Sports day"]


async def test_a_long_queue_is_sent_completely_and_once(
    records: Records,
    mail: MailServer,
    owner: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    world: World,
    school: SchoolFixture,
) -> None:
    monkeypatch.setattr(worker, "BATCH", 2)
    for _ in range(4):
        await world.hire(school, "accountant")
    await post(records)
    mail.sent.clear()
    await asyncio.gather(*(worker.run_once() for _ in range(3)))
    notice = await first_notice(records)
    assert notice["emails"] == {"sent": 6}
    people = {delivery["email"] for delivery in await deliveries(records)}
    addresses = [to for to, _, _ in mail.sent if to in people]
    assert sorted(addresses) == sorted(people)


async def test_removed_people_get_no_more_email(
    world: World, school: SchoolFixture, records: Records, mail: MailServer
) -> None:
    accountant = await world.hire(school, "accountant")
    await post(records)
    staff_id = await records.staff_id(accountant.email)
    await call(records.client, "DELETE", f"/staff/{staff_id}")
    await worker.run_once()
    assert mail.to(accountant) == []


# US-5.5


async def test_a_parent_can_turn_email_off(
    records: Records, family: Family, mail: MailServer, clock: Clock, owner: AsyncEngine
) -> None:
    student, parent = family
    # One is already waiting when the parent decides.
    await post(records, "First")
    await call(parent.client, "PUT", "/my/messages/email", email_alerts=False)
    await post(records, "Second")
    await mark(records, owner, clock, student, "absent")
    clock.forward(minutes=16)
    await worker.run_once()
    assert mail.to(parent) == []
    assert await inbox(parent) == [ABSENT, "Second", "First"]
    assert {
        delivery["status"]
        for delivery in await deliveries(records)
        if delivery["email"] == parent.email
    } == {"off"}

    await post(records, "School closed", is_important=True)
    await worker.run_once()
    assert mail.to(parent) == ["School closed"]

    await call(parent.client, "PUT", "/my/messages/email", email_alerts=True)
    await post(records, "Third")
    await worker.run_once()
    assert mail.to(parent) == ["School closed", "Third"]


async def test_turning_email_off_is_for_one_person(
    school: SchoolFixture, records: Records, family: Family, mail: MailServer
) -> None:
    await call(family[1].client, "PUT", "/my/messages/email", email_alerts=False)
    page = await call(school.admin.client, "GET", "/my/messages")
    assert page["email_alerts"] is True
    await post(records)
    await worker.run_once()
    assert mail.to(school.admin) == ["Sports day"]


async def test_the_log_names_notices_and_settings(records: Records, clock: Clock) -> None:
    await post(records, "Now")
    await post(records, "Later", publish_at=(clock.at + timedelta(hours=1)).isoformat())
    await call(records.client, "DELETE", f"/notices/{(await first_notice(records))['id']}")
    await call(records.client, "PUT", "/notices/settings", fee_reminder_days=3)
    events = await call(records.client, "GET", "/audit-events")
    assert [event["action"] for event in events[:4]] == [
        "fees.reminder_days_changed",
        "notice.cancelled",
        "notice.scheduled",
        "notice.posted",
    ]
    assert events[0]["details"] == {"from": 7, "to": 3}
