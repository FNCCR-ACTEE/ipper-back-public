import uuid

from sqlalchemy import Column, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class AdminProposition(Base):
    """One « Proposer un administrateur » email queued for an address.

    A plain history row: who proposed which address for which OP, and when
    (``created_at``). The same address can be proposed any number of times,
    each send adds a row. No role is granted from it.
    """

    __tablename__ = "admin_proposition"
    __table_group__ = DiagramGroup.utilisateur
    __table_args__ = {
        "comment": (
            "Historique des courriels « Proposer un administrateur » : un membre "
            "d'un organisme propose une adresse électronique pour en devenir "
            "administrateur. Une ligne par courriel envoyé ; aucun rôle n'est "
            "accordé par cette table."
        )
    }

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la proposition (UUID).",
    )
    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme concerné (organisme_public.id).",
    )
    # NULL once the account of the proposer is deleted: the row is kept.
    proposed_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment=(
            "Utilisateur qui a fait la proposition (users.id) ; NULL si son compte "
            "a été supprimé."
        ),
    )
    email = Column(
        String(255),
        nullable=False,
        comment="Adresse électronique proposée. Donnée personnelle.",
    )

    proposed_by = relationship("User", foreign_keys=[proposed_by_id])
