"""US-7.3 one download with everything the school has."""

import tempfile
from collections.abc import Iterator
from typing import IO, Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select, text

from app.audit import record_change
from app.database import Db, set_context
from app.deps import CurrentUser, require
from app.permissions import Permission
from app.school_export import write_export
from app.school_records import school_today

router = APIRouter(prefix="/export", tags=["export"])

PIECE = 256 * 1024


def _pieces(file: IO[bytes]) -> Iterator[bytes]:
    with file:
        while piece := file.read(PIECE):
            yield piece


@router.get("")
async def export_school(
    current: Annotated[CurrentUser, Depends(require(Permission.SCHOOL_EXPORT))], db: Db
) -> StreamingResponse:
    """Finished on disk before the first byte is sent, so a download is never half an export."""
    assert current.school
    # Logged first: from here on the data may leave.
    await record_change(db, current, "school.exported", {})
    await db.commit()

    # All files from the same moment.
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
    await set_context(db, "school", school_id=current.school_id, user_id=current.user.id)
    is_first = await db.scalar(
        select(func.pg_try_advisory_xact_lock(func.hashtextextended(str(current.school_id), 7)))
    )
    if not is_first:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An export is already being made. Wait for it to finish."
        )
    file = tempfile.TemporaryFile()
    try:
        await write_export(db, current.school, file)
        await db.commit()
        size = file.tell()
        file.seek(0)
    except BaseException:
        file.close()
        raise
    return StreamingResponse(
        _pieces(file),
        media_type="application/zip",
        headers={
            "Content-Length": str(size),
            "Content-Disposition": f'attachment; filename="school-{school_today(current.school)}.zip"',
        },
    )
