"""is-1988 add the DJU referential and the climatic adjustment

Weather stations of annexe III (``station_meteo``), their frozen 2001-2020
normal (``dju_normale``) and actual monthly degree-days (``dju_mensuel``),
the adjustment factors of the sites (``ajustement_climatique``), the station
assignment columns on ``site``, the loi littoral communes used by the
assignment rule (``commune_littorale``), the cooled surface on ``batiment``
and the period marker on ``consommation_pdl``.

Data migration: the placeholder PDLs created by the data team to hold the
Operat totals carry a UUID as identifier; they are marked
``pdl.source = 'operat'``. Their yearly totals are stored on ``mois = 1``
and marked ``periodicite = 'annuelle'`` when the row has neither a manual
entry timestamp nor an API provider (a bulk import, not a January reading;
``saisie_at`` rather than ``saisie_user_id``, which the deletion of the
author sets to null).

Revision ID: 2026_10_29_1000
Revises: 2026_10_05_1100
Create Date: 2026-10-15 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import geoalchemy2
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_10_29_1000"
down_revision: str | None = "2026_10_26_1917"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "station_meteo",
        sa.Column("numero_poste", sa.String(length=8), nullable=False),
        sa.Column("nom_annexe", sa.Text(), nullable=False),
        sa.Column("nom_meteo_france", sa.Text(), nullable=True),
        sa.Column("zone_climatique", sa.String(length=16), nullable=False),
        sa.Column("com_part", sa.String(length=32), nullable=True),
        sa.Column("altitude_m", sa.Integer(), nullable=True),
        sa.Column(
            "position",
            geoalchemy2.types.Geometry(
                geometry_type="POINT",
                srid=4326,
                from_text="ST_GeomFromEWKT",
                name="geometry",
            ),
            nullable=True,
        ),
        sa.Column("version_arrete", sa.Text(), nullable=False),
        sa.Column("origine", sa.String(length=16), nullable=False),
        sa.Column("date_active_depuis", sa.Date(), nullable=True),
        sa.Column("date_active_jusqua", sa.Date(), nullable=True),
        sa.Column(
            "est_remplacee", sa.Boolean(), server_default="FALSE", nullable=False
        ),
        sa.Column("remplacee_par_id", sa.String(length=8), nullable=True),
        sa.Column("statut_normale", sa.String(length=16), nullable=False),
        sa.Column("verifiee_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "NOT est_remplacee OR remplacee_par_id IS NOT NULL",
            name=op.f("ck_station_meteo_remplacement_coherent"),
        ),
        sa.CheckConstraint(
            "origine IN ('annexe_iii', 'repli')",
            name=op.f("ck_station_meteo_origine_valide"),
        ),
        sa.CheckConstraint(
            "statut_normale IN ('complete', 'partielle', 'insuffisante')",
            name=op.f("ck_station_meteo_statut_normale_valide"),
        ),
        sa.ForeignKeyConstraint(
            ["remplacee_par_id"],
            ["station_meteo.numero_poste"],
            name=op.f("station_meteo_remplacee_par_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("numero_poste", name=op.f("station_meteo_pkey")),
    )

    op.create_table(
        "station_meteo_departement",
        sa.Column("station_meteo_id", sa.String(length=8), nullable=False),
        sa.Column("departement", sa.String(length=3), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["station_meteo_id"],
            ["station_meteo.numero_poste"],
            name=op.f("station_meteo_departement_station_meteo_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "station_meteo_id",
            "departement",
            name=op.f("station_meteo_departement_pkey"),
        ),
    )
    op.create_index(
        op.f("ix_station_meteo_departement_departement"),
        "station_meteo_departement",
        ["departement"],
        unique=False,
    )

    op.create_table(
        "commune_littorale",
        sa.Column("code_insee", sa.String(length=5), nullable=False),
        sa.Column("nom_commune", sa.Text(), nullable=False),
        sa.Column("classement", sa.String(length=8), nullable=False),
        sa.Column("motif", sa.Text(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "classement IN ('Mer', 'Estuaire', 'Lac')",
            name=op.f("ck_commune_littorale_classement_valide"),
        ),
        sa.PrimaryKeyConstraint("code_insee", name=op.f("commune_littorale_pkey")),
    )

    op.create_table(
        "dju_normale",
        sa.Column("station_meteo_id", sa.String(length=8), nullable=False),
        sa.Column("mois", sa.Integer(), nullable=False),
        sa.Column("djch", sa.Float(), nullable=False),
        sa.Column("djfr", sa.Float(), nullable=False),
        sa.Column("periode_reference", sa.String(length=9), nullable=False),
        sa.Column("nombre_annees", sa.Integer(), nullable=False),
        sa.Column("calculee_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            "djch >= 0 AND djfr >= 0", name=op.f("ck_dju_normale_dju_positifs")
        ),
        sa.CheckConstraint(
            "mois BETWEEN 1 AND 12", name=op.f("ck_dju_normale_mois_valide")
        ),
        sa.ForeignKeyConstraint(
            ["station_meteo_id"],
            ["station_meteo.numero_poste"],
            name=op.f("dju_normale_station_meteo_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "station_meteo_id", "mois", name=op.f("dju_normale_pkey")
        ),
    )

    op.create_table(
        "dju_mensuel",
        sa.Column("station_meteo_id", sa.String(length=8), nullable=False),
        sa.Column("annee", sa.Integer(), nullable=False),
        sa.Column("mois", sa.Integer(), nullable=False),
        sa.Column("djch", sa.Float(), nullable=False),
        sa.Column("djfr", sa.Float(), nullable=False),
        sa.Column("nombre_jours", sa.Integer(), nullable=False),
        sa.Column("est_complet", sa.Boolean(), nullable=False),
        sa.Column("source_fichier", sa.String(length=64), nullable=False),
        sa.Column("calcule_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("annee >= 2021", name=op.f("ck_dju_mensuel_annee_min")),
        sa.CheckConstraint(
            "djch >= 0 AND djfr >= 0", name=op.f("ck_dju_mensuel_dju_positifs")
        ),
        sa.CheckConstraint(
            "mois BETWEEN 1 AND 12", name=op.f("ck_dju_mensuel_mois_valide")
        ),
        sa.ForeignKeyConstraint(
            ["station_meteo_id"],
            ["station_meteo.numero_poste"],
            name=op.f("dju_mensuel_station_meteo_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "station_meteo_id", "annee", "mois", name=op.f("dju_mensuel_pkey")
        ),
    )

    op.create_table(
        "ajustement_climatique",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("site_id", sa.UUID(), nullable=False),
        sa.Column("annee", sa.Integer(), nullable=False),
        sa.Column("mois", sa.Integer(), nullable=True),
        sa.Column("station_meteo_id", sa.String(length=8), nullable=True),
        sa.Column("djch_reel", sa.Float(), nullable=True),
        sa.Column("djch_normale", sa.Float(), nullable=True),
        sa.Column("djfr_reel", sa.Float(), nullable=True),
        sa.Column("djfr_normale", sa.Float(), nullable=True),
        sa.Column("ecart_chauffage", sa.Float(), nullable=True),
        sa.Column("ecart_refroidissement", sa.Float(), nullable=True),
        sa.Column("part_chauffage", sa.Float(), nullable=True),
        sa.Column("part_refroidissement", sa.Float(), nullable=True),
        sa.Column("part_surface_chauffee", sa.Float(), nullable=True),
        sa.Column("part_surface_refroidie", sa.Float(), nullable=True),
        sa.Column("facteur", sa.Float(), nullable=False),
        sa.Column("methode", sa.String(length=16), nullable=False),
        sa.Column("est_complet", sa.Boolean(), nullable=False),
        sa.Column("version_coefficients", sa.String(length=32), nullable=True),
        sa.Column("calcule_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            "facteur > 0", name=op.f("ck_ajustement_climatique_facteur_positif")
        ),
        sa.CheckConstraint(
            "methode IN ('calcul_dju', 'operat_import')",
            name=op.f("ck_ajustement_climatique_methode_valide"),
        ),
        sa.CheckConstraint(
            "mois IS NULL OR mois BETWEEN 1 AND 12",
            name=op.f("ck_ajustement_climatique_mois_valide"),
        ),
        sa.ForeignKeyConstraint(
            ["site_id"],
            ["site.id"],
            name=op.f("ajustement_climatique_site_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["station_meteo_id"],
            ["station_meteo.numero_poste"],
            name=op.f("ajustement_climatique_station_meteo_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("ajustement_climatique_pkey")),
        sa.UniqueConstraint(
            "site_id",
            "annee",
            "mois",
            "methode",
            name="uq_ajustement_climatique_site_id_annee_mois_methode",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        op.f("ix_ajustement_climatique_site_id"),
        "ajustement_climatique",
        ["site_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_ajustement_climatique_station_meteo_id"),
        "ajustement_climatique",
        ["station_meteo_id"],
        unique=False,
    )

    op.add_column(
        "site", sa.Column("station_meteo_id", sa.String(length=8), nullable=True)
    )
    op.add_column("site", sa.Column("altitude_m", sa.Integer(), nullable=True))
    op.add_column(
        "site",
        sa.Column("station_affectee_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        op.f("ix_site_station_meteo_id"), "site", ["station_meteo_id"], unique=False
    )
    op.create_foreign_key(
        op.f("site_station_meteo_id_fkey"),
        "site",
        "station_meteo",
        ["station_meteo_id"],
        ["numero_poste"],
        ondelete="SET NULL",
    )

    op.add_column("batiment", sa.Column("surface_refroidie", sa.Float(), nullable=True))
    op.create_check_constraint(
        "ck_batiment_surface_refroidie_positive",
        "batiment",
        "surface_refroidie IS NULL OR surface_refroidie >= 0",
    )

    op.add_column(
        "consommation_pdl",
        sa.Column(
            "periodicite",
            sa.String(length=10),
            server_default="mensuelle",
            nullable=False,
        ),
    )
    op.execute(
        """
        UPDATE pdl
        SET source = 'operat'
        WHERE source = 'utilisateur'
          AND pdl_identifier ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        """
    )
    op.execute(
        """
        UPDATE consommation_pdl
        SET periodicite = 'annuelle'
        FROM pdl
        WHERE pdl.id = consommation_pdl.pdl_id
          AND pdl.source = 'operat'
          AND consommation_pdl.mois = 1
          AND consommation_pdl.saisie_at IS NULL
          AND consommation_pdl.api_provider IS NULL
        """
    )
    # op.f(): the names are final, the naming convention must not prefix them
    # again (ck_consommation_pdl_ck_consommation_pdl_...).
    op.create_check_constraint(
        op.f("ck_consommation_pdl_periodicite_valide"),
        "consommation_pdl",
        "periodicite IN ('mensuelle', 'annuelle')",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_periodicite_annuelle_sur_janvier"),
        "consommation_pdl",
        "periodicite = 'mensuelle' OR mois = 1",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_consommation_pdl_periodicite_annuelle_sur_janvier"),
        "consommation_pdl",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_consommation_pdl_periodicite_valide"),
        "consommation_pdl",
        type_="check",
    )
    op.drop_column("consommation_pdl", "periodicite")

    op.drop_constraint(
        "ck_batiment_surface_refroidie_positive", "batiment", type_="check"
    )
    op.drop_column("batiment", "surface_refroidie")

    op.drop_constraint(op.f("site_station_meteo_id_fkey"), "site", type_="foreignkey")
    op.drop_index(op.f("ix_site_station_meteo_id"), table_name="site")
    op.drop_column("site", "station_affectee_at")
    op.drop_column("site", "altitude_m")
    op.drop_column("site", "station_meteo_id")

    op.drop_index(
        op.f("ix_ajustement_climatique_station_meteo_id"),
        table_name="ajustement_climatique",
    )
    op.drop_index(
        op.f("ix_ajustement_climatique_site_id"), table_name="ajustement_climatique"
    )
    op.drop_table("ajustement_climatique")
    op.drop_table("dju_mensuel")
    op.drop_table("dju_normale")
    op.drop_index(
        op.f("ix_station_meteo_departement_departement"),
        table_name="station_meteo_departement",
    )
    op.drop_table("station_meteo_departement")
    op.drop_table("station_meteo")
    op.drop_table("commune_littorale")
