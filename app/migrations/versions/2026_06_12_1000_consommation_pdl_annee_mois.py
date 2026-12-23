"""switch consommation_pdl to annee/mois model #is-1337

Replaces the date_debut/date_fin date range with annee + mois columns,
adds a unique constraint on (pdl_id, annee, mois) to prevent duplicate
monthly entries, and wipes existing data (confirmed disposable).

Revision ID: 2026_06_12_1000
Revises: 2026_06_11_0900
Create Date: 2026-06-12 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_06_12_1000"
down_revision: str | None = "2026_06_11_0900"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing data is disposable per IS-1337 (no conversion needed)
    op.execute("DELETE FROM consommation_pdl")

    op.drop_index(
        "ix_consommation_pdl_pdl_id_date_debut", table_name="consommation_pdl"
    )
    op.drop_index("ix_consommation_pdl_date_debut", table_name="consommation_pdl")
    op.drop_constraint(
        op.f("ck_consommation_pdl_dates_coherentes"),
        "consommation_pdl",
        type_="check",
    )
    op.drop_column("consommation_pdl", "date_fin")
    op.drop_column("consommation_pdl", "date_debut")

    op.add_column("consommation_pdl", sa.Column("annee", sa.Integer(), nullable=False))
    op.add_column("consommation_pdl", sa.Column("mois", sa.Integer(), nullable=False))

    op.create_check_constraint(
        op.f("ck_consommation_pdl_annee_min"), "consommation_pdl", "annee >= 2020"
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_mois_valide"),
        "consommation_pdl",
        "mois BETWEEN 1 AND 12",
    )
    op.create_unique_constraint(
        "uq_consommation_pdl_pdl_id_annee_mois",
        "consommation_pdl",
        ["pdl_id", "annee", "mois"],
    )


def downgrade() -> None:
    op.execute("DELETE FROM consommation_pdl")

    op.drop_constraint(
        op.f("uq_consommation_pdl_pdl_id_annee_mois"),
        "consommation_pdl",
        type_="unique",
    )
    op.drop_constraint(
        op.f("ck_consommation_pdl_mois_valide"), "consommation_pdl", type_="check"
    )
    op.drop_constraint(
        op.f("ck_consommation_pdl_annee_min"), "consommation_pdl", type_="check"
    )
    op.drop_column("consommation_pdl", "mois")
    op.drop_column("consommation_pdl", "annee")

    op.add_column(
        "consommation_pdl", sa.Column("date_debut", sa.Date(), nullable=False)
    )
    op.add_column("consommation_pdl", sa.Column("date_fin", sa.Date(), nullable=False))
    op.create_check_constraint(
        op.f("ck_consommation_pdl_dates_coherentes"),
        "consommation_pdl",
        "date_fin >= date_debut",
    )
    op.create_index(
        "ix_consommation_pdl_date_debut",
        "consommation_pdl",
        ["date_debut"],
        unique=False,
    )
    op.create_index(
        "ix_consommation_pdl_pdl_id_date_debut",
        "consommation_pdl",
        ["pdl_id", sa.literal_column("date_debut DESC")],
        unique=False,
    )
