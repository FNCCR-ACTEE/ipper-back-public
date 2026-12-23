"""chore(db): drop legacy historique_modification table

Revision ID: 2026_03_30_1800
Revises: 2026_03_26_1215
Create Date: 2026-03-30 18:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_03_30_1800"
down_revision: str | None = "2026_03_26_1215"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index(
        op.f("ix_historique_modification_updated_by"),
        table_name="historique_modification",
    )
    op.drop_table("historique_modification")


def downgrade() -> None:
    op.create_table(
        "historique_modification",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), nullable=False, primary_key=True
        ),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("champ", sa.String(), nullable=False),
        sa.Column("table", sa.String(), nullable=False),
        sa.Column("cible_id", sa.String(), nullable=False),
        sa.Column("verifie", sa.Boolean(), default=False),
        sa.Column("old_value", sa.String(), nullable=True),
        sa.Column("new_value", sa.String(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("historique_modification_updated_by_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("historique_modification_pkey")),
    )
    op.create_index(
        op.f("ix_historique_modification_updated_by"),
        "historique_modification",
        ["updated_by"],
    )
