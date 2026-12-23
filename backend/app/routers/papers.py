"""US-6.1 to US-6.6: a teacher's question papers, and the school's AI use."""

import uuid
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import ai_worker
from app.audit import record_change
from app.calendar_months import MonthQuery
from app.database import Db
from app.deps import CurrentUser, require
from app.models import (
    AcademicYear,
    AiJob,
    AiUsage,
    JobKind,
    JobStatus,
    Membership,
    PaperVersion,
    QuestionPaper,
    SchoolClass,
    Section,
    Subject,
    TeacherAssignment,
)
from app.paper_pdf import paper_response
from app.papers import (
    find_question,
    latest_version,
    limit_problem,
    month_times,
    student_named_in,
)
from app.permissions import Permission
from app.school_records import flush_or_conflict, natural_key
from app.schemas import (
    AiUse,
    ClassChoice,
    JobOut,
    PaperContent,
    PaperListItem,
    PaperOptions,
    PaperOut,
    PaperPage,
    PaperRequest,
    PaperSave,
    PaperVersionInput,
    PaperVersionItem,
    QuestionReplace,
    SubjectChoice,
    TeacherAiUse,
)
from app.security import now

router = APIRouter(tags=["question papers"])

Teacher = Annotated[CurrentUser, Depends(require(Permission.PAPERS_WRITE))]
UsageViewer = Annotated[CurrentUser, Depends(require(Permission.AI_USAGE_VIEW))]

PAGE_SIZE = 20
BUSY = "The AI service is still working on this paper."


async def _assigned(
    db: AsyncSession, current: CurrentUser
) -> list[tuple[uuid.UUID, str, uuid.UUID, str]]:
    """The classes and subjects the teacher has in the current year."""
    assert current.membership
    rows = await db.execute(
        select(SchoolClass.id, SchoolClass.name, Subject.id, Subject.name)
        .distinct()
        .select_from(TeacherAssignment)
        .join(Section, Section.id == TeacherAssignment.section_id)
        .join(AcademicYear, AcademicYear.id == Section.academic_year_id)
        .join(SchoolClass, SchoolClass.id == Section.class_id)
        .join(Subject, Subject.id == TeacherAssignment.subject_id)
        .where(
            TeacherAssignment.membership_id == current.membership.id,
            TeacherAssignment.school_id == current.school_id,
            AcademicYear.is_current,
        )
    )
    return [tuple(row) for row in rows]


async def _check_can_ask(
    db: AsyncSession, current: CurrentUser, class_id: uuid.UUID, subject_id: uuid.UUID, typed: str
) -> None:
    if (class_id, subject_id) not in {(row[0], row[2]) for row in await _assigned(db, current)}:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "You can only ask for papers in your own subjects."
        )
    assert current.school
    problem = await limit_problem(db, current.school)
    if problem:
        raise HTTPException(status.HTTP_409_CONFLICT, problem)
    name = await student_named_in(db, current.school_id, typed)
    if name:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Your text contains the name of a student, {name}. Student details are never sent"
            " to the AI service. Take the name out and ask again.",
        )


async def _find_paper(
    db: AsyncSession, current: CurrentUser, paper_id: uuid.UUID, *, lock: bool = False
) -> QuestionPaper:
    assert current.membership
    query = select(QuestionPaper).where(
        QuestionPaper.id == paper_id,
        QuestionPaper.school_id == current.school_id,
        QuestionPaper.membership_id == current.membership.id,
    )
    paper = await db.scalar(query.with_for_update() if lock else query)
    if paper is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Paper not found.")
    return paper


async def _find_draft(
    db: AsyncSession, current: CurrentUser, paper_id: uuid.UUID, version: int
) -> tuple[QuestionPaper, PaperVersion]:
    """The locked paper and its newest version, if it is the one the teacher has open."""
    paper = await _find_paper(db, current, paper_id, lock=True)
    if paper.approved_at:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This paper is approved. Reopen it to change it."
        )
    latest = await latest_version(db, paper.id)
    if latest is None or latest.number != version:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This paper has changed. Open it again to see the new version.",
        )
    return paper, latest


async def _newest_job(db: AsyncSession, paper_id: uuid.UUID, *, lock: bool = False) -> AiJob:
    query = (
        select(AiJob)
        .where(AiJob.paper_id == paper_id)
        .order_by(AiJob.created_at.desc(), AiJob.id)
        .limit(1)
    )
    job = await db.scalar(query.with_for_update() if lock else query)
    assert job
    return job


def _add_job(current: CurrentUser, paper: QuestionPaper, kind: JobKind, details: dict) -> AiJob:
    assert current.membership
    return AiJob(
        school_id=current.school_id,
        paper_id=paper.id,
        membership_id=current.membership.id,
        kind=kind,
        details=details,
        status=JobStatus.QUEUED,
        next_attempt_at=now(),
        created_at=now(),
    )


async def _paper_out(db: AsyncSession, paper: QuestionPaper) -> PaperOut:
    class_name = await db.scalar(select(SchoolClass.name).where(SchoolClass.id == paper.class_id))
    subject = await db.scalar(select(Subject.name).where(Subject.id == paper.subject_id))
    assert class_name and subject
    job = await _newest_job(db, paper.id)
    versions = await db.execute(
        select(PaperVersion.number, PaperVersion.created_at, PaperVersion.job_id)
        .where(PaperVersion.paper_id == paper.id)
        .order_by(PaperVersion.number.desc())
    )
    latest = await latest_version(db, paper.id)
    return PaperOut(
        id=paper.id,
        title=paper.title,
        class_name=class_name,
        subject_name=subject,
        request=PaperRequest.model_validate(paper.request),
        created_at=paper.created_at,
        approved_at=paper.approved_at,
        approved_version=paper.approved_version,
        job=JobOut(
            kind=JobKind(job.kind),
            status=JobStatus(job.status),
            problem=job.problem,
            next_attempt_at=job.next_attempt_at,
            created_at=job.created_at,
            question_id=job.details.get("question_id"),
        ),
        versions=[
            PaperVersionItem(number=number, created_at=created_at, by_ai=job_id is not None)
            for number, created_at, job_id in versions
        ],
        content=PaperContent.model_validate(latest.content) if latest else None,
    )


@router.get("/papers/options")
async def paper_options(current: Teacher, db: Db) -> PaperOptions:
    classes: dict[uuid.UUID, ClassChoice] = {}
    for class_id, class_name, subject_id, subject in await _assigned(db, current):
        choice = classes.setdefault(
            class_id, ClassChoice(id=class_id, name=class_name, subjects=[])
        )
        choice.subjects.append(SubjectChoice(id=subject_id, name=subject))
    for choice in classes.values():
        choice.subjects.sort(key=lambda subject: subject.name)
    assert current.school
    return PaperOptions(
        classes=sorted(classes.values(), key=lambda choice: natural_key(choice.name)),
        problem=await limit_problem(db, current.school),
    )


@router.get("/papers")
async def list_papers(
    current: Teacher, db: Db, offset: Annotated[int, Query(ge=0)] = 0
) -> PaperPage:
    assert current.membership
    mine = (
        QuestionPaper.membership_id == current.membership.id,
        QuestionPaper.school_id == current.school_id,
    )
    job_status = (
        select(AiJob.status)
        .where(AiJob.paper_id == QuestionPaper.id)
        .order_by(AiJob.created_at.desc(), AiJob.id)
        .limit(1)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(
            QuestionPaper,
            SchoolClass.name,
            Subject.name,
            job_status,
            exists().where(PaperVersion.paper_id == QuestionPaper.id),
        )
        .join(SchoolClass, SchoolClass.id == QuestionPaper.class_id)
        .join(Subject, Subject.id == QuestionPaper.subject_id)
        .where(*mine)
        .order_by(QuestionPaper.created_at.desc(), QuestionPaper.id)
        .limit(PAGE_SIZE)
        .offset(offset)
    )
    return PaperPage(
        papers=[
            PaperListItem(
                id=paper.id,
                title=paper.title,
                class_name=class_name,
                subject_name=subject,
                created_at=paper.created_at,
                approved_at=paper.approved_at,
                job_status=job,
                has_draft=has_draft,
            )
            for paper, class_name, subject, job, has_draft in rows
        ],
        total=await db.scalar(select(func.count()).select_from(QuestionPaper).where(*mine)) or 0,
    )


@router.post("/papers", status_code=status.HTTP_201_CREATED)
async def ask_for_paper(payload: PaperRequest, current: Teacher, db: Db) -> PaperOut:
    assert current.membership
    typed = f"{payload.language}\n{payload.topics}\n{payload.notes}"
    await _check_can_ask(db, current, payload.class_id, payload.subject_id, typed)
    paper = QuestionPaper(
        id=uuid.uuid4(),
        school_id=current.school_id,
        membership_id=current.membership.id,
        class_id=payload.class_id,
        subject_id=payload.subject_id,
        title=payload.title,
        request=payload.model_dump(mode="json"),
        created_at=now(),
    )
    db.add(paper)
    await db.flush()
    db.add(_add_job(current, paper, JobKind.PAPER, {}))
    await db.flush()
    result = await _paper_out(db, paper)
    await db.commit()
    ai_worker.wake()
    return result


@router.get("/papers/{paper_id}")
async def read_paper(paper_id: uuid.UUID, current: Teacher, db: Db) -> PaperOut:
    return await _paper_out(db, await _find_paper(db, current, paper_id))


@router.post("/papers/{paper_id}/retry")
async def try_again(paper_id: uuid.UUID, current: Teacher, db: Db) -> PaperOut:
    """After a failure, or at once while the service is not answering."""
    paper = await _find_paper(db, current, paper_id)
    request = PaperRequest.model_validate(paper.request)
    # The text was checked when it was typed, but the student may have joined since.
    job = await _newest_job(db, paper.id, lock=True)
    typed = f"{request.language}\n{request.topics}\n{request.notes}\n{job.details.get('wish', '')}"
    await _check_can_ask(db, current, paper.class_id, paper.subject_id, typed)
    if job.status not in (JobStatus.FAILED, JobStatus.QUEUED) or paper.approved_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "There is nothing to try again.")
    job.status = JobStatus.QUEUED
    job.attempts = job.rejections = 0
    job.problem = None
    job.next_attempt_at = now()
    await db.flush()
    result = await _paper_out(db, paper)
    await db.commit()
    ai_worker.wake()
    return result


@router.post("/papers/{paper_id}/stop")
async def stop_request(paper_id: uuid.UUID, current: Teacher, db: Db) -> PaperOut:
    paper = await _find_paper(db, current, paper_id)
    job = await _newest_job(db, paper.id, lock=True)
    if job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
        job.status, job.problem = JobStatus.FAILED, ai_worker.STOPPED
        await db.flush()
    result = await _paper_out(db, paper)
    await db.commit()
    return result


@router.get("/papers/{paper_id}/versions/{number}")
async def read_version(paper_id: uuid.UUID, number: int, current: Teacher, db: Db) -> PaperContent:
    paper = await _find_paper(db, current, paper_id)
    content = await db.scalar(
        select(PaperVersion.content).where(
            PaperVersion.paper_id == paper.id, PaperVersion.number == number
        )
    )
    if content is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Version not found.")
    return PaperContent.model_validate(content)


@router.post("/papers/{paper_id}/versions", status_code=status.HTTP_201_CREATED)
async def save_paper(paper_id: uuid.UUID, payload: PaperSave, current: Teacher, db: Db) -> PaperOut:
    paper, latest = await _find_draft(db, current, paper_id, payload.version)
    db.add(
        PaperVersion(
            school_id=current.school_id,
            paper_id=paper.id,
            number=latest.number + 1,
            content=payload.content.model_dump(mode="json"),
            created_at=now(),
        )
    )
    paper.title = payload.content.title
    await db.flush()
    result = await _paper_out(db, paper)
    await db.commit()
    return result


@router.post("/papers/{paper_id}/replace-question", status_code=status.HTTP_202_ACCEPTED)
async def replace_question(
    paper_id: uuid.UUID, payload: QuestionReplace, current: Teacher, db: Db
) -> PaperOut:
    paper = await _find_paper(db, current, paper_id, lock=True)
    latest = await latest_version(db, paper.id)
    if paper.approved_at:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This paper is approved. Reopen it to change it."
        )
    content = PaperContent.model_validate(latest.content) if latest else None
    if content is None or find_question(content, payload.question_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, ai_worker.QUESTION_GONE)
    # The rest of the paper goes along, so a name typed into it while editing counts too.
    typed = "\n".join([payload.wish, *(q.text for part in content.parts for q in part.questions)])
    await _check_can_ask(db, current, paper.class_id, paper.subject_id, typed)
    details = {"question_id": str(payload.question_id), "wish": payload.wish}
    db.add(_add_job(current, paper, JobKind.QUESTION, details))
    await flush_or_conflict(db, BUSY)
    result = await _paper_out(db, paper)
    await db.commit()
    ai_worker.wake()
    return result


@router.post("/papers/{paper_id}/approve")
async def approve_paper(
    paper_id: uuid.UUID, payload: PaperVersionInput, current: Teacher, db: Db
) -> PaperOut:
    paper, latest = await _find_draft(db, current, paper_id, payload.version)
    job = await _newest_job(db, paper.id)
    if job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
        raise HTTPException(status.HTTP_409_CONFLICT, BUSY)
    paper.approved_at = now()
    paper.approved_version = latest.number
    result = await _record(db, current, paper, "paper.approved")
    await db.commit()
    return result


@router.post("/papers/{paper_id}/reopen")
async def reopen_paper(paper_id: uuid.UUID, current: Teacher, db: Db) -> PaperOut:
    paper = await _find_paper(db, current, paper_id, lock=True)
    if paper.approved_at is None:
        return await _paper_out(db, paper)
    paper.approved_at = paper.approved_version = None
    result = await _record(db, current, paper, "paper.reopened")
    await db.commit()
    return result


async def _record(
    db: AsyncSession, current: CurrentUser, paper: QuestionPaper, action: str
) -> PaperOut:
    await db.flush()
    result = await _paper_out(db, paper)
    details = {"title": paper.title, "class": result.class_name, "subject": result.subject_name}
    await record_change(db, current, action, details)
    return result


@router.get("/papers/{paper_id}/{document}.pdf")
async def download_paper(
    paper_id: uuid.UUID, document: Literal["paper", "answer-key"], current: Teacher, db: Db
) -> Response:
    paper = await _find_paper(db, current, paper_id)
    result = await _paper_out(db, paper)
    if result.content is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This paper has no draft yet.")
    assert current.school
    return await paper_response(
        current.school.name,
        result.class_name,
        result.subject_name,
        result.content,
        is_key=document == "answer-key",
        is_draft=paper.approved_at is None,
    )


@router.get("/ai-usage")
async def ai_usage(current: UsageViewer, db: Db, month: MonthQuery = None) -> AiUse:
    assert current.school
    chosen, start, end = month_times(current.school, month)
    papers = func.count(func.distinct(AiJob.id)).filter(AiJob.kind == JobKind.PAPER)
    questions = func.count(func.distinct(AiJob.id)).filter(AiJob.kind == JobKind.QUESTION)
    rows = await db.execute(
        select(Membership.full_name, papers, questions, func.sum(AiUsage.cost))
        .select_from(AiUsage)
        .join(AiJob, AiJob.id == AiUsage.job_id)
        .join(Membership, Membership.id == AiUsage.membership_id)
        .where(
            AiUsage.school_id == current.school_id,
            AiUsage.created_at >= start,
            AiUsage.created_at < end,
        )
        .group_by(Membership.id, Membership.full_name)
        .order_by(func.sum(AiUsage.cost).desc(), Membership.full_name, Membership.id)
    )
    teachers = [
        TeacherAiUse(name=name, papers=paper_count, replaced_questions=question_count, cost=cost)
        for name, paper_count, question_count, cost in rows
    ]
    return AiUse(
        month=chosen.name,
        monthly_limit=current.school.ai_monthly_limit,
        cost=sum((teacher.cost for teacher in teachers), Decimal(0)),
        teachers=teachers,
    )
