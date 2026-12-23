"""The Postgres store of the OAuth proxy against the database, no mocks."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp.oauth_store import PostgresKeyValueStore, build_oauth_client_storage
from app.models.mcp_oauth_kv import McpOAuthKv


COLLECTION = "mcp-upstream-tokens"
JWT_SIGNING_KEY = "c" * 64


def _session_factory(session: AsyncSession):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


@pytest.fixture
def store(integration_db_session: AsyncSession) -> PostgresKeyValueStore:
    return PostgresKeyValueStore(
        session_factory=_session_factory(integration_db_session)
    )


async def _insert_expired(session: AsyncSession, key: str) -> None:
    session.add(
        McpOAuthKv(
            collection=COLLECTION,
            key=key,
            value={"stale": True},
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )
    )
    await session.commit()


async def _rows(session: AsyncSession) -> dict[str, McpOAuthKv]:
    result = await session.execute(
        select(McpOAuthKv).where(McpOAuthKv.collection == COLLECTION)
    )
    return {row.key: row for row in result.scalars()}


@pytest.mark.asyncio
async def test_put_then_get_round_trip(store: PostgresKeyValueStore):
    # GIVEN a value stored under a key of a collection
    await store.put("jti-1", {"access_token": "abc"}, collection=COLLECTION)

    # WHEN it is read back, from its collection and from another one
    found = await store.get("jti-1", collection=COLLECTION)
    elsewhere = await store.get("jti-1", collection="mcp-clients")

    # THEN the value comes back only from its collection
    assert found == {"access_token": "abc"}
    assert elsewhere is None


@pytest.mark.asyncio
async def test_put_replaces_the_value_and_its_expiration(
    store: PostgresKeyValueStore, integration_db_session: AsyncSession
):
    # GIVEN a permanent entry
    await store.put("client-1", {"version": 1}, collection=COLLECTION)

    # WHEN it is written again with a lifetime
    await store.put("client-1", {"version": 2}, collection=COLLECTION, ttl=3600)

    # THEN one row holds the new value and now expires
    rows = await _rows(integration_db_session)
    assert list(rows) == ["client-1"]
    assert rows["client-1"].value == {"version": 2}
    assert rows["client-1"].expires_at is not None
    value, ttl = await store.ttl("client-1", collection=COLLECTION)
    assert value == {"version": 2}
    assert 0 < ttl <= 3600


@pytest.mark.asyncio
async def test_expired_entry_is_absent_and_removed(
    store: PostgresKeyValueStore, integration_db_session: AsyncSession
):
    # GIVEN a row whose expiration is past
    await _insert_expired(integration_db_session, "code-old")

    # WHEN it is read
    found = await store.get("code-old", collection=COLLECTION)

    # THEN it is missing and gone from the table
    assert found is None
    assert "code-old" not in await _rows(integration_db_session)


@pytest.mark.asyncio
async def test_delete_reports_whether_a_row_existed(store: PostgresKeyValueStore):
    # GIVEN a stored entry
    await store.put("refresh-1", {"hash": "x"}, collection=COLLECTION)

    # WHEN it is deleted twice
    first = await store.delete("refresh-1", collection=COLLECTION)
    second = await store.delete("refresh-1", collection=COLLECTION)

    # THEN only the first deletion found a row
    assert first is True
    assert second is False
    assert await store.get("refresh-1", collection=COLLECTION) is None


@pytest.mark.asyncio
async def test_keys_list_the_live_entries_only(
    store: PostgresKeyValueStore, integration_db_session: AsyncSession
):
    # GIVEN two live entries and one expired
    await store.put("b", {"n": 2}, collection=COLLECTION)
    await store.put("a", {"n": 1}, collection=COLLECTION, ttl=3600)
    await _insert_expired(integration_db_session, "z")

    # WHEN the keys are listed
    keys = await store.keys(collection=COLLECTION)

    # THEN the expired one is left out, the others sorted
    assert keys == ["a", "b"]


@pytest.mark.asyncio
async def test_cull_purges_the_expired_rows(
    store: PostgresKeyValueStore, integration_db_session: AsyncSession
):
    # GIVEN live and expired rows
    await store.put("live", {"n": 1}, collection=COLLECTION)
    await _insert_expired(integration_db_session, "stale-1")
    await _insert_expired(integration_db_session, "stale-2")

    # WHEN the store is culled
    await store.cull()

    # THEN only the live row remains
    assert list(await _rows(integration_db_session)) == ["live"]


@pytest.mark.asyncio
async def test_encrypted_storage_is_shared_between_replicas(
    integration_db_session: AsyncSession,
):
    # GIVEN the storage of two API replicas sharing the database and the key
    factory = _session_factory(integration_db_session)
    first = build_oauth_client_storage(
        jwt_signing_key=JWT_SIGNING_KEY, session_factory=factory
    )
    second = build_oauth_client_storage(
        jwt_signing_key=JWT_SIGNING_KEY, session_factory=factory
    )

    # WHEN one replica stores the ProConnect tokens of an issued access token
    await first.put("jti-shared", {"access_token": "secret"}, collection=COLLECTION)

    # THEN the row never shows the token and the other replica reads it
    row = (await _rows(integration_db_session))["jti-shared"]
    assert "secret" not in json.dumps(row.value)
    assert "__encrypted_data__" in row.value
    assert await second.get("jti-shared", collection=COLLECTION) == {
        "access_token": "secret"
    }


@pytest.mark.asyncio
async def test_rotated_key_reads_the_former_entries_as_missing(
    integration_db_session: AsyncSession,
):
    # GIVEN an entry written under the former SECRET_KEY
    factory = _session_factory(integration_db_session)
    former = build_oauth_client_storage(
        jwt_signing_key=JWT_SIGNING_KEY, session_factory=factory
    )
    await former.put("jti-former", {"access_token": "secret"}, collection=COLLECTION)

    # WHEN the storage of the rotated key reads it
    rotated = build_oauth_client_storage(
        jwt_signing_key="d" * 64, session_factory=factory
    )

    # THEN the entry is a miss, not an error: the assistant reconnects
    assert await rotated.get("jti-former", collection=COLLECTION) is None
