"""allow_non_localized_sites_batiments

Revision ID: 2026_05_22_1243
Revises: 2026_05_22_0900
Create Date: 2026-05-22 12:43:00.885862+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_05_22_1243"
down_revision: str | None = "2026_05_22_0900"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Batiment columns
    op.add_column(
        "batiment", sa.Column("adresse_label_import", sa.Text(), nullable=True)
    )
    op.add_column("batiment", sa.Column("code_postal_import", sa.Text(), nullable=True))
    op.add_column("batiment", sa.Column("nom_commune_import", sa.Text(), nullable=True))
    op.add_column("batiment", sa.Column("rnbs_import", sa.Text(), nullable=True))

    # Site columns
    op.add_column("site", sa.Column("adresse_label_import", sa.Text(), nullable=True))
    op.add_column("site", sa.Column("code_postal_import", sa.Text(), nullable=True))
    op.add_column("site", sa.Column("nom_commune_import", sa.Text(), nullable=True))
    op.add_column("site", sa.Column("parcelles_import", sa.Text(), nullable=True))
    op.add_column(
        "site",
        sa.Column(
            "est_non_localise", sa.Boolean(), server_default="TRUE", nullable=False
        ),
    )

    # Data migration: correctly initialize est_non_localise for existing sites.
    # A site is considered localized (est_non_localise = FALSE) if:
    # 1. It has an emprise AND a normalized address.
    # 2. AND all its buildings also have an emprise AND a normalized address.
    op.execute(
        """
        UPDATE site
        SET est_non_localise = FALSE
        WHERE emprise IS NOT NULL
          AND adresse_principale_id IS NOT NULL
          AND NOT EXISTS (
            SELECT 1 FROM batiment
            WHERE batiment.site_id = site.id
              AND (batiment.emprise IS NULL OR batiment.adresse_principale_id IS NULL)
          )
        """
    )


def downgrade() -> None:
    op.drop_column("site", "est_non_localise")
    op.drop_column("site", "parcelles_import")
    op.drop_column("site", "nom_commune_import")
    op.drop_column("site", "code_postal_import")
    op.drop_column("site", "adresse_label_import")

    op.drop_column("batiment", "rnbs_import")
    op.drop_column("batiment", "nom_commune_import")
    op.drop_column("batiment", "code_postal_import")
    op.drop_column("batiment", "adresse_label_import")
