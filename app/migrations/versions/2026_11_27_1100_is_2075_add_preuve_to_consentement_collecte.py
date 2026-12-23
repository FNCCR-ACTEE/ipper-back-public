"""add the frozen proof of the grant to consentement_collecte #IS-2075

Revision ID: 2026_11_27_1100
Revises: 2026_11_27_1000
Create Date: 2026-11-27 11:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_11_27_1100"
down_revision: str | None = "2026_11_27_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "consentement_collecte",
        sa.Column(
            "preuve",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            comment="Trace figée du consentement à la signature (preuve, jamais modifiée)",
        ),
    )


def downgrade() -> None:
    op.drop_column("consentement_collecte", "preuve")
