"""Server-side state of the MCP OAuth proxy, one row per key-value entry.

FastMCP's ``OIDCProxy`` keeps its own state in a key-value store
(``py-key-value-aio``): dynamically registered clients, pending authorization
transactions, authorization codes, the mapping from the ``jti`` of an issued
token to the ProConnect tokens it stands for, refresh tokens, consent CSRF
tokens. Its default store is a directory inside the container, lost at every
restart. This table is the Postgres backend behind
:class:`app.mcp.oauth_store.PostgresKeyValueStore`, so that the assistants
stay connected across deployments and that several API replicas share it.

The proxy encrypts every value (Fernet, key derived from ``SECRET_KEY``) before
it reaches the store: ``value`` holds the opaque payload of that wrapper, never
a token in clear. Collections and keys are FastMCP's own identifiers, and the
keys include authorization codes and token ids: the table is excluded from
``audit_sql_log`` (``app/db/audit.py``).
"""

from sqlalchemy import Column, DateTime, Index, String
from sqlalchemy.dialects.postgresql import JSONB

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


MCP_OAUTH_KV_COLLECTION_MAX_LENGTH = 128
MCP_OAUTH_KV_KEY_MAX_LENGTH = 512


class McpOAuthKv(Base):
    """One entry of the MCP OAuth proxy store.

    Attributes:
        collection: FastMCP collection (``mcp-upstream-tokens``...)
        key: entry key within the collection (client id, ``jti``, token hash...)
        value: encrypted payload as handed by the proxy's encryption wrapper
        expires_at: when the entry stops being valid; ``NULL`` never expires
    """

    __tablename__ = "mcp_oauth_kv"
    __table_group__ = DiagramGroup.utilisateur
    __table_args__ = (
        Index("ix_mcp_oauth_kv_expires_at", "expires_at"),
        {
            "comment": (
                "État interne du serveur OAuth du serveur MCP (clients "
                "enregistrés, codes et jetons, chiffrés), sous forme clé-valeur. "
                "Technique, sensible : ne pas exporter."
            )
        },
    )

    collection = Column(
        String(MCP_OAUTH_KV_COLLECTION_MAX_LENGTH),
        primary_key=True,
        comment="Collection FastMCP (clients, transactions, jetons...)",
    )
    key = Column(
        String(MCP_OAUTH_KV_KEY_MAX_LENGTH),
        primary_key=True,
        comment="Clé de l'entrée dans la collection",
    )
    value = Column(
        JSONB,
        nullable=False,
        comment="Valeur chiffrée (Fernet) telle que fournie par le proxy OAuth",
    )
    expires_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Expiration de l'entrée, NULL si permanente",
    )

    def __repr__(self):
        return f"<McpOAuthKv(collection={self.collection}, key={self.key})>"
