"""US-1.4 staff and roles, US-1.6 isolation between schools, US-1.7 audit log."""

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app import database
from app.database import check_database_role, session_factory, set_context
from app.models import AiJob, AiUsage, Base, PaperVersion, QuestionPaper
from app.security import now
from tests.conftest import (
    OWNER_URL,
    Records,
    SchoolFixture,
    World,
    call,
    link_token,
    set_up_records,
)

STAFF_ROLES = ["school_admin", "accountant", "teacher"]


async def staff_id(school: SchoolFixture, email: str) -> str:
    staff = (await school.admin.client.get("/staff")).json()
    return next(member["id"] for member in staff if member["email"] == email)


@pytest.mark.parametrize("role", STAFF_ROLES)
async def test_admin_invites_staff_with_a_role(world: World, role: str) -> None:
    member = await world.hire(await world.make_school(), role)
    assert (await member.client.get("/auth/me")).json()["role"] == role


@pytest.mark.parametrize("role", ["platform_admin", "parent", ""])
async def test_other_roles_are_refused(world: World, role: str) -> None:
    school = await world.make_school()
    response = await school.admin.client.post(
        "/staff", json={"full_name": "X", "email": "x@example.com", "role": role}
    )
    assert response.status_code == 422


@pytest.mark.parametrize("role", ["accountant", "teacher"])
async def test_staff_without_permission_are_refused(world: World, role: str) -> None:
    school = await world.make_school()
    member = await world.hire(school, role)
    own_id = await staff_id(school, member.email)
    client = member.client
    assert (await client.get("/staff")).status_code == 403
    assert (await client.get("/audit-events")).status_code == 403
    assert (await client.get("/platform/schools")).status_code == 403
    promote = await client.patch(f"/staff/{own_id}", json={"role": "school_admin"})
    assert promote.status_code == 403


async def test_role_changes_apply_on_the_next_request(world: World) -> None:
    school = await world.make_school()
    second = await world.hire(school, "school_admin")
    assert (await second.client.get("/staff")).status_code == 200

    path = f"/staff/{await staff_id(school, second.email)}"
    await school.admin.client.patch(path, json={"role": "teacher"})
    assert (await second.client.get("/staff")).status_code == 403
    assert (await school.admin.client.delete(path)).status_code == 204
    assert (await second.client.get("/auth/me")).status_code == 401
    assert (await second.submit_password()).status_code == 403


async def test_promotion_to_admin_needs_the_second_step(world: World) -> None:
    school = await world.make_school()
    teacher = await world.hire(school, "teacher")
    path = f"/staff/{await staff_id(school, teacher.email)}"
    await school.admin.client.patch(path, json={"role": "school_admin"})
    assert (await teacher.client.get("/staff")).status_code == 401
    await teacher.sign_in()
    assert teacher.secret
    assert (await teacher.client.get("/staff")).status_code == 200


async def test_removing_an_invited_person_stops_their_link(world: World) -> None:
    school = await world.make_school()
    email = f"gone-{school.id}@example.com"
    invited = await school.admin.client.post(
        "/staff", json={"full_name": "Gone", "email": email, "role": "teacher"}
    )
    token = link_token(world.outbox[-1][1])
    await school.admin.client.delete(f"/staff/{invited.json()['staff']['id']}")
    response = await school.admin.client.post("/auth/invites/lookup", json={"token": token})
    assert response.status_code == 400


async def test_the_last_admin_cannot_leave(world: World) -> None:
    school = await world.make_school()
    path = f"/staff/{await staff_id(school, school.admin.email)}"
    assert (await school.admin.client.delete(path)).status_code == 409
    response = await school.admin.client.patch(path, json={"role": "teacher"})
    assert response.status_code == 409


async def test_two_admins_cannot_remove_each_other_at_once(
    world: World, owner: AsyncEngine
) -> None:
    school = await world.make_school()
    second = await world.hire(school, "school_admin")
    first_id = await staff_id(school, school.admin.email)
    second_id = await staff_id(school, second.email)
    await asyncio.gather(
        school.admin.client.delete(f"/staff/{second_id}"),
        second.client.delete(f"/staff/{first_id}"),
    )
    async with owner.connect() as connection:
        admins = await connection.scalar(
            text("SELECT count(*) FROM memberships WHERE school_id = :id AND status = 'active'"),
            {"id": school.id},
        )
    assert admins == 1


async def test_schools_cannot_see_or_change_each_others_staff(world: World) -> None:
    ours, theirs = await world.make_school(), await world.make_school()
    teacher = await world.hire(theirs, "teacher")
    their_id = await staff_id(theirs, teacher.email)

    emails = {member["email"] for member in (await ours.admin.client.get("/staff")).json()}
    assert emails == {ours.admin.email}
    path = f"/staff/{their_id}"
    changed = await ours.admin.client.patch(path, json={"role": "accountant"})
    missing = await ours.admin.client.patch(f"/staff/{uuid.uuid4()}", json={"role": "accountant"})
    assert (changed.status_code, changed.json()) == (404, missing.json())
    assert (await ours.admin.client.delete(path)).status_code == 404
    opened = await ours.admin.client.post("/auth/open-school", json={"school_id": theirs.id})
    assert opened.status_code == 404


async def test_a_person_in_two_schools_sees_one_at_a_time(world: World) -> None:
    ours, theirs = await world.make_school(), await world.make_school()
    member = await world.hire(ours, "school_admin")
    await theirs.admin.client.post(
        "/staff", json={"full_name": "Shared", "email": member.email, "role": "teacher"}
    )
    token = link_token(world.outbox[-1][1])
    accepted = await member.client.post("/auth/invites/accept", json={"token": token})
    assert accepted.status_code == 200

    their_id = await staff_id(theirs, member.email)
    await member.client.post("/auth/open-school", json={"school_id": ours.id})
    assert their_id not in {m["id"] for m in (await member.client.get("/staff")).json()}
    promote = await member.client.patch(f"/staff/{their_id}", json={"role": "school_admin"})
    assert promote.status_code == 404

    await member.client.post("/auth/open-school", json={"school_id": theirs.id})
    assert (await member.client.get("/auth/me")).json()["role"] == "teacher"
    assert (await member.client.get("/staff")).status_code == 403


OTHER_SCHOOL_ROWS = {
    "schools": "id = :school",
    "users": "id IN (SELECT user_id FROM memberships WHERE school_id = :school)",
    "memberships": "school_id = :school",
    "user_sessions": "school_id = :school",
    "user_tokens": "school_id = :school",
    "recovery_codes": "user_id IN (SELECT user_id FROM memberships WHERE school_id = :school)",
    "audit_events": "school_id = :school",
    "academic_years": "school_id = :school",
    "classes": "school_id = :school",
    "subjects": "school_id = :school",
    "sections": "school_id = :school",
    "teacher_assignments": "school_id = :school",
    "students": "school_id = :school",
    "guardians": "school_id = :school",
    "student_guardians": "school_id = :school",
    "enrolments": "school_id = :school",
    "consents": "school_id = :school",
    "holidays": "school_id = :school",
    "holiday_classes": "school_id = :school",
    "attendance_sessions": "school_id = :school",
    "attendance_records": "school_id = :school",
    "fee_structures": "school_id = :school",
    "fee_instalments": "school_id = :school",
    "fee_items": "school_id = :school",
    "invoices": "school_id = :school",
    "concessions": "school_id = :school",
    "concession_lines": "school_id = :school",
    "payments": "school_id = :school",
    "payment_lines": "school_id = :school",
    "notices": "school_id = :school",
    "notice_files": "school_id = :school",
    "notifications": "school_id = :school",
    "question_papers": "school_id = :school",
    "ai_jobs": "school_id = :school",
    "paper_versions": "school_id = :school",
    "ai_usage": "school_id = :school",
    # Belongs to no school, so all of it is hidden from every school.
    "maintenance_runs": "true",
}
UPDATES = {
    "schools": "name = 'x'",
    "users": "password_hash = 'x'",
    "memberships": "role = 'teacher'",
    "user_sessions": "revoked_at = now()",
    "user_tokens": "used_at = NULL",
    "recovery_codes": "used_at = NULL",
    "audit_events": "action = 'x'",
    "academic_years": "name = 'x'",
    "classes": "name = 'x'",
    "subjects": "name = 'x'",
    "sections": "name = 'x'",
    "teacher_assignments": "section_id = section_id",
    "students": "full_name = 'x'",
    "guardians": "membership_id = NULL",
    "student_guardians": "relationship = 'x'",
    "enrolments": "section_id = section_id",
    "consents": "action = 'withdrawn'",
    "holidays": "name = 'x'",
    "holiday_classes": "class_id = class_id",
    "attendance_sessions": "saved_by_email = 'x'",
    "attendance_records": "status = 'absent'",
    "fee_structures": "replaced_at = now()",
    "fee_instalments": "name = 'x'",
    "fee_items": "amount = 1",
    "invoices": "amount = 1",
    "concessions": "withdrawn_at = now()",
    "concession_lines": "amount = 1",
    "payments": "amount = 1",
    "payment_lines": "amount = 1",
    "notices": "published_at = now()",
    "notice_files": "notice_id = NULL",
    "notifications": "read_at = now()",
    "question_papers": "title = 'x'",
    "ai_jobs": "status = 'failed'",
    "paper_versions": "number = 9",
    "ai_usage": "cost = 0",
    "maintenance_runs": "seconds = 0",
}
INSERTS = {
    "schools": "(id, name, board, timezone) VALUES (:id, 'x', 'x', 'UTC')",
    "users": "(id, email) VALUES (:id, 'intruder@example.com')",
    "memberships": "(id, school_id, user_id, full_name, role, status)"
    " VALUES (:id, :school, :user, 'x', 'school_admin', 'active')",
    "user_sessions": "(id, user_id, school_id, second_step_passed, token_hash, expires_at)"
    " VALUES (:id, :user, :school, true, 'x', now() + interval '1 day')",
    "user_tokens": "(id, user_id, school_id, purpose, token_hash, expires_at)"
    " VALUES (:id, :user, :school, 'reset', 'x', now() + interval '1 day')",
    "recovery_codes": "(id, user_id, code_hash) VALUES (:id, :user, 'x')",
    "audit_events": "(school_id, actor_user_id, actor_email, action, details)"
    " VALUES (:school, :user, 'x', 'x', '{}')",
    "academic_years": "(id, school_id, name, starts_on, ends_on, is_current)"
    " VALUES (:id, :school, 'x', '2026-01-01', '2026-12-31', false)",
    "classes": "(id, school_id, name) VALUES (:id, :school, 'x')",
    "subjects": "(id, school_id, name) VALUES (:id, :school, 'x')",
    "sections": "(id, school_id, academic_year_id, class_id, name)"
    " VALUES (:id, :school, :id, :id, 'x')",
    "teacher_assignments": "(id, school_id, section_id, subject_id, membership_id)"
    " VALUES (:id, :school, :id, :id, :id)",
    "students": "(id, school_id, admission_number, full_name, date_of_birth)"
    " VALUES (:id, :school, 'x', 'x', '2015-01-01')",
    "guardians": "(id, school_id, full_name) VALUES (:id, :school, 'x')",
    "student_guardians": "(id, school_id, student_id, guardian_id, relationship)"
    " VALUES (:id, :school, :id, :id, 'x')",
    "enrolments": "(id, school_id, student_id, academic_year_id, section_id)"
    " VALUES (:id, :school, :id, :id, :id)",
    "consents": "(school_id, student_id, guardian_id, purpose, version, action, decided_on,"
    " recorded_by_user_id, recorded_by_email)"
    " VALUES (:school, :user, :user, 'x', 'x', 'given', '2026-01-01', :user, 'x')",
    "holidays": "(id, school_id, name, starts_on, ends_on, whole_school)"
    " VALUES (:id, :school, 'x', '2026-01-01', '2026-01-01', true)",
    "holiday_classes": "(id, school_id, holiday_id, class_id) VALUES (:id, :school, :id, :id)",
    "attendance_sessions": "(id, school_id, section_id, day, saved_by_email)"
    " VALUES (:id, :school, :id, '2026-01-01', 'x')",
    "attendance_records": "(id, school_id, session_id, student_id, day, status)"
    " VALUES (:id, :school, :id, :id, '2026-01-01', 'present')",
    "fee_structures": "(id, school_id, academic_year_id, class_id, created_by_email)"
    " VALUES (:id, :school, :id, :id, 'x')",
    "fee_instalments": "(id, school_id, academic_year_id, structure_id, number, name, due_on)"
    " VALUES (:id, :school, :id, :id, 1, 'x', '2026-01-01')",
    "fee_items": "(id, school_id, instalment_id, position, name, amount)"
    " VALUES (:id, :school, :id, 1, 'x', 1)",
    "invoices": "(id, school_id, student_id, academic_year_id, instalment_number, instalment_id,"
    " amount) VALUES (:id, :school, :id, :id, 1, :id, 1)",
    "concessions": "(id, school_id, student_id, academic_year_id, kind, value, reason,"
    " created_by_email) VALUES (:id, :school, :id, :id, 'amount', 1, 'x', 'x')",
    "concession_lines": "(id, school_id, concession_id, invoice_id, amount)"
    " VALUES (:id, :school, :id, :id, 1)",
    "payments": "(id, school_id, student_id, academic_year_id, receipt_number, request_key, method,"
    " amount, received_on, recorded_by_email)"
    " VALUES (:id, :school, :id, :id, 1, :id, 'cash', 1, '2026-01-01', 'x')",
    "payment_lines": "(id, school_id, payment_id, invoice_id, amount)"
    " VALUES (:id, :school, :id, :id, 1)",
    "notices": "(id, school_id, title, body, is_important, publish_at, created_by_email)"
    " VALUES (:id, :school, 'x', 'x', false, now(), 'x')",
    "notice_files": "(id, school_id, uploaded_by_user_id, name, content_type, size, content)"
    " VALUES (:id, :school, :user, 'x', 'image/png', 1, 'x')",
    "notifications": "(id, school_id, membership_id, kind, notice_id, email_status,"
    " next_attempt_at) VALUES (:id, :school, :id, 'notice', :id, 'off', now())",
    "question_papers": "(id, school_id, membership_id, class_id, subject_id, title, request)"
    " VALUES (:id, :school, :id, :id, :id, 'x', '{}')",
    "ai_jobs": "(id, school_id, paper_id, membership_id, kind, details, status, next_attempt_at)"
    " VALUES (:id, :school, :id, :id, 'paper', '{}', 'queued', now())",
    "paper_versions": "(id, school_id, paper_id, number, content)"
    " VALUES (:id, :school, :id, 1, '{}')",
    "ai_usage": "(id, school_id, job_id, membership_id, model, input_tokens, output_tokens, cost)"
    " VALUES (:id, :school, :id, :id, 'x', 1, 1, 1)",
    "maintenance_runs": "(kind, finished_at, seconds, details) VALUES ('backup', now(), 1, '{}')",
}
# Only the operator's commands write these, as the table owner.
READ_ONLY = {"maintenance_runs"}
# The web app may delete these within its own school. Every other table refuses.
DELETABLE = {
    "classes",
    "subjects",
    "sections",
    "teacher_assignments",
    "student_guardians",
    "holidays",
    "holiday_classes",
    "fee_structures",
    "fee_instalments",
    "fee_items",
    "notices",
    "notice_files",
}


def test_every_table_is_covered_by_the_isolation_test() -> None:
    tables = set(Base.metadata.tables)
    assert tables == set(OTHER_SCHOOL_ROWS) == set(UPDATES) == set(INSERTS)


async def add_paper(school: SchoolFixture, records: Records, teacher: str) -> None:
    """A paper with a draft and its cost, without asking an AI service."""
    ids = {"school_id": uuid.UUID(school.id), "membership_id": uuid.UUID(teacher)}
    async with session_factory() as db:
        await set_context(db, "school", school_id=ids["school_id"])
        paper = QuestionPaper(
            id=uuid.uuid4(),
            class_id=uuid.UUID(records.class_id),
            subject_id=uuid.UUID(records.subject),
            title="Test",
            request={},
            **ids,
        )
        db.add(paper)
        await db.flush()
        job = AiJob(
            id=uuid.uuid4(),
            paper_id=paper.id,
            kind="paper",
            details={},
            status="done",
            next_attempt_at=now(),
            **ids,
        )
        db.add(job)
        await db.flush()
        db.add(PaperVersion(school_id=ids["school_id"], paper_id=paper.id, number=1, content={}))
        db.add(AiUsage(job_id=job.id, model="x", input_tokens=1, output_tokens=1, cost=1, **ids))
        await db.commit()


async def fill_every_table(world: World, school: SchoolFixture) -> None:
    records = await set_up_records(school)
    teacher = await world.hire(school, "teacher")
    await records.assign(teacher)
    await add_paper(school, records, await records.staff_id(teacher.email))
    student = await records.add_student("1")
    guardian = (await records.student(student))["guardians"][0]["id"]
    await call(
        records.client,
        "POST",
        f"/students/{student}/consents",
        guardian_id=guardian,
        purpose="Photos",
        version="1",
        decided_on="2026-01-01",
    )
    await call(
        records.client,
        "PUT",
        f"/attendance/sections/{records.section}/day",
        day="2026-04-01",
        marks=[{"student_id": student, "status": "present"}],
        reason="Marked on paper",
    )
    await call(
        records.client,
        "POST",
        "/attendance/holidays",
        name="Trip",
        starts_on="2026-04-02",
        ends_on="2026-04-02",
        class_ids=[records.class_id],
    )
    await records.charge([("Term 1", "2026-04-10", "1000")])
    await call(
        records.client,
        "POST",
        f"/fees/students/{student}/concessions",
        kind="amount",
        value="100",
        reason="Sibling",
    )
    await call(
        records.client,
        "POST",
        f"/fees/students/{student}/payments",
        request_key=str(uuid.uuid4()),
        amount="50",
        method="cash",
    )
    await records.client.post("/notices/files?name=a.pdf", content=b"%PDF-1")
    await call(records.client, "POST", "/notices", title="Welcome", body="Hello")


@pytest.mark.parametrize("table", sorted(Base.metadata.tables))
async def test_database_refuses_another_schools_rows(
    world: World, owner: AsyncEngine, table: str
) -> None:
    ours, theirs = await world.make_school(), await world.make_school()
    await fill_every_table(world, theirs)
    where = OTHER_SCHOOL_ROWS[table]
    query = f"SELECT id::text FROM {table} WHERE {where}"
    if table in READ_ONLY:
        async with owner.begin() as connection:
            await connection.execute(text(f"INSERT INTO {table} {INSERTS[table]}"))
    async with owner.connect() as connection:
        school = {"school": theirs.id} if ":school" in where else {}
        their_rows = list(await connection.scalars(text(query), school))
        our_user = await connection.scalar(
            text("SELECT user_id FROM memberships WHERE school_id = :school"), {"school": ours.id}
        )
    assert their_rows, "the test needs rows that could leak"
    rows = {"rows": their_rows}

    async with session_factory() as db:
        await set_context(db, "school", school_id=uuid.UUID(ours.id), user_id=our_user)
        seen = await db.scalar(
            text(f"SELECT count(*) FROM {table} WHERE id::text = ANY(:rows)"), rows
        )
        assert seen == 0

    async with session_factory() as db:
        await set_context(db, "school", school_id=uuid.UUID(ours.id), user_id=our_user)
        try:
            result = await db.execute(
                text(f"UPDATE {table} SET {UPDATES[table]} WHERE id::text = ANY(:rows)"), rows
            )
            assert result.rowcount == 0
        except DBAPIError as error:
            assert "permission denied" in str(error)

    async with session_factory() as db:
        await set_context(db, "school", school_id=uuid.UUID(ours.id), user_id=our_user)
        statement = text(f"DELETE FROM {table} WHERE id::text = ANY(:rows)")
        if table in DELETABLE:
            assert (await db.execute(statement, rows)).rowcount == 0
        else:
            with pytest.raises(DBAPIError, match="permission denied"):
                await db.execute(statement, rows)

    async with session_factory() as db:
        await set_context(db, "school", school_id=uuid.UUID(ours.id), user_id=our_user)
        values = {"id": uuid.uuid4(), "school": uuid.UUID(theirs.id), "user": our_user}
        statement = text(f"INSERT INTO {table} {INSERTS[table]}")
        used = {key: value for key, value in values.items() if f":{key}" in INSERTS[table]}
        refusal = "permission denied" if table in READ_ONLY else "row-level security"
        with pytest.raises(DBAPIError, match=refusal):
            await db.execute(statement, used)


@pytest.mark.parametrize("table", sorted(Base.metadata.tables))
async def test_without_a_school_context_nothing_is_visible(world: World, table: str) -> None:
    async with session_factory() as db:
        assert await db.scalar(text(f"SELECT count(*) FROM {table}")) == 0


async def test_a_school_cannot_change_another_schools_threshold(world: World) -> None:
    ours, theirs = await world.make_school(), await world.make_school()
    async with session_factory() as db:
        await set_context(db, "school", school_id=uuid.UUID(ours.id))
        result = await db.execute(
            text("UPDATE schools SET attendance_threshold = 1 WHERE id = :id"),
            {"id": uuid.UUID(theirs.id)},
        )
        assert result.rowcount == 0


async def test_context_does_not_reach_the_next_transaction(world: World) -> None:
    school = await world.make_school()
    async with session_factory() as db:
        await set_context(db, "school", school_id=uuid.UUID(school.id))
        assert await db.scalar(text("SELECT count(*) FROM memberships")) == 1
        await db.commit()
        assert await db.scalar(text("SELECT count(*) FROM memberships")) == 0


async def test_web_app_role_cannot_make_a_platform_admin(world: World) -> None:
    async with session_factory() as db:
        await set_context(db, "auth")
        with pytest.raises(DBAPIError, match="permission denied"):
            await db.execute(text("UPDATE users SET is_platform_admin = true"))


async def test_app_refuses_to_start_as_the_table_owner(
    owner: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    await check_database_role()
    engine = create_async_engine(OWNER_URL)
    monkeypatch.setattr(database, "engine", engine)
    with pytest.raises(RuntimeError, match="bypasses row-level security"):
        await check_database_role()
    await engine.dispose()


async def test_log_shows_who_did_what_in_this_school_only(world: World) -> None:
    ours, theirs = await world.make_school(), await world.make_school()
    teacher = await world.hire(ours, "teacher")
    await teacher.submit_password("wrong password")
    path = f"/staff/{await staff_id(ours, teacher.email)}"
    await ours.admin.client.patch(path, json={"role": "accountant"})
    await ours.admin.client.delete(path)

    events = (await ours.admin.client.get("/audit-events")).json()
    log = [(event["actor_email"], event["action"]) for event in events]
    assert log == [
        (ours.admin.email, "staff.removed"),
        (ours.admin.email, "staff.role_changed"),
        (teacher.email, "auth.sign_in_failed"),
        (teacher.email, "auth.signed_in"),
        (teacher.email, "auth.invite_accepted"),
        (ours.admin.email, "staff.invited"),
        (ours.admin.email, "auth.signed_in"),
        (ours.admin.email, "auth.second_step_enabled"),
        (ours.admin.email, "auth.invite_accepted"),
        (world.platform.email, "staff.invited"),
        (world.platform.email, "school.created"),
    ]
    assert events[1]["details"] == {
        "email": teacher.email,
        "from": "teacher",
        "to": "accountant",
    }
    assert all(event["created_at"] for event in events)

    others = (await theirs.admin.client.get("/audit-events")).json()
    assert not {event["id"] for event in events} & {event["id"] for event in others}

    page = (await ours.admin.client.get("/audit-events", params={"limit": 2})).json()
    rest = await ours.admin.client.get("/audit-events", params={"before": page[-1]["id"]})
    assert page + rest.json() == events


@pytest.mark.parametrize(
    "statement",
    ["UPDATE audit_events SET action = 'x'", "DELETE FROM audit_events", "TRUNCATE audit_events"],
)
async def test_log_cannot_be_changed_even_by_the_table_owner(
    world: World, owner: AsyncEngine, statement: str
) -> None:
    with pytest.raises(DBAPIError, match="cannot be changed"):
        async with owner.begin() as connection:
            await connection.execute(text(statement))
