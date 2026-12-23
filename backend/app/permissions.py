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
        }
    ),
    Role.ACCOUNTANT: frozenset({Permission.STUDENTS_VIEW}),
    Role.TEACHER: frozenset(
        {Permission.SECTIONS_VIEW_ASSIGNED, Permission.ATTENDANCE_MARK_ASSIGNED}
    ),
    # Parents open children through the guardian link, so staff can be parents too.
    Role.PARENT: frozenset(),
}

PLATFORM_PERMISSIONS = frozenset({Permission.PLATFORM_MANAGE_SCHOOLS})

ROLES_NEEDING_SECOND_STEP = frozenset({Role.SCHOOL_ADMIN})
