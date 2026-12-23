"""heated/cooled flag: a "no" becomes "not filled in" (NULL) #IS-2164

Revision ID: 2026_12_10_1200
Revises: 2026_12_08_1400
Create Date: 2026-12-10 12:00:00.000000+01:00

The "Chauffé / refroidi" field now has three values: yes (true), no (false)
and not filled in (NULL, the default whatever the entry point). Until now the
form and the import defaulted to "no", so almost every stored "no" (455 872
of 455 996 in production on 2026-12-07, all from the BDNB enrichment of the
initial import) means "unknown", not "unheated". The product decision is to
take every existing "no" as not filled in, including the few entered by hand.

A building whose flag is not filled in keeps counting as a missing field in
the site verification: the sites that were complete and have such a building
become incomplete and, as through the application, lose their verification.
A flag going from "no" to NULL can only make a site incomplete, never
complete, so only those sites are touched.

The climatic factors are not recomputed here: run
``python -m app.cli.recompute_climat --no-stations`` after the deployment
(docs/dju-exploitation.md).
"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_12_10_1200"
down_revision: str | None = "2026_12_08_1400"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMN_COMMENT = (
    "Chauffé et/ou refroidi : true = oui, false = non, NULL = non renseigné "
    "(valeur par défaut)"
)


def upgrade() -> None:
    op.execute(
        "UPDATE batiment SET est_chauffe_refroidi = NULL "
        "WHERE est_chauffe_refroidi IS FALSE"
    )
    op.alter_column("batiment", "est_chauffe_refroidi", comment=COLUMN_COMMENT)
    # A null flag is a missing field (check_batiment_required_fields): the
    # complete sites that now have one become incomplete, and lose their
    # verification as recompute_sites_computed_fields_bulk would do.
    op.execute(
        """
        UPDATE site SET est_incomplet = true
        WHERE est_incomplet IS NOT TRUE
        AND EXISTS (
            SELECT 1 FROM batiment b
            WHERE b.site_id = site.id AND b.est_chauffe_refroidi IS NULL
        )
        """
    )
    op.execute(
        """
        UPDATE site SET est_verifie = false
        WHERE est_verifie IS TRUE
        AND EXISTS (
            SELECT 1 FROM batiment b
            WHERE b.site_id = site.id AND b.est_chauffe_refroidi IS NULL
        )
        """
    )


def downgrade() -> None:
    # The former "no" values cannot be told apart from the buildings that
    # were never filled in: the data stay as they are.
    op.alter_column("batiment", "est_chauffe_refroidi", comment=None)
