"""extend consommation_pdl motif domain with product-validated list #is-1675

Extends the ck_consommation_pdl_motif_valide CHECK constraint with the
product-validated arbitration reasons: 'compteur_defaillant',
'compteur_remplace', 'ecart_releve_physique', 'incoherence_historique'
and 'telereleve_selectionne' (the user keeps the API-retrieved reading,
symmetric to 'saisie_manuelle_selectionnee').

WARNING: the downgrade restores the previous domain and will fail if
rows already hold one of the new motifs; those rows must be updated to
another motif first.

Revision ID: 2026_08_21_1200
Revises: 2026_08_21_1100
Create Date: 2026-08-21 12:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_08_21_1200"
down_revision: str | None = "2026_08_21_1100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        op.f("ck_consommation_pdl_motif_valide"),
        "consommation_pdl",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_motif_valide"),
        "consommation_pdl",
        "motif IS NULL OR motif IN"
        " ('erreur_compteur', 'compteur_defaillant', 'compteur_remplace',"
        " 'ecart_releve_physique', 'incoherence_historique',"
        " 'saisie_manuelle_selectionnee', 'telereleve_selectionne', 'autre')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_consommation_pdl_motif_valide"),
        "consommation_pdl",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_motif_valide"),
        "consommation_pdl",
        "motif IS NULL OR motif IN"
        " ('erreur_compteur', 'saisie_manuelle_selectionnee', 'autre')",
    )
