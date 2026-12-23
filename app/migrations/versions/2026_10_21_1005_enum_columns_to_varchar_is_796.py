"""is-796 store enum columns as varchar and drop the PostgreSQL enum types

Every enum-backed column of the backend is now a plain VARCHAR validated in
Python (``app/enums``), following the pattern set for ``usage_principal``
(revision 2026_05_21_1252). PostgreSQL enum types are a maintenance burden:
Alembic cannot autogenerate their changes and a label can never be removed.

Upgrade, in order:

1. drop the three partial unique indexes and the CHECK constraint whose
   expressions cast to an enum type (PostgreSQL cannot rebuild them once the
   column is a VARCHAR);
2. drop the enum-typed server defaults of ``consommation_vehicule``;
3. convert the 11 columns to VARCHAR (``USING column::text``);
4. restore the defaults, the CHECK constraint and the partial indexes with
   plain string literals;
5. drop every PostgreSQL enum type that no column uses any more, including
   the ``usagebatimentenum`` orphan left by revision 2026_05_21_1252. A type
   still referenced elsewhere (data-team table, view…) is kept and reported,
   so the migration never fails on such an environment.

Downgrade recreates the eight types from the label snapshots below and casts
the columns back. ``usagebatimentenum`` is not recreated: it was already
unused before this revision.

The label lists are snapshots taken at migration time (after revision
2026_10_05_1501): migrations must not import live application code.

Revision ID: 2026_10_21_1005
Revises: 2026_10_21_1004
Create Date: 2026-10-21 10:05:00.000000+02:00

"""

from collections.abc import Sequence
import logging

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_10_21_1005"
down_revision: str | None = "2026_10_21_1004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

ENUM_LABELS: dict[str, tuple[str, ...]] = {
    "typeopenum": (
        "commune",
        "cc",
        "cu",
        "ca",
        "metro",
        "epci_sfp",
        "departement",
        "region",
        "etat",
        "agence_etat",
        "ept",
        "smf",
        "autre",
        "syndicat_intercommunal_autre",
        "syndicat_intercommunal_a_vocation",
        "syndicat_intercommunal_a_vocation_multiple",
        "collectivite_territoriale_specifique",
        "syndicat_mixte",
        "intercommunalite",
        "smo",
        "collectivite_de_paris",
        "sivu",
        "met69",
        "sivom",
        "petr",
    ),
    "pdl_type_enum": ("pdl", "electricite", "gaz_naturel", "rcu_rfu", "hors_reseau"),
    "energy_type_enum": (
        "electricite",
        "gaz_naturel",
        "rcu",
        "rfu",
        "plaquettes_industrie",
        "plaquettes_forestieres",
        "pellets",
        "bois_buches",
        "gaz_naturel_liquefie",
        "propane",
        "butane",
        "fioul_domestique",
        "charbon_agglomeres_briquettes",
        "autres_combustibles_fossiles",
    ),
    "mandate_type_enum": ("not_applicable", "pending", "terminated", "not_requested"),
    "declarationopenfantstatusenum": ("pending", "accepted", "refused"),
    "demandeaccesstatusenum": ("pending", "accepted", "refused"),
    "demandecreationopstatusenum": ("pending", "accepted", "refused"),
    "unite_consommation_enum": ("litre", "kwh"),
}

# Enum types with no column left before this revision (dropped on upgrade only).
ORPHAN_TYPES: tuple[str, ...] = ("usagebatimentenum",)

VEHICULE_TABLE = "consommation_vehicule"
UNIT_TYPE = "unite_consommation_enum"
# (column, server default) of the vehicle consumption units.
UNIT_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("essence_unit", "litre"),
    ("diesel_unit", "litre"),
    ("gaz_unit", "litre"),
    ("electrique_unit", "kwh"),
)
CHECK_NAME = "ck_consommation_vehicule_electrique_pas_litre"

# (table, column, enum type, VARCHAR length) — lengths match the models.
COLUMNS: tuple[tuple[str, str, str, int], ...] = (
    ("organisme_public", "type_op", "typeopenum", 50),
    ("pdl", "energy_class", "pdl_type_enum", 20),
    ("pdl", "type_energie", "energy_type_enum", 32),
    ("pdl", "mandat_status", "mandate_type_enum", 20),
    ("declaration_op_enfant", "status", "declarationopenfantstatusenum", 20),
    ("demande_acces", "status", "demandeaccesstatusenum", 20),
    ("demande_creation_op", "status", "demandecreationopstatusenum", 20),
    *((VEHICULE_TABLE, column, UNIT_TYPE, 10) for column, _ in UNIT_DEFAULTS),
)

# (index name, table, columns, enum type of the ``status`` column): unique
# partial indexes on ``status = 'pending'``. The one of declaration_op_enfant
# was dropped before this migration (imports became repeatable).
PARTIAL_INDEXES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    (
        "uq_demande_acces_user_op_pending",
        "demande_acces",
        ("user_id", "op_id"),
        "demandeaccesstatusenum",
    ),
    (
        "uq_demande_creation_op_siren_pending",
        "demande_creation_op",
        ("siren",),
        "demandecreationopstatusenum",
    ),
)

DEPENDENT_COLUMNS_SQL = sa.text(
    """
    SELECT n.nspname || '.' || c.relname || '.' || a.attname
    FROM pg_type t
    JOIN pg_attribute a
        ON a.atttypid IN (t.oid, t.typarray) AND a.attnum > 0 AND NOT a.attisdropped
    JOIN pg_class c ON c.oid = a.attrelid AND c.relkind IN ('r', 'v', 'm', 'p', 'f')
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE t.typtype = 'e' AND t.typname = :type_name
    ORDER BY 1
    """
)


def _enum(type_name: str) -> postgresql.ENUM:
    return postgresql.ENUM(*ENUM_LABELS[type_name], name=type_name)


def _drop_partial_indexes_and_check() -> None:
    for name, table, _, _ in PARTIAL_INDEXES:
        op.drop_index(op.f(name), table_name=table)
    op.drop_constraint(op.f(CHECK_NAME), VEHICULE_TABLE, type_="check")


def _create_partial_indexes_and_check(*, native: bool) -> None:
    """Recreate the objects dropped above.

    ``native=True`` casts the literals to the enum types (downgrade),
    ``native=False`` uses plain string literals (upgrade).
    """
    for name, table, columns, type_name in PARTIAL_INDEXES:
        pending = f"'pending'::{type_name}" if native else "'pending'"
        op.create_index(
            op.f(name),
            table,
            list(columns),
            unique=True,
            postgresql_where=sa.text(f"status = {pending}"),
        )
    litre = f"'litre'::{UNIT_TYPE}" if native else "'litre'"
    op.create_check_constraint(
        op.f(CHECK_NAME), VEHICULE_TABLE, f"electrique_unit <> {litre}"
    )


def _drop_enum_type_if_unused(type_name: str) -> None:
    """Drop ``type_name`` unless a column still uses it.

    The columns check gives an explicit report; the SAVEPOINT guards against
    any other dependency (domain, function…) so the migration keeps going.
    """
    bind = op.get_bind()
    dependents = (
        bind.execute(DEPENDENT_COLUMNS_SQL, {"type_name": type_name}).scalars().all()
    )
    if dependents:
        logger.warning(
            "is-796: keeping PostgreSQL enum type %s, still used by %s",
            type_name,
            ", ".join(dependents),
        )
        return
    try:
        with bind.begin_nested():
            bind.execute(sa.text(f"DROP TYPE IF EXISTS {type_name}"))
    except sa.exc.DBAPIError as exc:
        logger.warning(
            "is-796: keeping PostgreSQL enum type %s: %s", type_name, exc.orig
        )


def upgrade() -> None:
    _drop_partial_indexes_and_check()

    for column, _ in UNIT_DEFAULTS:
        op.alter_column(
            VEHICULE_TABLE,
            column,
            server_default=None,
            existing_type=_enum(UNIT_TYPE),
            existing_nullable=False,
        )

    for table, column, type_name, length in COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=_enum(type_name),
            type_=sa.String(length=length),
            existing_nullable=False,
            postgresql_using=f"{column}::text",
        )

    for column, default in UNIT_DEFAULTS:
        op.alter_column(
            VEHICULE_TABLE,
            column,
            server_default=default,
            existing_type=sa.String(length=10),
            existing_nullable=False,
        )

    _create_partial_indexes_and_check(native=False)

    for type_name in (*ENUM_LABELS, *ORPHAN_TYPES):
        _drop_enum_type_if_unused(type_name)


def downgrade() -> None:
    bind = op.get_bind()
    for type_name in ENUM_LABELS:
        _enum(type_name).create(bind, checkfirst=True)

    _drop_partial_indexes_and_check()

    for column, _ in UNIT_DEFAULTS:
        op.alter_column(
            VEHICULE_TABLE,
            column,
            server_default=None,
            existing_type=sa.String(length=10),
            existing_nullable=False,
        )

    for table, column, type_name, length in COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=sa.String(length=length),
            type_=_enum(type_name),
            existing_nullable=False,
            postgresql_using=f"{column}::{type_name}",
        )

    for column, default in UNIT_DEFAULTS:
        op.alter_column(
            VEHICULE_TABLE,
            column,
            server_default=sa.text(f"'{default}'::{UNIT_TYPE}"),
            existing_type=_enum(UNIT_TYPE),
            existing_nullable=False,
        )

    _create_partial_indexes_and_check(native=True)
