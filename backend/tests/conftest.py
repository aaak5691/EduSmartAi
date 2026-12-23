"""Tests need a real PostgreSQL. Set EDUSMART_TEST_OWNER_URL to an empty database's owner."""

import os
import re
import secrets
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pyotp
import pytest
from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url

OWNER_URL = os.environ.get("EDUSMART_TEST_OWNER_URL")
if not OWNER_URL:
    pytest.exit("Set EDUSMART_TEST_OWNER_URL to a disposable PostgreSQL database.", returncode=2)

APP_PASSWORD = secrets.token_hex(16)
os.environ |= {
    "EDUSMART_ENVIRONMENT": "development",
    "EDUSMART_MIGRATION_DATABASE_URL": OWNER_URL,
    "EDUSMART_DATABASE_URL": make_url(OWNER_URL)
    .set(username="edusmart_app", password=APP_PASSWORD)
    .render_as_string(hide_password=False),
    "EDUSMART_JWT_SECRET": secrets.token_hex(32),
    "EDUSMART_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    # Keys in a developer's .env must not reach the tests, which would then cost money.
    "EDUSMART_AI_PROVIDER": "nvidia",
    "EDUSMART_NVIDIA_API_KEY": "",
    "EDUSMART_ANTHROPIC_API_KEY": "",
}

from httpx import ASGITransport, AsyncClient, Response  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine  # noqa: E402

from app import mailer  # noqa: E402
from app.cli import create_platform_admin  # noqa: E402
from app.main import app  # noqa: E402

BACKEND = Path(__file__).parent.parent
PASSWORD = "correct horse battery"


@pytest.fixture(scope="session")
async def owner() -> AsyncIterator[AsyncEngine]:
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, check=True)
    engine = create_async_engine(OWNER_URL)
    async with engine.begin() as connection:
        await connection.execute(text(f"ALTER ROLE edusmart_app LOGIN PASSWORD '{APP_PASSWORD}'"))
    yield engine
    await engine.dispose()


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []

    async def capture(to: str, subject: str, body: str) -> bool:
        sent.append((to, body))
        return True

    monkeypatch.setattr(mailer, "send_email", capture)
    return sent


def link_token(body: str) -> str:
    match = re.search(r"#(\S+)", body)
    assert match
    return match.group(1)


async def call(client: AsyncClient, method: str, path: str, /, **body: Any) -> Any:
    """For steps that must work. Tests of refusals use the client directly."""
    response = await client.request(method, path, json=body or None)
    assert response.is_success, f"{method} {path}: {response.text}"
    return response.json() if response.content else None


def new_client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/v1")


@dataclass
class Person:
    email: str
    client: AsyncClient
    secret: str | None = None
    recovery_codes: list[str] = field(default_factory=list)

    def use(self, response: Response) -> None:
        self.client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"

    async def accept(self, token: str) -> None:
        response = await self.client.post(
            "/auth/invites/accept", json={"token": token, "password": PASSWORD}
        )
        assert response.status_code == 200, response.text

    async def submit_password(self, password: str = PASSWORD) -> Response:
        return await self.client.post(
            "/auth/sign-in", json={"email": self.email, "password": password}
        )

    async def sign_in(self) -> None:
        """First sign-in for anyone. Sets up the second step when it is asked for."""
        response = await self.submit_password()
        assert response.status_code == 200, response.text
        if response.json()["status"] == "setup_required":
            challenge = response.json()["challenge"]
            setup = await self.client.post("/auth/second-step/setup", json={"challenge": challenge})
            self.secret = setup.json()["secret"]
            response = await self.client.post(
                "/auth/second-step/confirm",
                json={"challenge": challenge, "code": pyotp.TOTP(self.secret).now()},
            )
            assert response.status_code == 200, response.text
            self.recovery_codes = response.json()["recovery_codes"]
        self.use(response)


@dataclass
class SchoolFixture:
    id: str
    name: str
    admin: Person


@dataclass
class World:
    outbox: list[tuple[str, str]]
    platform: Person
    make_school: Callable[[], Awaitable[SchoolFixture]]
    hire: Callable[[SchoolFixture, str], Awaitable[Person]]


@pytest.fixture
async def world(owner: AsyncEngine, outbox: list[tuple[str, str]]) -> AsyncIterator[World]:
    clients: list[AsyncClient] = []

    def person(kind: str) -> Person:
        client = new_client()
        clients.append(client)
        return Person(f"{kind}-{secrets.token_hex(4)}@example.com", client)

    platform = person("platform")
    await platform.accept(link_token(await create_platform_admin(platform.email)))
    await platform.sign_in()

    async def make_school() -> SchoolFixture:
        admin = person("admin")
        name = f"School {secrets.token_hex(4)}"
        response = await platform.client.post(
            "/platform/schools",
            json={"name": name, "admin_name": "Asha Admin", "admin_email": admin.email},
        )
        assert response.status_code == 201, response.text
        await admin.accept(link_token(outbox[-1][1]))
        await admin.sign_in()
        return SchoolFixture(response.json()["school"]["id"], name, admin)

    async def hire(school: SchoolFixture, role: str) -> Person:
        member = person(role)
        response = await school.admin.client.post(
            "/staff", json={"full_name": f"Test {role}", "email": member.email, "role": role}
        )
        assert response.status_code == 201, response.text
        await member.accept(link_token(outbox[-1][1]))
        await member.sign_in()
        return member

    yield World(outbox, platform, make_school, hire)
    for client in clients:
        await client.aclose()


GUARDIAN = {
    "full_name": "Meena Rao",
    "relationship": "Mother",
    "phone": "9876543210",
    "email": None,
}


@dataclass
class Records:
    """One school year with a class, a section and a subject."""

    client: AsyncClient
    year: str
    class_id: str
    section: str
    subject: str

    async def add_section(self, name: str, year: str | None = None) -> str:
        section = await call(
            self.client,
            "POST",
            "/academics/sections",
            academic_year_id=year or self.year,
            class_id=self.class_id,
            name=name,
        )
        return section["id"]

    async def add_student(self, number: str, **changes: Any) -> str:
        student = {
            "admission_number": number,
            "full_name": f"Student {number}",
            "date_of_birth": "2015-06-01",
            "section_id": self.section,
            "guardians": [GUARDIAN],
        } | changes
        return (await call(self.client, "POST", "/students", **student))["id"]

    async def student(self, student_id: str) -> dict[str, Any]:
        return await call(self.client, "GET", f"/students/{student_id}")

    async def staff_id(self, email: str) -> str:
        staff = await call(self.client, "GET", "/staff")
        return next(member["id"] for member in staff if member["email"] == email)

    async def assign(self, teacher: Person, section: str | None = None) -> str:
        assignment = await call(
            self.client,
            "POST",
            f"/academics/sections/{section or self.section}/assignments",
            subject_id=self.subject,
            staff_id=await self.staff_id(teacher.email),
        )
        return assignment["id"]

    async def add_structure(
        self, terms: list[tuple[str, str, str]], replaces: str | None = None
    ) -> dict[str, Any]:
        """Each term is a name, a due date and a tuition amount."""
        await call(
            self.client,
            "POST",
            "/fees/structures",
            academic_year_id=self.year,
            class_id=self.class_id,
            replaces_id=replaces,
            instalments=[
                {"name": name, "due_on": due_on, "items": [{"name": "Tuition", "amount": amount}]}
                for name, due_on, amount in terms
            ],
        )
        return (await call(self.client, "GET", "/fees/structures"))[0]

    async def charge(self, terms: list[tuple[str, str, str]]) -> dict[str, Any]:
        """Adds a structure and creates the dues of every term."""
        structure = await self.add_structure(terms)
        for instalment in structure["instalments"]:
            await call(self.client, "POST", "/fees/dues", instalment_id=instalment["id"])
        return structure


async def set_up_records(school: SchoolFixture) -> Records:
    client = school.admin.client
    year = await call(
        client,
        "POST",
        "/academics/years",
        name="2026-27",
        starts_on="2026-04-01",
        ends_on="2027-03-31",
    )
    school_class = await call(client, "POST", "/academics/classes", name="Class 5")
    subject = await call(client, "POST", "/academics/subjects", name="Maths")
    records = Records(client, year["id"], school_class["id"], "", subject["id"])
    records.section = await records.add_section("A")
    return records
