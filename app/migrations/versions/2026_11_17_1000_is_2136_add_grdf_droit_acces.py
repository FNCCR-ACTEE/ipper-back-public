"""add grdf_droit_acces (GRDF ADICT access rights per PCE) #IS-2136

Revision ID: 2026_11_17_1000
Revises: 2026_11_16_1000
Create Date: 2026-11-17 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_11_17_1000"
down_revision: str | None = "2026_11_16_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "grdf_droit_acces",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("pdl_id", sa.UUID(), nullable=False),
        sa.Column("consentement_id", sa.UUID(), nullable=False),
        sa.Column(
            "id_droit_acces",
            sa.String(length=36),
            nullable=True,
            comment="Identifiant du droit chez GRDF (NULL si la déclaration a échoué)",
        ),
        sa.Column(
            "etat",
            sa.String(length=16),
            nullable=True,
            comment="Etat GRDF du droit (NULL si la déclaration n'a pas abouti)",
        ),
        sa.Column("role_tiers", sa.String(length=32), nullable=True),
        sa.Column(
            "code_postal",
            sa.String(length=5),
            nullable=True,
            comment="Code postal du PCE envoyé à GRDF",
        ),
        sa.Column("statut_controle_preuve", sa.String(length=32), nullable=True),
        sa.Column("date_limite_transmission_preuve", sa.Date(), nullable=True),
        sa.Column("preuve_transmise_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("date_debut", sa.Date(), nullable=True),
        sa.Column("date_fin", sa.Date(), nullable=True),
        sa.Column("date_debut_perimetre_conso", sa.Date(), nullable=True),
        sa.Column("date_fin_perimetre_conso", sa.Date(), nullable=True),
        sa.Column("a_perimetre_contractuelles", sa.Boolean(), nullable=True),
        sa.Column("a_perimetre_techniques", sa.Boolean(), nullable=True),
        sa.Column("a_perimetre_informatives", sa.Boolean(), nullable=True),
        sa.Column("a_perimetre_publiees", sa.Boolean(), nullable=True),
        sa.Column(
            "last_code_statut",
            sa.String(length=10),
            nullable=True,
            comment="Dernier code de traitement GRDF",
        ),
        sa.Column(
            "last_message",
            sa.Text(),
            nullable=True,
            comment="Dernier message de traitement GRDF",
        ),
        sa.Column("source_revocation", sa.String(length=64), nullable=True),
        sa.Column("source_obsolescence", sa.String(length=64), nullable=True),
        sa.Column("source_refus", sa.String(length=64), nullable=True),
        sa.Column("declared_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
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
            ["consentement_id"],
            ["consentement_collecte.id"],
            name=op.f("grdf_droit_acces_consentement_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["pdl_id"],
            ["pdl.id"],
            name=op.f("grdf_droit_acces_pdl_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("grdf_droit_acces_pkey")),
    )
    op.create_index(
        op.f("ix_grdf_droit_acces_consentement_id"),
        "grdf_droit_acces",
        ["consentement_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_grdf_droit_acces_id_droit_acces"),
        "grdf_droit_acces",
        ["id_droit_acces"],
        unique=False,
    )
    op.create_index(
        op.f("ix_grdf_droit_acces_pdl_id"), "grdf_droit_acces", ["pdl_id"], unique=False
    )
    op.create_index(
        "uq_grdf_droit_acces_pdl_non_terminal",
        "grdf_droit_acces",
        ["pdl_id"],
        unique=True,
        postgresql_where=sa.text("etat IN ('a_reverifier', 'a_valider', 'active')"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_grdf_droit_acces_pdl_non_terminal",
        table_name="grdf_droit_acces",
        postgresql_where=sa.text("etat IN ('a_reverifier', 'a_valider', 'active')"),
    )
    op.drop_index(op.f("ix_grdf_droit_acces_pdl_id"), table_name="grdf_droit_acces")
    op.drop_index(
        op.f("ix_grdf_droit_acces_id_droit_acces"), table_name="grdf_droit_acces"
    )
    op.drop_index(
        op.f("ix_grdf_droit_acces_consentement_id"), table_name="grdf_droit_acces"
    )
    op.drop_table("grdf_droit_acces")
