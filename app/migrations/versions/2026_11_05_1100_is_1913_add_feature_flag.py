"""add feature_flag (front feature flags managed from the admin) #IS-1913

Revision ID: 2026_11_05_1100
Revises: 2026_11_04_1500
Create Date: 2026-11-05 11:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_11_05_1100"
down_revision: str | None = "2026_11_04_1500"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "feature_flag",
        sa.Column(
            "name",
            sa.String(length=64),
            nullable=False,
            comment="Identifiant du flag, partagé avec le front (camelCase)",
        ),
        sa.Column(
            "is_enabled",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
            comment="Feature active pour tous les utilisateurs de l'environnement",
        ),
        sa.Column(
            "updated_by_name",
            sa.Text(),
            nullable=True,
            comment="Nom de l'administrateur ayant basculé le flag en dernier",
        ),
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
        sa.CheckConstraint(
            "name ~ '^[A-Za-z0-9_]{1,64}$'", name="ck_feature_flag_name_format"
        ),
        sa.PrimaryKeyConstraint("name", name="feature_flag_pkey"),
    )


def downgrade() -> None:
    op.drop_table("feature_flag")
