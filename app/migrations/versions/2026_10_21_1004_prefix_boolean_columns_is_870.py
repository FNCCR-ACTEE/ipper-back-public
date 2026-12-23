"""is-870 prefix boolean columns with is_ / est_

Rename the seven boolean columns that predate the IPPER naming convention
(``is_`` / ``has_`` / ``est_`` / ``a_`` prefix):

| Table               | Before              | After                   |
|---------------------|---------------------|-------------------------|
| site                | verifie             | est_verifie             |
| users               | active              | is_active               |
| users               | pending             | is_pending              |
| batiment            | occupation_totale   | est_occupation_totale   |
| batiment            | chauffe_refroidi    | est_chauffe_refroidi    |
| pdl_electricite     | communicant         | est_communicant         |
| pdl_gaznaturel      | communicant         | est_communicant         |

Plain renames (catalog only). The audit trail keeps field names inside
``audit_activity.old_values`` / ``new_values`` (JSONB written by
``capture_changes``): the four business keys are rewritten so the history
of a site, a batiment or a PDL reads with the current field names. The
user flags never reached the audit payloads.

Revision ID: 2026_10_21_1004
Revises: 2026_10_21_1003
Create Date: 2026-10-21 10:04:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_10_21_1004"
down_revision: str | None = "2026_10_21_1003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMN_RENAMES: tuple[tuple[str, str, str], ...] = (
    ("site", "verifie", "est_verifie"),
    ("users", "active", "is_active"),
    ("users", "pending", "is_pending"),
    ("batiment", "occupation_totale", "est_occupation_totale"),
    ("batiment", "chauffe_refroidi", "est_chauffe_refroidi"),
    ("pdl_electricite", "communicant", "est_communicant"),
    ("pdl_gaznaturel", "communicant", "est_communicant"),
)

AUDIT_KEY_RENAMES: tuple[tuple[str, str], ...] = (
    ("verifie", "est_verifie"),
    ("occupation_totale", "est_occupation_totale"),
    ("chauffe_refroidi", "est_chauffe_refroidi"),
    ("communicant", "est_communicant"),
)

AUDIT_JSON_COLUMNS: tuple[str, ...] = ("old_values", "new_values")


def rename_json_key(
    connection: sa.Connection, table: str, column: str, old: str, new: str
) -> None:
    """Rename top-level key ``old`` to ``new`` in the JSONB ``table.column``."""
    connection.execute(
        sa.text(
            f"UPDATE {table} SET {column} = ({column} - CAST(:old AS text)) "
            f"|| jsonb_build_object(CAST(:new AS text), {column} -> CAST(:old AS text)) "
            f"WHERE {column} ? CAST(:old AS text)"
        ),
        {"old": old, "new": new},
    )


def upgrade() -> None:
    for table, old, new in COLUMN_RENAMES:
        op.alter_column(table, old, new_column_name=new)
    connection = op.get_bind()
    for column in AUDIT_JSON_COLUMNS:
        for old, new in AUDIT_KEY_RENAMES:
            rename_json_key(connection, "audit_activity", column, old, new)


def downgrade() -> None:
    connection = op.get_bind()
    for column in AUDIT_JSON_COLUMNS:
        for old, new in AUDIT_KEY_RENAMES:
            rename_json_key(connection, "audit_activity", column, new, old)
    for table, old, new in COLUMN_RENAMES:
        op.alter_column(table, new, new_column_name=old)
