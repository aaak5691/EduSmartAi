"""US-7.4 who may call each address. A new address fails these tests until it is listed here."""

import re
import uuid

import pytest
from fastapi.routing import APIRoute

from app.main import app
from tests.conftest import Person, World, call, link_token, new_client, set_up_records

PUBLIC = """
GET /health
GET /api/v1/health
POST /api/v1/auth/sign-in
POST /api/v1/auth/second-step/setup
POST /api/v1/auth/second-step/confirm
POST /api/v1/auth/second-step/verify
POST /api/v1/auth/refresh
POST /api/v1/auth/sign-out
POST /api/v1/auth/invites/lookup
POST /api/v1/auth/invites/accept
POST /api/v1/auth/forgot-password
POST /api/v1/auth/reset-password
"""

# Each answers only about the person asking and the children linked to them.
ANYONE_SIGNED_IN = """
GET /auth/me
POST /auth/open-school
GET /my/children
GET /my/children/{student_id}/attendance
GET /my/children/{student_id}/fees
GET /my/children/{student_id}/receipts/{payment_id}
"""
ANYONE_IN_A_SCHOOL = """
GET /my/messages
POST /my/messages/{message_id}/read
GET /my/messages/files/{file_id}
PUT /my/messages/email
"""
PLATFORM = """
GET /platform/system
GET /platform/schools
POST /platform/schools
PUT /platform/schools/{school_id}/ai-limit
POST /platform/schools/{school_id}/admin-invites
"""
ADMIN = """
GET /staff
POST /staff
PATCH /staff/{staff_id}
DELETE /staff/{staff_id}
POST /academics/years
PUT /academics/years/{year_id}
POST /academics/years/{year_id}/make-current
POST /academics/sections
PATCH /academics/sections/{section_id}
DELETE /academics/sections/{section_id}
POST /academics/sections/{section_id}/assignments
DELETE /academics/assignments/{assignment_id}
POST /academics/{kind}
PATCH /academics/{kind}/{item_id}
DELETE /academics/{kind}/{item_id}
GET /students/import/template
POST /students/import/check
POST /students/import
POST /students
PUT /students/{student_id}
PUT /students/{student_id}/section
POST /students/{student_id}/guardians
PUT /students/{student_id}/guardians/{guardian_id}
DELETE /students/{student_id}/guardians/{guardian_id}
POST /students/{student_id}/guardians/{guardian_id}/invite
DELETE /students/{student_id}/guardians/{guardian_id}/access
POST /students/{student_id}/consents
POST /students/{student_id}/consents/{consent_id}/withdraw
POST /promotions
GET /attendance/holidays
POST /attendance/holidays
DELETE /attendance/holidays/{holiday_id}
GET /attendance/settings
PUT /attendance/settings
GET /attendance/today
POST /fees/students/{student_id}/concessions
POST /fees/concessions/{concession_id}/withdraw
POST /notices/files
GET /notices/reach
POST /notices
GET /notices
DELETE /notices/{notice_id}
GET /notices/files/{file_id}
GET /notices/settings
PUT /notices/settings
GET /notices/deliveries
GET /ai-usage
GET /audit-events
GET /export
GET /guide
"""
ADMIN_AND_ACCOUNTANT = """
GET /academics
GET /academics/years/{year_id}/sections
GET /students
GET /students/{student_id}
GET /fees/structures
POST /fees/structures
POST /fees/dues
GET /fees/collection
GET /fees/collection/export
GET /fees/outstanding
GET /fees/outstanding/export
GET /fees/students/{student_id}
POST /fees/students/{student_id}/payments
GET /fees/payments/{payment_id}/receipt
POST /fees/payments/{payment_id}/reverse
"""
# Teachers only for the sections they are assigned to.
ADMIN_AND_TEACHER = """
GET /attendance/sections/{section_id}/day
PUT /attendance/sections/{section_id}/day
GET /attendance/sections/{section_id}/month
GET /attendance/sections/{section_id}/month/export
"""
TEACHER = """
GET /my/sections
GET /my/sections/{section_id}/students
GET /papers/options
GET /papers
POST /papers
GET /papers/{paper_id}
POST /papers/{paper_id}/retry
POST /papers/{paper_id}/stop
GET /papers/{paper_id}/versions/{number}
POST /papers/{paper_id}/versions
POST /papers/{paper_id}/replace-question
POST /papers/{paper_id}/approve
POST /papers/{paper_id}/reopen
GET /papers/{paper_id}/{document}.pdf
"""
SCHOOL_ROLES = {"school_admin", "accountant", "teacher", "parent"}
ACCESS = {
    f"{line.split()[0]} /api/v1{line.split()[1]}": roles
    for lines, roles in [
        (ANYONE_SIGNED_IN, SCHOOL_ROLES | {"platform"}),
        (ANYONE_IN_A_SCHOOL, SCHOOL_ROLES),
        (PLATFORM, {"platform"}),
        (ADMIN, {"school_admin"}),
        (ADMIN_AND_ACCOUNTANT, {"school_admin", "accountant"}),
        (ADMIN_AND_TEACHER, {"school_admin", "teacher"}),
        (TEACHER, {"teacher"}),
    ]
    for line in lines.strip().splitlines()
}
ROUTES = {
    f"{method} {route.path}"
    for route in app.routes
    if isinstance(route, APIRoute)
    for method in route.methods
}


def test_every_address_is_listed() -> None:
    assert ROUTES == ACCESS.keys() | set(PUBLIC.strip().splitlines())


def request_for(route: str) -> tuple[str, str]:
    method, path = route.split()
    path = path.removeprefix("/api/v1").replace("{kind}", "classes").replace("{number}", "1")
    path = path.replace("{document}", "paper").replace("{consent_id}", "1")
    return method, re.sub(r"\{\w+\}", str(uuid.uuid4()), path)


@pytest.mark.parametrize("route", sorted(ACCESS))
async def test_nobody_gets_in_without_signing_in(route: str) -> None:
    method, path = request_for(route)
    async with new_client() as client:
        assert (await client.request(method, path, json={})).status_code == 401


async def test_each_role_reaches_only_its_own_addresses(world: World) -> None:
    school = await world.make_school()
    records = await set_up_records(school)
    student = await records.add_student("1")
    guardian = (await records.student(student))["guardians"][0]
    parent = Person(f"parent-{school.id}@example.com", new_client())
    guardian_path = f"/students/{student}/guardians/{guardian['id']}"
    await call(
        records.client,
        "PUT",
        guardian_path,
        full_name="Meena",
        relationship="Mother",
        email=parent.email,
    )
    await call(records.client, "POST", f"{guardian_path}/invite")
    await parent.accept(link_token(world.outbox[-1][1]))
    await parent.sign_in()
    people = {
        "platform": world.platform,
        "school_admin": school.admin,
        "accountant": await world.hire(school, "accountant"),
        "teacher": await world.hire(school, "teacher"),
        "parent": parent,
    }
    wrong = []
    for route, allowed in ACCESS.items():
        for role, person in people.items():
            method, path = request_for(route)
            # Nothing exists under these ids, so whoever is let in gets 404 or 422, not a change.
            status = (await person.client.request(method, path, json={})).status_code
            if (status == 403) is (role in allowed) or status in (401, 500):
                wrong.append((route, role, status))
    await parent.client.aclose()
    assert wrong == []
