"""User View Filter model for storing user-specific filtered views."""

import uuid

from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class UserViewFilter(Base):
    """Model for storing user-specific filtered views of data.

    Allows users to save custom filter configurations with names and icons
    for quick access to frequently used filtered views within an organisation.

    Attributes:
        id: Unique identifier for the view filter
        name: Display name for the filter (max 100 characters)
        icon: Icon identifier for UI display (max 30 characters)
        user_id: UUID of the user who created this filter
        op_id: SIREN of the organisme public this filter belongs to
        filters: JSONB field storing filter configuration
        position: Display order chosen by the user (NULL = not ordered, listed last)
        is_hidden: Whether the user hid the view from the views bar
        user: Relationship to User model
    """

    __tablename__ = "user_view_filter"
    __table_group__ = DiagramGroup.utilisateur
    __table_args__ = (
        UniqueConstraint(
            "user_id", "op_id", "name", name="uq_user_view_filter_user_op_id_name"
        ),
        {
            "extend_existing": True,
            "comment": (
                "Vues filtrées enregistrées par un utilisateur sur un organisme "
                "(ex. « Sites sans adresse ») : un nom, une icône et un jeu de "
                "filtres réappliqué par l'interface. Nom unique par utilisateur et "
                "organisme."
            ),
        },
    )

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la vue (UUID).",
    )

    name = Column(
        String(100),
        nullable=False,
        comment="Nom de la vue, saisi par l'utilisateur.",
    )

    icon = Column(
        String(30),
        nullable=True,
        comment="Nom de l'icône affichée dans l'interface ; NULL = sans icône.",
    )

    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Utilisateur propriétaire de la vue (users.id).",
    )

    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme auquel la vue s'applique (organisme_public.id).",
    )

    filters = Column(
        JSONB,
        nullable=False,
        default={},
        comment=(
            "Filtres de la vue : objet champ → {operator, value} interprété par "
            "l'interface. Technique."
        ),
    )

    position = Column(
        Integer,
        nullable=True,
        comment=(
            "Rang d'affichage de la vue choisi par l'utilisateur (croissant) ; "
            "NULL = non ordonnée, affichée après les vues ordonnées, par nom."
        ),
    )

    is_hidden = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="Vrai si l'utilisateur a masqué la vue de sa barre de vues.",
    )

    # Relationships
    user = relationship("User", back_populates="filtered_views")
