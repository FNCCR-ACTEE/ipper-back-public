"""Send history of the once-per-account transactional emails."""

import uuid

import sqlalchemy as sa
from sqlalchemy import Column, DateTime, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class UserEmailEnvoi(Base):
    """One row per (user, Brevo template) email sent once in the account's life.

    Written by the adoption emails sweep (``app.services.adoption_email``) as
    soon as Brevo accepted the send. The unique constraint is what guarantees
    that a template never goes twice to the same user, whatever the number of
    runs: the eligibility queries leave out the users already holding a row.

    Attributes:
        user_id: UUID of the recipient
        template_id: Brevo template number (see ``app.constants.email``)
        sent_at: when Brevo accepted the send
    """

    __tablename__ = "user_email_envoi"
    __table_group__ = DiagramGroup.utilisateur
    __table_args__ = (
        UniqueConstraint(
            "user_id", "template_id", name="uq_user_email_envoi_user_template"
        ),
        {
            "comment": (
                "Historique des courriels envoyés une seule fois par compte (mails "
                "d'adoption J+5, J+14 et relance d'inactivité). Une ligne par "
                "utilisateur et par template Brevo : sa présence empêche un second "
                "envoi."
            )
        },
    )

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa.func.gen_random_uuid(),
        nullable=False,
        comment="Identifiant technique de l'envoi (UUID).",
    )
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        comment="Utilisateur destinataire (users.id).",
    )
    template_id = Column(
        Integer,
        nullable=False,
        comment=(
            "Numéro du template Brevo envoyé (36, 37 ou 40 pour les mails d'adoption)."
        ),
    )
    sent_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
        comment="Date et heure d'acceptation de l'envoi par Brevo.",
    )
