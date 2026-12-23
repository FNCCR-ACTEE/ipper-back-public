"""feat(authorization): granular permissions with 8 roles, modules, and cascade

Replace PostgreSQL enum type with VARCHAR(50) + CHECK constraint for role column.
Add inherited column for cascade role management.
Migrate existing data: op_user -> editor, op_admin -> admin.

Revision ID: 2026_04_28_1000
Revises: 2026_04_21_1731
Create Date: 2026-04-28 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_04_28_1000"
down_revision: str | None = "2026_04_21_1731"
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
)


def upgrade() -> None:
    # 1. Add inherited column with default
    op.add_column(
        "user_op_role",
        sa.Column(
            "is_inherited",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )

    # 2. Convert role column from PG enum to VARCHAR(50)
    op.execute(
        "ALTER TABLE user_op_role ALTER COLUMN role TYPE VARCHAR(50) USING role::text"
    )

    # 3. Migrate existing data
    op.execute("UPDATE user_op_role SET role = 'editor' WHERE role = 'op_user'")
    op.execute("UPDATE user_op_role SET role = 'admin' WHERE role = 'op_admin'")

    # 4. Add CHECK constraint for valid role values
    roles_list = ", ".join(f"'{r}'" for r in VALID_ROLES)
    op.execute(
        f"ALTER TABLE user_op_role ADD CONSTRAINT ck_user_op_role_role_valid "
        f"CHECK (role IN ({roles_list}))"
    )

    # 5. Drop the old PG enum type
    op.execute("DROP TYPE IF EXISTS roleenum")


def downgrade() -> None:
    # 1. Drop CHECK constraint
    op.execute(
        "ALTER TABLE user_op_role DROP CONSTRAINT IF EXISTS ck_user_op_role_role_valid"
    )

    # 2. Migrate data back to old role names (best effort: all editors -> op_user)
    op.execute("UPDATE user_op_role SET role = 'op_user' WHERE role != 'admin'")
    op.execute("UPDATE user_op_role SET role = 'op_admin' WHERE role = 'admin'")

    # 3. Recreate the old PG enum type
    op.execute("CREATE TYPE roleenum AS ENUM ('op_user', 'op_admin')")

    # 4. Convert column back to PG enum
    op.execute(
        "ALTER TABLE user_op_role ALTER COLUMN role TYPE roleenum USING role::roleenum"
    )

    # 5. Drop inherited column
    op.drop_column("user_op_role", "is_inherited")
