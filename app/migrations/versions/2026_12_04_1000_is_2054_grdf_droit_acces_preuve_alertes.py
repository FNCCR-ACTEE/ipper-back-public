"""add the proof alerts already sent to grdf_droit_acces #IS-2054

Revision ID: 2026_12_04_1000
Revises: 2026_12_03_1200
Create Date: 2026-12-04 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_12_04_1000"
down_revision: str | None = "2026_12_03_1200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "grdf_droit_acces",
        sa.Column(
            "preuve_alertes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            comment=(
                "Alertes de preuve déjà envoyées au CSM pour le contrôle en cours "
                "(motif -> horodatage) ; vidé quand le contrôle se referme"
            ),
        ),
    )


def downgrade() -> None:
    op.drop_column("grdf_droit_acces", "preuve_alertes")
