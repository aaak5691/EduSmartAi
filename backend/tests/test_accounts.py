"""US-1.1 schools and invites, US-1.2 sign-in, US-1.3 reset, US-1.5 second step."""

import time

import pyotp
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.main import app
from tests.conftest import PASSWORD, Person, World, link_token, new_client

NEW_PASSWORD = "a different long password"


async def run(owner: AsyncEngine, sql: str, **params: object) -> None:
    async with owner.begin() as connection:
        await connection.execute(text(sql), params)


async def test_school_is_saved_with_name_board_and_timezone(world: World) -> None:
    school = await world.make_school()
    schools = (await world.platform.client.get("/platform/schools")).json()
    saved = next(s for s in schools if s["id"] == school.id)
    assert (saved["name"], saved["board"], saved["timezone"]) == (
        school.name,
        "CBSE",
        "Asia/Kolkata",
    )
    assert saved["has_admin"] is True


async def test_unknown_timezone_is_refused(world: World) -> None:
    response = await world.platform.client.post(
        "/platform/schools",
        json={
            "name": "X",
            "timezone": "Mars/One",
            "admin_name": "A",
            "admin_email": "a@example.com",
        },
    )
    assert response.status_code == 422


async def test_platform_admin_cannot_open_school_data(world: World) -> None:
    await world.make_school()
    assert (await world.platform.client.get("/staff")).status_code == 403
    assert (await world.platform.client.get("/audit-events")).status_code == 403


async def test_platform_admin_cannot_add_an_admin_to_a_running_school(world: World) -> None:
    school = await world.make_school()
    response = await world.platform.client.post(
        f"/platform/schools/{school.id}/admin-invites",
        json={"full_name": "Extra", "email": "extra@example.com"},
    )
    assert response.status_code == 409


async def test_only_platform_admin_can_manage_schools(world: World) -> None:
    school = await world.make_school()
    assert (await school.admin.client.get("/platform/schools")).status_code == 403


async def test_invite_link_works_once(world: World) -> None:
    await world.make_school()
    token = link_token(world.outbox[-1][1])
    async with new_client() as client:
        response = await client.post(
            "/auth/invites/accept", json={"token": token, "password": NEW_PASSWORD}
        )
    assert response.status_code == 400


async def test_invite_link_expires_after_7_days(world: World, owner: AsyncEngine) -> None:
    school = await world.make_school()
    email = f"late-{school.id}@example.com"
    await school.admin.client.post(
        "/staff", json={"full_name": "Late", "email": email, "role": "teacher"}
    )
    token = link_token(world.outbox[-1][1])
    async with owner.connect() as connection:
        days = await connection.scalar(
            text(
                "SELECT extract(epoch FROM t.expires_at - t.created_at) / 86400 FROM user_tokens t"
                " JOIN users u ON u.id = t.user_id WHERE u.email = :email"
            ),
            {"email": email},
        )
    assert round(float(days), 2) == 7
    await run(
        owner,
        "UPDATE user_tokens SET expires_at = now() - interval '1 second'"
        " FROM users u WHERE u.id = user_id AND u.email = :email",
        email=email,
    )
    async with new_client() as client:
        response = await client.post("/auth/invites/lookup", json={"token": token})
    assert response.status_code == 400


async def test_inviting_again_replaces_the_first_link(world: World) -> None:
    school = await world.make_school()
    body = {"full_name": "Twice", "email": f"twice-{school.id}@example.com", "role": "teacher"}
    await school.admin.client.post("/staff", json=body)
    first = link_token(world.outbox[-1][1])
    await school.admin.client.post("/staff", json=body)
    second = link_token(world.outbox[-1][1])
    async with new_client() as client:
        assert (await client.post("/auth/invites/lookup", json={"token": first})).status_code == 400
        found = await client.post("/auth/invites/lookup", json={"token": second})
    assert found.json() == {
        "email": body["email"],
        "school_name": school.name,
        "needs_password": True,
    }


@pytest.mark.parametrize(("password", "status"), [("123456789", 422), ("1234567890", 200)])
async def test_password_needs_10_characters(world: World, password: str, status: int) -> None:
    school = await world.make_school()
    await school.admin.client.post(
        "/staff",
        json={"full_name": "P", "email": f"p-{school.id}@example.com", "role": "teacher"},
    )
    async with new_client() as client:
        response = await client.post(
            "/auth/invites/accept",
            json={"token": link_token(world.outbox[-1][1]), "password": password},
        )
    assert response.status_code == status


async def test_five_wrong_passwords_lock_sign_in_for_15_minutes(
    world: World, owner: AsyncEngine
) -> None:
    teacher = await world.hire(await world.make_school(), "teacher")
    for _ in range(4):
        assert (await teacher.submit_password("wrong password")).status_code == 401
    assert (await teacher.submit_password()).status_code == 200

    for _ in range(5):
        await teacher.submit_password("wrong password")
    assert (await teacher.submit_password()).status_code == 401

    shift = "UPDATE users SET locked_until = locked_until - interval '{}' WHERE email = :email"
    await run(owner, shift.format("14 minutes"), email=teacher.email)
    assert (await teacher.submit_password()).status_code == 401
    await run(owner, shift.format("1 minute"), email=teacher.email)
    assert (await teacher.submit_password("wrong password")).status_code == 401
    assert (await teacher.submit_password()).status_code == 200


async def test_wrong_codes_lock_sign_in_even_with_the_right_password(world: World) -> None:
    admin = (await world.make_school()).admin
    for _ in range(5):
        challenge = (await admin.submit_password()).json()["challenge"]
        await admin.client.post(
            "/auth/second-step/verify", json={"challenge": challenge, "code": "0000-0000"}
        )
    assert (await admin.submit_password()).status_code == 401


async def test_unknown_email_gets_the_same_answer_as_a_wrong_password(world: World) -> None:
    teacher = await world.hire(await world.make_school(), "teacher")
    wrong = await teacher.submit_password("wrong password")
    teacher.email = "nobody@example.com"
    unknown = await teacher.submit_password("wrong password")
    assert (wrong.status_code, wrong.json()) == (unknown.status_code, unknown.json())


async def test_session_lasts_30_days_and_ends_at_sign_out(world: World, owner: AsyncEngine) -> None:
    teacher = await world.hire(await world.make_school(), "teacher")
    cookie = (await teacher.submit_password()).headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert f"max-age={30 * 24 * 3600}" in cookie

    age = (
        "UPDATE user_sessions SET expires_at = expires_at - interval '{}'"
        " FROM users u WHERE u.id = user_id AND u.email = :email"
    )
    await run(owner, age.format("29 days"), email=teacher.email)
    assert (await teacher.client.post("/auth/refresh")).status_code == 200
    await run(owner, age.format("1 day"), email=teacher.email)
    assert (await teacher.client.post("/auth/refresh")).status_code == 401

    teacher.use(await teacher.submit_password())
    assert (await teacher.client.post("/auth/sign-out")).status_code == 204
    assert (await teacher.client.get("/auth/me")).status_code == 401
    assert (await teacher.client.post("/auth/refresh")).status_code == 401


async def test_copied_session_cookie_ends_the_session(world: World, owner: AsyncEngine) -> None:
    teacher = await world.hire(await world.make_school(), "teacher")
    old = teacher.client.cookies["edusmart_session"]
    assert (await teacher.client.post("/auth/refresh")).status_code == 200
    async with new_client() as thief:
        thief.cookies.set("edusmart_session", old)
        assert (await thief.post("/auth/refresh")).status_code == 200  # Within the tab grace.
        await run(owner, "UPDATE user_sessions SET rotated_at = rotated_at - interval '1 minute'")
        assert (await thief.post("/auth/refresh")).status_code == 401
    assert (await teacher.client.get("/auth/me")).status_code == 401


async def test_reset_link_works_once_and_signs_out_other_devices(world: World) -> None:
    teacher = await world.hire(await world.make_school(), "teacher")
    await teacher.client.post("/auth/forgot-password", json={"email": teacher.email})
    assert world.outbox[-1][0] == teacher.email
    body = {"token": link_token(world.outbox[-1][1]), "password": NEW_PASSWORD}
    assert (await teacher.client.post("/auth/reset-password", json=body)).status_code == 200
    assert (await teacher.client.get("/auth/me")).status_code == 401
    assert (await teacher.submit_password(PASSWORD)).status_code == 401
    assert (await teacher.submit_password(NEW_PASSWORD)).status_code == 200
    assert (await teacher.client.post("/auth/reset-password", json=body)).status_code == 400


async def test_reset_link_expires_after_1_hour(world: World, owner: AsyncEngine) -> None:
    teacher = await world.hire(await world.make_school(), "teacher")
    await teacher.client.post("/auth/forgot-password", json={"email": teacher.email})
    body = {"token": link_token(world.outbox[-1][1]), "password": NEW_PASSWORD}
    age = (
        "UPDATE user_tokens SET expires_at = expires_at - interval '{}' FROM users u"
        " WHERE u.id = user_id AND u.email = :email AND purpose = 'reset'"
    )
    await run(owner, age.format("60 minutes"), email=teacher.email)
    assert (await teacher.client.post("/auth/reset-password", json=body)).status_code == 400
    await run(owner, age.format("-1 minutes"), email=teacher.email)
    assert (await teacher.client.post("/auth/reset-password", json=body)).status_code == 200


async def test_forgot_password_does_not_reveal_accounts(world: World) -> None:
    teacher = await world.hire(await world.make_school(), "teacher")
    sent = len(world.outbox)
    known = await teacher.client.post("/auth/forgot-password", json={"email": teacher.email})
    unknown = await teacher.client.post(
        "/auth/forgot-password", json={"email": "nobody@example.com"}
    )
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    assert len(world.outbox) == sent + 1


async def test_admins_need_a_code_and_teachers_do_not(world: World) -> None:
    school = await world.make_school()
    teacher = await world.hire(school, "teacher")
    assert (await teacher.submit_password()).json()["status"] == "signed_in"
    for admin in (school.admin, world.platform):
        response = await admin.submit_password()
        assert response.json()["status"] == "code_required"
        assert "access_token" not in response.json()
        assert "set-cookie" not in response.headers


async def verify(person: Person, code: str) -> int:
    challenge = (await person.submit_password()).json()["challenge"]
    response = await person.client.post(
        "/auth/second-step/verify", json={"challenge": challenge, "code": code}
    )
    return response.status_code


async def test_a_code_cannot_be_used_twice(world: World) -> None:
    admin = (await world.make_school()).admin
    assert admin.secret
    code = pyotp.TOTP(admin.secret).at(int(time.time()) + 30)
    assert await verify(admin, code) == 200
    assert await verify(admin, code) == 401


async def test_recovery_codes_work_once(world: World) -> None:
    admin = (await world.make_school()).admin
    assert len(set(admin.recovery_codes)) == 10
    assert await verify(admin, admin.recovery_codes[0]) == 200
    assert await verify(admin, admin.recovery_codes[0]) == 401
    assert await verify(admin, admin.recovery_codes[1]) == 200


async def test_password_alone_cannot_replace_the_second_step(world: World) -> None:
    admin = (await world.make_school()).admin
    challenge = (await admin.submit_password()).json()["challenge"]
    response = await admin.client.post("/auth/second-step/setup", json={"challenge": challenge})
    assert response.status_code == 409


async def test_a_challenge_is_not_an_access_token(world: World) -> None:
    admin = (await world.make_school()).admin
    challenge = (await admin.submit_password()).json()["challenge"]
    admin.client.headers["Authorization"] = f"Bearer {challenge}"
    assert (await admin.client.get("/auth/me")).status_code == 401


async def test_every_route_needs_sign_in_unless_listed() -> None:
    public = {
        "/api/v1/auth/sign-in",
        "/api/v1/auth/second-step/setup",
        "/api/v1/auth/second-step/confirm",
        "/api/v1/auth/second-step/verify",
        "/api/v1/auth/refresh",
        "/api/v1/auth/sign-out",
        "/api/v1/auth/invites/lookup",
        "/api/v1/auth/invites/accept",
        "/api/v1/auth/forgot-password",
        "/api/v1/auth/reset-password",
        "/api/v1/health",
        "/health",
    }
    open_paths = {
        path
        for path, operations in app.openapi()["paths"].items()
        for operation in operations.values()
        if not operation.get("security")
    }
    assert open_paths == public
