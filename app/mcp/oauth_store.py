"""Postgres backend of the key-value store of the MCP OAuth proxy.

FastMCP's ``OIDCProxy`` keeps all of its server-side state in a
``py-key-value-aio`` store: dynamically registered clients, pending
authorization transactions, authorization codes, the ``jti`` → provider
tokens mapping behind every access token it issues, refresh tokens, consent
CSRF tokens. Without a ``client_storage`` it writes an encrypted directory
inside the container, so every deployment forgets the connected assistants:
clients registered dynamically (Le Chat, Claude Desktop) even have to be
re-created by hand, since their registration is gone too.

:class:`PostgresKeyValueStore` keeps that state in ``mcp_oauth_kv`` instead,
through the application's own session factory, and
:func:`build_oauth_client_storage` wraps it in the same Fernet encryption as
FastMCP's default store, with the same key derivation from the JWT signing
key: a rotation of ``SECRET_KEY`` turns the old entries into cache misses, as
it did before, instead of errors. Several API replicas can share the table.

Expired entries are treated as absent, deleted when they are read, and purged
in bulk the first time the store is used by a process (:meth:`_setup`).
"""

from collections.abc import Callable
from datetime import UTC, datetime
import logging

from cryptography.fernet import Fernet
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from key_value.aio.protocols import AsyncKeyValue
from key_value.aio.stores.base import (
    BaseCullStore,
    BaseEnumerateKeysStore,
    ManagedEntry,
)
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import session_scope
from app.models.mcp_oauth_kv import McpOAuthKv


logger = logging.getLogger(__name__)

# Salt of FastMCP's default store (``OAuthProxy.__init__``): keeping it means the
# values are encrypted exactly as they were in the file store.
STORAGE_ENCRYPTION_SALT = "fastmcp-storage-encryption-key"


class PostgresKeyValueStore(BaseEnumerateKeysStore, BaseCullStore):
    """``py-key-value-aio`` store over the ``mcp_oauth_kv`` table.

    One short transaction per operation, opened with ``session_scope``: FastMCP
    calls the store outside any request-scoped session. ``session_factory``
    lets a test hand one over, as for the proxy itself.
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncSession] | None = None,
        default_collection: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        super().__init__(default_collection=default_collection, stable_api=True)

    async def _setup(self) -> None:
        """First use by this process: drop the entries that expired meanwhile."""
        await self._cull()

    async def _get_managed_entry(
        self, *, collection: str, key: str
    ) -> ManagedEntry | None:
        async with session_scope(self._session_factory) as session:
            row = await session.get(McpOAuthKv, (collection, key))
            if row is None:
                return None
            if row.expires_at is not None and row.expires_at <= datetime.now(UTC):
                await session.delete(row)
                await session.commit()
                return None
            return ManagedEntry(
                value=row.value,
                created_at=row.created_at,
                expires_at=row.expires_at,
            )

    async def _put_managed_entry(
        self, *, collection: str, key: str, managed_entry: ManagedEntry
    ) -> None:
        stmt = pg_insert(McpOAuthKv).values(
            collection=collection,
            key=key,
            value=dict(managed_entry.value),
            expires_at=managed_entry.expires_at,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[McpOAuthKv.collection, McpOAuthKv.key],
            set_={
                "value": stmt.excluded.value,
                "expires_at": stmt.excluded.expires_at,
                "updated_at": func.now(),
            },
        )
        async with session_scope(self._session_factory) as session:
            await session.execute(stmt)
            await session.commit()

    async def _delete_managed_entry(self, *, key: str, collection: str) -> bool:
        stmt = delete(McpOAuthKv).where(
            McpOAuthKv.collection == collection, McpOAuthKv.key == key
        )
        async with session_scope(self._session_factory) as session:
            result = await session.execute(stmt)
            await session.commit()
        return result.rowcount > 0

    async def _get_collection_keys(
        self, *, collection: str, limit: int | None = None
    ) -> list[str]:
        stmt = (
            select(McpOAuthKv.key)
            .where(
                McpOAuthKv.collection == collection,
                or_(
                    McpOAuthKv.expires_at.is_(None),
                    McpOAuthKv.expires_at > datetime.now(UTC),
                ),
            )
            .order_by(McpOAuthKv.key)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        async with session_scope(self._session_factory) as session:
            return list((await session.execute(stmt)).scalars())

    async def _cull(self) -> None:
        stmt = delete(McpOAuthKv).where(McpOAuthKv.expires_at <= datetime.now(UTC))
        async with session_scope(self._session_factory) as session:
            result = await session.execute(stmt)
            await session.commit()
        if result.rowcount:
            logger.info("MCP OAuth store: %d expired entries purged", result.rowcount)


def build_oauth_client_storage(
    *,
    jwt_signing_key: str,
    session_factory: Callable[[], AsyncSession] | None = None,
) -> AsyncKeyValue:
    """The ``client_storage`` of the proxy: Postgres rows, values encrypted.

    ``jwt_signing_key`` is the hex material handed to ``OIDCProxy``; the
    encryption key derives from it exactly as in FastMCP's default store.
    Undecryptable entries (key rotation) read as missing rather than failing.
    """
    encryption_key = derive_jwt_key(
        high_entropy_material=jwt_signing_key, salt=STORAGE_ENCRYPTION_SALT
    )
    return FernetEncryptionWrapper(
        key_value=PostgresKeyValueStore(session_factory=session_factory),
        fernet=Fernet(key=encryption_key),
        raise_on_decryption_error=False,
    )
