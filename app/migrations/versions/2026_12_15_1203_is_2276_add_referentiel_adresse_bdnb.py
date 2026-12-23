"""add the BDNB address source table (referentiel_adresse_bdnb) #is-2276

``referentiel_adresse_bdnb`` holds the BDNB ``adresse`` table, pre-normalized
and projected to WGS 84: it is the second source the address sync merges into
``referentiel_adresse``, next to the BAN. The table is created **empty** —
the sync job loads it in a shadow schema and swaps it in.

Two details are deliberate:

- the coordinates are two ``double precision`` columns, not a PostGIS point:
  the BAN × BDNB merge compares them numerically, and nothing queries this
  table spatially, so it carries no index beyond its primary key;
- ``nom_ld`` is nullable, but the BDNB rows carry the empty string for it
  (the source has no lieu-dit), which keeps them aligned with the rows already
  in ``referentiel_adresse``.

Revision ID: 2026_12_15_1203
Revises: 2026_12_17_1000
Create Date: 2026-12-15 12:03:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_15_1203"
down_revision: str | None = "2026_12_17_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "referentiel_adresse_bdnb",
        sa.Column(
            "cle_interop_ban",
            sa.String(length=30),
            nullable=False,
            comment=(
                "Clé d'interopérabilité de l'adresse dans la BDNB "
                "(cle_interop_adr du fichier source)."
            ),
        ),
        sa.Column(
            "numero",
            sa.Integer(),
            nullable=True,
            comment="Numéro dans la voie ; NULL pour une adresse sans numéro.",
        ),
        sa.Column(
            "rep",
            sa.Text(),
            nullable=True,
            comment="Indice de répétition du numéro (bis, ter, a, b…) ; NULL sinon.",
        ),
        sa.Column(
            "nom_voie",
            sa.Text(),
            nullable=True,
            comment=(
                "Nom de la voie, précédé du type de voie (type_voie) quand la "
                "BDNB en fournit un."
            ),
        ),
        sa.Column(
            "code_postal",
            sa.Text(),
            nullable=False,
            comment=(
                "Code postal, à défaut le code INSEE de la commune quand la BDNB "
                "ne fournit pas de code postal."
            ),
        ),
        sa.Column(
            "code_insee",
            sa.Text(),
            nullable=False,
            comment="Code INSEE de la commune.",
        ),
        sa.Column(
            "nom_commune",
            sa.Text(),
            nullable=False,
            comment="Nom de la commune.",
        ),
        sa.Column(
            "nom_ld",
            sa.Text(),
            nullable=True,
            comment=(
                "Nom du lieu-dit ; la BDNB n'en fournit pas, ses lignes portent donc "
                "la chaîne vide, comme dans referentiel_adresse."
            ),
        ),
        sa.Column(
            "lon",
            sa.Float(),
            nullable=True,
            comment=(
                "Longitude de l'adresse (WGS 84 / EPSG:4326, degrés décimaux) ; "
                "NULL quand la BDNB n'a pas de coordonnée exploitable."
            ),
        ),
        sa.Column(
            "lat",
            sa.Float(),
            nullable=True,
            comment=(
                "Latitude de l'adresse (WGS 84 / EPSG:4326, degrés décimaux) ; "
                "NULL quand la BDNB n'a pas de coordonnée exploitable."
            ),
        ),
        sa.PrimaryKeyConstraint(
            "cle_interop_ban", name=op.f("referentiel_adresse_bdnb_pkey")
        ),
        comment=(
            "Copie de la table adresse de la Base de Données Nationale des "
            "Bâtiments (BDNB), normalisée et projetée en WGS 84. Sert de "
            "source à la fusion BAN × BDNB qui remplit referentiel_adresse : "
            "rechargée en bloc à chaque millésime BDNB, jamais lue directement "
            "par l'application."
        ),
    )


def downgrade() -> None:
    # The table is a copy of an upstream dataset: the next sync reloads it, so
    # rolling back loses nothing that the app cannot rebuild. The ETag skip
    # also requires the table to hold rows, so a table an upgrade recreated
    # empty is read again even on an unchanged archive.
    op.drop_table("referentiel_adresse_bdnb")
