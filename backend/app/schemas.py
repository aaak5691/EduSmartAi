import uuid
from datetime import datetime
from typing import Annotated, Any, Literal
from zoneinfo import available_timezones

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.models import MembershipStatus, Role


def _known_timezone(value: str) -> str:
    if value not in available_timezones():
        raise ValueError("Unknown timezone")
    return value


Email = Annotated[EmailStr, AfterValidator(str.lower)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
NewPassword = Annotated[str, Field(min_length=10, max_length=128)]
LinkToken = Annotated[str, Field(min_length=1, max_length=200)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=6, max_length=32)]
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
    role: Role


class StaffUpdate(Input):
    role: Role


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
