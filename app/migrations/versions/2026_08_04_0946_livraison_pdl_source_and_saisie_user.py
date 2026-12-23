"""add source and saisie user fields to livraison_pdl

Adds the provenance of a delivery row (source, only 'manuelle' for now)
and the denormalized author/date of the entry (saisie_user_id,
saisie_user_name, saisie_at) on livraison_pdl, so list views never need
to read the audit log. The saisie_* fields are frozen at creation:
later edits do not overwrite the original author.

Existing rows are backfilled with source = 'manuelle' via the server
default (they were all manually entered); their saisie_* fields stay
NULL since the original author is unknown.

Revision ID: 2026_08_04_0946
Revises: 2026_08_05_1000
Create Date: 2026-08-04 09:46:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_08_04_0946"
down_revision: str | None = "2026_08_05_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "livraison_pdl",
        sa.Column(
            "source",
            sa.String(length=8),
            server_default="manuelle",
            nullable=False,
        ),
    )
    op.add_column(
        "livraison_pdl", sa.Column("saisie_user_id", sa.UUID(), nullable=True)
    )
    op.add_column(
        "livraison_pdl", sa.Column("saisie_user_name", sa.Text(), nullable=True)
    )
    op.add_column(
        "livraison_pdl",
        sa.Column("saisie_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_foreign_key(
        op.f("livraison_pdl_saisie_user_id_fkey"),
        "livraison_pdl",
        "users",
        ["saisie_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_check_constraint(
        op.f("ck_livraison_pdl_source_valide"),
        "livraison_pdl",
        "source IN ('manuelle')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_livraison_pdl_source_valide"),
        "livraison_pdl",
        type_="check",
    )
    op.drop_constraint(
        op.f("livraison_pdl_saisie_user_id_fkey"),
        "livraison_pdl",
        type_="foreignkey",
    )

    op.drop_column("livraison_pdl", "saisie_at")
    op.drop_column("livraison_pdl", "saisie_user_name")
    op.drop_column("livraison_pdl", "saisie_user_id")
    op.drop_column("livraison_pdl", "source")
