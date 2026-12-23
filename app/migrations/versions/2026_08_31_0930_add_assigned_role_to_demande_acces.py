"""feat(demandes-acces): store assigned role, refusal reason and processing date

Add to demande_acces:
- assigned_role: role chosen by the admin at accept time (NULL while pending
  or refused). Backfilled for already-accepted requests from user_op_role.
- refusal_reason: optional reason given by the admin when refusing.
- processed_at: decision timestamp. Backfilled from updated_at for
  already-processed requests.

Revision ID: 2026_08_31_0930
Revises: 2026_08_21_1200
Create Date: 2026-08-31 09:30:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_08_31_0930"
down_revision: str | None = "2026_08_21_1200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Keep in sync with app.enums.role.RoleEnum (same list as the
# ck_user_op_role_role_valid constraint)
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
    op.add_column(
        "demande_acces",
        sa.Column("assigned_role", sa.String(length=50), nullable=True),
    )
    op.add_column(
        "demande_acces",
        sa.Column("refusal_reason", sa.Text(), nullable=True),
    )
    op.add_column(
        "demande_acces",
        sa.Column(
            "processed_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )

    # CHECK constraint for valid role values (NULL passes CHECK constraints)
    roles_list = ", ".join(f"'{r}'" for r in VALID_ROLES)
    op.create_check_constraint(
        "ck_demande_acces_assigned_role_valid",
        "demande_acces",
        f"assigned_role IN ({roles_list})",
    )

    # Backfill:
    # - decision timestamp for already-processed requests
    op.execute(
        """
        UPDATE demande_acces
        SET processed_at = updated_at
        WHERE status <> 'pending'
        """
    )
    # - assigned role for already-accepted requests, read back from the
    #   role that was actually created at accept time. user_op_role is
    #   unique on (user_id, op_id, role): if the user holds several roles
    #   on that OP, pick deterministically the lexicographically greatest.
    op.execute(
        """
        UPDATE demande_acces da
        SET assigned_role = assigned.role
        FROM (
            SELECT ur.user_id, ur.op_id, max(ur.role) AS role
            FROM user_op_role ur
            GROUP BY ur.user_id, ur.op_id
        ) AS assigned
        WHERE da.user_id = assigned.user_id
          AND da.op_id = assigned.op_id
          AND da.status = 'accepted'
          AND da.assigned_role IS NULL
        """
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_demande_acces_assigned_role_valid",
        "demande_acces",
        type_="check",
    )
    op.drop_column("demande_acces", "processed_at")
    op.drop_column("demande_acces", "refusal_reason")
    op.drop_column("demande_acces", "assigned_role")
