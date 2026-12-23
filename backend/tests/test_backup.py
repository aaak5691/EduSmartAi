"""US-7.1 backups that can be restored."""

import base64
import secrets
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app import backup, monitoring
from app.config import settings
from tests.conftest import BACKEND, OWNER_URL, World, set_up_records


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "backups"))
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    monkeypatch.setattr(settings, "backup_key", key)
    return tmp_path / "backups"


@pytest.fixture
async def empty_database(
    owner: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncEngine]:
    name = f"restored_{secrets.token_hex(4)}"
    url = make_url(OWNER_URL or "").set(database=name).render_as_string(hide_password=False)
    server = create_async_engine(OWNER_URL or "", isolation_level="AUTOCOMMIT")
    async with server.connect() as connection:
        await connection.execute(text(f"CREATE DATABASE {name} TEMPLATE template0"))
    monkeypatch.setattr(settings, "restore_database_url", url)
    engine = create_async_engine(url)
    yield engine
    await engine.dispose()
    async with server.connect() as connection:
        await connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    await server.dispose()


async def add_student(world: World) -> str:
    school = await world.make_school()
    name = f"Asha {secrets.token_hex(6)}"
    await (await set_up_records(school)).add_student("1", full_name=name)
    return name


async def test_backup_is_encrypted_and_restores_every_row(
    world: World, folder: Path, empty_database: AsyncEngine
) -> None:
    name = await add_student(world)
    await backup.make_backup()
    [file] = folder.iterdir()
    assert file.stat().st_mode & 0o777 == 0o600
    assert name.encode() not in file.read_bytes()
    assert b"PGDMP" not in file.read_bytes()

    assert "Restored" in await backup.restore(None)
    async with empty_database.connect() as connection:
        found = await connection.scalar(
            text("SELECT count(*) FROM students WHERE full_name = :name"), {"name": name}
        )
        assert found == 1
        # The app's role gets its rights back, and no more than those.
        rights = await connection.scalar(
            text(
                "SELECT has_table_privilege('edusmart_app', 'payments', 'INSERT')"
                " AND NOT has_table_privilege('edusmart_app', 'payments', 'UPDATE')"
            )
        )
        assert rights is True


async def test_restore_never_overwrites(
    world: World, folder: Path, empty_database: AsyncEngine
) -> None:
    await backup.make_backup()
    async with empty_database.begin() as connection:
        await connection.execute(text("CREATE TABLE precious (id int)"))
    with pytest.raises(backup.BackupError, match="not empty"):
        await backup.restore(None)
    async with empty_database.connect() as connection:
        tables = await connection.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        assert tables.all() == ["precious"]


async def test_restore_test_is_timed_recorded_and_cleaned_up(
    world: World, owner: AsyncEngine, folder: Path
) -> None:
    await backup.make_backup()
    assert "The restore works" in await backup.test_restore(None)
    async with owner.connect() as connection:
        left = await connection.scalar(
            text("SELECT count(*) FROM pg_database WHERE datname LIKE 'edusmart_restore_test_%'")
        )
    assert left == 0
    status = (await world.platform.client.get("/platform/system")).json()
    assert [run["kind"] for run in status["runs"][:2]] == ["restore_test", "backup"]
    assert status["runs"][0]["details"]["rows"] > 0
    assert status["runs"][0]["seconds"] >= 0
    assert (status["backup_overdue"], status["restore_test_overdue"]) == (False, False)


@pytest.mark.parametrize("damage", ["cut", "changed", "reordered", "key"])
async def test_a_damaged_backup_is_refused(
    owner: AsyncEngine,
    folder: Path,
    empty_database: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    monkeypatch.setattr(backup, "PIECE", 20_000)
    await backup.make_backup()
    [file] = folder.iterdir()
    content = file.read_bytes()
    start = len(backup.HEADER) + backup.SALT_BYTES
    pieces = []
    while start < len(content):
        end = start + 4 + int.from_bytes(content[start : start + 4])
        pieces.append(content[start:end])
        start = end
    assert len(pieces) > 3
    head = content[: len(backup.HEADER) + backup.SALT_BYTES]
    if damage == "cut":
        file.write_bytes(head + b"".join(pieces[:-1]))
    elif damage == "changed":
        file.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
    elif damage == "reordered":
        file.write_bytes(head + pieces[0] + pieces[2] + pieces[1] + b"".join(pieces[3:]))
    else:
        other = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
        monkeypatch.setattr(settings, "backup_key", other)
    with pytest.raises(backup.BackupError, match="damaged or incomplete"):
        await backup.restore(None)
    async with empty_database.connect() as connection:
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
            )
            == 0
        )


async def test_missing_rows_are_noticed(
    owner: AsyncEngine, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = backup._row_counts

    async def one_more(connection):  # type: ignore[no-untyped-def]
        return {**await real(connection), "students": 1_000_000}

    monkeypatch.setattr(backup, "_row_counts", one_more)
    await backup.make_backup()
    monkeypatch.setattr(backup, "_row_counts", real)
    with pytest.raises(backup.BackupError, match="students .1000000 saved"):
        await backup.test_restore(None)


async def test_a_failed_dump_leaves_no_file(
    owner: AsyncEngine, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = backup._dump
    monkeypatch.setattr(
        backup, "_dump", lambda path, manifest, snapshot: real(path, manifest, "nonsense")
    )
    with pytest.raises(backup.BackupError, match="pg_dump failed"):
        await backup.make_backup()
    assert list(folder.iterdir()) == []


async def test_old_backups_are_deleted_but_never_the_last_ones(folder: Path) -> None:
    folder.mkdir()
    now = datetime.now(UTC)

    def add(days: int) -> Path:
        time = (now - timedelta(days=days)).strftime(backup.TIME_FORMAT)
        path = folder / f"edusmart-{time}.backup"
        path.touch()
        return path

    old = [add(days) for days in range(100, 107)]
    other = folder / "notes.txt"
    other.touch()
    assert backup._delete_old() == 0
    recent = [add(days) for days in range(3)]
    assert backup._delete_old() == 3
    assert set(folder.iterdir()) == {other, *recent, *old[:4]}


async def test_late_backups_are_reported(
    world: World, owner: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "alert_email", "owner@example.com")
    monitoring.forget()
    async with owner.begin() as connection:
        await connection.execute(text("DELETE FROM maintenance_runs"))
        await connection.execute(
            text(
                "INSERT INTO maintenance_runs (kind, finished_at, seconds, details) VALUES"
                " ('backup', now() - interval '27 hours', 1, '{}'),"
                " ('restore_test', now() - interval '20 days', 1, '{}')"
            )
        )
    world.outbox.clear()
    await monitoring.check_once()
    await monitoring.check_once()
    assert [to for to, _ in world.outbox] == ["owner@example.com"]
    assert "The last one finished at" in world.outbox[0][1]
    monitoring.forget()


def test_the_commands_say_what_is_missing() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "app.cli", "backup"], cwd=BACKEND, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert result.stderr.strip() == "Set EDUSMART_BACKUP_DIR first."


@pytest.mark.parametrize("tool", ["pg_dump", "pg_restore"])
@pytest.mark.parametrize("version", ["18.1", None])
async def test_tools_of_another_version_are_refused(
    world: World,
    folder: Path,
    empty_database: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    version: str | None,
) -> None:
    if tool == "pg_restore":
        await backup.make_backup()
    if version:
        fake = tmp_path / tool
        fake.write_text(f"#!/bin/sh\necho '{tool} (PostgreSQL) {version}'\n")
        fake.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    run = backup.make_backup() if tool == "pg_dump" else backup.restore(None)
    with pytest.raises(backup.BackupError, match=f"{tool} of PostgreSQL"):
        await run
