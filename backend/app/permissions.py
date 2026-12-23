import enum

from app.models import Role


class Permission(enum.StrEnum):
    STAFF_MANAGE = "staff.manage"
    AUDIT_VIEW = "audit.view"
    ACADEMICS_MANAGE = "academics.manage"
    STUDENTS_VIEW = "students.view"
    STUDENTS_MANAGE = "students.manage"
    SECTIONS_VIEW_ASSIGNED = "sections.view_assigned"
    ATTENDANCE_MANAGE = "attendance.manage"
    ATTENDANCE_MARK_ASSIGNED = "attendance.mark_assigned"
    FEES_VIEW = "fees.view"
    FEES_MANAGE = "fees.manage"
    FEES_RECORD_PAYMENT = "fees.record_payment"
    FEES_GIVE_CONCESSION = "fees.give_concession"
    NOTICES_MANAGE = "notices.manage"
    PAPERS_WRITE = "papers.write"
    AI_USAGE_VIEW = "ai_usage.view"
    SCHOOL_EXPORT = "school.export"
    PLATFORM_MANAGE_SCHOOLS = "platform.manage_schools"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.SCHOOL_ADMIN: frozenset(
        {
            Permission.STAFF_MANAGE,
            Permission.AUDIT_VIEW,
            Permission.ACADEMICS_MANAGE,
            Permission.STUDENTS_VIEW,
            Permission.STUDENTS_MANAGE,
            Permission.ATTENDANCE_MANAGE,
            Permission.FEES_VIEW,
            Permission.FEES_MANAGE,
            Permission.FEES_RECORD_PAYMENT,
            Permission.FEES_GIVE_CONCESSION,
            Permission.NOTICES_MANAGE,
            Permission.AI_USAGE_VIEW,
            Permission.SCHOOL_EXPORT,
        }
    ),
    # Accountants cannot give concessions, so nobody can both reduce a fee and hide the cash,
    # except an admin, whose every change is in the activity log.
    Role.ACCOUNTANT: frozenset(
        {
            Permission.STUDENTS_VIEW,
            Permission.FEES_VIEW,
            Permission.FEES_MANAGE,
            Permission.FEES_RECORD_PAYMENT,
        }
    ),
    Role.TEACHER: frozenset(
        {
            Permission.SECTIONS_VIEW_ASSIGNED,
            Permission.ATTENDANCE_MARK_ASSIGNED,
            Permission.PAPERS_WRITE,
        }
    ),
    # Parents open children through the guardian link, so staff can be parents too.
    Role.PARENT: frozenset(),
}

PLATFORM_PERMISSIONS = frozenset({Permission.PLATFORM_MANAGE_SCHOOLS})

ROLES_NEEDING_SECOND_STEP = frozenset({Role.SCHOOL_ADMIN})
