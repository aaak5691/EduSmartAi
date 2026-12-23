"""US-2.4 import students from a CSV file. The check saves nothing, and an import saves all or nothing."""

import csv
import io
import re
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record_change
from app.database import Db
from app.deps import CurrentUser, require
from app.models import Enrolment, SchoolClass, Section, Student
from app.permissions import Permission
from app.school_records import (
    GuardianBook,
    current_year,
    find_duplicates,
    flush_or_conflict,
    link_guardians,
)
from app.schemas import ImportIssue, ImportReport, StudentInput

router = APIRouter(prefix="/students/import", tags=["students"])

Manager = Annotated[CurrentUser, Depends(require(Permission.STUDENTS_MANAGE))]

MAX_ROWS = 2000
MAX_BYTES = 2_000_000
STUDENT_COLUMNS = ("admission_number", "full_name", "date_of_birth", "class", "section")
GUARDIAN_FIELDS = ("full_name", "relationship", "phone", "email")
GUARDIANS = ("guardian1", "guardian2")
COLUMNS = (
    *STUDENT_COLUMNS,
    *(f"{guardian}_{field}" for guardian in GUARDIANS for field in GUARDIAN_FIELDS),
)


@dataclass
class ImportRow:
    number: int
    student: StudentInput
    section_id: uuid.UUID


@dataclass
class ParsedFile:
    year_id: uuid.UUID | None
    rows: list[ImportRow]
    errors: list[ImportIssue]
    warnings: list[ImportIssue]

    def report(self) -> ImportReport:
        return ImportReport(
            student_count=len(self.rows),
            errors=sorted(self.errors, key=lambda issue: issue.row),
            warnings=sorted(self.warnings, key=lambda issue: issue.row),
        )


async def _read_text(request: Request) -> str:
    content = bytearray()
    async for chunk in request.stream():
        content += chunk
        if len(content) > MAX_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The file is larger than 2 MB.")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            'This file cannot be read. In Excel, save it as "CSV UTF-8 (Comma delimited)".',
        ) from error


def _parse_date(value: str) -> date | str:
    """Spreadsheets often save dates as day/month/year, so both forms are accepted."""
    match = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", value)
    try:
        if match:
            day, month, year = map(int, match.groups())
            return date(year, month, day)
        return date.fromisoformat(value)
    except ValueError:
        return value


def _describe(error: Any) -> str:
    location = [str(part) for part in error["loc"]]
    if error["type"] == "value_error":
        # Our own rules put the exception here. The email check gives only a message.
        message = str(error.get("ctx", {}).get("error", "is not valid"))
    elif error["type"] in ("string_too_short", "too_short", "missing"):
        message = "is missing"
    elif error["type"].startswith("date"):
        message = "is not a date. Use YYYY-MM-DD or DD/MM/YYYY"
    else:
        message = error["msg"]
    if location[0] == "guardians" and len(location) > 1:
        column = f"{GUARDIANS[int(location[1])]}_{location[2]}"
    elif location[0] == "guardians":
        return message
    else:
        column = location[0]
    return f"{column}: {message}"


def _to_student(values: dict[str, str]) -> StudentInput:
    guardians = [
        {field: values[f"{guardian}_{field}"] for field in GUARDIAN_FIELDS}
        for guardian in GUARDIANS
        if guardian == GUARDIANS[0] or any(values[f"{guardian}_{f}"] for f in GUARDIAN_FIELDS)
    ]
    return StudentInput.model_validate(
        {
            "admission_number": values["admission_number"],
            "full_name": values["full_name"],
            "date_of_birth": _parse_date(values["date_of_birth"]),
            "guardians": guardians,
        }
    )


def _read_rows(text: str) -> list[tuple[int, list[str]]]:
    try:
        rows = [
            (number, [cell.strip() for cell in cells])
            for number, cells in enumerate(csv.reader(io.StringIO(text, newline=""), strict=True), 1)
        ]
    except csv.Error as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "This is not a valid CSV file."
        ) from error
    return [(number, cells) for number, cells in rows if any(cells)]


async def _check(db: AsyncSession, school_id: uuid.UUID, text: str) -> ParsedFile:
    parsed = ParsedFile(None, [], [], [])

    def fail(row: int, message: str) -> None:
        parsed.errors.append(ImportIssue(row=row, message=message))

    lines = _read_rows(text)
    header = [cell.lower() for cell in lines[0][1]] if lines else []
    while header and not header[-1]:
        header.pop()
    if sorted(header) != sorted(COLUMNS):
        missing = [column for column in COLUMNS if column not in header]
        fail(
            1,
            f"Missing columns: {', '.join(missing)}."
            if missing
            else "There are extra or repeated columns. Use the columns in the template.",
        )
        return parsed
    lines = lines[1:]
    if not lines:
        fail(1, "The file has no students.")
        return parsed
    if len(lines) > MAX_ROWS:
        fail(1, f"The file has {len(lines)} students. The limit is {MAX_ROWS}.")
        return parsed
    year = await current_year(db, school_id)
    if year is None:
        fail(1, "Set up the academic year first.")
        return parsed
    parsed.year_id = year.id

    sections = {
        (class_name, section.name): section.id
        for section, class_name in await db.execute(
            select(Section, SchoolClass.name)
            .join(SchoolClass, SchoolClass.id == Section.class_id)
            .where(Section.school_id == school_id, Section.academic_year_id == year.id)
        )
    }
    # Exact names win. Otherwise "class 5" in the file still finds "Class 5".
    any_case = {(a.lower(), b.lower()): section_id for (a, b), section_id in sections.items()}
    taken = set(
        await db.scalars(select(Student.admission_number).where(Student.school_id == school_id))
    )
    first_row: dict[str, int] = {}
    for number, cells in lines:
        if any(cells[len(header) :]):
            fail(number, "There are more values than columns.")
            continue
        values = dict(zip(header, cells + [""] * (len(header) - len(cells)), strict=False))
        student = None
        try:
            student = _to_student(values)
        except ValidationError as error:
            for problem in error.errors():
                fail(number, _describe(problem))
        class_name, section_name = (" ".join(values[key].split()) for key in ("class", "section"))
        section_id = sections.get((class_name, section_name)) or any_case.get(
            (class_name.lower(), section_name.lower())
        )
        if section_id is None:
            fail(number, f'There is no class "{class_name}" section "{section_name}" in {year.name}.')

        admission_number = " ".join(values["admission_number"].split())
        if admission_number in taken:
            fail(number, f"Admission number {admission_number} is already in the school.")
        elif admission_number in first_row:
            fail(
                number,
                f"Admission number {admission_number} is also in row {first_row[admission_number]}.",
            )
        elif admission_number:
            first_row[admission_number] = number
        if student and section_id:
            parsed.rows.append(ImportRow(number, student, section_id))

    people = {(row.student.full_name.lower(), row.student.date_of_birth) for row in parsed.rows}
    existing = await find_duplicates(db, school_id, people)
    seen: dict[tuple[str, date], int] = {}
    for row in parsed.rows:
        key = (row.student.full_name.lower(), row.student.date_of_birth)
        match = (
            f"admission number {existing[key].admission_number}"
            if key in existing
            else f"row {seen[key]}"
            if key in seen
            else None
        )
        if match:
            parsed.warnings.append(
                ImportIssue(row=row.number, message=f"Same name and date of birth as {match}.")
            )
        seen.setdefault(key, row.number)
    return parsed


@router.get("/template")
async def download_template(current: Manager) -> Response:
    return Response(
        ",".join(COLUMNS) + "\r\n",
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="students.csv"'},
    )


@router.post("/check")
async def check_file(request: Request, current: Manager, db: Db) -> ImportReport:
    """The body is the CSV file itself."""
    return (await _check(db, current.school_id, await _read_text(request))).report()


@router.post("", status_code=status.HTTP_201_CREATED)
async def import_file(
    request: Request, response: Response, current: Manager, db: Db
) -> ImportReport:
    """Checks the file again, because the school may have changed since the first check."""
    school_id = current.school_id
    parsed = await _check(db, school_id, await _read_text(request))
    if parsed.errors:
        response.status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
        return parsed.report()

    book = await GuardianBook.load(
        db, school_id, [guardian for row in parsed.rows for guardian in row.student.guardians]
    )
    later: list[Any] = []
    for row in parsed.rows:
        student = Student(
            id=uuid.uuid4(),
            school_id=school_id,
            admission_number=row.student.admission_number,
            full_name=row.student.full_name,
            date_of_birth=row.student.date_of_birth,
        )
        db.add(student)
        later.extend(link_guardians(db, book, student, row.student.guardians))
        later.append(
            Enrolment(
                school_id=school_id,
                student_id=student.id,
                academic_year_id=parsed.year_id,
                section_id=row.section_id,
            )
        )
    message = "The school's records changed during the import. Nothing was saved. Try again."
    await flush_or_conflict(db, message)
    db.add_all(later)
    await flush_or_conflict(db, message)
    await record_change(db, current, "students.imported", {"count": len(parsed.rows)})
    await db.commit()
    return parsed.report()
