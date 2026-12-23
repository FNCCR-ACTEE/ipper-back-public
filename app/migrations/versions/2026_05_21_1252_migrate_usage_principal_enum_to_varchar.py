"""is-1151 migrate usage_principal enum to varchar.

- Converts batiment.usage_principal, site.usage_principal and
  zone.usage_principal from the PostgreSQL ``usagebatimentenum`` type to
  ``VARCHAR(50)``. Validation moves to the Python layer.
- The ``usagebatimentenum`` PostgreSQL type is intentionally left in the
  database. Data-pipeline tables (site_v1, batiment_v1, …) outside of the
  backend's Alembic scope still reference this type; dropping it would fail
  with ``DependentObjectsStillExist``. The orphan type is harmless and will
  be dropped by the data team once their tables migrate to VARCHAR too.
- Re-tags rows whose previous value has been merged into a new one in the
  product list (IL-103). New values (BIBLIOTHEQUE_MEDIATHEQUE, EQUIPEMENT_LOISIRS,
  RESTAURATION_COLLECTIVE, SALLE_FETES_POLYVALENTE, ETABLISSEMENTS_SANITAIRES)
  are not back-filled — the data team will retag them manually.

Revision ID: 2026_05_21_1252
Revises: 2026_05_15_1700
Create Date: 2026-05-21 12:52:31.286531+02:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "2026_05_21_1252"
down_revision: str | None = "2026_05_15_1700"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Order matters: alter columns first (USING text cast), then retag the
    # merged values now that each column is plain VARCHAR. The PG enum type
    # itself is NOT dropped — see the module docstring.
    usage_tables = ("batiment", "site", "zone")

    old_usage_values = (
        "MAIRIE",
        "ADMINISTRATIF",
        "FORCES_ARMEES",
        "SECOURS_POMPIERS",
        "ECOLE",
        "LYCEE",
        "COLLEGE",
        "ETABLISSEMENTS_FORMATION_PROFESSIONNELLE",
        "UNIVERSITE_ENSEIGNEMENT_SUPERIEUR",
        "AUTRE_ETABLISSEMENT_SCOLAIRE",
        "INSTITUT_MEDICO_EDUCATIF",
        "ETABLISSEMENT_ENSEIGNEMENT_ADAPTE",
        "MAISON_FAMILIALE_RURALE",
        "PETITE_ENFANCE",
        "SANITAIRE_MEDICO_SOCIAL",
        "EQUIPEMENT_CULTUREL",
        "EQUIPEMENT_SPORTIF",
        "PISCINE",
        "CULTUEL",
        "CIMETIERE",
        "BATIMENTS_USINE",
        "GESTION_DECHETS",
        "ALIMENTATION_EAU",
        "TRAITEMENT_EAUX_RESIDUAIRES",
        "SALLES_SERVEURS_CENTRES_EXPLOITATION_INFORMATIQUE",
        "LOGEMENT_HABITATION",
        "AUTRES",
    )

    for table in usage_tables:
        op.alter_column(
            table,
            "usage_principal",
            existing_type=postgresql.ENUM(*old_usage_values, name="usagebatimentenum"),
            type_=sa.String(length=50),
            existing_nullable=True,
            postgresql_using="usage_principal::text",
        )

    # Retag rows whose old key was merged into a new key (IL-103).
    # Hospitals split (SANITAIRE_MEDICO_SOCIAL -> ETABLISSEMENTS_SANITAIRES vs
    # MEDICO_SOCIAL) is intentionally left to the data team — every existing
    # SANITAIRE_MEDICO_SOCIAL row is mapped to MEDICO_SOCIAL for now.
    for table in usage_tables:
        op.execute(
            f"""
            UPDATE {table} SET usage_principal = 'AUTRE_ETABLISSEMENT_SCOLAIRE'
            WHERE usage_principal IN (
                'ETABLISSEMENT_ENSEIGNEMENT_ADAPTE',
                'ETABLISSEMENTS_FORMATION_PROFESSIONNELLE',
                'MAISON_FAMILIALE_RURALE'
            )
            """
        )
        op.execute(
            f"""
            UPDATE {table} SET usage_principal = 'MEDICO_SOCIAL'
            WHERE usage_principal IN (
                'INSTITUT_MEDICO_EDUCATIF',
                'SANITAIRE_MEDICO_SOCIAL'
            )
            """
        )


def downgrade() -> None:
    # The merges in upgrade() lose information (e.g. EHPAD vs. hospital splits).
    # Downgrade recreates the old PG enum and casts back, but pre-merge values
    # cannot be reconstructed; merged rows keep their post-merge value.
    raise NotImplementedError(
        "IS-1151: downgrade is intentionally not supported — usage_principal "
        "merges (school variants, INSTITUT_MEDICO_EDUCATIF + "
        "SANITAIRE_MEDICO_SOCIAL) are lossy and cannot be reversed. Restore "
        "from a pre-migration dump if rollback is required."
    )
