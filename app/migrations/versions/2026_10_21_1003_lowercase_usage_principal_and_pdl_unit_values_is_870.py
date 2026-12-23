"""is-870 lowercase usage_principal and PDL unit values

``UsageBatimentEnum`` (VARCHAR columns ``batiment.usage_principal`` and
``site.usage_principal``) and ``EnergyStorageUnitEnum`` (VARCHAR columns
``pdl.unit`` and ``livraison_pdl.unit``) now follow the IPPER convention:
snake_case members whose value equals the name. The persisted strings are
normalized accordingly:

- usage_principal: ``ADMINISTRATIF`` → ``administratif`` (plain lowercase);
- unit: ``kWh`` → ``kwh``, ``L`` → ``litre`` (``l`` alone is an ambiguous
  identifier); ``m3``, ``kg`` and ``stere`` are
  already lowercase;
- saved views (``user_view_filter.filters``): the filter conditions store the
  raw usage codes selected by the user, so they are lowercased too, otherwise
  the saved filters would silently stop matching.

Downgrade restores uppercase usages (columns and saved views) and the two
legacy unit spellings.

Revision ID: 2026_10_21_1003
Revises: 2026_10_21_1002
Create Date: 2026-10-21 10:03:00.000000+02:00

"""

from collections.abc import Sequence
import json

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_10_21_1003"
down_revision: str | None = "2026_10_21_1002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

USAGE_TABLES: tuple[str, ...] = ("batiment", "site")
UNIT_TABLES: tuple[str, ...] = ("pdl", "livraison_pdl")
UNIT_LABELS: tuple[tuple[str, str], ...] = (("kWh", "kwh"), ("L", "litre"))
SAVED_VIEW_TABLE = "user_view_filter"
# Column labels under which the front stores usage filter conditions
# (sites table and sites map).
USAGE_FILTER_CATEGORIES: frozenset[str] = frozenset({"Usage", "Usages"})
# Usage codes as persisted before this revision (uppercase member names).
LEGACY_USAGE_CODES: tuple[str, ...] = (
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
USAGE_CODE_LOWERCASING: dict[str, str] = {
    code: code.lower() for code in LEGACY_USAGE_CODES
}
USAGE_CODE_UPPERCASING: dict[str, str] = {
    code.lower(): code for code in LEGACY_USAGE_CODES
}


def lowercase_usage_principal(connection: sa.Connection, table: str) -> None:
    """Lowercase every non-null ``usage_principal`` of ``table`` that is not yet."""
    connection.execute(
        sa.text(
            f"UPDATE {table} SET usage_principal = lower(usage_principal) "
            "WHERE usage_principal IS NOT NULL "
            "AND usage_principal <> lower(usage_principal)"
        )
    )


def uppercase_usage_principal(connection: sa.Connection, table: str) -> None:
    connection.execute(
        sa.text(
            f"UPDATE {table} SET usage_principal = upper(usage_principal) "
            "WHERE usage_principal IS NOT NULL "
            "AND usage_principal <> upper(usage_principal)"
        )
    )


def rename_unit_values(
    connection: sa.Connection, table: str, pairs: tuple[tuple[str, str], ...]
) -> None:
    """Rewrite ``table.unit`` from the first to the second spelling of each pair."""
    for old, new in pairs:
        connection.execute(
            sa.text(f"UPDATE {table} SET unit = :new WHERE unit = :old"),
            {"old": old, "new": new},
        )


def _map_condition_value(value: object, mapping: dict[str, str]) -> object:
    """Map a filter condition value (scalar or list) through ``mapping``."""
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [
            mapping.get(item, item) if isinstance(item, str) else item for item in value
        ]
    return value


def rewrite_saved_view_values(
    connection: sa.Connection, table: str, mapping: dict[str, str]
) -> None:
    """Rewrite the ``value`` of every filter condition stored in ``table.filters``.

    The JSON document has the shape
    ``{"filters": [{"category": ..., "value": ...}, ...], ...}``; only the
    conditions of the usage categories whose value (or list items) is present
    in ``mapping`` are rewritten, so free-text filters and the other categories
    are left untouched.
    """
    rows = connection.execute(
        sa.text(f"SELECT id, filters FROM {table} WHERE filters ? 'filters'")
    ).all()
    for row_id, document in rows:
        conditions = document.get("filters")
        if not isinstance(conditions, list):
            continue
        changed = False
        for condition in conditions:
            if not isinstance(condition, dict) or "value" not in condition:
                continue
            if condition.get("category") not in USAGE_FILTER_CATEGORIES:
                continue
            new_value = _map_condition_value(condition["value"], mapping)
            if new_value != condition["value"]:
                condition["value"] = new_value
                changed = True
        if changed:
            connection.execute(
                sa.text(
                    f"UPDATE {table} SET filters = CAST(:filters AS jsonb) "
                    "WHERE id = :id"
                ),
                {"filters": json.dumps(document), "id": row_id},
            )


def upgrade() -> None:
    connection = op.get_bind()
    for table in USAGE_TABLES:
        lowercase_usage_principal(connection, table)
    for table in UNIT_TABLES:
        rename_unit_values(connection, table, UNIT_LABELS)
    rewrite_saved_view_values(connection, SAVED_VIEW_TABLE, USAGE_CODE_LOWERCASING)


def downgrade() -> None:
    connection = op.get_bind()
    for table in USAGE_TABLES:
        uppercase_usage_principal(connection, table)
    reversed_pairs = tuple((new, old) for old, new in UNIT_LABELS)
    for table in UNIT_TABLES:
        rename_unit_values(connection, table, reversed_pairs)
    rewrite_saved_view_values(connection, SAVED_VIEW_TABLE, USAGE_CODE_UPPERCASING)
