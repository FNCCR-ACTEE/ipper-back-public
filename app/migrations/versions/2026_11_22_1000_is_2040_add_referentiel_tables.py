"""create the geographic reference tables (referentiel_rnb/adresse/parcelle) #is-2040

The three tables hold a copy of the geographic reference data (RNB buildings,
BAN addresses, cadastral parcels) in the main database, in ``public``, under a
``referentiel_`` prefix. They are created **empty**: nothing writes them yet, so
this revision only changes the schema — no data, no application behaviour.

Same columns, same types, same nullability as the reference dataset, with no FK,
no trigger and no ``created_at``/``updated_at``. Three details are easy to get
wrong and are deliberate here:

- ``rnb.rnb_id`` is a ``varchar`` **without length** (not ``String(15)``);
- ``rnb.hauteur`` carries the comment ``Building height in centimetres``: the
  column name states no unit, and ``alembic check`` compares comments, so
  dropping it would drift from the model;
- ``rnb.cle_interop_ban`` is a ``text[]``, indexed by a **GIN** index: no column
  type declares that index, so the model declares it and this migration creates
  it, under the canonical name ``idx_referentiel_rnb_cle_interop_ban``.

The indexes carry canonical names: ``referentiel_*_pkey`` and
``idx_referentiel_*``. The four GiST indexes are created by GeoAlchemy2 together
with the tables, the GIN one by the explicit statement below.

Revision ID: 2026_11_22_1000
Revises: 2026_11_24_1000
Create Date: 2026-11-22 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import geoalchemy2
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_11_22_1000"
down_revision: str | None = "2026_11_24_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _geometry(name: str, geometry_type: str, *, nullable: bool) -> sa.Column:
    """A WGS84 geometry column, with the PostGIS type and SRID of the dataset."""
    return sa.Column(
        name,
        geoalchemy2.types.Geometry(
            geometry_type=geometry_type,
            srid=4326,
            dimension=2,
            from_text="ST_GeomFromEWKT",
            name="geometry",
        ),
        nullable=nullable,
    )


def upgrade() -> None:
    # RNB buildings: a footprint (nullable), a centroid (mandatory) and the
    # BAN addresses the building is linked to.
    op.create_table(
        "referentiel_rnb",
        sa.Column("rnb_id", sa.String(), nullable=False),
        _geometry("emprise", "MULTIPOLYGON", nullable=True),
        _geometry("position", "POINT", nullable=False),
        sa.Column("cle_interop_ban", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column(
            "hauteur",
            sa.Integer(),
            nullable=True,
            comment="Building height in centimetres",
        ),
        sa.PrimaryKeyConstraint("rnb_id", name=op.f("referentiel_rnb_pkey")),
    )
    # BAN addresses. ``position`` is nullable: some entries carry no coordinate.
    op.create_table(
        "referentiel_adresse",
        sa.Column("cle_interop_ban", sa.String(length=30), nullable=False),
        sa.Column("numero", sa.Integer(), nullable=True),
        sa.Column("rep", sa.Text(), nullable=True),
        sa.Column("nom_voie", sa.Text(), nullable=True),
        sa.Column("code_postal", sa.Text(), nullable=False),
        sa.Column("code_insee", sa.Text(), nullable=False),
        sa.Column("nom_commune", sa.Text(), nullable=False),
        sa.Column("nom_ld", sa.Text(), nullable=True),
        _geometry("position", "POINT", nullable=True),
        sa.PrimaryKeyConstraint(
            "cle_interop_ban", name=op.f("referentiel_adresse_pkey")
        ),
    )
    # Cadastral parcels. ``emprise`` is nullable: a parcel without a known
    # outline still exists in the cadastre.
    op.create_table(
        "referentiel_parcelle",
        sa.Column("reference_cadastrale", sa.String(length=255), nullable=False),
        _geometry("emprise", "MULTIPOLYGON", nullable=True),
        sa.PrimaryKeyConstraint(
            "reference_cadastrale", name=op.f("referentiel_parcelle_pkey")
        ),
    )

    # The four GiST indexes came with the CREATE TABLE above: GeoAlchemy2
    # declares and creates one per geometry column, under the canonical
    # ``idx_{table}_{column}`` name (``idx_referentiel_rnb_emprise``,
    # ``idx_referentiel_rnb_position``, ``idx_referentiel_adresse_position``,
    # ``idx_referentiel_parcelle_emprise``). The GIN index needs an explicit
    # statement because no column type declares it. ``include_object``
    # (``app/db/alembic_filters.py``) keeps the GiST indexes of geometry tables
    # out of autogenerate but compares the GIN ones, so a missing or renamed
    # GIN index is reported by ``alembic check``.
    # No CONCURRENTLY: the tables are empty and a migration runs in a
    # transaction.
    op.execute(
        "CREATE INDEX idx_referentiel_rnb_cle_interop_ban "
        "ON referentiel_rnb USING gin (cle_interop_ban)"
    )


def downgrade() -> None:
    # ⚠️  DESTRUCTIVE once the tables hold the reference dataset: rolling this
    # revision back drops that data, and getting it back takes a full load.
    # The indexes go with the tables.
    op.drop_table("referentiel_parcelle")
    op.drop_table("referentiel_adresse")
    op.drop_table("referentiel_rnb")
