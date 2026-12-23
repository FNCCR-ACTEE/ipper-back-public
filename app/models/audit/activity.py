"""AuditActivity model for business-level audit logging.

Actions métier lisibles par un humain.
Stocke les opérations CRUD explicitement loggées dans les services.

Example: "Hamza a passé le statut HPE du bâtiment 'École Ferry' de 'en cours' à 'validé'"

Correlation:
- request_id : Lien avec audit_http_log et audit_sql_log
- op_id : Filtrage multi-tenant par organisme public
"""

import uuid

from sqlalchemy import Column, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class AuditActivity(Base):
    """Business-level audit log for human-readable actions.

    Explicitly logged CRUD operations from services with rich context and description.
    """

    __tablename__ = "audit_activity"
    __table_group__ = DiagramGroup.audit

    # PK
    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de l'action (UUID).",
    )

    # Qui
    user_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Utilisateur qui a effectué l'action (NULL = action système)",
    )
    user_name = Column(
        String(255),
        nullable=True,
        comment="Nom de l'utilisateur au moment de l'action (dénormalisé)",
    )
    source = Column(
        String(20),
        nullable=True,
        comment="Canal de l'action: ui, mcp, partner, system (NULL = inconnu)",
    )

    # Quoi
    action = Column(
        String(20),
        nullable=False,
        comment="Type d'action: CREATE, UPDATE, DELETE, STATUS_CHANGE, etc.",
    )
    entity_type = Column(
        String(50),
        nullable=False,
        comment="Type d'entité: batiment, pdl, site_inventaire, etc.",
    )
    entity_id = Column(
        UUID(as_uuid=True),
        nullable=False,
        comment="UUID de l'entité concernée",
    )
    entity_name = Column(
        String(255),
        nullable=True,
        comment="Nom lisible de l'entité au moment de l'action (dénormalisé)",
    )
    description = Column(
        Text,
        nullable=False,
        comment="Message lisible en français décrivant l'action",
    )

    # Parent hiérarchique (ex: site parent d'un bâtiment, ou site rattaché à un
    # event LINK/UNLINK de PDL). Dénormalisé pour permettre l'agrégation par site
    # sans requête supplémentaire. Scalaire : un event a au plus un parent site.
    parent_entity_type = Column(
        String(50),
        nullable=True,
        comment="Type de l'entité parente (ex: 'site' pour un bâtiment)",
    )
    parent_entity_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        comment="UUID de l'entité parente (permet l'agrégation par site)",
    )
    parent_entity_name = Column(
        String(255),
        nullable=True,
        comment="Nom lisible de l'entité parente au moment de l'action",
    )

    # Détails techniques (optionnel)
    old_values = Column(
        JSONB,
        nullable=True,
        comment="Valeurs avant modification (JSON)",
    )
    new_values = Column(
        JSONB,
        nullable=True,
        comment="Valeurs après modification (JSON)",
    )
    reason = Column(
        Text,
        nullable=True,
        comment="Motif saisi par l'utilisateur (ex: raison de suppression)",
    )

    # Contexte
    request_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Corrélation avec audit_http_log et audit_sql_log",
    )
    op_id = Column(
        String(9),
        nullable=True,
        index=True,
        comment="SIREN de l'organisme public concerné (filtrage multi-tenant)",
    )
    op_name = Column(
        String(255),
        nullable=True,
        comment="Nom de l'organisme au moment de l'action (dénormalisé)",
    )

    # Indexes composites
    __table_args__ = (
        # Period range scans of the partner usage statistics
        Index("ix_audit_activity_created_at", "created_at"),
        Index(
            "ix_audit_activity_entity",
            "entity_type",
            "entity_id",
            postgresql_using="btree",
        ),
        Index(
            "ix_audit_activity_parent",
            "parent_entity_type",
            "parent_entity_id",
            postgresql_using="btree",
        ),
        {
            "comment": (
                "Piste d'audit métier : une ligne par action enregistrée par "
                "l'application (création, modification, suppression d'un site, "
                "d'un PDL, d'un rôle…), avec son auteur, l'objet concerné et une "
                "description lisible. Jamais purgée."
            )
        },
    )

    def __repr__(self):
        return (
            f"<AuditActivity(id={self.id}, user_id={self.user_id}, "
            f"action={self.action}, entity_type={self.entity_type})>"
        )
