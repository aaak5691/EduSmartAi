"""Foundation: schools, accounts, memberships, audit log and row-level security

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels = None
depends_on = None

APP_ROLE = "edusmart_app"

SCOPE = "current_setting('app.scope', true)"
SCHOOL = "nullif(current_setting('app.school_id', true), '')::uuid"
USER = "nullif(current_setting('app.user_id', true), '')::uuid"

TABLES = (
    "schools",
    "users",
    "memberships",
    "user_sessions",
    "user_tokens",
    "recovery_codes",
    "audit_events",
)


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True)


def _time(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _ref(name: str, table: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(f"{table}.id"), nullable=nullable)


def _policy(table: str, command: str, *, using: str | None = None, check: str | None = None) -> None:
    clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
    op.execute(
        f"CREATE POLICY {table}_{command.lower()} ON {table} FOR {command} TO {APP_ROLE}{clauses}"
    )


def upgrade() -> None:
    op.create_table(
        "schools",
        _id(),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("board", sa.String(), nullable=False),
        sa.Column("timezone", sa.String(), nullable=False),
        _created_at(),
    )
    op.create_table(
        "users",
        _id(),
        sa.Column("email", sa.String(), nullable=False, unique=True),
        sa.Column("password_hash", sa.String()),
        sa.Column("is_platform_admin", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("failed_sign_ins", sa.Integer(), server_default="0", nullable=False),
        _time("locked_until"),
        sa.Column("totp_secret_encrypted", sa.String()),
        _time("totp_confirmed_at"),
        sa.Column("totp_last_step", sa.BigInteger()),
        _created_at(),
        sa.CheckConstraint("email = lower(email)", name="ck_users_email_lower"),
    )
    op.create_table(
        "memberships",
        _id(),
        _ref("school_id", "schools"),
        _ref("user_id", "users"),
        sa.Column("full_name", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        _created_at(),
        sa.UniqueConstraint("school_id", "user_id", name="uq_memberships_school_user"),
        sa.CheckConstraint(
            "role IN ('school_admin', 'accountant', 'teacher')", name="ck_memberships_role"
        ),
        sa.CheckConstraint(
            "status IN ('invited', 'active', 'removed')", name="ck_memberships_status"
        ),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])
    op.create_table(
        "user_sessions",
        _id(),
        _ref("user_id", "users"),
        _ref("school_id", "schools", nullable=True),
        sa.Column("second_step_passed", sa.Boolean(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False, unique=True),
        sa.Column("previous_token_hash", sa.String(), unique=True),
        _time("rotated_at"),
        _time("expires_at", nullable=False),
        _time("revoked_at"),
        _created_at(),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_table(
        "user_tokens",
        _id(),
        _ref("user_id", "users"),
        _ref("school_id", "schools", nullable=True),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False, unique=True),
        _time("expires_at", nullable=False),
        _time("used_at"),
        _created_at(),
        sa.CheckConstraint("purpose IN ('invite', 'reset')", name="ck_user_tokens_purpose"),
    )
    op.create_index("ix_user_tokens_user_id", "user_tokens", ["user_id"])
    op.create_table(
        "recovery_codes",
        _id(),
        _ref("user_id", "users"),
        sa.Column("code_hash", sa.String(), nullable=False),
        _time("used_at"),
        sa.UniqueConstraint("user_id", "code_hash", name="uq_recovery_codes_user_code"),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        _ref("school_id", "schools", nullable=True),
        _ref("actor_user_id", "users", nullable=True),
        sa.Column("actor_email", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False),
        sa.Column("ip_address", sa.String()),
        _created_at(),
    )
    op.create_index("ix_audit_events_school_id_id", "audit_events", ["school_id", "id"])

    # The role is created without a password or login. The operator enables both, so no secret is here.
    op.execute(
        f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN"
        f" CREATE ROLE {APP_ROLE} NOLOGIN; END IF; END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON"
        f" memberships, user_sessions, user_tokens, recovery_codes TO {APP_ROLE}"
    )
    op.execute(f"GRANT SELECT, INSERT ON schools, audit_events TO {APP_ROLE}")
    # is_platform_admin is left out, so the web app can never create a platform admin.
    op.execute(f"GRANT SELECT, INSERT (id, email) ON users TO {APP_ROLE}")
    op.execute(
        "GRANT UPDATE (password_hash, failed_sign_ins, locked_until, totp_secret_encrypted,"
        f" totp_confirmed_at, totp_last_step) ON users TO {APP_ROLE}"
    )

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")

    auth = f"{SCOPE} = 'auth'"
    platform = f"{SCOPE} = 'platform'"
    own_school = f"school_id = {SCHOOL}"

    _policy("schools", "SELECT", using=f"id = {SCHOOL} OR {auth} OR {platform}")
    _policy("schools", "INSERT", check=platform)

    _policy(
        "users",
        "SELECT",
        using=f"{auth} OR id = {USER} OR EXISTS (SELECT 1 FROM memberships m"
        f" WHERE m.user_id = users.id AND m.school_id = {SCHOOL})",
    )
    _policy("users", "INSERT", check=auth)
    _policy("users", "UPDATE", using=auth, check=auth)

    _policy(
        "memberships",
        "SELECT",
        using=f"{own_school} OR ({auth} AND user_id = {USER})"
        f" OR ({platform} AND role = 'school_admin')",
    )
    _policy("memberships", "INSERT", check=own_school)
    _policy("memberships", "UPDATE", using=own_school, check=own_school)

    for table in ("user_sessions", "user_tokens", "recovery_codes"):
        _policy(table, "SELECT", using=auth)
        _policy(table, "INSERT", check=auth)
        _policy(table, "UPDATE", using=auth, check=auth)

    _policy("audit_events", "SELECT", using=f"{SCOPE} = 'school' AND {own_school}")
    _policy("audit_events", "INSERT", check=f"{own_school} OR school_id IS NULL")

    op.execute(
        "CREATE FUNCTION refuse_audit_change() RETURNS trigger LANGUAGE plpgsql AS"
        " $$ BEGIN RAISE EXCEPTION 'audit_events cannot be changed'; END $$"
    )
    op.execute(
        "CREATE TRIGGER audit_events_are_final BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_events"
        " FOR EACH STATEMENT EXECUTE FUNCTION refuse_audit_change()"
    )


def downgrade() -> None:
    op.execute("DROP POLICY users_select ON users")  # It depends on memberships.
    for table in reversed(TABLES):
        op.drop_table(table)
    op.execute("DROP FUNCTION refuse_audit_change()")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {APP_ROLE}")
