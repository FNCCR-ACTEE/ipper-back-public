"""is-1764 rename proconnect_op columns to api_entreprise

Rename ``users.proconnect_op_name`` / ``users.proconnect_op_type`` to
``api_entreprise_nom`` / ``api_entreprise_statut``. The ``proconnect_``
prefix was misleading: ProConnect exposes no organisation-type claim at
all, and its ``organization_label`` claim (never requested by the front
scope) is free-form text of lower quality than the sources IPPER already
has. The columns are now fed by the SIREN resolution cascade of the
``/organismes-publics/verify`` endpoint — the IPPER referentiel first,
API Recherche Entreprises otherwise.

``api_entreprise_statut`` stores the resolution status (known_op,
public_op_external, private_entity, not_found), not an organisation
type. ``api_entreprise_nom`` only stores names actually returned by the
external API — it stays NULL for known_op rows, where
``organisme_public.nom`` is authoritative.

A plain rename (no drop/create): both columns have been NULL for every
row since their creation — no writer ever existed — so there is no data
to migrate and no backfill to run.

Revision ID: 2026_09_10_1000
Revises: 2026_09_09_1600
Create Date: 2026-09-10 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_09_10_1000"
down_revision: str | None = "2026_09_09_1600"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("users", "proconnect_op_name", new_column_name="api_entreprise_nom")
    op.alter_column(
        "users", "proconnect_op_type", new_column_name="api_entreprise_statut"
    )


def downgrade() -> None:
    op.alter_column("users", "api_entreprise_nom", new_column_name="proconnect_op_name")
    op.alter_column(
        "users", "api_entreprise_statut", new_column_name="proconnect_op_type"
    )
