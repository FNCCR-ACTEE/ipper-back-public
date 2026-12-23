"""update_pdl_indexes

Revision ID: 2026_03_24_1736
Revises: 2026_03_13_0102
Create Date: 2026-03-24 17:36:12.023611+01:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_03_24_1736"
down_revision: str | None = "2026_03_23_1822"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Drop the old conditional unique index for electricite/gaz_naturel
    op.drop_index(
        op.f("pdl_pdl_identifier_energy_class_key"),
        table_name="pdl",
        postgresql_where="(energy_class = ANY (ARRAY['electricite'::pdl_type_enum, 'gaz_naturel'::pdl_type_enum]))",
    )
    # Drop the old conditional unique index for rcu_rfu/hors_reseau
    op.drop_index(
        op.f("pdl_pdl_identifier_energy_class_op_id_key"),
        table_name="pdl",
        postgresql_where="(energy_class = ANY (ARRAY['rcu_rfu'::pdl_type_enum, 'hors_reseau'::pdl_type_enum]))",
    )
    # Create the new unconditional unique index on (pdl_identifier, energy_class, op_id)
    op.create_index(
        op.f("pdl_pdl_identifier_energy_class_op_id_key"),
        "pdl",
        ["pdl_identifier", "energy_class", "op_id"],
        unique=True,
    )


def downgrade() -> None:
    # Drop the unconditional unique index
    op.drop_index(
        op.f("pdl_pdl_identifier_energy_class_op_id_key"),
        table_name="pdl",
    )
    # Recreate the conditional unique index for rcu_rfu/hors_reseau
    op.create_index(
        op.f("pdl_pdl_identifier_energy_class_op_id_key"),
        "pdl",
        ["pdl_identifier", "energy_class", "op_id"],
        unique=True,
        postgresql_where="(energy_class = ANY (ARRAY['rcu_rfu'::pdl_type_enum, 'hors_reseau'::pdl_type_enum]))",
    )
    # Recreate the conditional unique index for electricite/gaz_naturel
    op.create_index(
        op.f("pdl_pdl_identifier_energy_class_key"),
        "pdl",
        ["pdl_identifier", "energy_class"],
        unique=True,
        postgresql_where="(energy_class = ANY (ARRAY['electricite'::pdl_type_enum, 'gaz_naturel'::pdl_type_enum]))",
    )
