"""fix(authorization): enforce global role / OP coherence on user_op_role

Add a CHECK constraint so a global role (ipper_editor, ipper_admin) can only
be stored with op_id = NULL, and an OP-scoped role always carries an op_id.

PATCH /user-roles did not validate the (role, opId) pair, so an OP admin
(write on gestion_equipe for one OP) could store a global role on an
OP-scoped row. The permission engine keys global roles on the role name, so
such a row was then seen as "global" and granted platform-wide
administration access (privilege escalation).

Incoherent rows are deleted before adding the constraint: they can only
come from that escalation (an OP-scoped role without OP cannot be
attributed to any OP), never from a legitimate assignment.

Revision ID: 2026_09_14_1657
Revises: 2026_09_14_1230
Create Date: 2026-09-14 10:38:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_09_14_1657"
down_revision: str | None = "2026_09_14_1230"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Keep in sync with app.enums.role.GLOBAL_ROLES
GLOBAL_ROLES = ("ipper_admin", "ipper_editor")

CONSTRAINT_NAME = "ck_user_op_role_global_no_op"
GLOBAL_ROLES_SQL = ", ".join(f"'{role}'" for role in GLOBAL_ROLES)


def upgrade() -> None:
    # Drop rows violating the constraint (privilege escalations).
    op.execute(
        f"""
        DELETE FROM user_op_role
        WHERE (role IN ({GLOBAL_ROLES_SQL}) AND op_id IS NOT NULL)
           OR (role NOT IN ({GLOBAL_ROLES_SQL}) AND op_id IS NULL)
        """
    )

    op.create_check_constraint(
        op.f(CONSTRAINT_NAME),
        "user_op_role",
        f"(role IN ({GLOBAL_ROLES_SQL})) = (op_id IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f(CONSTRAINT_NAME),
        "user_op_role",
        type_="check",
    )
