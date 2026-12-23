import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    LargeBinary,
    Numeric,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Role(enum.StrEnum):
    SCHOOL_ADMIN = "school_admin"
    ACCOUNTANT = "accountant"
    TEACHER = "teacher"
    PARENT = "parent"


class MembershipStatus(enum.StrEnum):
    INVITED = "invited"
    ACTIVE = "active"
    REMOVED = "removed"


class TokenPurpose(enum.StrEnum):
    INVITE = "invite"
    RESET = "reset"


class AttendanceStatus(enum.StrEnum):
    PRESENT = "present"
    ABSENT = "absent"
    LATE = "late"


class PaymentMethod(enum.StrEnum):
    CASH = "cash"
    UPI = "upi"
    CHEQUE = "cheque"
    BANK_TRANSFER = "bank_transfer"


class ConcessionKind(enum.StrEnum):
    AMOUNT = "amount"
    PERCENTAGE = "percentage"


class NotificationKind(enum.StrEnum):
    NOTICE = "notice"
    ABSENCE = "absence"
    FEE_DUE = "fee_due"
    FEE_OVERDUE = "fee_overdue"


class EmailStatus(enum.StrEnum):
    QUEUED = "queued"
    SENT = "sent"
    FAILED = "failed"
    # The person turned email off, so the message is only in the app.
    OFF = "off"
    # No longer true before it was sent, such as an absence that was corrected.
    CANCELLED = "cancelled"


class QuestionKind(enum.StrEnum):
    MCQ = "mcq"
    TRUE_FALSE = "true_false"
    FILL_BLANK = "fill_blank"
    SHORT = "short"
    LONG = "long"


class Difficulty(enum.StrEnum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class JobKind(enum.StrEnum):
    PAPER = "paper"
    QUESTION = "question"


class JobStatus(enum.StrEnum):
    # Waiting for its first or next attempt.
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class MaintenanceKind(enum.StrEnum):
    BACKUP = "backup"
    RESTORE_TEST = "restore_test"


class Base(DeclarativeBase):
    # RETURNING would need SELECT rights on rows the current scope may only insert.
    __mapper_args__ = {"eager_defaults": False}
    type_annotation_map = {
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        Decimal: Numeric(12, 2),
    }


class School(Base):
    __tablename__ = "schools"
    __table_args__ = (
        CheckConstraint(
            "attendance_threshold BETWEEN 0 AND 100", name="ck_schools_attendance_threshold"
        ),
        CheckConstraint(
            "fee_reminder_days BETWEEN 0 AND 60", name="ck_schools_fee_reminder_days"
        ),
        CheckConstraint("ai_monthly_limit >= 0", name="ck_schools_ai_monthly_limit"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str]
    board: Mapped[str]
    timezone: Mapped[str]
    # Students below this attendance percentage are highlighted.
    attendance_threshold: Mapped[int] = mapped_column(default=75, server_default="75")
    # Parents get a reminder this many days before a fee is due.
    fee_reminder_days: Mapped[int] = mapped_column(default=7, server_default="7")
    # What the school's AI requests may cost in a month, in US dollars.
    ai_monthly_limit: Mapped[Decimal] = mapped_column(default=Decimal(5), server_default="5")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("email = lower(email)", name="ck_users_email_lower"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str | None]
    is_platform_admin: Mapped[bool] = mapped_column(server_default=false())
    failed_sign_ins: Mapped[int] = mapped_column(server_default="0")
    locked_until: Mapped[datetime | None]
    totp_secret_encrypted: Mapped[str | None]
    totp_confirmed_at: Mapped[datetime | None]
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("school_id", "user_id", name="uq_memberships_school_user"),
        UniqueConstraint("school_id", "id", name="uq_memberships_school_id"),
        CheckConstraint(
            "role IN ('school_admin', 'accountant', 'teacher', 'parent')",
            name="ck_memberships_role",
        ),
        CheckConstraint(
            "status IN ('invited', 'active', 'removed')", name="ck_memberships_status"
        ),
        Index("ix_memberships_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    full_name: Mapped[str]
    role: Mapped[str]
    status: Mapped[str]
    email_alerts: Mapped[bool] = mapped_column(default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (Index("ix_user_sessions_user_id", "user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    school_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("schools.id"))
    second_step_passed: Mapped[bool]
    token_hash: Mapped[str] = mapped_column(unique=True)
    previous_token_hash: Mapped[str | None] = mapped_column(unique=True)
    rotated_at: Mapped[datetime | None]
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class UserToken(Base):
    __tablename__ = "user_tokens"
    __table_args__ = (
        CheckConstraint("purpose IN ('invite', 'reset')", name="ck_user_tokens_purpose"),
        Index("ix_user_tokens_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    school_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("schools.id"))
    purpose: Mapped[str]
    token_hash: Mapped[str] = mapped_column(unique=True)
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RecoveryCode(Base):
    __tablename__ = "recovery_codes"
    __table_args__ = (UniqueConstraint("user_id", "code_hash", name="uq_recovery_codes_user_code"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    code_hash: Mapped[str]
    used_at: Mapped[datetime | None]


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_school_id_id", "school_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    school_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("schools.id"))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    actor_email: Mapped[str]
    action: Mapped[str]
    details: Mapped[dict[str, Any]]
    ip_address: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


def _school_fk(columns: list[str], table: str, targets: list[str]) -> ForeignKeyConstraint:
    """Includes school_id, so a row cannot point into another school."""
    return ForeignKeyConstraint(
        ["school_id", *columns], [f"{table}.school_id", *(f"{table}.{name}" for name in targets)]
    )


class AcademicYear(Base):
    __tablename__ = "academic_years"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_academic_years_school_id"),
        UniqueConstraint("school_id", "name", name="uq_academic_years_name"),
        CheckConstraint("ends_on > starts_on", name="ck_academic_years_dates"),
        Index(
            "uq_academic_years_current",
            "school_id",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    name: Mapped[str]
    starts_on: Mapped[date]
    ends_on: Mapped[date]
    is_current: Mapped[bool]


class SchoolClass(Base):
    __tablename__ = "classes"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_classes_school_id"),
        UniqueConstraint("school_id", "name", name="uq_classes_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    name: Mapped[str]


class Subject(Base):
    __tablename__ = "subjects"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_subjects_school_id"),
        UniqueConstraint("school_id", "name", name="uq_subjects_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    name: Mapped[str]


class Section(Base):
    __tablename__ = "sections"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_sections_school_id"),
        UniqueConstraint("school_id", "academic_year_id", "id", name="uq_sections_school_year_id"),
        UniqueConstraint("academic_year_id", "class_id", "name", name="uq_sections_name"),
        _school_fk(["academic_year_id"], "academic_years", ["id"]),
        _school_fk(["class_id"], "classes", ["id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    academic_year_id: Mapped[uuid.UUID]
    class_id: Mapped[uuid.UUID]
    name: Mapped[str]


class TeacherAssignment(Base):
    __tablename__ = "teacher_assignments"
    __table_args__ = (
        UniqueConstraint(
            "section_id", "subject_id", "membership_id", name="uq_teacher_assignments"
        ),
        _school_fk(["section_id"], "sections", ["id"]),
        _school_fk(["subject_id"], "subjects", ["id"]),
        _school_fk(["membership_id"], "memberships", ["id"]),
        Index("ix_teacher_assignments_membership_id", "membership_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    section_id: Mapped[uuid.UUID]
    subject_id: Mapped[uuid.UUID]
    membership_id: Mapped[uuid.UUID]


class Student(Base):
    __tablename__ = "students"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_students_school_id"),
        UniqueConstraint("school_id", "admission_number", name="uq_students_admission_number"),
        Index("ix_students_school_id_full_name", "school_id", "full_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    admission_number: Mapped[str]
    full_name: Mapped[str]
    date_of_birth: Mapped[date]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Guardian(Base):
    """membership_id is the parent's account. It alone decides which children they can open."""

    __tablename__ = "guardians"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_guardians_school_id"),
        _school_fk(["membership_id"], "memberships", ["id"]),
        Index("ix_guardians_school_id_email", "school_id", "email"),
        Index("ix_guardians_membership_id", "membership_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    full_name: Mapped[str]
    phone: Mapped[str | None]
    email: Mapped[str | None]
    membership_id: Mapped[uuid.UUID | None]


class StudentGuardian(Base):
    __tablename__ = "student_guardians"
    __table_args__ = (
        UniqueConstraint("student_id", "guardian_id", name="uq_student_guardians"),
        UniqueConstraint("school_id", "student_id", "guardian_id", name="uq_student_guardians_school"),
        _school_fk(["student_id"], "students", ["id"]),
        _school_fk(["guardian_id"], "guardians", ["id"]),
        Index("ix_student_guardians_guardian_id", "guardian_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    student_id: Mapped[uuid.UUID]
    guardian_id: Mapped[uuid.UUID]
    relationship: Mapped[str]


class Enrolment(Base):
    __tablename__ = "enrolments"
    __table_args__ = (
        UniqueConstraint("student_id", "academic_year_id", name="uq_enrolments_student_year"),
        _school_fk(["student_id"], "students", ["id"]),
        _school_fk(
            ["academic_year_id", "section_id"], "sections", ["academic_year_id", "id"]
        ),
        Index("ix_enrolments_section_id", "section_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    student_id: Mapped[uuid.UUID]
    academic_year_id: Mapped[uuid.UUID]
    section_id: Mapped[uuid.UUID]


class Consent(Base):
    """Insert only. A withdrawal is a new row, and the newest row per purpose is the current one."""

    __tablename__ = "consents"
    __table_args__ = (
        CheckConstraint("action IN ('given', 'withdrawn')", name="ck_consents_action"),
        _school_fk(["student_id"], "students", ["id"]),
        _school_fk(["guardian_id"], "guardians", ["id"]),
        Index("ix_consents_student_id", "student_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    student_id: Mapped[uuid.UUID]
    guardian_id: Mapped[uuid.UUID]
    purpose: Mapped[str]
    version: Mapped[str]
    action: Mapped[str]
    decided_on: Mapped[date]
    recorded_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    recorded_by_email: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Holiday(Base):
    """For the whole school, or only for the classes listed in holiday_classes."""

    __tablename__ = "holidays"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_holidays_school_id"),
        CheckConstraint("ends_on >= starts_on", name="ck_holidays_dates"),
        Index("ix_holidays_school_id_starts_on", "school_id", "starts_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    name: Mapped[str]
    starts_on: Mapped[date]
    ends_on: Mapped[date]
    whole_school: Mapped[bool]


class HolidayClass(Base):
    __tablename__ = "holiday_classes"
    __table_args__ = (
        UniqueConstraint("holiday_id", "class_id", name="uq_holiday_classes"),
        _school_fk(["holiday_id"], "holidays", ["id"]),
        _school_fk(["class_id"], "classes", ["id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    holiday_id: Mapped[uuid.UUID]
    class_id: Mapped[uuid.UUID]


class AttendanceSession(Base):
    """One section's attendance for one day."""

    __tablename__ = "attendance_sessions"
    __table_args__ = (
        UniqueConstraint("section_id", "day", name="uq_attendance_sessions_section_day"),
        UniqueConstraint("school_id", "day", "id", name="uq_attendance_sessions_school_day_id"),
        _school_fk(["section_id"], "sections", ["id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    section_id: Mapped[uuid.UUID]
    day: Mapped[date]
    saved_by_email: Mapped[str]
    saved_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AttendanceRecord(Base):
    """The day is repeated here, so the database allows one record per student per day."""

    __tablename__ = "attendance_records"
    __table_args__ = (
        UniqueConstraint("student_id", "day", name="uq_attendance_records_student_day"),
        CheckConstraint(
            "status IN ('present', 'absent', 'late')", name="ck_attendance_records_status"
        ),
        _school_fk(["day", "session_id"], "attendance_sessions", ["day", "id"]),
        _school_fk(["student_id"], "students", ["id"]),
        Index("ix_attendance_records_session_id", "session_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    session_id: Mapped[uuid.UUID]
    student_id: Mapped[uuid.UUID]
    day: Mapped[date]
    status: Mapped[str]


class FeeStructure(Base):
    """What one class pays in one year. A structure with dues is never changed: a new version
    replaces it, and existing dues keep pointing at the old one."""

    __tablename__ = "fee_structures"
    __table_args__ = (
        UniqueConstraint("school_id", "academic_year_id", "id", name="uq_fee_structures_year_id"),
        _school_fk(["academic_year_id"], "academic_years", ["id"]),
        _school_fk(["class_id"], "classes", ["id"]),
        Index(
            "uq_fee_structures_active",
            "academic_year_id",
            "class_id",
            unique=True,
            postgresql_where=text("replaced_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    academic_year_id: Mapped[uuid.UUID]
    class_id: Mapped[uuid.UUID]
    created_by_email: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    replaced_at: Mapped[datetime | None]


class FeeInstalment(Base):
    __tablename__ = "fee_instalments"
    __table_args__ = (
        UniqueConstraint("structure_id", "number", name="uq_fee_instalments_number"),
        UniqueConstraint("school_id", "id", name="uq_fee_instalments_school_id"),
        UniqueConstraint(
            "school_id", "academic_year_id", "number", "id", name="uq_fee_instalments_year_number"
        ),
        _school_fk(
            ["academic_year_id", "structure_id"], "fee_structures", ["academic_year_id", "id"]
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    academic_year_id: Mapped[uuid.UUID]
    structure_id: Mapped[uuid.UUID]
    number: Mapped[int]
    name: Mapped[str]
    due_on: Mapped[date]


class FeeItem(Base):
    __tablename__ = "fee_items"
    __table_args__ = (
        UniqueConstraint("instalment_id", "position", name="uq_fee_items_position"),
        CheckConstraint("amount > 0", name="ck_fee_items_amount"),
        _school_fk(["instalment_id"], "fee_instalments", ["id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    instalment_id: Mapped[uuid.UUID]
    position: Mapped[int]
    name: Mapped[str]
    amount: Mapped[Decimal]


class Invoice(Base):
    """One student's due for one instalment. Insert only. What is left to pay is worked out from
    the concession and payment lines (app/fees.py).

    The instalment number is repeated here, so the database allows one due per student per
    instalment, even after the structure is replaced or the student changes class.
    """

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_invoices_school_id"),
        UniqueConstraint(
            "student_id",
            "academic_year_id",
            "instalment_number",
            name="uq_invoices_student_instalment",
        ),
        CheckConstraint("amount > 0", name="ck_invoices_amount"),
        _school_fk(["student_id"], "students", ["id"]),
        _school_fk(
            ["academic_year_id", "instalment_number", "instalment_id"],
            "fee_instalments",
            ["academic_year_id", "number", "id"],
        ),
        Index("ix_invoices_instalment_id", "instalment_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    student_id: Mapped[uuid.UUID]
    academic_year_id: Mapped[uuid.UUID]
    instalment_number: Mapped[int]
    instalment_id: Mapped[uuid.UUID]
    amount: Mapped[Decimal]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Concession(Base):
    """For one due, or without an invoice for every due of the year, including later ones."""

    __tablename__ = "concessions"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_concessions_school_id"),
        CheckConstraint(
            "value > 0 AND (kind = 'amount' OR (kind = 'percentage' AND value <= 100))",
            name="ck_concessions_value",
        ),
        CheckConstraint(
            "num_nulls(withdrawn_at, withdrawn_by_email, withdrawn_reason) IN (0, 3)",
            name="ck_concessions_withdrawn",
        ),
        _school_fk(["student_id"], "students", ["id"]),
        _school_fk(["academic_year_id"], "academic_years", ["id"]),
        _school_fk(["invoice_id"], "invoices", ["id"]),
        Index("ix_concessions_student_id", "student_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    student_id: Mapped[uuid.UUID]
    academic_year_id: Mapped[uuid.UUID]
    invoice_id: Mapped[uuid.UUID | None]
    kind: Mapped[str]
    value: Mapped[Decimal]
    reason: Mapped[str]
    created_by_email: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    withdrawn_at: Mapped[datetime | None]
    withdrawn_by_email: Mapped[str | None]
    withdrawn_reason: Mapped[str | None]


class ConcessionLine(Base):
    """How much a concession takes off one due. Does not count once it is withdrawn."""

    __tablename__ = "concession_lines"
    __table_args__ = (
        UniqueConstraint("concession_id", "invoice_id", name="uq_concession_lines"),
        CheckConstraint("amount > 0", name="ck_concession_lines_amount"),
        _school_fk(["concession_id"], "concessions", ["id"]),
        _school_fk(["invoice_id"], "invoices", ["id"]),
        Index("ix_concession_lines_invoice_id", "invoice_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    concession_id: Mapped[uuid.UUID]
    invoice_id: Mapped[uuid.UUID]
    amount: Mapped[Decimal]


class Payment(Base):
    """Insert only. A reversal is a new row with a negative amount and no receipt number."""

    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_payments_school_id"),
        UniqueConstraint("academic_year_id", "receipt_number", name="uq_payments_receipt_number"),
        UniqueConstraint("school_id", "request_key", name="uq_payments_request_key"),
        UniqueConstraint("reverses_id", name="uq_payments_reverses_id"),
        CheckConstraint(
            "method IN ('cash', 'upi', 'cheque', 'bank_transfer')", name="ck_payments_method"
        ),
        CheckConstraint(
            "(reverses_id IS NULL AND amount > 0 AND receipt_number > 0"
            " AND receipt_number IS NOT NULL AND request_key IS NOT NULL)"
            " OR (reverses_id IS NOT NULL AND amount < 0 AND receipt_number IS NULL"
            " AND reason IS NOT NULL)",
            name="ck_payments_kind",
        ),
        _school_fk(["student_id"], "students", ["id"]),
        _school_fk(["academic_year_id"], "academic_years", ["id"]),
        _school_fk(["reverses_id"], "payments", ["id"]),
        Index("ix_payments_student_id", "student_id"),
        Index("ix_payments_school_id_received_on", "school_id", "received_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    student_id: Mapped[uuid.UUID]
    # The current year when the money came in. Receipts are numbered within it.
    academic_year_id: Mapped[uuid.UUID]
    receipt_number: Mapped[int | None]
    # Made by the browser for each payment form, so sending it twice saves one payment.
    request_key: Mapped[uuid.UUID | None]
    reverses_id: Mapped[uuid.UUID | None]
    method: Mapped[str]
    amount: Mapped[Decimal]
    reference: Mapped[str | None]
    reason: Mapped[str | None]
    received_on: Mapped[date]
    recorded_by_email: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class PaymentLine(Base):
    """The part of a payment that went to one due. Negative for a reversal."""

    __tablename__ = "payment_lines"
    __table_args__ = (
        UniqueConstraint("payment_id", "invoice_id", name="uq_payment_lines"),
        CheckConstraint("amount <> 0", name="ck_payment_lines_amount"),
        _school_fk(["payment_id"], "payments", ["id"]),
        _school_fk(["invoice_id"], "invoices", ["id"]),
        Index("ix_payment_lines_invoice_id", "invoice_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    payment_id: Mapped[uuid.UUID]
    invoice_id: Mapped[uuid.UUID]
    amount: Mapped[Decimal]


class Notice(Base):
    """For the whole school, or for one class or section of the current year."""

    __tablename__ = "notices"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_notices_school_id"),
        CheckConstraint(
            "num_nonnulls(class_id, section_id) <= 1", name="ck_notices_audience"
        ),
        _school_fk(["class_id"], "classes", ["id"]),
        _school_fk(["section_id"], "sections", ["id"]),
        Index("ix_notices_school_id_publish_at", "school_id", "publish_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    title: Mapped[str]
    body: Mapped[str]
    class_id: Mapped[uuid.UUID | None]
    section_id: Mapped[uuid.UUID | None]
    # An important notice is emailed even to people who turned email off.
    is_important: Mapped[bool]
    publish_at: Mapped[datetime]
    # Set when the notice reached its recipients. From then on it cannot be deleted.
    published_at: Mapped[datetime | None]
    created_by_email: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NoticeFile(Base):
    """Uploaded first, then attached to a notice. The worker deletes files never attached."""

    __tablename__ = "notice_files"
    __table_args__ = (
        CheckConstraint(
            "content_type IN ('application/pdf', 'image/jpeg', 'image/png')",
            name="ck_notice_files_content_type",
        ),
        _school_fk(["notice_id"], "notices", ["id"]),
        Index("ix_notice_files_notice_id", "notice_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    notice_id: Mapped[uuid.UUID | None]
    uploaded_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str]
    content_type: Mapped[str]
    size: Mapped[int]
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Notification(Base):
    """One message to one person: what they see in the app, and the state of its email.

    The unique rules stop a second notice, absence alert or fee reminder of the same kind.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("notice_id", "membership_id", name="uq_notifications_notice"),
        UniqueConstraint(
            "student_id", "day", "membership_id", name="uq_notifications_absence"
        ),
        UniqueConstraint(
            "invoice_id", "kind", "membership_id", name="uq_notifications_fee"
        ),
        CheckConstraint(
            "(kind = 'notice' AND notice_id IS NOT NULL AND title IS NULL AND body IS NULL"
            " AND num_nonnulls(student_id, day, invoice_id) = 0)"
            " OR (kind <> 'notice' AND notice_id IS NULL AND title IS NOT NULL"
            " AND body IS NOT NULL AND student_id IS NOT NULL"
            " AND (kind = 'absence' AND day IS NOT NULL AND invoice_id IS NULL"
            " OR kind IN ('fee_due', 'fee_overdue') AND day IS NULL AND invoice_id IS NOT NULL))",
            name="ck_notifications_kind",
        ),
        CheckConstraint(
            "email_status IN ('queued', 'sent', 'failed', 'off', 'cancelled')",
            name="ck_notifications_email_status",
        ),
        _school_fk(["membership_id"], "memberships", ["id"]),
        _school_fk(["notice_id"], "notices", ["id"]),
        _school_fk(["student_id"], "students", ["id"]),
        _school_fk(["invoice_id"], "invoices", ["id"]),
        Index(
            "ix_notifications_membership_id_created_at", "membership_id", "created_at"
        ),
        Index("ix_notifications_school_id_created_at", "school_id", "created_at"),
        Index(
            "ix_notifications_queue",
            "school_id",
            "next_attempt_at",
            postgresql_where=text("email_status = 'queued'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    membership_id: Mapped[uuid.UUID]
    kind: Mapped[str]
    # A notice's text is in the notice.
    notice_id: Mapped[uuid.UUID | None]
    student_id: Mapped[uuid.UUID | None]
    day: Mapped[date | None]
    invoice_id: Mapped[uuid.UUID | None]
    title: Mapped[str | None]
    body: Mapped[str | None]
    read_at: Mapped[datetime | None]
    email_status: Mapped[str]
    email_attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    next_attempt_at: Mapped[datetime]
    emailed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class QuestionPaper(Base):
    """What a teacher asked for. The paper itself is in its versions."""

    __tablename__ = "question_papers"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_question_papers_school_id"),
        CheckConstraint(
            "num_nonnulls(approved_at, approved_version) <> 1", name="ck_question_papers_approval"
        ),
        _school_fk(["membership_id"], "memberships", ["id"]),
        _school_fk(["class_id"], "classes", ["id"]),
        _school_fk(["subject_id"], "subjects", ["id"]),
        Index("ix_question_papers_membership_id_created_at", "membership_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    membership_id: Mapped[uuid.UUID]
    class_id: Mapped[uuid.UUID]
    subject_id: Mapped[uuid.UUID]
    title: Mapped[str]
    request: Mapped[dict[str, Any]]
    approved_at: Mapped[datetime | None]
    approved_version: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class PaperVersion(Base):
    """Every save adds one. The web app cannot change or delete them."""

    __tablename__ = "paper_versions"
    __table_args__ = (
        UniqueConstraint("paper_id", "number", name="uq_paper_versions_number"),
        _school_fk(["paper_id"], "question_papers", ["id"]),
        _school_fk(["job_id"], "ai_jobs", ["id"]),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    paper_id: Mapped[uuid.UUID]
    number: Mapped[int]
    content: Mapped[dict[str, Any]]
    # The request that wrote it, or none if the teacher did.
    job_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AiJob(Base):
    """One request to the AI service. It stays here until it is answered, so none is lost."""

    __tablename__ = "ai_jobs"
    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_ai_jobs_school_id"),
        CheckConstraint("kind IN ('paper', 'question')", name="ck_ai_jobs_kind"),
        CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')", name="ck_ai_jobs_status"
        ),
        _school_fk(["paper_id"], "question_papers", ["id"]),
        _school_fk(["membership_id"], "memberships", ["id"]),
        Index("ix_ai_jobs_paper_id_created_at", "paper_id", "created_at"),
        Index(
            "uq_ai_jobs_open",
            "paper_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        Index(
            "ix_ai_jobs_queue",
            "school_id",
            "next_attempt_at",
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    paper_id: Mapped[uuid.UUID]
    membership_id: Mapped[uuid.UUID]
    kind: Mapped[str]
    # Which question to replace, and what the teacher wants instead.
    details: Mapped[dict[str, Any]]
    status: Mapped[str]
    # Times the service was asked and did not answer, and drafts that did not match the request.
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    rejections: Mapped[int] = mapped_column(default=0, server_default="0")
    problem: Mapped[str | None]
    # While running, the time after which another process may take it over.
    next_attempt_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AiUsage(Base):
    """What one answer cost, whether or not the draft was usable."""

    __tablename__ = "ai_usage"
    __table_args__ = (
        _school_fk(["job_id"], "ai_jobs", ["id"]),
        _school_fk(["membership_id"], "memberships", ["id"]),
        Index("ix_ai_usage_school_id_created_at", "school_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("schools.id"))
    job_id: Mapped[uuid.UUID]
    membership_id: Mapped[uuid.UUID]
    model: Mapped[str]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    # In US dollars.
    cost: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MaintenanceRun(Base):
    """Backups and restore tests that worked. Written by the operator's commands (app/cli.py). The
    web app can only read it, to notice when the next one is late."""

    __tablename__ = "maintenance_runs"
    __table_args__ = (
        CheckConstraint("kind IN ('backup', 'restore_test')", name="ck_maintenance_runs_kind"),
        Index("ix_maintenance_runs_kind_finished_at", "kind", "finished_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    kind: Mapped[str]
    finished_at: Mapped[datetime]
    seconds: Mapped[int]
    details: Mapped[dict[str, Any]]
