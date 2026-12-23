"""is-1663 add source columns on batiment and pdl

Revision ID: 2026_09_02_1625
Revises: 2026_08_31_0930
Create Date: 2026-09-02 16:25:43.071517+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_09_02_1625"
down_revision: str | None = "2026_08_31_0930"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # batiment: the column stays empty where there is no surface, so it is
    # added nullable and without a default, then backfilled explicitly. This
    # keeps the invariant "source IS NOT NULL implies surface IS NOT NULL".
    op.add_column(
        "batiment",
        sa.Column("source_surface_plancher", sa.String(length=32), nullable=True),
    )
    # Surfaces entered by a user: audit_activity records old/new values on
    # batiment CREATE/UPDATE with the acting user (user_id IS NULL means a
    # system action). Limitation: the audit system only exists since
    # 2026-03-31, so manual entries older than that are seen as 'urbs' below.
    op.execute(
        """
        UPDATE batiment b SET source_surface_plancher = 'utilisateur'
        WHERE b.surface_plancher IS NOT NULL
          AND EXISTS (
            SELECT 1 FROM audit_activity a
            WHERE a.entity_type = 'batiment' AND a.entity_id = b.id
              AND a.user_id IS NOT NULL
              AND a.new_values ? 'surface_plancher'
              AND (a.new_values->>'surface_plancher') IS NOT NULL
        )
        """
    )
    # Every other existing surface comes from the URBS dataset. CSV imports
    # write no audit rows, so "no user audit trace" correctly lands here.
    op.execute(
        """
        UPDATE batiment SET source_surface_plancher = 'urbs'
        WHERE surface_plancher IS NOT NULL
          AND source_surface_plancher IS NULL
        """
    )

    # pdl: creation origin of the PDL. Every existing PDL was created through
    # the app, so 'utilisateur' fills them all; the data team will requalify
    # its Operat placeholder PDLs to 'operat' later.
    op.add_column(
        "pdl",
        sa.Column(
            "source",
            sa.String(length=32),
            server_default="utilisateur",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("pdl", "source")
    op.drop_column("batiment", "source_surface_plancher")
