"""OAuth authorization given by a user to an MCP client (an assistant).

Written when the user authorizes a client (Claude Code, Claude, Le Chat...)
on the consent page of the MCP OAuth server: one row per (user, OAuth
client). It is the durable, user-facing side of the authorization, next to
the short-lived tokens the OAuth server keeps in its own store: the admin
page lists these rows and revokes them, after which the tokens of the client
are refused on the next call and can no longer be refreshed. Authorizing a
revoked client again reuses the row (the revocation is lifted).

``scopes`` are the scopes granted to the client (``lecture``, ``ecriture``):
what the assistant may attempt on behalf of the account, never the rights of
the account itself.

Status is derived, not stored: an authorization is active iff ``revoked_at IS NULL``.
A revocation outlives the next authorization of the same client: ``reauthorized_at``
refuses every token issued before it.
"""

import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY, TEXT, UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class UserMcpAuthorization(Base):
    __tablename__ = "user_mcp_authorization"
    __table_group__ = DiagramGroup.utilisateur

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de l'autorisation (UUID).",
    )
    # Indexed by the unique constraint (user_id, client_id) below.
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        comment="Utilisateur qui a donné l'autorisation (users.id).",
    )
    # OAuth client_id as registered on the MCP server: the metadata URL of a
    # CIMD client (``https://claude.ai/oauth/...``), a random id otherwise.
    client_id = Column(
        Text,
        nullable=False,
        index=True,
        comment=(
            "Identifiant OAuth de l'assistant autorisé (URL de métadonnées ou "
            "identifiant aléatoire). Technique."
        ),
    )
    # Name the client declared at registration (``Claude Code``, ``Claude``...).
    client_name = Column(
        Text,
        nullable=True,
        comment=(
            "Nom déclaré par l'assistant (ex. Claude Code, Le Chat) ; NULL s'il "
            "n'en déclare pas."
        ),
    )
    # Dialect type inside the array so that ``alembic check`` compares it as reflected.
    scopes = Column(
        ARRAY(TEXT),
        nullable=False,
        comment=(
            "Portées accordées à l'assistant (lecture, ecriture) : ce qu'il peut "
            "tenter au nom du compte, dans la limite des rôles de l'utilisateur."
        ),
    )

    revoked_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Utilisateur qui a révoqué l'autorisation (users.id).",
    )

    last_authorized_at = Column(
        DateTime(timezone=True),
        nullable=False,
        comment="Date de la dernière autorisation donnée à cet assistant.",
    )
    last_used_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date de dernière utilisation par l'assistant, à la minute près ; "
            "NULL = jamais utilisé."
        ),
    )
    revoked_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date de révocation de l'autorisation ; NULL = active.",
    )
    # Set when the client is authorized again after a revocation: the tokens
    # issued before (a leaked refresh token, say) stay refused.
    reauthorized_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date à laquelle l'assistant a été autorisé de nouveau après une "
            "révocation ; NULL s'il n'a jamais été révoqué puis réautorisé."
        ),
    )

    user = relationship(
        "User", foreign_keys=[user_id], back_populates="mcp_authorizations"
    )
    revoked_by_user = relationship("User", foreign_keys=[revoked_by_user_id])

    __table_args__ = (
        UniqueConstraint(
            "user_id", "client_id", name="user_mcp_authorization_user_id_client_id_key"
        ),
        {
            "comment": (
                "Autorisations OAuth données par un utilisateur à un assistant IA "
                "(Claude, Le Chat…) pour utiliser le serveur MCP d'IPPER en son "
                "nom : une ligne par (utilisateur, assistant). Active si "
                "revoked_at est NULL."
            )
        },
    )

    def __repr__(self):
        return (
            f"<UserMcpAuthorization(id={self.id}, user_id={self.user_id}, "
            f"client_id={self.client_id})>"
        )
