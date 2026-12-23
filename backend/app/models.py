import enum
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    UniqueConstraint,
    false,
    func,
    text,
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


class Base(DeclarativeBase):
    # RETURNING would need SELECT rights on rows the current scope may only insert.
    __mapper_args__ = {"eager_defaults": False}
    type_annotation_map = {datetime: DateTime(timezone=True), dict[str, Any]: JSONB}


class School(Base):
    __tablename__ = "schools"
    __table_args__ = (
        CheckConstraint(
            "attendance_threshold BETWEEN 0 AND 100", name="ck_schools_attendance_threshold"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str]
    board: Mapped[str]
    timezone: Mapped[str]
    # Students below this attendance percentage are highlighted.
    attendance_threshold: Mapped[int] = mapped_column(default=75, server_default="75")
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
