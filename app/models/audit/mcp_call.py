"""AuditMcpCall model: one row per tool call on the internal MCP server.

Journal « qui, quoi, quand » des appels MCP, écrit par le middleware du
serveur (``app/mcp/middleware.py``) quel que soit l'outil appelé.

Correlation:
- request_id : partagé avec les lignes audit_activity écrites pendant l'appel
- mcp_key_id : clé personnelle utilisée (révocable depuis /mcp-keys)
"""

import uuid

from sqlalchemy import Column, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class AuditMcpCall(Base):
    """Audit log of the MCP tool calls (who, which tool, which arguments, outcome)."""

    __tablename__ = "audit_mcp_call"
    __table_group__ = DiagramGroup.audit

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de l'appel (UUID).",
    )

    # Qui
    user_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Utilisateur au nom duquel le MCP a agi (NULL si clé non résolue)",
    )
    user_name = Column(
        String(255),
        nullable=True,
        comment="Nom de l'utilisateur au moment de l'appel (dénormalisé)",
    )
    mcp_key_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Clé MCP personnelle utilisée pour l'appel",
    )
    oauth_client_id = Column(
        Text,
        nullable=True,
        index=True,
        comment="Client OAuth (assistant) utilisé pour l'appel, cf. user_mcp_authorization",
    )

    # Quoi
    tool_name = Column(
        String(100),
        nullable=False,
        index=True,
        comment="Nom de l'outil MCP appelé",
    )
    arguments = Column(
        JSONB,
        nullable=True,
        comment="Arguments de l'appel (tronqués au-delà de 10 Ko)",
    )

    # Résultat
    status = Column(
        String(32),
        nullable=False,
        comment="Issue de l'appel: success, error, confirmation_requested",
    )
    error_message = Column(
        Text,
        nullable=True,
        comment="Message d'erreur renvoyé au client (si status = error)",
    )
    duration_ms = Column(
        Integer,
        nullable=False,
        comment="Durée de l'appel en millisecondes",
    )

    # Contexte
    protocol_version = Column(
        String(20),
        nullable=True,
        comment="Version du protocole MCP négociée avec le client",
    )
    request_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Corrélation avec les lignes audit_activity écrites pendant l'appel",
    )

    __table_args__ = (
        Index("ix_audit_mcp_call_created_at", "created_at"),
        {
            "comment": (
                "Journal des appels aux outils du serveur MCP d'IPPER (assistants "
                "IA) : qui a appelé quel outil, avec quels arguments, et le "
                "résultat."
            )
        },
    )

    def __repr__(self):
        return (
            f"<AuditMcpCall(id={self.id}, user_id={self.user_id}, "
            f"tool_name={self.tool_name}, status={self.status})>"
        )
