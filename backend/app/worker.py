"""Background work inside the API process: scheduled notices, absence alerts, fee reminders and
emails.

The queue is the notifications table, so nothing is lost when the server stops. Each school is
handled in its own transactions, under the same row-level security as a request. Rows are locked
or claimed, so several API processes can run at once.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from itertools import batched
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import mailer, monitoring
from app.calendar_months import HolidayCalendar
from app.config import settings
from app.database import session_factory, set_context
from app.fees import HAS_BALANCE, load_dues
from app.models import (
    AttendanceRecord,
    AttendanceSession,
    AttendanceStatus,
    EmailStatus,
    FeeInstalment,
    Guardian,
    Invoice,
    Membership,
    MembershipStatus,
    Notice,
    NoticeFile,
    Notification,
    NotificationKind,
    School,
    Section,
    Student,
    StudentGuardian,
    User,
)
from app.notifications import email_status, publish
from app.receipts import format_day, money
from app.security import now

logger = logging.getLogger("uvicorn.error")

POLL_SECONDS = 20
# Fee reminders read every open due, so they are looked for less often.
FEE_CHECK_SECONDS = 15 * 60
# Time for a teacher to correct a mistake before parents hear of it.
ABSENCE_DELAY = timedelta(minutes=15)
# Fee reminders wait for the morning, by the school's clock.
REMINDERS_FROM_HOUR = 9
# The first attempt and three retries, waiting longer each time.
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=30))
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
BATCH = 20
# PostgreSQL takes at most 32,767 values in one statement.
ROWS_AT_ONCE = 1000
SENDING_AT_ONCE = 5
# If the server stops while sending, the email is tried again after this.
CLAIM_TIME = timedelta(minutes=5)
KEEP_UNUSED_FILES = timedelta(days=1)


async def run_forever() -> None:
    fees_checked_at: datetime | None = None
    while True:
        check_fees = (
            fees_checked_at is None
            or (now() - fees_checked_at).total_seconds() >= FEE_CHECK_SECONDS
        )
        if check_fees:
            fees_checked_at = now()
        monitoring.beat("messages")
        try:
            await run_once(check_fees=check_fees)
        except Exception as error:
            logger.exception("Background work failed. It is tried again shortly.")
            _note_failure("Messages", error)
        await asyncio.sleep(POLL_SECONDS)


def _note_failure(work: str, error: Exception) -> None:
    monitoring.note(monitoring.Trouble.WORK, f"{work}: {type(error).__name__}")


async def run_once(*, check_fees: bool = True) -> None:
    """Creates what is due, then sends emails until none is waiting. Schools take turns, so a
    large notice in one school does not hold up the others."""
    async with session_factory() as db:
        await set_context(db, "platform")
        schools = list(await db.scalars(select(School).order_by(School.id)))
    for school in schools:
        monitoring.beat("messages")
        try:
            await _publish_scheduled(school)
            await _create_absence_alerts(school)
            if check_fees:
                await _create_fee_reminders(school)
                await _delete_unused_files(school)
        except Exception as error:
            logger.exception("Could not prepare messages for school %s", school.id)
            _note_failure(f"Preparing messages for school {school.id}", error)
    waiting = schools
    while waiting:
        still_waiting = []
        for school in waiting:
            monitoring.beat("messages")
            try:
                if await _send_batch(school):
                    still_waiting.append(school)
            except Exception as error:
                logger.exception("Could not send messages for school %s", school.id)
                _note_failure(f"Sending messages for school {school.id}", error)
        waiting = still_waiting


async def _open(db: AsyncSession, school: School) -> None:
    await set_context(db, "school", school_id=school.id)


async def _publish_scheduled(school: School) -> None:
    while True:
        async with session_factory() as db:
            await _open(db, school)
            notice = await db.scalar(
                select(Notice)
                .where(
                    Notice.school_id == school.id,
                    Notice.published_at.is_(None),
                    Notice.publish_at <= now(),
                )
                .order_by(Notice.publish_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if notice is None:
                return
            await publish(db, notice, now())
            await db.commit()


async def _save(db: AsyncSession, constraint: str, rows: list[dict[str, Any]]) -> None:
    """A message that was cancelled and is true again is used again, such as when a student is
    marked absent, corrected, and marked absent once more."""
    columns = ("title", "body", "email_status", "next_attempt_at")
    for some in batched(rows, ROWS_AT_ONCE):
        statement = insert(Notification).values(list(some))
        await db.execute(
            statement.on_conflict_do_update(
                constraint=constraint,
                set_={name: statement.excluded[name] for name in columns} | {"email_attempts": 0},
                where=Notification.email_status == EmailStatus.CANCELLED,
            )
        )


async def _create_absence_alerts(school: School) -> None:
    """For marks saved on the day itself. A correction of an earlier day alerts nobody."""
    zone = ZoneInfo(school.timezone)
    ready = now() - ABSENCE_DELAY
    # Marks saved just before midnight are ready just after it.
    days = {now().astimezone(zone).date(), ready.astimezone(zone).date()}
    alerted = exists().where(
        Notification.student_id == AttendanceRecord.student_id,
        Notification.day == AttendanceRecord.day,
        Notification.membership_id == Membership.id,
        Notification.email_status != EmailStatus.CANCELLED,
    )
    async with session_factory() as db:
        await _open(db, school)
        rows = (
            await db.execute(
                select(AttendanceRecord.day, Student, Membership, Section.class_id)
                .select_from(AttendanceRecord)
                .join(
                    AttendanceSession,
                    AttendanceSession.id == AttendanceRecord.session_id,
                )
                .join(Section, Section.id == AttendanceSession.section_id)
                .join(Student, Student.id == AttendanceRecord.student_id)
                .join(StudentGuardian, StudentGuardian.student_id == Student.id)
                .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
                .join(Membership, Membership.id == Guardian.membership_id)
                .where(
                    AttendanceRecord.school_id == school.id,
                    AttendanceRecord.status == AttendanceStatus.ABSENT,
                    AttendanceRecord.day.in_(days),
                    func.date(func.timezone(school.timezone, AttendanceSession.saved_at))
                    == AttendanceRecord.day,
                    AttendanceSession.saved_at <= ready,
                    Membership.status == MembershipStatus.ACTIVE,
                    ~alerted,
                )
            )
        ).all()
        if not rows:
            return
        holidays = await HolidayCalendar.load(db, school.id, min(days), max(days))
        values = {
            (student.id, day, membership.id): {
                "id": uuid.uuid4(),
                "school_id": school.id,
                "membership_id": membership.id,
                "kind": NotificationKind.ABSENCE,
                "student_id": student.id,
                "day": day,
                "title": f"{student.full_name} was marked absent on {format_day(day)}",
                "body": f"{student.full_name} (admission number {student.admission_number}) was"
                f" marked absent on {format_day(day)}. If this is not right, contact the school.",
                "email_status": email_status(membership.email_alerts),
                "next_attempt_at": now(),
            }
            for day, student, membership, class_id in rows
            if holidays.name(day, class_id) is None
        }
        if values:
            await _save(db, "uq_notifications_absence", list(values.values()))
        await db.commit()


async def _create_fee_reminders(school: School) -> None:
    """One before the due date and one after it, for each due that still has a balance."""
    local = now().astimezone(ZoneInfo(school.timezone))
    if local.hour < REMINDERS_FROM_HOUR:
        return
    today = local.date()
    async with session_factory() as db:
        await _open(db, school)
        people = (
            await db.execute(
                select(Invoice.id, Student, Membership)
                .select_from(Invoice)
                .join(FeeInstalment, FeeInstalment.id == Invoice.instalment_id)
                .join(Student, Student.id == Invoice.student_id)
                .join(StudentGuardian, StudentGuardian.student_id == Student.id)
                .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
                .join(Membership, Membership.id == Guardian.membership_id)
                .where(
                    Invoice.school_id == school.id,
                    FeeInstalment.due_on <= today + timedelta(days=school.fee_reminder_days),
                    HAS_BALANCE,
                    Membership.status == MembershipStatus.ACTIVE,
                    ~exists().where(
                        Notification.invoice_id == Invoice.id,
                        Notification.membership_id == Membership.id,
                        Notification.email_status != EmailStatus.CANCELLED,
                        # After the due date only the overdue reminder counts.
                        (Notification.kind == NotificationKind.FEE_OVERDUE)
                        | (FeeInstalment.due_on >= today),
                    ),
                )
            )
        ).all()
        if not people:
            return
        dues = {
            due.id: due
            for ids in batched({invoice_id for invoice_id, _, _ in people}, ROWS_AT_ONCE)
            for due in await load_dues(db, school.id, Invoice.id.in_(ids))
        }
        values = {}
        for invoice_id, student, membership in people:
            due = dues[invoice_id]
            overdue = due.due_on < today
            day = format_day(due.due_on)
            values[invoice_id, membership.id] = {
                "id": uuid.uuid4(),
                "school_id": school.id,
                "membership_id": membership.id,
                "kind": NotificationKind.FEE_OVERDUE if overdue else NotificationKind.FEE_DUE,
                "student_id": student.id,
                "invoice_id": invoice_id,
                "title": f"Fee overdue since {day}: {due.instalment}, {student.full_name}"
                if overdue
                else f"Fee due on {day}: {due.instalment}, {student.full_name}",
                "body": f"{money(due.balance)} is left to pay for {due.instalment}"
                f" ({due.class_name}, {due.year}) of {student.full_name},"
                f" admission number {student.admission_number}."
                f" It {'was' if overdue else 'is'} due on {day}.",
                "email_status": email_status(membership.email_alerts),
                "next_attempt_at": now(),
            }
        if values:
            await _save(db, "uq_notifications_fee", list(values.values()))
        await db.commit()


async def _delete_unused_files(school: School) -> None:
    async with session_factory() as db:
        await _open(db, school)
        await db.execute(
            delete(NoticeFile).where(
                NoticeFile.school_id == school.id,
                NoticeFile.notice_id.is_(None),
                NoticeFile.created_at < now() - KEEP_UNUSED_FILES,
            )
        )
        await db.commit()


# Sending


def _note_unsent(school: School) -> None:
    monitoring.note(
        monitoring.Trouble.EMAIL,
        f"school {school.id}. The school sees which ones under Notices, Delivery status.",
    )


async def _send_batch(school: School) -> bool:
    """Claims some emails, sends them, then records the results. Returns whether any was
    claimed. No transaction stays open while the mail server is being talked to."""
    async with session_factory() as db:
        await _open(db, school)
        claimed = list(
            await db.scalars(
                select(Notification)
                .where(
                    Notification.school_id == school.id,
                    Notification.email_status == EmailStatus.QUEUED,
                    Notification.next_attempt_at <= now(),
                )
                .order_by(Notification.next_attempt_at, Notification.id)
                .limit(BATCH)
                .with_for_update(skip_locked=True)
            )
        )
        if not claimed:
            return False
        emails = []
        for notification in claimed:
            if notification.email_attempts >= MAX_ATTEMPTS:
                # The server stopped during the last attempt.
                notification.email_status = EmailStatus.FAILED
                _note_unsent(school)
                continue
            email = await _prepare(db, school, notification)
            if email:
                notification.email_attempts += 1
                notification.next_attempt_at = now() + CLAIM_TIME
                emails.append((notification.id, notification.email_attempts, *email))
        await db.commit()

    limit = asyncio.Semaphore(SENDING_AT_ONCE)

    async def send(to: str, subject: str, body: str) -> bool:
        async with limit:
            return await mailer.send_email(to, subject, body)

    results = await asyncio.gather(*(send(*email) for _, _, *email in emails))

    async with session_factory() as db:
        await _open(db, school)
        for (notification_id, attempts, *_), was_sent in zip(emails, results, strict=True):
            if was_sent:
                change = {"email_status": EmailStatus.SENT, "emailed_at": now()}
            elif attempts >= MAX_ATTEMPTS:
                change = {"email_status": EmailStatus.FAILED}
                _note_unsent(school)
            else:
                change = {"next_attempt_at": now() + RETRY_DELAYS[attempts - 1]}
            await db.execute(
                update(Notification).where(Notification.id == notification_id).values(change)
            )
        await db.commit()
    return True


async def _prepare(
    db: AsyncSession, school: School, notification: Notification
) -> tuple[str, str, str] | None:
    """The email to send, or None if it should no longer go out."""
    membership, address = (
        await db.execute(
            select(Membership, User.email)
            .join(User, User.id == Membership.user_id)
            .where(Membership.id == notification.membership_id)
        )
    ).one()
    notice = await db.get(Notice, notification.notice_id) if notification.notice_id else None
    if membership.status != MembershipStatus.ACTIVE or not (
        notice or await _still_true(db, notification)
    ):
        notification.email_status = EmailStatus.CANCELLED
        return None
    if not membership.email_alerts and not (notice and notice.is_important):
        notification.email_status = EmailStatus.OFF
        return None
    title, body = (notice.title, notice.body) if notice else (notification.title, notification.body)
    link = f"{settings.app_url}/messages"
    footer = f"Sent by {school.name} with EduSmart AI."
    if notice:
        files = await db.scalar(
            select(func.count()).select_from(NoticeFile).where(NoticeFile.notice_id == notice.id)
        )
        if files:
            body = f"{body}\n\nThis notice has attachments. Open them here: {link}"
    footer += (
        " The school marked this notice as important, so it is always emailed."
        if notice and notice.is_important
        else f" To stop these emails, open {link}"
    )
    return address, f"{school.name}: {title}", f"{body}\n\n{footer}"


async def _still_true(db: AsyncSession, notification: Notification) -> bool:
    """Whether the child is still linked to this parent, and still absent or still owes."""
    linked = await db.scalar(
        select(StudentGuardian.id)
        .join(Guardian, Guardian.id == StudentGuardian.guardian_id)
        .where(
            StudentGuardian.student_id == notification.student_id,
            Guardian.membership_id == notification.membership_id,
        )
        .limit(1)
    )
    if linked is None:
        return False
    if notification.kind == NotificationKind.ABSENCE:
        saved = await db.scalar(
            select(AttendanceRecord.status).where(
                AttendanceRecord.student_id == notification.student_id,
                AttendanceRecord.day == notification.day,
            )
        )
        return saved == AttendanceStatus.ABSENT
    [due] = await load_dues(db, notification.school_id, Invoice.id == notification.invoice_id)
    return due.balance > 0
