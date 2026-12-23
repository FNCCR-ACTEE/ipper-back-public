"""add GRDF technical and contractual data columns to pdl_gaznaturel #IS-2052

Revision ID: 2026_11_24_1000
Revises: 2026_11_23_1000
Create Date: 2026-11-24 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_11_24_1000"
down_revision: str | None = "2026_11_23_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "pdl_gaznaturel",
        sa.Column(
            "frequence_releve",
            sa.String(length=2),
            nullable=True,
            comment="Fréquence de relève GRDF (6M, 1M, MM, JJ)",
        ),
    )
    op.add_column(
        "pdl_gaznaturel",
        sa.Column(
            "date_mes",
            sa.Date(),
            nullable=True,
            comment="Date de mise en service connue de GRDF",
        ),
    )
    op.add_column(
        "pdl_gaznaturel",
        sa.Column("matricule_compteur", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "pdl_gaznaturel",
        sa.Column(
            "donnees_ct_synced_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="Dernière synchro des données contractuelles et techniques GRDF",
        ),
    )
    op.create_check_constraint(
        op.f("ck_pdl_gaznaturel_frequence_releve_valide"),
        "pdl_gaznaturel",
        "frequence_releve IN ('6M', '1M', 'MM', 'JJ')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_pdl_gaznaturel_frequence_releve_valide"),
        "pdl_gaznaturel",
        type_="check",
    )
    op.drop_column("pdl_gaznaturel", "donnees_ct_synced_at")
    op.drop_column("pdl_gaznaturel", "matricule_compteur")
    op.drop_column("pdl_gaznaturel", "date_mes")
    op.drop_column("pdl_gaznaturel", "frequence_releve")
