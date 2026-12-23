"""drop zone table #is-1427

Revision ID: 2026_06_19_1000
Revises: 2026_06_18_1516
Create Date: 2026-06-19 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_06_19_1000"
down_revision: str | None = "2026_06_18_1516"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index(op.f("ix_zone_batiment_id"), table_name="zone")
    op.drop_table("zone")


def downgrade() -> None:
    op.create_table(
        "zone",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("batiment_id", sa.UUID(), nullable=False),
        sa.Column("nom", sa.Text(), nullable=False),
        sa.Column("siren_occupant", sa.Text(), nullable=True),
        sa.Column("usage_principal", sa.String(length=50), nullable=True),
        sa.Column("surface_plancher", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "surface_plancher > 0",
            name="ck_zone_surface_plancher_positive",
        ),
        sa.ForeignKeyConstraint(
            ["batiment_id"],
            ["batiment.id"],
            name=op.f("zone_batiment_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("zone_pkey")),
    )
    op.create_index(op.f("ix_zone_batiment_id"), "zone", ["batiment_id"], unique=False)
