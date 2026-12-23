"""add readings_source to pdl_sync_state #IS-1681

Last SGE measure type that produced readings for a PDL: 'energie' (daily
points aggregated into months) or 'index' (index readings of C1-C4 meters,
differenced client-side). The monthly sync of an INDEX-fed PDL skips the
ENERGIE call SGE refuses for those meters. No data backfill: the next sync
fills the column.

Revision ID: 2026_12_17_1000
Revises: 2026_12_18_1200
Create Date: 2026-12-17 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_17_1000"
down_revision: str | None = "2026_12_18_1200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pdl_sync_state",
        sa.Column(
            "readings_source",
            sa.String(length=8),
            nullable=True,
            comment=(
                "Type de mesure Enedis ayant fourni les dernières consommations : "
                "energie (énergies quotidiennes) ou index (différence d'index, "
                "compteurs C1-C4). NULL si inconnu ou hors Enedis."
            ),
        ),
    )
    # op.f(): the name is final, the naming convention must not re-prefix it.
    op.create_check_constraint(
        op.f("ck_pdl_sync_state_readings_source_valide"),
        "pdl_sync_state",
        "readings_source IS NULL OR readings_source IN ('energie', 'index')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_pdl_sync_state_readings_source_valide"),
        "pdl_sync_state",
        type_="check",
    )
    op.drop_column("pdl_sync_state", "readings_source")
