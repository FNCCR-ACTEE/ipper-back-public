"""is-2005 add import hors plateforme on declaration_op_enfant

Revision ID: 2026_10_21_1651
Revises: 2026_10_21_1005
Create Date: 2026-10-21 16:51:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_10_21_1651"
down_revision: str | None = "2026_10_21_1005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Traceability of a SIREN file imported by the IPPER team on behalf of an OP
    # (source import_ipper_hors_plateforme, IS-2005): sender, free comment, file
    # name and the result of the file check. NULL for the other sources, so the
    # existing rows are left untouched.
    op.add_column(
        "declaration_op_enfant", sa.Column("expediteur", sa.Text(), nullable=True)
    )
    op.add_column(
        "declaration_op_enfant", sa.Column("commentaire", sa.Text(), nullable=True)
    )
    op.add_column(
        "declaration_op_enfant", sa.Column("fichier_nom", sa.Text(), nullable=True)
    )
    op.add_column(
        "declaration_op_enfant",
        sa.Column(
            "controle_fichier", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
    )


def downgrade() -> None:
    op.drop_column("declaration_op_enfant", "controle_fichier")
    op.drop_column("declaration_op_enfant", "fichier_nom")
    op.drop_column("declaration_op_enfant", "commentaire")
    op.drop_column("declaration_op_enfant", "expediteur")
