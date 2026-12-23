"""Encrypted backups and restoring them (US-7.1). Run through app/cli.py, by the table owner.

A backup is one file: a short header, then encrypted pieces. The first piece lists how many rows
each table had, the rest is what pg_dump wrote. Each piece is sealed with its number and whether
it is the last one, so a file that was changed, reordered or cut short is refused.
"""

import asyncio
import base64
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import insert, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.config import settings
from app.models import MaintenanceKind, MaintenanceRun

HEADER = b"EDUSMART BACKUP 1\n"
SALT_BYTES = 16
PIECE = 1_000_000
FILE_NAME = re.compile(r"edusmart-(\d{8}T\d{6}Z)\.backup")
TIME_FORMAT = "%Y%m%dT%H%M%SZ"
# Kept whatever their age, in case backups stopped for a while.
ALWAYS_KEEP = 7
APP_ROLE = "edusmart_app"


class BackupError(Exception):
    """Something the operator can act on."""


# The file


def _cipher(salt: bytes) -> AESGCM:
    if not settings.backup_key:
        raise BackupError("Set EDUSMART_BACKUP_KEY first.")
    # Each file gets its own key, so the numbers of the pieces can start at zero again.
    derive = HKDF(hashes.SHA256(), 32, salt, b"edusmart backup")
    return AESGCM(derive.derive(base64.urlsafe_b64decode(settings.backup_key)))


def _nonce(number: int, last: bool) -> bytes:
    return number.to_bytes(11) + bytes([last])


def _write(file: IO[bytes], pieces: Iterator[bytes]) -> None:
    salt = secrets.token_bytes(SALT_BYTES)
    cipher = _cipher(salt)
    file.write(HEADER + salt)
    number, piece = 0, next(pieces)
    while True:
        following = next(pieces, None)
        sealed = cipher.encrypt(_nonce(number, following is None), piece, None)
        file.write(len(sealed).to_bytes(4) + sealed)
        if following is None:
            return
        number, piece = number + 1, following


def _read(file: IO[bytes]) -> Iterator[bytes]:
    if file.read(len(HEADER)) != HEADER:
        raise BackupError("This is not an EduSmart AI backup.")
    cipher = _cipher(file.read(SALT_BYTES))
    number = 0
    size = file.read(4)
    while size:
        sealed = file.read(int.from_bytes(size))
        size = file.read(4)
        try:
            yield cipher.decrypt(_nonce(number, not size), sealed, None)
        except (InvalidTag, ValueError) as error:
            raise BackupError(
                "The backup is damaged or incomplete, or EDUSMART_BACKUP_KEY is not its key."
            ) from error
        number += 1


# PostgreSQL


def _url(value: str | None, name: str) -> URL:
    if not value:
        raise BackupError(f"Set {name} first.")
    return make_url(value)


def _owner_url() -> URL:
    return _url(settings.migration_database_url, "EDUSMART_MIGRATION_DATABASE_URL")


def _environment(url: URL) -> dict[str, str]:
    """For pg_dump and pg_restore. As arguments, the password would show in the process list."""
    ssl = url.query.get("ssl") or url.query.get("sslmode")
    values = {
        "PGHOST": url.host,
        "PGPORT": url.port and str(url.port),
        "PGUSER": url.username,
        "PGPASSWORD": url.password,
        "PGDATABASE": url.database,
        "PGSSLMODE": ssl if isinstance(ssl, str) else None,
    }
    return os.environ | {name: str(value) for name, value in values.items() if value}


async def _check_tool(connection: AsyncConnection, tool: str) -> None:
    """An older tool refuses a newer server, and what a newer one writes can fail on an older
    server. That would only show in the middle of a recovery."""
    server = int(await connection.scalar(text("SHOW server_version_num")) or 0) // 10_000
    try:
        output = await asyncio.to_thread(subprocess.check_output, [tool, "--version"], text=True)
    except FileNotFoundError as error:
        raise BackupError(f"Install {tool} of PostgreSQL {server} first.") from error
    match = re.search(r"\d+", output)
    if match is None or int(match[0]) != server:
        raise BackupError(
            f"The database is PostgreSQL {server}, but this machine runs {output.strip()}."
            f" Put {tool} of PostgreSQL {server} first on the PATH."
        )


async def _row_counts(connection: AsyncConnection) -> dict[str, int]:
    tables = await connection.scalars(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
    )
    quote = connection.dialect.identifier_preparer.quote
    return {
        table: await connection.scalar(text(f"SELECT count(*) FROM {quote(table)}")) or 0
        for table in tables.all()
    }


async def _record(kind: MaintenanceKind, started: float, details: dict[str, Any]) -> int:
    seconds = round(time.monotonic() - started)
    engine = create_async_engine(_owner_url())
    async with engine.begin() as connection:
        await connection.execute(
            insert(MaintenanceRun).values(
                kind=kind, finished_at=datetime.now(UTC), seconds=seconds, details=details
            )
        )
    await engine.dispose()
    return seconds


# Making backups


def _folder() -> Path:
    if not settings.backup_dir:
        raise BackupError("Set EDUSMART_BACKUP_DIR first.")
    return Path(settings.backup_dir)


def _backups() -> list[Path]:
    """Oldest first. The time is in the name, because copying a file changes its date."""
    return sorted(path for path in _folder().glob("*") if FILE_NAME.fullmatch(path.name))


def _dump(path: Path, manifest: dict[str, Any], snapshot: str) -> None:
    def pieces(process: subprocess.Popen[bytes], errors: IO[bytes]) -> Iterator[bytes]:
        yield json.dumps(manifest).encode()
        assert process.stdout
        while piece := process.stdout.read(PIECE):
            yield piece
        # Before the last piece is sealed, so a dump that failed never becomes a whole file.
        if process.wait() != 0:
            errors.seek(0)
            raise BackupError(f"pg_dump failed: {errors.read().decode(errors='replace').strip()}")

    command = ["pg_dump", "--format=custom", "--no-owner", f"--snapshot={snapshot}"]
    unfinished = path.with_suffix(".part")
    try:
        descriptor = os.open(unfinished, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with open(descriptor, "wb") as file, tempfile.TemporaryFile() as errors:
            with subprocess.Popen(
                command, env=_environment(_owner_url()), stdout=subprocess.PIPE, stderr=errors
            ) as process:
                try:
                    _write(file, pieces(process, errors))
                except BaseException:
                    process.kill()
                    raise
            file.flush()
            os.fsync(file.fileno())
        unfinished.rename(path)
    finally:
        unfinished.unlink(missing_ok=True)


def _delete_old() -> int:
    oldest = datetime.now(UTC) - timedelta(days=settings.backup_keep_days)
    old = []
    for path in _backups()[:-ALWAYS_KEEP]:
        match = FILE_NAME.fullmatch(path.name)
        assert match
        if datetime.strptime(match[1], TIME_FORMAT).replace(tzinfo=UTC) < oldest:
            old.append(path)
    for path in old:
        path.unlink()
    return len(old)


async def make_backup() -> str:
    started = time.monotonic()
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"edusmart-{datetime.now(UTC).strftime(TIME_FORMAT)}.backup"
    engine = create_async_engine(_owner_url())
    try:
        async with engine.connect() as connection:
            await _check_tool(connection, "pg_dump")
            await connection.rollback()
            # The rows are counted in the same moment of the database that pg_dump reads.
            await connection.execution_options(isolation_level="REPEATABLE READ")
            # Without this, another role than the owner would count and save only what it may see.
            await connection.execute(text("SET LOCAL row_security = off"))
            snapshot = await connection.scalar(text("SELECT pg_export_snapshot()"))
            manifest = {
                "taken_at": datetime.now(UTC).isoformat(),
                "version": await connection.scalar(text("SELECT version_num FROM alembic_version")),
                "rows": await _row_counts(connection),
            }
            assert isinstance(snapshot, str)
            await asyncio.to_thread(_dump, path, manifest, snapshot)
    finally:
        await engine.dispose()
    deleted = _delete_old()
    size = path.stat().st_size
    seconds = await _record(MaintenanceKind.BACKUP, started, {"file": path.name, "bytes": size})
    return (
        f"Saved {path} ({size / 1_000_000:.1f} MB) in {seconds} seconds."
        f" Deleted {deleted} old backups."
    )


# Restoring


def _run_restore(url: URL, pieces: Iterator[bytes]) -> None:
    command = ["pg_restore", "--no-owner", "--single-transaction", "--exit-on-error"]
    command.append(f"--dbname={url.database}")
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(
            command,
            env=_environment(url),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=errors,
        ) as process:
            assert process.stdin
            try:
                for piece in pieces:
                    process.stdin.write(piece)
                process.stdin.close()
            except BrokenPipeError:
                pass  # It stopped by itself, and says why below.
            except BaseException:
                # Nothing was saved yet: the restore is one transaction.
                process.kill()
                raise
        if process.returncode != 0:
            errors.seek(0)
            raise BackupError(
                f"pg_restore failed: {errors.read().decode(errors='replace').strip()}"
            )


async def _check_empty(connection: AsyncConnection) -> None:
    tables = await connection.scalar(
        text(
            "SELECT count(*) FROM pg_tables"
            " WHERE schemaname NOT IN ('pg_catalog', 'information_schema')"
        )
    )
    if tables:
        raise BackupError("The database to restore into is not empty. Nothing was changed.")


async def _check_restored(connection: AsyncConnection, manifest: dict[str, Any]) -> None:
    """Every row is back, and schools are still kept apart."""
    await connection.execute(text("SET LOCAL row_security = off"))
    rows = await _row_counts(connection)
    if rows != manifest["rows"]:
        wrong = [
            f"{table} ({manifest['rows'].get(table, 0)} saved, {rows.get(table, 0)} restored)"
            for table in sorted(rows.keys() | manifest["rows"].keys())
            if rows.get(table) != manifest["rows"].get(table)
        ]
        raise BackupError(f"These tables are not complete: {', '.join(wrong)}")
    version = await connection.scalar(text("SELECT version_num FROM alembic_version"))
    if version != manifest["version"]:
        raise BackupError("The restored database has another version than the backup.")
    open_tables = await connection.scalars(
        text(
            "SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace"
            " AND c.relkind = 'r' AND c.relname <> 'alembic_version' AND NOT (c.relrowsecurity"
            " AND EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid))"
        )
    )
    if unprotected := open_tables.all():
        raise BackupError(f"Schools are not kept apart in: {', '.join(unprotected)}")


async def _restore(path: Path, url: URL) -> dict[str, Any]:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            await _check_tool(connection, "pg_restore")
            await _check_empty(connection)
            # The rights in the backup name this role, and a new server does not have it.
            await connection.execute(
                text(
                    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles"
                    f" WHERE rolname = '{APP_ROLE}') THEN CREATE ROLE {APP_ROLE} NOLOGIN;"
                    " END IF; END $$"
                )
            )
        with path.open("rb") as file:
            pieces = _read(file)
            manifest: dict[str, Any] = json.loads(next(pieces))
            await asyncio.to_thread(_run_restore, url, pieces)
        async with engine.connect() as connection:
            await _check_restored(connection, manifest)
        return manifest
    finally:
        await engine.dispose()


def _chosen(file: str | None) -> Path:
    if file:
        return Path(file)
    backups = _backups()
    if not backups:
        raise BackupError(f"There is no backup in {_folder()}.")
    return backups[-1]


async def restore(file: str | None) -> str:
    """Into an empty database, for a real recovery."""
    started = time.monotonic()
    path = _chosen(file)
    url = _url(settings.restore_database_url, "EDUSMART_RESTORE_DATABASE_URL")
    manifest = await _restore(path, url)
    return (
        f"Restored {path.name} into {url.database} in {time.monotonic() - started:.0f} seconds."
        f" It holds everything up to {manifest['taken_at']}, {sum(manifest['rows'].values())} rows."
    )


async def test_restore(file: str | None) -> str:
    """Into a new database that is deleted again. On another server if one is set."""
    started = time.monotonic()
    path = _chosen(file)
    server = make_url(settings.restore_database_url) if settings.restore_database_url else None
    server = server or _owner_url()
    copy = server.set(database=f"edusmart_restore_test_{secrets.token_hex(4)}")
    engine = create_async_engine(server, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f"CREATE DATABASE {copy.database} TEMPLATE template0"))
            try:
                manifest = await _restore(path, copy)
            finally:
                await connection.execute(text(f"DROP DATABASE {copy.database} WITH (FORCE)"))
    finally:
        await engine.dispose()
    rows = sum(manifest["rows"].values())
    seconds = await _record(
        MaintenanceKind.RESTORE_TEST,
        started,
        {"file": path.name, "rows": rows, "taken_at": manifest["taken_at"]},
    )
    return (
        f"The restore works: {path.name}, all {rows} rows in {len(manifest['rows'])} tables,"
        f" in {seconds} seconds. The test copy was deleted."
    )
