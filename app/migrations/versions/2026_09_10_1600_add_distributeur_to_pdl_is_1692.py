"""add distributeur to pdl

Backend-computed ``distributeur`` column on ``pdl``: the distributor with
which a connection was established ('enedis'), NULL when none. Filled by the
asynchronous Enedis verification task at PDL creation and by the
``verify_enedis_pdls`` admin task for existing rows — no data backfill here.
``distributeur_verifie_at`` records the last definitive SGE answer so the
sweeps skip already-verified PDLs (only repeated at Enedis consent creation).

Revision ID: 2026_09_10_1600
Revises: 2026_09_10_1000
Create Date: 2026-08-28 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_09_10_1600"
down_revision: str | None = "2026_09_10_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("pdl", sa.Column("distributeur", sa.String(length=32), nullable=True))
    op.create_index(op.f("ix_pdl_distributeur"), "pdl", ["distributeur"])
    # Timestamp of the last definitive SGE answer (point found or rejected):
    # the verification sweeps only pick PDLs never verified, unless forced.
    op.add_column(
        "pdl",
        sa.Column("distributeur_verifie_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("pdl", "distributeur_verifie_at")
    op.drop_index(op.f("ix_pdl_distributeur"), table_name="pdl")
    op.drop_column("pdl", "distributeur")
