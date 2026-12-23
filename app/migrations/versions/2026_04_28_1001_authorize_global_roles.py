"""refactor(authorization): add UUID PK, nullable op_id, global roles support

Replace composite PK (user_id, op_id) with UUID PK + unique constraint.
Make op_id nullable to support global roles (ipper_editor, ipper_admin).
Update CHECK constraint to include new roles.
Migrate superuser users to ipper_admin global role.

Revision ID: 2026_04_28_1001
Revises: 2026_04_28_1000
Create Date: 2026-04-28 10:01:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_04_28_1001"
down_revision: str | None = "2026_04_28_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VALID_ROLES = (
    "reader",
    "editor",
    "editor_sites_pdl",
    "editor_eclairage_pdl",
    "editor_vehicules",
    "editor_sites_pdl_eclairage",
    "editor_sites_pdl_vehicules",
    "admin",
    "ipper_editor",
    "ipper_admin",
)


def upgrade() -> None:
    # 1. Drop the old composite primary key
    op.execute("ALTER TABLE user_op_role DROP CONSTRAINT user_op_role_pkey")

    # 2. Add UUID primary key column
    op.execute(
        "ALTER TABLE user_op_role ADD COLUMN id UUID DEFAULT gen_random_uuid() NOT NULL"
    )
    op.execute("ALTER TABLE user_op_role ADD PRIMARY KEY (id)")

    # 3. Make op_id nullable (was NOT NULL as part of composite PK)
    op.alter_column("user_op_role", "op_id", existing_type=sa.String(9), nullable=True)

    # 4. Add unique constraint (user_id, op_id, role) to prevent duplicates
    # Note: PostgreSQL unique constraints treat NULLs as distinct,
    # so (user1, NULL, ipper_admin) won't conflict with (user1, NULL, ipper_editor)
    op.create_unique_constraint(
        "uq_user_op_role_user_op_role",
        "user_op_role",
        ["user_id", "op_id", "role"],
    )

    # 5. Update CHECK constraint to include new roles
    op.execute(
        "ALTER TABLE user_op_role DROP CONSTRAINT IF EXISTS ck_user_op_role_role_valid"
    )
    roles_list = ", ".join(f"'{r}'" for r in VALID_ROLES)
    op.execute(
        f"ALTER TABLE user_op_role ADD CONSTRAINT ck_user_op_role_role_valid "
        f"CHECK (role IN ({roles_list}))"
    )

    # 6. Migrate superusers to ipper_admin global role
    # Insert a global role (op_id=NULL) for each superuser that doesn't already have one
    op.execute(
        """
        INSERT INTO user_op_role (id, user_id, op_id, role, is_inherited)
        SELECT gen_random_uuid(), u.id, NULL, 'ipper_admin', false
        FROM users u
        WHERE u.superuser = true
        AND NOT EXISTS (
            SELECT 1 FROM user_op_role r
            WHERE r.user_id = u.id AND r.op_id IS NULL AND r.role = 'ipper_admin'
        )
        """
    )


def downgrade() -> None:
    # 1. Remove global roles (op_id IS NULL)
    op.execute("DELETE FROM user_op_role WHERE op_id IS NULL")

    # 2. Drop unique constraint
    op.execute(
        "ALTER TABLE user_op_role DROP CONSTRAINT IF EXISTS uq_user_op_role_user_op_role"
    )

    # 3. Make op_id NOT NULL again
    op.alter_column("user_op_role", "op_id", existing_type=sa.String(9), nullable=False)

    # 4. Drop UUID PK and restore composite PK
    op.execute("ALTER TABLE user_op_role DROP CONSTRAINT user_op_role_pkey")
    op.execute("ALTER TABLE user_op_role DROP COLUMN id")
    op.execute("ALTER TABLE user_op_role ADD PRIMARY KEY (user_id, op_id)")

    # 5. Restore old CHECK constraint (without new roles)
    op.execute(
        "ALTER TABLE user_op_role DROP CONSTRAINT IF EXISTS ck_user_op_role_role_valid"
    )
    old_roles = (
        "reader",
        "editor",
        "editor_sites_pdl",
        "editor_eclairage_pdl",
        "editor_vehicules",
        "editor_sites_pdl_eclairage",
        "editor_sites_pdl_vehicules",
        "admin",
    )
    roles_list = ", ".join(f"'{r}'" for r in old_roles)
    op.execute(
        f"ALTER TABLE user_op_role ADD CONSTRAINT ck_user_op_role_role_valid "
        f"CHECK (role IN ({roles_list}))"
    )
