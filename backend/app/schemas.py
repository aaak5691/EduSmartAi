import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from zoneinfo import available_timezones

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    PlainSerializer,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.models import (
    AttendanceStatus,
    ConcessionKind,
    Difficulty,
    EmailStatus,
    JobKind,
    JobStatus,
    MaintenanceKind,
    MembershipStatus,
    NotificationKind,
    PaymentMethod,
    QuestionKind,
    Role,
)


def _known_timezone(value: str) -> str:
    if value not in available_timezones():
        raise ValueError("Unknown timezone")
    return value


Email = Annotated[EmailStr, AfterValidator(str.lower)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
NewPassword = Annotated[str, Field(min_length=10, max_length=128)]
LinkToken = Annotated[str, Field(min_length=1, max_length=200)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=6, max_length=32)]
StaffRole = Literal[Role.SCHOOL_ADMIN, Role.ACCOUNTANT, Role.TEACHER]
Timezone = Annotated[str, AfterValidator(_known_timezone)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class SignInRequest(Input):
    email: Email
    password: Annotated[str, Field(max_length=128)]


class SignedIn(Output):
    status: Literal["signed_in"] = "signed_in"
    access_token: str


class SecondStepNeeded(Output):
    status: Literal["code_required", "setup_required"]
    challenge: str


SignInResponse = Annotated[SignedIn | SecondStepNeeded, Field(discriminator="status")]


class ChallengeRequest(Input):
    challenge: str


class SecondStepRequest(ChallengeRequest):
    code: Code


class SecondStepSetup(Output):
    secret: str
    uri: str


class SecondStepConfirmed(SignedIn):
    recovery_codes: list[str]


class InviteLookupRequest(Input):
    token: LinkToken


class InviteDetails(Output):
    email: str
    school_name: str | None
    needs_password: bool


class InviteAcceptRequest(Input):
    token: LinkToken
    password: NewPassword | None = None


class ForgotPasswordRequest(Input):
    email: Email


class ResetPasswordRequest(Input):
    token: LinkToken
    password: NewPassword


class Message(Output):
    message: str


class SchoolSummary(Output):
    id: uuid.UUID
    name: str


class Me(Output):
    email: str
    is_platform_admin: bool
    school: SchoolSummary | None
    role: Role | None
    permissions: list[str]
    has_children: bool
    unread_messages: int
    # An admin of a school that has not marked attendance yet starts at the setup guide.
    is_new_school: bool
    schools: list[SchoolSummary]


class OpenSchoolRequest(Input):
    school_id: uuid.UUID


class SchoolCreate(Input):
    name: Name
    board: Name = "CBSE"
    timezone: Timezone = "Asia/Kolkata"
    admin_name: Name
    admin_email: Email


class SchoolOut(Output):
    id: uuid.UUID
    name: str
    board: str
    timezone: str
    created_at: datetime


class SchoolListItem(SchoolOut):
    has_admin: bool
    ai_monthly_limit: Decimal


class AiLimit(Input):
    """US dollars a month. Zero turns AI off for the school."""

    ai_monthly_limit: Annotated[Decimal, Field(ge=0, le=100_000, decimal_places=2)]


class SchoolCreated(Output):
    school: SchoolOut
    email_sent: bool


class AdminInvite(Input):
    full_name: Name
    email: Email


class InviteSent(Output):
    email_sent: bool


class StaffInvite(Input):
    full_name: Name
    email: Email
    role: StaffRole


class StaffUpdate(Input):
    role: StaffRole


class StaffOut(Output):
    id: uuid.UUID
    full_name: str
    email: str
    role: Role
    status: MembershipStatus


class StaffInvited(Output):
    staff: StaffOut
    email_sent: bool


class AuditEventOut(Output):
    id: int
    actor_email: str
    action: str
    details: dict[str, Any]
    ip_address: str | None
    created_at: datetime


def _single_spaces(value: Any) -> Any:
    return " ".join(value.split()) if isinstance(value, str) else value


def _blank_to_none(value: Any) -> Any:
    return None if isinstance(value, str) and not value.strip() else value


def _phone(value: str) -> str:
    digits = re.sub(r"[\s().-]", "", value)
    if not re.fullmatch(r"\+?[0-9]{7,15}", digits):
        raise ValueError("Phone number must have 7 to 15 digits")
    return digits


def _birth_date(value: date) -> date:
    if not date(1950, 1, 1) <= value < date.today():
        raise ValueError("Date of birth must be in the past")
    return value


Label = Annotated[
    str, BeforeValidator(_single_spaces), StringConstraints(min_length=1, max_length=100)
]
PersonName = Annotated[
    str, BeforeValidator(_single_spaces), StringConstraints(min_length=1, max_length=200)
]
OptionalPhone = Annotated[
    Annotated[str, AfterValidator(_phone)] | None, BeforeValidator(_blank_to_none)
]
OptionalEmail = Annotated[Email | None, BeforeValidator(_blank_to_none)]
BirthDate = Annotated[date, AfterValidator(_birth_date)]


class NameInput(Input):
    name: Label


class NamedOut(Output):
    id: uuid.UUID
    name: str


class YearInput(Input):
    name: Label
    starts_on: date
    ends_on: date

    @model_validator(mode="after")
    def check_dates(self) -> Self:
        if self.ends_on <= self.starts_on:
            raise ValueError("The year must end after it starts")
        return self


class YearCreate(YearInput):
    copy_sections_from: uuid.UUID | None = None


class YearOut(NamedOut):
    starts_on: date
    ends_on: date
    is_current: bool


class Academics(Output):
    years: list[YearOut]
    classes: list[NamedOut]
    subjects: list[NamedOut]


class SectionCreate(Input):
    academic_year_id: uuid.UUID
    class_id: uuid.UUID
    name: Label


class AssignmentCreate(Input):
    subject_id: uuid.UUID
    staff_id: uuid.UUID


class AssignmentOut(Output):
    id: uuid.UUID
    subject: str
    teacher: str


class SectionOut(NamedOut):
    class_name: str
    student_count: int
    assignments: list[AssignmentOut]


class GuardianInput(Input):
    full_name: PersonName
    relationship: Label
    phone: OptionalPhone = None
    email: OptionalEmail = None


class StudentDetailsInput(Input):
    admission_number: Label
    full_name: PersonName
    date_of_birth: BirthDate


class StudentInput(StudentDetailsInput):
    guardians: Annotated[list[GuardianInput], Field(min_length=1, max_length=4)]

    @field_validator("guardians")
    @classmethod
    def check_contact(cls, guardians: list[GuardianInput]) -> list[GuardianInput]:
        if not any(guardian.phone or guardian.email for guardian in guardians):
            raise ValueError("At least one guardian needs a phone number or email")
        return guardians


class StudentCreate(StudentInput):
    section_id: uuid.UUID
    allow_duplicate: bool = False


class StudentCreated(Output):
    id: uuid.UUID


class StudentListItem(Output):
    id: uuid.UUID
    admission_number: str
    full_name: str
    date_of_birth: date
    class_name: str | None
    section_name: str | None


class StudentPage(Output):
    total: int
    students: list[StudentListItem]


class GuardianOut(Output):
    id: uuid.UUID
    full_name: str
    relationship: str
    phone: str | None
    email: str | None
    access: Literal["none", "invited", "active"]


class EnrolmentOut(Output):
    year: str
    is_current: bool
    class_name: str
    section_name: str


class ConsentOut(Output):
    id: int
    guardian_name: str
    purpose: str
    version: str
    action: Literal["given", "withdrawn"]
    decided_on: date
    recorded_by_email: str
    created_at: datetime
    can_withdraw: bool


class StudentDetail(StudentListItem):
    guardians: list[GuardianOut]
    enrolments: list[EnrolmentOut]
    consents: list[ConsentOut]


class SectionChange(Input):
    section_id: uuid.UUID


class ConsentCreate(Input):
    guardian_id: uuid.UUID
    purpose: Label
    version: Label
    decided_on: date


class ConsentWithdraw(Input):
    decided_on: date


class PromotionRequest(Input):
    from_section_id: uuid.UUID
    to_section_id: uuid.UUID
    student_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=500)]


class PromotionResult(Output):
    moved: int
    already_enrolled: int


class ImportIssue(Output):
    row: int
    message: str


class ImportReport(Output):
    student_count: int
    errors: list[ImportIssue]
    warnings: list[ImportIssue]


class SectionStudent(Output):
    id: uuid.UUID
    admission_number: str
    full_name: str


class AssignedSection(Output):
    id: uuid.UUID
    class_name: str
    section_name: str
    subjects: list[str]
    student_count: int


class Child(Output):
    id: uuid.UUID
    full_name: str
    admission_number: str
    year: str | None
    class_name: str | None
    section_name: str | None


class HolidayCreate(Input):
    """Without classes, the holiday is for the whole school."""

    name: Label
    starts_on: date
    ends_on: date
    class_ids: Annotated[set[uuid.UUID], Field(max_length=200)] = set()

    @model_validator(mode="after")
    def check_dates(self) -> Self:
        if not 0 <= (self.ends_on - self.starts_on).days <= 100:
            raise ValueError("The last day must be within 100 days after the first day")
        return self


class HolidayOut(Output):
    id: uuid.UUID
    name: str
    starts_on: date
    ends_on: date
    whole_school: bool
    classes: list[str]


class AttendanceSettings(Input):
    threshold: Annotated[int, Field(ge=0, le=100)]


class AttendanceMark(Input):
    student_id: uuid.UUID
    status: AttendanceStatus


class AttendanceSave(Input):
    day: date
    marks: Annotated[list[AttendanceMark], Field(min_length=1, max_length=500)]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""


class SheetStudent(SectionStudent):
    status: AttendanceStatus | None


class AttendanceSheet(Output):
    section: str
    day: date
    today: date
    holiday: str | None
    can_edit: bool
    needs_reason: bool
    saved_at: datetime | None
    saved_by_email: str | None
    students: list[SheetStudent]


class UnmarkedSection(Output):
    id: uuid.UUID
    section: str
    teachers: list[str]


class TodayOverview(Output):
    day: date
    marked: int
    on_holiday: int
    unmarked: list[UnmarkedSection]


class AttendanceTotals(Output):
    present: int
    absent: int
    late: int
    percentage: float | None


class StudentMonth(SectionStudent, AttendanceTotals):
    below_threshold: bool


class SectionMonth(Output):
    section: str
    month: str
    threshold: int
    students: list[StudentMonth]


class ChildDay(Output):
    day: date
    status: AttendanceStatus | Literal["holiday"]
    holiday: str | None


class ChildMonth(AttendanceTotals):
    full_name: str
    month: str
    days: list[ChildDay]


# Exact decimals, sent as text so a browser cannot round them.
MoneyInput = Annotated[Decimal, Field(gt=0, max_digits=10, decimal_places=2)]
Money = Annotated[Decimal, PlainSerializer(lambda value: f"{value:.2f}", return_type=str)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class FeeItemInput(Input):
    name: Label
    amount: MoneyInput


class FeeInstalmentInput(Input):
    name: Label
    due_on: date
    items: Annotated[list[FeeItemInput], Field(min_length=1, max_length=30)]

    @model_validator(mode="after")
    def check_items(self) -> Self:
        if len({item.name.casefold() for item in self.items}) != len(self.items):
            raise ValueError(f"{self.name} has the same item twice")
        return self


class FeeStructureSave(Input):
    academic_year_id: uuid.UUID
    class_id: uuid.UUID
    # The version on screen, so two people cannot overwrite each other.
    replaces_id: uuid.UUID | None = None
    instalments: Annotated[list[FeeInstalmentInput], Field(min_length=1, max_length=12)]

    @model_validator(mode="after")
    def check_order(self) -> Self:
        days = [instalment.due_on for instalment in self.instalments]
        if days != sorted(days):
            raise ValueError("Put the instalments in order of their due dates")
        return self


class FeeItemOut(Output):
    name: str
    amount: Money


class FeeInstalmentOut(Output):
    id: uuid.UUID
    number: int
    name: str
    due_on: date
    total: Money
    items: list[FeeItemOut]
    not_charged: int


class FeeStructureOut(Output):
    id: uuid.UUID
    class_id: uuid.UUID
    class_name: str
    in_use: bool
    replaced_at: datetime | None
    total: Money
    instalments: list[FeeInstalmentOut]


class DuesCreate(Input):
    instalment_id: uuid.UUID


class DuesResult(Output):
    created: int
    already_charged: int


class DueOut(Output):
    id: uuid.UUID
    year: str
    class_name: str
    instalment: str
    due_on: date
    amount: Money
    concession: Money
    paid: Money
    balance: Money
    overdue: bool


class ConcessionCreate(Input):
    """Without an invoice, it applies to every instalment of the current year."""

    invoice_id: uuid.UUID | None = None
    kind: ConcessionKind
    value: MoneyInput
    reason: Reason

    @model_validator(mode="after")
    def check_value(self) -> Self:
        if self.kind == ConcessionKind.PERCENTAGE and self.value > 100:
            raise ValueError("A percentage cannot be more than 100")
        return self


class ReasonInput(Input):
    reason: Reason


class ConcessionOut(Output):
    id: uuid.UUID
    year: str
    instalment: str | None
    kind: ConcessionKind
    value: Money
    total: Money
    reason: str
    created_by_email: str
    created_at: datetime
    withdrawn_at: datetime | None
    withdrawn_reason: str | None


class PaymentCreate(Input):
    request_key: uuid.UUID
    amount: MoneyInput
    method: PaymentMethod
    reference: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] = ""


class PaymentSaved(Output):
    id: uuid.UUID
    receipt: str


class PaymentEntry(Output):
    """A reversal carries the receipt it reverses."""

    id: uuid.UUID
    kind: Literal["payment", "reversal"]
    receipt: str
    method: PaymentMethod
    amount: Money
    reference: str | None
    received_on: date
    reversed: bool


class StaffPaymentEntry(PaymentEntry):
    reason: str | None
    recorded_by_email: str


class FeeAccount(Output):
    full_name: str
    admission_number: str
    balance: Money
    overdue: Money
    dues: list[DueOut]


class StaffFeeAccount(FeeAccount):
    concessions: list[ConcessionOut]
    payments: list[StaffPaymentEntry]


class ChildFeeAccount(FeeAccount):
    payments: list[PaymentEntry]


class CollectionEntry(StaffPaymentEntry):
    student_id: uuid.UUID
    full_name: str
    admission_number: str


class MethodTotal(Output):
    method: PaymentMethod
    received: Money
    reversed: Money
    net: Money


class DayCollection(Output):
    day: date
    today: date
    totals: list[MethodTotal]
    net: Money
    entries: list[CollectionEntry]


class OutstandingStudent(Output):
    student_id: uuid.UUID
    full_name: str
    admission_number: str
    section: str | None
    balance: Money
    overdue: Money


class OutstandingClass(Output):
    # None for students without a class in the current year.
    class_name: str | None
    balance: Money
    overdue: Money
    students: list[OutstandingStudent]


class Outstanding(Output):
    balance: Money
    overdue: Money
    classes: list[OutstandingClass]


class NoticeFileOut(Output):
    id: uuid.UUID
    name: str
    size: int


class NoticeCreate(Input):
    """Without a class or section, it goes to the whole school. Without a time, it goes now."""

    title: Label
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
    class_id: uuid.UUID | None = None
    section_id: uuid.UUID | None = None
    is_important: bool = False
    publish_at: AwareDatetime | None = None
    file_ids: Annotated[set[uuid.UUID], Field(max_length=3)] = set()

    @model_validator(mode="after")
    def check_audience(self) -> Self:
        if self.class_id and self.section_id:
            raise ValueError("Choose a class or a section, not both")
        return self


class NoticeOut(Output):
    id: uuid.UUID
    title: str
    body: str
    audience: str
    is_important: bool
    publish_at: datetime
    published_at: datetime | None
    created_by_email: str
    files: list[NoticeFileOut]
    recipients: int
    emails: dict[EmailStatus, int]


class NoticePage(Output):
    total: int
    notices: list[NoticeOut]


class AudienceReach(Output):
    people: int
    students_without_parent: int


class Delivery(Output):
    id: uuid.UUID
    kind: NotificationKind
    title: str
    full_name: str
    email: str
    status: EmailStatus
    attempts: int
    created_at: datetime
    emailed_at: datetime | None
    read: bool


class DeliveryPage(Output):
    total: int
    deliveries: list[Delivery]


class ReminderSettings(Input):
    fee_reminder_days: Annotated[int, Field(ge=0, le=60)]


class EmailAlerts(Input):
    email_alerts: bool


class MessageOut(Output):
    id: uuid.UUID
    kind: NotificationKind
    title: str
    body: str
    is_important: bool
    created_at: datetime
    read: bool
    files: list[NoticeFileOut]


class MessagePage(Output):
    total: int
    unread: int
    email_alerts: bool
    messages: list[MessageOut]


LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
QuestionText = Annotated[LongText, StringConstraints(min_length=1)]
# Half marks are allowed.
Marks = Annotated[Decimal, Field(gt=0, le=100, multiple_of=Decimal("0.5"), decimal_places=1)]
Percent = Annotated[int, Field(ge=0, le=100)]
Option = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class PartRequest(Input):
    """For example 10 multiple choice questions of 1 mark each."""

    kind: QuestionKind
    count: Annotated[int, Field(ge=1, le=40)]
    marks: Marks


class DifficultyMix(Input):
    """The share of the questions, in percent."""

    easy: Percent
    medium: Percent
    hard: Percent

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.easy + self.medium + self.hard != 100:
            raise ValueError("The easy, medium and hard shares must add up to 100")
        return self


class PaperRequest(Input):
    class_id: uuid.UUID
    subject_id: uuid.UUID
    title: Name
    language: Annotated[Name, StringConstraints(max_length=40)] = "English"
    topics: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20_000)] = ""
    duration_minutes: Annotated[int, Field(ge=5, le=360)]
    total_marks: Annotated[Decimal, Field(gt=0, le=500, decimal_places=1)]
    parts: Annotated[list[PartRequest], Field(min_length=1, max_length=8)]
    mix: DifficultyMix

    @model_validator(mode="after")
    def check(self) -> Self:
        marks = sum((part.count * part.marks for part in self.parts), Decimal(0))
        if marks != self.total_marks:
            raise ValueError(
                f"The questions add up to {marks.normalize():f} marks,"
                f" not {self.total_marks.normalize():f}"
            )
        if sum(part.count for part in self.parts) > 60:
            raise ValueError("A paper can have at most 60 questions")
        return self


class Question(Input):
    # Given by the app to a new question, and kept while it is edited.
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    text: QuestionText
    options: Annotated[list[Option], Field(max_length=6)]
    # For multiple choice the letter of the option, for true or false that word.
    answer: QuestionText
    marks: Marks
    difficulty: Difficulty


class PaperPart(Input):
    kind: QuestionKind
    questions: Annotated[list[Question], Field(min_length=1, max_length=60)]

    @model_validator(mode="after")
    def check(self) -> Self:
        for number, question in enumerate(self.questions, 1):
            if self.kind != QuestionKind.MCQ:
                if question.options:
                    raise ValueError(f"Question {number}: only multiple choice has options")
            elif len(question.options) < 2:
                raise ValueError(f"Question {number}: give at least two options")
            elif question.answer not in tuple("ABCDEF")[: len(question.options)]:
                raise ValueError(f"Question {number}: the answer must be the letter of an option")
            if self.kind == QuestionKind.TRUE_FALSE and question.answer not in ("True", "False"):
                raise ValueError(f"Question {number}: the answer must be True or False")
        return self


class PaperContent(Input):
    title: Name
    duration_minutes: Annotated[int, Field(ge=5, le=360)]
    instructions: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    parts: Annotated[list[PaperPart], Field(min_length=1, max_length=8)]

    @model_validator(mode="after")
    def check(self) -> Self:
        ids = [question.id for part in self.parts for question in part.questions]
        if len(ids) != len(set(ids)):
            raise ValueError("Two questions have the same id")
        return self

    @property
    def total_marks(self) -> Decimal:
        return sum((q.marks for part in self.parts for q in part.questions), Decimal(0))


class PaperSave(Input):
    # The version that was edited. The save is refused if there is a newer one.
    version: int
    content: PaperContent


class PaperVersionInput(Input):
    version: int


class QuestionReplace(Input):
    question_id: uuid.UUID
    wish: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


class JobOut(Output):
    kind: JobKind
    status: JobStatus
    problem: str | None
    # While waiting after a problem, when it is tried again.
    next_attempt_at: datetime
    created_at: datetime
    question_id: uuid.UUID | None = None


class PaperListItem(Output):
    id: uuid.UUID
    title: str
    class_name: str
    subject_name: str
    created_at: datetime
    approved_at: datetime | None
    job_status: JobStatus
    has_draft: bool


class PaperPage(Output):
    papers: list[PaperListItem]
    total: int


class PaperVersionItem(Output):
    number: int
    created_at: datetime
    by_ai: bool


class PaperOut(Output):
    id: uuid.UUID
    title: str
    class_name: str
    subject_name: str
    request: PaperRequest
    created_at: datetime
    approved_at: datetime | None
    approved_version: int | None
    # The newest request to the AI service.
    job: JobOut
    versions: list[PaperVersionItem]
    # The newest version.
    content: PaperContent | None


class SubjectChoice(Output):
    id: uuid.UUID
    name: str


class ClassChoice(Output):
    id: uuid.UUID
    name: str
    subjects: list[SubjectChoice]


class PaperOptions(Output):
    classes: list[ClassChoice]
    # Why no draft can be asked for now, or none.
    problem: str | None


class TeacherAiUse(Output):
    name: str
    papers: int
    replaced_questions: int
    cost: Decimal


class AiUse(Output):
    month: str
    monthly_limit: Decimal
    cost: Decimal
    teachers: list[TeacherAiUse]


class GuideProgress(Output):
    """Whether each step of the setup guide is done."""

    year: bool
    classes: bool
    staff: bool
    teachers: bool
    students: bool
    attendance: bool
    parents: bool
    fees: bool
    notices: bool


class MaintenanceRunOut(Output):
    kind: MaintenanceKind
    finished_at: datetime
    seconds: int
    details: dict[str, Any]


class SystemStatus(Output):
    database: bool
    background_work: bool
    email: bool
    alert_email: str | None
    backup_overdue: bool
    restore_test_overdue: bool
    # The newest first.
    runs: list[MaintenanceRunOut]
