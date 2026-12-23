import enum

from app.models import Role


class Permission(enum.StrEnum):
    STAFF_MANAGE = "staff.manage"
    AUDIT_VIEW = "audit.view"
    PLATFORM_MANAGE_SCHOOLS = "platform.manage_schools"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.SCHOOL_ADMIN: frozenset({Permission.STAFF_MANAGE, Permission.AUDIT_VIEW}),
    Role.ACCOUNTANT: frozenset(),
    Role.TEACHER: frozenset(),
}

PLATFORM_PERMISSIONS = frozenset({Permission.PLATFORM_MANAGE_SCHOOLS})

ROLES_NEEDING_SECOND_STEP = frozenset({Role.SCHOOL_ADMIN})
