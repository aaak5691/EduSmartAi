"""Sends the teachers' AI requests, inside the API process and apart from the emails.

The queue is the ai_jobs table. A request that the service does not answer stays there and is
tried again, so an outage loses nothing and touches nothing else. Several API processes can run
at once: a request is claimed for a while, and another process takes it over after that.
"""

import asyncio
import logging
import uuid
from datetime import timedelta
from typing import Any, NamedTuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import ai, monitoring
from app.database import session_factory, set_context
from app.models import (
    AiJob,
    AiUsage,
    JobKind,
    JobStatus,
    PaperVersion,
    QuestionPaper,
    School,
    SchoolClass,
    Subject,
)
from app.papers import (
    PAPER_SCHEMA,
    QUESTION_SCHEMA,
    SYSTEM,
    Rejected,
    latest_version,
    limit_problem,
    paper_prompt,
    question_prompt,
    read_paper,
    read_question,
)
from app.schemas import PaperContent, PaperRequest
from app.security import now

logger = logging.getLogger("uvicorn.error")

# New requests wake the worker at once. This is for retries and for other processes' requests.
POLL_SECONDS = 20
AT_ONCE = 5
ANSWER_WITHIN = timedelta(minutes=8)
# If the server stops while waiting for an answer, the request is sent again after this.
CLAIM_TIME = timedelta(minutes=10)
# Then hourly, for about a day in all.
RETRY_DELAYS = tuple(timedelta(minutes=minutes) for minutes in (1, 2, 5, 10, 30))
RETRY_LATER = timedelta(hours=1)
MAX_ATTEMPTS = 28
# The first draft and one more.
MAX_REJECTIONS = 2

NOT_ANSWERING = "The AI service is not answering."
STOPPED = "You stopped this request."
QUESTION_GONE = "The question is no longer in the paper."

_wake = asyncio.Event()


def wake() -> None:
    """Call it after the commit that adds a request."""
    _wake.set()


class Claim(NamedTuple):
    school: School
    job_id: uuid.UUID
    attempt: int


async def run_forever() -> None:
    running: set[asyncio.Task[None]] = set()
    try:
        while True:
            _wake.clear()
            monitoring.beat("ai")
            try:
                await _start_waiting(running)
            except Exception as error:
                logger.exception("AI requests could not be read. They are tried again shortly.")
                monitoring.note(
                    monitoring.Trouble.WORK, f"Reading AI requests: {type(error).__name__}"
                )
            try:
                await asyncio.wait_for(_wake.wait(), POLL_SECONDS)
            except TimeoutError:
                pass
    finally:
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


async def _start_waiting(running: set[asyncio.Task[None]]) -> None:
    def done(task: asyncio.Task[None]) -> None:
        running.discard(task)
        wake()

    # Schools take turns, so one school's requests do not hold up the others.
    schools = await _schools()
    while schools and len(running) < AT_ONCE:
        waiting = []
        for school in schools:
            if len(running) >= AT_ONCE:
                break
            claim = await _claim(school)
            if claim:
                waiting.append(school)
                task = asyncio.create_task(_run(claim))
                running.add(task)
                task.add_done_callback(done)
        schools = waiting


async def run_once() -> None:
    """Answers every request that is due, one after another."""
    for school in await _schools():
        while claim := await _claim(school):
            await _run(claim)


async def _schools() -> list[School]:
    async with session_factory() as db:
        await set_context(db, "platform")
        # In another order each time, so the same schools are not always first.
        return list(await db.scalars(select(School).order_by(func.random())))


async def _claim(school: School) -> Claim | None:
    while True:
        async with session_factory() as db:
            await set_context(db, "school", school_id=school.id)
            job = await db.scalar(
                select(AiJob)
                .where(
                    AiJob.school_id == school.id,
                    AiJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
                    AiJob.next_attempt_at <= now(),
                )
                .order_by(AiJob.next_attempt_at, AiJob.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            # The limit may have been reached or changed since the teacher asked.
            fresh = await db.get(School, school.id)
            assert fresh
            problem = await limit_problem(db, fresh)
            if problem:
                job.status, job.problem = JobStatus.FAILED, problem
            elif job.attempts >= MAX_ATTEMPTS:
                job.status, job.problem = JobStatus.FAILED, NOT_ANSWERING
            else:
                job.status = JobStatus.RUNNING
                job.attempts += 1
                job.next_attempt_at = now() + CLAIM_TIME
            claim = Claim(fresh, job.id, job.attempts) if job.status == JobStatus.RUNNING else None
            await db.commit()
        if claim:
            return claim


async def _run(claim: Claim) -> None:
    try:
        request = await _prepare(claim)
        if request is None:
            return
        try:
            async with asyncio.timeout(ANSWER_WITHIN.total_seconds()):
                reply = await ai.ask(*request)
        except (ai.Unavailable, TimeoutError) as error:
            monitoring.note(monitoring.Trouble.AI, str(error) or "no answer in time")
            await _postpone(claim)
            return
        await _finish(claim, reply)
    except asyncio.CancelledError:
        # The server is stopping. The next one starts with this request.
        await _postpone(claim, at_once=True)
        raise
    except Exception as error:
        logger.exception("The AI request %s failed", claim.job_id)
        monitoring.note(
            monitoring.Trouble.WORK, f"AI request {claim.job_id}: {type(error).__name__}"
        )
        await _postpone(claim)


async def _own_job(db: AsyncSession, claim: Claim) -> AiJob | None:
    """The locked request, unless the teacher stopped it or another process took it over."""
    await set_context(db, "school", school_id=claim.school.id)
    return await db.scalar(
        select(AiJob)
        .where(
            AiJob.id == claim.job_id,
            AiJob.status == JobStatus.RUNNING,
            AiJob.attempts == claim.attempt,
        )
        .with_for_update()
    )


async def _postpone(claim: Claim, *, at_once: bool = False) -> None:
    async with session_factory() as db:
        job = await _own_job(db, claim)
        if job is None:
            return
        job.status = JobStatus.QUEUED
        if at_once:
            job.next_attempt_at = now()
        else:
            step = job.attempts - 1
            delay = RETRY_DELAYS[step] if step < len(RETRY_DELAYS) else RETRY_LATER
            job.next_attempt_at = now() + delay
            job.problem = NOT_ANSWERING
        await db.commit()


async def _prepare(claim: Claim) -> tuple[str, str, dict[str, Any]] | None:
    """The instructions, the request and the form of the answer. This is all that is sent."""
    async with session_factory() as db:
        job = await _own_job(db, claim)
        if job is None:
            return None
        paper, class_name, subject = (
            await db.execute(
                select(QuestionPaper, SchoolClass.name, Subject.name)
                .join(SchoolClass, SchoolClass.id == QuestionPaper.class_id)
                .join(Subject, Subject.id == QuestionPaper.subject_id)
                .where(QuestionPaper.id == job.paper_id)
            )
        ).one()
        request = PaperRequest.model_validate(paper.request)
        # After a refused draft, the reasons go along.
        problem = job.problem if job.rejections and job.problem != NOT_ANSWERING else None
        background = (claim.school.board, class_name, subject, request)
        if job.kind == JobKind.PAPER:
            return SYSTEM, paper_prompt(*background, problem), PAPER_SCHEMA
        latest = await latest_version(db, paper.id)
        assert latest
        prompt = question_prompt(
            *background,
            PaperContent.model_validate(latest.content),
            uuid.UUID(job.details["question_id"]),
            job.details["wish"],
            problem,
        )
        if prompt is None:
            job.status, job.problem = JobStatus.FAILED, QUESTION_GONE
            await db.commit()
            return None
        return SYSTEM, prompt, QUESTION_SCHEMA


async def _finish(claim: Claim, reply: ai.Reply) -> None:
    async with session_factory() as db:
        await set_context(db, "school", school_id=claim.school.id)
        teacher = await db.scalar(select(AiJob.membership_id).where(AiJob.id == claim.job_id))
        assert teacher
        # Every answer is paid for, also one that cannot be used or came too late.
        for used in reply.usage:
            db.add(
                AiUsage(
                    school_id=claim.school.id,
                    job_id=claim.job_id,
                    membership_id=teacher,
                    model=used.model,
                    input_tokens=used.input_tokens,
                    output_tokens=used.output_tokens,
                    cost=used.cost,
                    created_at=now(),
                )
            )
        await db.commit()

    async with session_factory() as db:
        job = await _own_job(db, claim)
        if job is None:
            return
        try:
            await _save_answer(db, job, reply)
        except Rejected as rejected:
            job.rejections += 1
            job.problem = "\n".join(rejected.problems[:10])
            if job.rejections >= MAX_REJECTIONS:
                job.status = JobStatus.FAILED
            else:
                job.status = JobStatus.QUEUED
                job.next_attempt_at = now()
        await db.commit()


async def _save_answer(db: AsyncSession, job: AiJob, reply: ai.Reply) -> None:
    if reply.declined:
        job.status = JobStatus.FAILED
        job.problem = (
            "The AI service declined this request. Change the topics or the notes and ask again."
        )
        return
    if reply.data is None:
        raise Rejected("The answer was cut off or was not in the right form.")
    # The teacher may be saving the same paper.
    paper = await db.scalar(
        select(QuestionPaper).where(QuestionPaper.id == job.paper_id).with_for_update()
    )
    assert paper
    latest = await latest_version(db, paper.id)
    if job.kind == JobKind.PAPER:
        content = read_paper(reply.data, PaperRequest.model_validate(paper.request))
    else:
        assert latest
        replaced = read_question(
            reply.data,
            PaperContent.model_validate(latest.content),
            uuid.UUID(job.details["question_id"]),
            job.details["wish"],
        )
        if replaced is None:
            job.status, job.problem = JobStatus.FAILED, QUESTION_GONE
            return
        content = replaced
    db.add(
        PaperVersion(
            school_id=job.school_id,
            paper_id=paper.id,
            number=latest.number + 1 if latest else 1,
            content=content.model_dump(mode="json"),
            job_id=job.id,
            created_at=now(),
        )
    )
    job.status, job.problem = JobStatus.DONE, None
