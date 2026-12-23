"""The Postgres store of the OAuth proxy, with the database simulated."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
import pytest

from app.mcp.oauth_store import PostgresKeyValueStore, build_oauth_client_storage


JWT_SIGNING_KEY = "a" * 64
OTHER_JWT_SIGNING_KEY = "b" * 64


def _session_factory(session: AsyncMock):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


def _row(expires_at: datetime | None) -> SimpleNamespace:
    return SimpleNamespace(
        value={"__encrypted_data__": "..."},
        created_at=datetime(2026, 11, 16, 9, 0, tzinfo=UTC),
        expires_at=expires_at,
    )


def test_storage_is_an_encrypted_postgres_store():
    # GIVEN the JWT signing material of the proxy
    # WHEN the client storage is built
    storage = build_oauth_client_storage(jwt_signing_key=JWT_SIGNING_KEY)

    # THEN it encrypts the values of a Postgres store and tolerates a key
    # rotation (undecryptable entries read as missing)
    assert isinstance(storage, FernetEncryptionWrapper)
    assert isinstance(storage.key_value, PostgresKeyValueStore)
    assert storage.raise_on_decryption_error is False


def test_same_key_material_reads_the_encrypted_values_back():
    # GIVEN two storages derived from the same material (two API replicas)
    first = build_oauth_client_storage(jwt_signing_key=JWT_SIGNING_KEY)
    second = build_oauth_client_storage(jwt_signing_key=JWT_SIGNING_KEY)

    # WHEN one encrypts a value as it does before writing a row
    encrypted = first._encrypt_value({"access_token": "secret"})

    # THEN the row never shows the token and the other replica decrypts it
    assert "secret" not in str(encrypted)
    assert second._decrypt_value(encrypted) == {"access_token": "secret"}


def test_other_key_material_reads_nothing():
    # GIVEN a value encrypted with the former SECRET_KEY
    former = build_oauth_client_storage(jwt_signing_key=JWT_SIGNING_KEY)
    encrypted = former._encrypt_value({"access_token": "secret"})

    # WHEN the storage of the rotated key reads it
    rotated = build_oauth_client_storage(jwt_signing_key=OTHER_JWT_SIGNING_KEY)

    # THEN the entry is a miss, not an error
    assert rotated._decrypt_value(encrypted) is None


@pytest.mark.asyncio
async def test_expired_row_is_absent_and_deleted():
    # GIVEN a row whose expiration is past
    session = AsyncMock()
    session.get.return_value = _row(datetime.now(UTC) - timedelta(seconds=1))
    store = PostgresKeyValueStore(session_factory=_session_factory(session))

    # WHEN the entry is read
    entry = await store._get_managed_entry(collection="mcp-codes", key="code")

    # THEN it is reported missing and the row is dropped on the way
    assert entry is None
    session.delete.assert_awaited_once()
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_live_row_is_returned_with_its_expiration():
    # GIVEN a row still valid for an hour
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    session = AsyncMock()
    session.get.return_value = _row(expires_at)
    store = PostgresKeyValueStore(session_factory=_session_factory(session))

    # WHEN the entry is read
    entry = await store._get_managed_entry(collection="mcp-codes", key="code")

    # THEN its payload and expiration come back untouched
    assert entry is not None
    assert entry.value == {"__encrypted_data__": "..."}
    assert entry.expires_at == expires_at
    session.delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_first_use_purges_the_expired_rows():
    # GIVEN a process that never used the store
    session = AsyncMock()
    session.execute.return_value = SimpleNamespace(rowcount=3)
    store = PostgresKeyValueStore(session_factory=_session_factory(session))

    # WHEN the store is set up
    await store.setup()

    # THEN one purge ran and was committed
    session.execute.assert_awaited_once()
    session.commit.assert_awaited_once()
