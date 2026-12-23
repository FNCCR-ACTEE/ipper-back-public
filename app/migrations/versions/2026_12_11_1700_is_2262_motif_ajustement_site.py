"""site: cached reason of the missing climatic adjustment #IS-2262

Revision ID: 2026_12_11_1700
Revises: 2026_12_11_1203
Create Date: 2026-12-11 17:00:00.000000+01:00

``site.motif_ajustement`` caches, at each recompute of the site's factors,
why the site has no climatic factor (``AjustementAbsenceEnum``: not located,
no station, usage missing or without Operat category, unusable normal, no
heated nor cooled surface), NULL when it is adjusted or has nothing to
correct. The site list reads and filters on it in one query.

No backfill here: the column is written by ``compute_site_factors`` only, so
it stays NULL until ``python -m app.cli.recompute_climat --no-stations`` runs
after this migration (the monthly refresh only covers the sites with a station
and a consumption). That run is already part of the DJU deployment
(docs/dju-exploitation.md § 5).
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_11_1700"
down_revision: str | None = "2026_12_11_1203"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMN_COMMENT = (
    "Calculé. Motif d'absence d'ajustement climatique au dernier recalcul "
    "(site_non_localise, site_sans_station, usage_non_renseigne, "
    "usage_sans_categorie, normale_insuffisante, "
    "site_sans_surface_chauffee), NULL = ajusté ou rien à corriger. "
    "Lu par la liste des sites ; le détail le recalcule à la volée."
)


def upgrade() -> None:
    op.add_column(
        "site",
        sa.Column(
            "motif_ajustement",
            sa.String(length=40),
            nullable=True,
            comment=COLUMN_COMMENT,
        ),
    )


def downgrade() -> None:
    op.drop_column("site", "motif_ajustement")
