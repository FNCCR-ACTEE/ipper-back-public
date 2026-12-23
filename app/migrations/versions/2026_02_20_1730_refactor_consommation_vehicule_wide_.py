"""refactor consommation vehicule wide table

Refactors consommation_vehicule from a 2-table structure (parent + details)
to a single wide table with 4 energy types (essence, diesel, gaz, electrique).

Changes:
- Removes type_saisie distinction (global vs detail)
- Stores all 4 energies in 1 row per (op_id, annee)
- Each energy has 4 fields: valeur, unit, nombre_vehicules, kwh
- All fields NOT NULL DEFAULT 0 (except units with specific defaults)

Data Migration:
- Environments (dev/staging/prod): Fresh empty tables (no data migration)
- Local dev: Data via fixtures/backups if needed

Revision ID: 2026_02_20_1730
Revises: 2026_02_13_1105
Create Date: 2026-02-20 17:30:23.118987+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_02_20_1730"
down_revision: str | None = "2026_02_13_1105"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade to wide table schema.

    Drops old 2-table structure and creates new wide table.
    No data migration on environments (fresh start).
    Uses raw SQL to avoid SQLAlchemy enum hooks.
    """
    # 1. Drop old detail table (cascade will handle FK)
    op.execute("DROP TABLE IF EXISTS consommation_vehicule_detail CASCADE")

    # 2. Drop old parent table
    op.execute("DROP TABLE IF EXISTS consommation_vehicule CASCADE")

    # 3. Drop old enums (unite_consommation_enum will be recreated)
    op.execute("DROP TYPE IF EXISTS type_saisie_enum CASCADE")
    op.execute("DROP TYPE IF EXISTS unite_consommation_enum CASCADE")
    op.execute("DROP TYPE IF EXISTS categorie_vehicule_enum CASCADE")
    op.execute("DROP TYPE IF EXISTS energie_vehicule_enum CASCADE")

    # 4. Create unite_consommation_enum with only 'litre' and 'kwh' (no 'km')
    op.execute("CREATE TYPE unite_consommation_enum AS ENUM ('litre', 'kwh')")

    # 5. Create new wide table with raw SQL (avoids SQLAlchemy hooks)
    op.execute("""
        CREATE TABLE consommation_vehicule (
            -- Identification
            id UUID NOT NULL,
            op_id VARCHAR(9) NOT NULL,
            annee INTEGER NOT NULL,

            -- ESSENCE (4 fields)
            essence_valeur FLOAT NOT NULL DEFAULT 0,
            essence_unit unite_consommation_enum NOT NULL DEFAULT 'litre',
            essence_nombre_vehicules INTEGER NOT NULL DEFAULT 0,
            essence_kwh FLOAT NOT NULL DEFAULT 0,

            -- DIESEL (4 fields)
            diesel_valeur FLOAT NOT NULL DEFAULT 0,
            diesel_unit unite_consommation_enum NOT NULL DEFAULT 'litre',
            diesel_nombre_vehicules INTEGER NOT NULL DEFAULT 0,
            diesel_kwh FLOAT NOT NULL DEFAULT 0,

            -- GAZ (4 fields)
            gaz_valeur FLOAT NOT NULL DEFAULT 0,
            gaz_unit unite_consommation_enum NOT NULL DEFAULT 'litre',
            gaz_nombre_vehicules INTEGER NOT NULL DEFAULT 0,
            gaz_kwh FLOAT NOT NULL DEFAULT 0,

            -- ÉLECTRIQUE (4 fields)
            electrique_valeur FLOAT NOT NULL DEFAULT 0,
            electrique_unit unite_consommation_enum NOT NULL DEFAULT 'kwh',
            electrique_nombre_vehicules INTEGER NOT NULL DEFAULT 0,
            electrique_kwh FLOAT NOT NULL DEFAULT 0,

            -- TOTAL kWh (calculated field)
            consommation_kwh_totale FLOAT NOT NULL DEFAULT 0,

            -- Audit fields
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

            -- Constraints
            CONSTRAINT consommation_vehicule_pkey PRIMARY KEY (id),
            CONSTRAINT consommation_vehicule_op_id_fkey
                FOREIGN KEY (op_id) REFERENCES organisme_public(id) ON DELETE CASCADE,
            CONSTRAINT uq_consommation_vehicule_op_annee UNIQUE (op_id, annee),
            CONSTRAINT ck_consommation_vehicule_annee_min CHECK (annee >= 2021),

            -- Valeurs positives
            CONSTRAINT ck_consommation_vehicule_essence_valeur_positive
                CHECK (essence_valeur >= 0),
            CONSTRAINT ck_consommation_vehicule_diesel_valeur_positive
                CHECK (diesel_valeur >= 0),
            CONSTRAINT ck_consommation_vehicule_gaz_valeur_positive
                CHECK (gaz_valeur >= 0),
            CONSTRAINT ck_consommation_vehicule_electrique_valeur_positive
                CHECK (electrique_valeur >= 0),

            -- Nombre véhicules positifs
            CONSTRAINT ck_consommation_vehicule_essence_nb_positive
                CHECK (essence_nombre_vehicules >= 0),
            CONSTRAINT ck_consommation_vehicule_diesel_nb_positive
                CHECK (diesel_nombre_vehicules >= 0),
            CONSTRAINT ck_consommation_vehicule_gaz_nb_positive
                CHECK (gaz_nombre_vehicules >= 0),
            CONSTRAINT ck_consommation_vehicule_electrique_nb_positive
                CHECK (electrique_nombre_vehicules >= 0),

            -- Électrique pas en litres
            CONSTRAINT ck_consommation_vehicule_electrique_pas_litre
                CHECK (electrique_unit != 'litre')
        )
    """)

    # 6. Create indexes
    op.create_index(
        "ix_consommation_vehicule_op_id",
        "consommation_vehicule",
        ["op_id"],
        unique=False,
    )
    op.create_index(
        "ix_consommation_vehicule_op_id_annee",
        "consommation_vehicule",
        ["op_id", "annee"],
        unique=False,
    )
    op.create_index(
        "ix_consommation_vehicule_created_at",
        "consommation_vehicule",
        [sa.literal_column("created_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade to old 2-table schema.

    Recreates old consommation_vehicule and consommation_vehicule_detail tables.
    No data migration (data will be lost).
    """
    # 1. Drop new wide table
    op.drop_table("consommation_vehicule")

    # 2. Drop enum (will be recreated with old values)
    op.execute("DROP TYPE IF EXISTS unite_consommation_enum CASCADE")

    # 3. Recreate old enums with original values
    op.execute("CREATE TYPE type_saisie_enum AS ENUM ('global', 'detail')")
    op.execute("CREATE TYPE unite_consommation_enum AS ENUM ('km', 'litre', 'kwh')")
    op.execute(
        "CREATE TYPE energie_vehicule_enum AS ENUM "
        "('essence', 'electrique', 'diesel', 'ethanol_e85', 'gpl')"
    )
    op.execute(
        "CREATE TYPE categorie_vehicule_enum AS ENUM "
        "('citadine', 'berline_suv', 'utilitaire', 'poids_lourd', 'flotte_mixte')"
    )

    # 4. Recreate old parent table with raw SQL
    op.execute("""
        CREATE TABLE consommation_vehicule (
            id UUID NOT NULL,
            op_id VARCHAR(9) NOT NULL,
            annee INTEGER NOT NULL,
            type_saisie type_saisie_enum NOT NULL,
            valeur_consommation_globale FLOAT,
            unite_consommation_globale unite_consommation_enum,
            taux_conversion_global FLOAT,
            energie_globale energie_vehicule_enum,
            categorie_globale categorie_vehicule_enum,
            consommation_kwh_totale FLOAT NOT NULL,
            nombre_vehicules_total INTEGER,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

            CONSTRAINT consommation_vehicule_pkey PRIMARY KEY (id),
            CONSTRAINT consommation_vehicule_op_id_fkey
                FOREIGN KEY (op_id) REFERENCES organisme_public(id) ON DELETE CASCADE,
            CONSTRAINT uq_consommation_vehicule_op_id_annee UNIQUE (op_id, annee),
            CONSTRAINT ck_consommation_vehicule_annee_min CHECK (annee >= 2021),
            CONSTRAINT ck_consommation_vehicule_coherence_type_saisie CHECK (
                (type_saisie = 'global'
                 AND valeur_consommation_globale IS NOT NULL
                 AND unite_consommation_globale IS NOT NULL
                 AND energie_globale IS NOT NULL)
                OR
                (type_saisie = 'detail'
                 AND valeur_consommation_globale IS NULL
                 AND unite_consommation_globale IS NULL
                 AND energie_globale IS NULL
                 AND categorie_globale IS NULL)
            )
        )
    """)

    # 5. Create indexes for parent table
    op.create_index(
        "ix_consommation_vehicule_op_id",
        "consommation_vehicule",
        ["op_id"],
        unique=False,
    )
    op.create_index(
        "ix_consommation_vehicule_created_at",
        "consommation_vehicule",
        [sa.literal_column("created_at DESC")],
        unique=False,
    )

    # 6. Recreate detail table with raw SQL
    op.execute("""
        CREATE TABLE consommation_vehicule_detail (
            id UUID NOT NULL,
            consommation_vehicule_id UUID NOT NULL,
            energie energie_vehicule_enum NOT NULL,
            valeur_consommation FLOAT NOT NULL,
            unite_consommation unite_consommation_enum NOT NULL,
            categorie categorie_vehicule_enum,
            taux_conversion FLOAT,
            consommation_kwh FLOAT NOT NULL,
            nombre_vehicules INTEGER,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

            CONSTRAINT consommation_vehicule_detail_pkey PRIMARY KEY (id),
            CONSTRAINT consommation_vehicule_detail_consommation_vehicule_id_fkey
                FOREIGN KEY (consommation_vehicule_id)
                REFERENCES consommation_vehicule(id) ON DELETE CASCADE,
            CONSTRAINT uq_consommation_vehicule_detail_consommation_energie
                UNIQUE (consommation_vehicule_id, energie),
            CONSTRAINT ck_consommation_vehicule_detail_valeur_positive
                CHECK (valeur_consommation > 0),
            CONSTRAINT ck_consommation_vehicule_detail_nombre_vehicules_positive
                CHECK (nombre_vehicules IS NULL OR nombre_vehicules > 0),
            CONSTRAINT ck_consommation_vehicule_detail_electrique_pas_litre
                CHECK (NOT (energie = 'electrique' AND unite_consommation = 'litre')),
            CONSTRAINT ck_consommation_vehicule_detail_km_needs_categorie_ou_taux
                CHECK (
                    (unite_consommation = 'km'
                     AND (categorie IS NOT NULL OR taux_conversion IS NOT NULL))
                    OR
                    (unite_consommation != 'km')
                )
        )
    """)

    # 7. Create indexes for detail table
    op.create_index(
        "ix_consommation_vehicule_detail_consommation_vehicule_id",
        "consommation_vehicule_detail",
        ["consommation_vehicule_id"],
        unique=False,
    )
