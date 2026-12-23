"""is-870 rename typeopenum and mandate_type_enum labels to snake_case

SQLAlchemy persists the member *names* of ``TypeOpEnum`` and
``MandateStatusEnum``. Both enums now follow the IPPER convention
(snake_case members, value identical to the name), so every label of the
two PostgreSQL types is renamed in place: ``COMMUNE`` → ``commune``,
``EPCI_SFP`` → ``epci_sfp``, ``NOT_APPLICABLE`` → ``not_applicable``…

``ALTER TYPE … RENAME VALUE`` is a catalog-only change: the stored rows
keep their internal enum oid and need no rewrite. The label lists are a
snapshot taken at migration time (migrations must not import live
application code).

Revision ID: 2026_10_21_1002
Revises: 2026_10_21_1001
Create Date: 2026-10-21 10:02:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_10_21_1002"
down_revision: str | None = "2026_10_21_1001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TYPE_OP_LABELS: tuple[tuple[str, str], ...] = tuple(
    (name, name.lower())
    for name in (
        "COMMUNE",
        "CC",
        "CU",
        "CA",
        "METRO",
        "EPCI_SFP",
        "DEPARTEMENT",
        "REGION",
        "ETAT",
        "AGENCE_ETAT",
        "EPT",
        "SMF",
        "AUTRE",
        "SYNDICAT_INTERCOMMUNAL_AUTRE",
        "SYNDICAT_INTERCOMMUNAL_A_VOCATION",
        "SYNDICAT_INTERCOMMUNAL_A_VOCATION_MULTIPLE",
        "COLLECTIVITE_TERRITORIALE_SPECIFIQUE",
        "SYNDICAT_MIXTE",
        "INTERCOMMUNALITE",
        "SMO",
        "COLLECTIVITE_DE_PARIS",
        "SIVU",
        "MET69",
        "SIVOM",
        "PETR",
    )
)

MANDATE_STATUS_LABELS: tuple[tuple[str, str], ...] = tuple(
    (name, name.lower())
    for name in ("NOT_APPLICABLE", "PENDING", "TERMINATED", "NOT_REQUESTED")
)


def _rename_labels(enum_type: str, pairs: tuple[tuple[str, str], ...]) -> None:
    for old, new in pairs:
        op.execute(f"ALTER TYPE {enum_type} RENAME VALUE '{old}' TO '{new}'")


def upgrade() -> None:
    _rename_labels("typeopenum", TYPE_OP_LABELS)
    _rename_labels("mandate_type_enum", MANDATE_STATUS_LABELS)


def downgrade() -> None:
    _rename_labels("typeopenum", tuple((new, old) for old, new in TYPE_OP_LABELS))
    _rename_labels(
        "mandate_type_enum", tuple((new, old) for old, new in MANDATE_STATUS_LABELS)
    )
