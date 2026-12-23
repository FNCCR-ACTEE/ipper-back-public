"""User-OP favorite association model."""

from sqlalchemy import Column, ForeignKey, PrimaryKeyConstraint, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class UserOpFavorite(Base):
    """Association table for user favorite organizations.

    Creates a many-to-many relationship between users and organismes publics,
    allowing users to maintain a list of favorite organizations.

    Attributes:
        user_id: UUID of the user
        op_id: SIREN of the organisme public
        user: Relationship to User model
        organisme_public: Relationship to OrganismePublic model
    """

    __tablename__ = "user_op_favorite"
    __table_group__ = DiagramGroup.utilisateur
    __table_args__ = (
        PrimaryKeyConstraint("user_id", "op_id"),
        {
            "extend_existing": True,
            "comment": (
                "Organismes mis en favori par chaque utilisateur, pour y accéder "
                "rapidement dans l'interface : une ligne par (utilisateur, "
                "organisme)."
            ),
        },
    )

    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Utilisateur concerné (users.id).",
    )

    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme mis en favori (organisme_public.id).",
    )

    # Relationships
    user = relationship("User", back_populates="favorite_ops")
    organisme_public = relationship("OrganismePublic", back_populates="user_favorites")
