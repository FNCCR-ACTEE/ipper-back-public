"""fix(data): default invalid or missing batiment usage_principal to AUTRES

Business rule: a batiment is never stored without a usage. Legacy rows
hold values that predate the Python-side validation (e.g. 'carré') or
NULL when no usage was provided. Both cases are normalized to 'AUTRES'.

The list of valid values is a hardcoded snapshot of UsageBatimentEnum at
migration time (migrations must not depend on live application code).

Revision ID: 2026_08_06_1200
Revises: 2026_08_06_1037
Create Date: 2026-08-06 12:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_08_06_1200"
down_revision: str | None = "2026_08_06_1037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Snapshot of UsageBatimentEnum values at migration time.
VALID_USAGE_VALUES = (
    "ADMINISTRATIF",
    "ALIMENTATION_EAU",
    "AUTRES",
    "AUTRE_ETABLISSEMENT_SCOLAIRE",
    "BATIMENTS_USINE",
    "BIBLIOTHEQUE_MEDIATHEQUE",
    "CIMETIERE",
    "COLLEGE",
    "CULTUEL",
    "ECOLE",
    "EQUIPEMENT_CULTUREL",
    "EQUIPEMENT_LOISIRS",
    "EQUIPEMENT_SPORTIF",
    "ETABLISSEMENTS_SANITAIRES",
    "FORCES_ARMEES",
    "GESTION_DECHETS",
    "LOGEMENT_HABITATION",
    "LYCEE",
    "MAIRIE",
    "MEDICO_SOCIAL",
    "PETITE_ENFANCE",
    "PISCINE",
    "RESTAURATION_COLLECTIVE",
    "SALLE_FETES_POLYVALENTE",
    "SALLES_SERVEURS_CENTRES_EXPLOITATION_INFORMATIQUE",
    "SECOURS_POMPIERS",
    "TRAITEMENT_EAUX_RESIDUAIRES",
    "UNIVERSITE_ENSEIGNEMENT_SUPERIEUR",
)


def upgrade() -> None:
    values = ", ".join(f"'{v}'" for v in VALID_USAGE_VALUES)
    op.execute(f"""
        UPDATE batiment SET usage_principal = 'AUTRES'
        WHERE usage_principal IS NULL
           OR usage_principal NOT IN ({values});
    """)


def downgrade() -> None:
    # Data-only migration: the original NULL/invalid values are lost,
    # nothing to restore.
    pass
