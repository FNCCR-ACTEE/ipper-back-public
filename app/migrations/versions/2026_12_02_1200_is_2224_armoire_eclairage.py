"""add public lighting armoires (armoire_eclairage) and the PDL attachment type #IS-2224

Revision ID: 2026_12_02_1200
Revises: 2026_11_27_1100
Create Date: 2026-12-02 12:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_02_1200"
down_revision: str | None = "2026_11_27_1100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "armoire_eclairage",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("op_id", sa.String(length=9), nullable=False),
        sa.Column("nom", sa.Text(), nullable=True),
        sa.Column("adresse_principale_id", sa.String(length=30), nullable=True),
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
            "nom IS NOT NULL OR adresse_principale_id IS NOT NULL",
            name=op.f("ck_armoire_eclairage_nom_ou_adresse"),
        ),
        sa.ForeignKeyConstraint(
            ["adresse_principale_id"],
            ["adresse.cle_interop_ban"],
            name=op.f("armoire_eclairage_adresse_principale_id_fkey"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["op_id"],
            ["organisme_public.id"],
            name=op.f("armoire_eclairage_op_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("armoire_eclairage_pkey")),
    )
    op.create_index(
        op.f("ix_armoire_eclairage_adresse_principale_id"),
        "armoire_eclairage",
        ["adresse_principale_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_armoire_eclairage_op_id"), "armoire_eclairage", ["op_id"], unique=False
    )
    op.add_column(
        "pdl",
        sa.Column(
            "type_rattachement",
            sa.String(length=32),
            server_default="sites_batiments",
            nullable=False,
        ),
    )
    op.add_column("pdl", sa.Column("armoire_id", sa.UUID(), nullable=True))
    op.create_index(
        op.f("ix_pdl_type_rattachement"), "pdl", ["type_rattachement"], unique=False
    )
    op.create_unique_constraint(op.f("pdl_armoire_id_key"), "pdl", ["armoire_id"])
    op.create_foreign_key(
        op.f("pdl_armoire_id_fkey"),
        "pdl",
        "armoire_eclairage",
        ["armoire_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("pdl_armoire_id_fkey"), "pdl", type_="foreignkey")
    op.drop_constraint(op.f("pdl_armoire_id_key"), "pdl", type_="unique")
    op.drop_index(op.f("ix_pdl_type_rattachement"), table_name="pdl")
    op.drop_column("pdl", "armoire_id")
    op.drop_column("pdl", "type_rattachement")
    op.drop_index(op.f("ix_armoire_eclairage_op_id"), table_name="armoire_eclairage")
    op.drop_index(
        op.f("ix_armoire_eclairage_adresse_principale_id"),
        table_name="armoire_eclairage",
    )
    op.drop_table("armoire_eclairage")
