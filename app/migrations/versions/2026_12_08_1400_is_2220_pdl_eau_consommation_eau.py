"""feat(pdl): add the water meter PDL type and its annual consumptions #IS-2220

Adds the two water tables, in one revision.

``pdl_eau`` is the joined-inheritance table of the ``eau`` PDL class: the
water operator entered by the user, nothing else. A water meter is otherwise
an ordinary PDL row (identifier, internal identifier, description, position,
distribution over sites), with ``energy_class`` and ``type_energie`` set to
``eau`` and its unit fixed to m³.

``consommation_eau`` holds one row per water meter and calendar year, with a
single volume in m³. A year without a row is a year not entered yet, never a
zero consumption.

No existing row is touched.

Revision ID: 2026_12_08_1400
Revises: 2026_12_07_1000
Create Date: 2026-12-08 14:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_08_1400"
down_revision: str | None = "2026_12_07_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pdl_eau",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("distributeur_eau", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(
            ["id"], ["pdl.id"], name=op.f("pdl_eau_id_fkey"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pdl_eau_pkey")),
    )
    op.create_table(
        "consommation_eau",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("pdl_id", sa.UUID(), nullable=False),
        sa.Column("annee", sa.Integer(), nullable=False),
        sa.Column("volume", sa.Float(), nullable=False),
        sa.Column("saisie_user_id", sa.UUID(), nullable=True),
        sa.Column("saisie_user_name", sa.Text(), nullable=True),
        sa.Column("saisie_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint("annee >= 2020", name=op.f("ck_consommation_eau_annee_min")),
        sa.CheckConstraint(
            "volume >= 0", name=op.f("ck_consommation_eau_volume_positif")
        ),
        sa.ForeignKeyConstraint(
            ["pdl_id"],
            ["pdl.id"],
            name=op.f("consommation_eau_pdl_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["saisie_user_id"],
            ["users.id"],
            name=op.f("consommation_eau_saisie_user_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("consommation_eau_pkey")),
        sa.UniqueConstraint(
            "pdl_id", "annee", name=op.f("uq_consommation_eau_pdl_id_annee")
        ),
    )
    op.create_index(
        op.f("ix_consommation_eau_pdl_id"),
        "consommation_eau",
        ["pdl_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_consommation_eau_pdl_id"), table_name="consommation_eau")
    op.drop_table("consommation_eau")
    # A water meter also carries a row in the inherited `pdl` table, and the
    # cascade runs from the parent to the child only: dropping `pdl_eau` alone
    # would strand every water row in `pdl`, with an energy class no mapper
    # answers for any more. Every other foreign key to `pdl.id` cascades.
    op.execute(sa.text("DELETE FROM pdl WHERE energy_class = 'eau'"))
    op.drop_table("pdl_eau")
