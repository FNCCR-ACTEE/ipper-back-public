"""add position and is_hidden to user_view_filter

Revision ID: 2026_12_14_1150
Revises: 2026_12_11_1700
Create Date: 2026-12-14 11:50:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_14_1150"
down_revision: str | None = "2026_12_11_1700"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_view_filter",
        sa.Column(
            "position",
            sa.Integer(),
            nullable=True,
            comment=(
                "Rang d'affichage de la vue choisi par l'utilisateur (croissant) ; "
                "NULL = non ordonnée, affichée après les vues ordonnées, par nom."
            ),
        ),
    )
    # The server default makes every existing view visible.
    op.add_column(
        "user_view_filter",
        sa.Column(
            "is_hidden",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
            comment="Vrai si l'utilisateur a masqué la vue de sa barre de vues.",
        ),
    )


def downgrade() -> None:
    op.drop_column("user_view_filter", "is_hidden")
    op.drop_column("user_view_filter", "position")
