"""make cout optional on consommation_pdl and livraison_pdl #is-1565

Allows users to record a consumption or a delivery without knowing the
cost yet: the cout columns become nullable and the positivity check
constraints are relaxed to only apply when a cost is provided.

Note: downgrade restores NOT NULL and will fail if rows with a NULL
cout exist (they must be filled or removed beforehand).

Revision ID: 2026_07_23_1000
Revises: 2026_07_06_1000
Create Date: 2026-07-23 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_07_23_1000"
down_revision: str | None = "2026_07_06_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("consommation_pdl", "cout", existing_type=sa.Float(), nullable=True)
    op.drop_constraint(
        op.f("ck_consommation_pdl_cout_positif"), "consommation_pdl", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_cout_positif"),
        "consommation_pdl",
        "cout IS NULL OR cout > 0",
    )

    op.alter_column("livraison_pdl", "cout", existing_type=sa.Float(), nullable=True)
    op.drop_constraint(
        op.f("ck_livraison_pdl_ck_livraison_pdl_cout_positif"),
        "livraison_pdl",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_livraison_pdl_ck_livraison_pdl_cout_positif"),
        "livraison_pdl",
        "cout IS NULL OR cout > 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_livraison_pdl_ck_livraison_pdl_cout_positif"),
        "livraison_pdl",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_livraison_pdl_ck_livraison_pdl_cout_positif"),
        "livraison_pdl",
        "cout > 0",
    )
    op.alter_column("livraison_pdl", "cout", existing_type=sa.Float(), nullable=False)

    op.drop_constraint(
        op.f("ck_consommation_pdl_cout_positif"), "consommation_pdl", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_cout_positif"),
        "consommation_pdl",
        "cout > 0",
    )
    op.alter_column(
        "consommation_pdl", "cout", existing_type=sa.Float(), nullable=False
    )
