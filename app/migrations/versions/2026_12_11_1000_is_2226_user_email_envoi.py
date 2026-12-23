"""send history of the once-per-account emails (adoption mails) #IS-2226

Revision ID: 2026_12_11_1000
Revises: 2026_12_03_1200
Create Date: 2026-12-11 10:00:00.000000+01:00

One row per (user, Brevo template) sent once in the life of an account: the
J+5, J+14 and inactivity emails of the daily adoption sweep. The unique
constraint is the guarantee that a template never goes twice to a user.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_11_1000"
down_revision: str | None = "2026_12_03_1200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_email_envoi",
        sa.Column(
            "id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
            comment="Identifiant technique de l'envoi (UUID).",
        ),
        sa.Column(
            "user_id",
            sa.UUID(),
            nullable=False,
            comment="Utilisateur destinataire (users.id).",
        ),
        sa.Column(
            "template_id",
            sa.Integer(),
            nullable=False,
            comment=(
                "Numéro du template Brevo envoyé (36, 37 ou 40 pour les mails "
                "d'adoption)."
            ),
        ),
        sa.Column(
            "sent_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="Date et heure d'acceptation de l'envoi par Brevo.",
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
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("user_email_envoi_user_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("user_email_envoi_pkey")),
        sa.UniqueConstraint(
            "user_id", "template_id", name="uq_user_email_envoi_user_template"
        ),
        comment=(
            "Historique des courriels envoyés une seule fois par compte (mails "
            "d'adoption J+5, J+14 et relance d'inactivité). Une ligne par "
            "utilisateur et par template Brevo : sa présence empêche un second "
            "envoi."
        ),
    )


def downgrade() -> None:
    op.drop_table("user_email_envoi")
