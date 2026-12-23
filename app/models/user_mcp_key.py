"""Personal key of an internal user for the MCP server.

The person-side analogue of :class:`~app.models.partner.Partner`: a hashed,
revocable credential, but one that *represents a user* rather than a third
party. The MCP server resolves the key to its ``User`` and acts with that
user's roles, so the key carries no scope of its own.

Status is derived, not stored: a key is active iff ``revoked_at IS NULL AND
(expires_at IS NULL OR expires_at > now())``.
"""

import uuid

from sqlalchemy import Column, DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class UserMcpKey(Base):
    __tablename__ = "user_mcp_key"
    __table_group__ = DiagramGroup.utilisateur
    __table_args__ = {
        "comment": (
            "Clés personnelles d'accès au serveur MCP d'IPPER (assistants IA) : "
            "une clé agit au nom de son utilisateur, avec ses rôles. Une clé est "
            "active si revoked_at est NULL et expires_at NULL ou futur."
        )
    }

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la clé (UUID).",
    )
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Utilisateur propriétaire de la clé (users.id).",
    )
    name = Column(Text, nullable=False, comment="Nom donné à la clé par l'utilisateur.")
    # Public, non-secret prefix shown in lists (e.g. "ipper_mcp_develop_a1b2c3d4").
    key_prefix = Column(
        String(64),
        nullable=False,
        index=True,
        comment="Début public de la clé, affiché dans les listes (non secret).",
    )
    # SHA-256 hex digest of the full key — the only persisted credential.
    key_hash = Column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
        comment=(
            "Empreinte SHA-256 de la clé complète. Technique, sensible : ne pas "
            "exporter."
        ),
    )

    revoked_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Utilisateur qui a révoqué la clé (users.id).",
    )

    expires_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date d'expiration de la clé ; NULL = sans expiration.",
    )
    revoked_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date de révocation de la clé ; NULL = non révoquée.",
    )
    last_used_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date de dernière utilisation de la clé, à la minute près ; NULL = "
            "jamais utilisée."
        ),
    )

    user = relationship("User", foreign_keys=[user_id], back_populates="mcp_keys")
    revoked_by_user = relationship("User", foreign_keys=[revoked_by_user_id])

    def __repr__(self):
        return f"<UserMcpKey(id={self.id}, user_id={self.user_id}, prefix={self.key_prefix})>"
