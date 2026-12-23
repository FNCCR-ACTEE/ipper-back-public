"""Integration tests: how many Postgres connections a process keeps open.

Regression context: on develop the API held ~28 idle connections
(``state=idle``, ``wait_event=ClientRead``), because each of the 4 gunicorn
workers kept ``pool_size=5`` connections open forever and each process also
pinned one Procrastinate connector connection.

The shared environments now run 2 gunicorn workers with
``DATABASE_POOL_SIZE=2`` (develop, staging) and
``PROCRASTINATE_POOL_MIN_SIZE=0``; these tests measure the real
``pg_stat_activity`` footprint of that sizing: ``pool_size`` connections are
kept per process, extra ones are opened under load and closed when returned.

The engines built here are tagged with a dedicated ``application_name`` so the
count only sees the connections created by this test.
"""

import asyncio

from psycopg import sql
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.settings import PostgresSettings
from app.db.database import postgres_pool_kwargs

from tests.integration.database_util import _admin_conn


TEST_APPLICATION_NAME = "ipper-pool-footprint-test"


def _settings_for(dbconfig, **pool_settings) -> PostgresSettings:
    """Build the app's PostgresSettings against the isolated test database.

    ``pool_settings`` are the pool variables the environment files set, e.g.
    ``database_pool_size=2`` for develop/staging.
    """
    return PostgresSettings(
        database_user=dbconfig.username,
        database_password=dbconfig.password,
        database_host=dbconfig.host,
        database_port=dbconfig.port,
        database_name=dbconfig.dbname,
        **pool_settings,
    )


def _build_engine(settings: PostgresSettings):
    """Build an engine exactly like app.db.database.connect_to_postgres does."""
    return create_async_engine(
        settings.database_url,
        connect_args={"application_name": TEST_APPLICATION_NAME},
        **postgres_pool_kwargs(settings),
    )


def _backends(dbconfig) -> list[tuple[str, str]]:
    """(state, last query) of this test's connections on the test database.

    Filtered on ``current_database()`` as well: the integration suite runs under
    xdist, so the other workers' test databases are visible in
    ``pg_stat_activity`` and must not be counted.
    """
    with _admin_conn(dbconfig, dbname=dbconfig.dbname) as conn:
        rows = conn.execute(
            sql.SQL(
                "select state, coalesce(query, '') from pg_stat_activity"
                " where datname = current_database()"
                " and application_name = %s and pid <> pg_backend_pid()"
            ),
            (TEST_APPLICATION_NAME,),
        ).fetchall()
    return [(state, query) for state, query in rows]


async def _wait_for_connections(
    dbconfig,
    expected_count: int,
    expected_states: set[str] | None = None,
    timeout: float = 10.0,
) -> list[tuple[str, str]]:
    """Poll pg_stat_activity until the footprint matches the expectation."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        backends = _backends(dbconfig)
        states = {state for state, _ in backends}
        if len(backends) == expected_count and (
            expected_states is None or states == expected_states
        ):
            return backends
        if loop.time() > deadline:
            raise AssertionError(
                f"expected {expected_count} connection(s) in state "
                f"{expected_states or 'any'}, got {len(backends)}: {backends}"
            )
        await asyncio.sleep(0.1)


async def _run_sessions(engine, count: int) -> None:
    """Run `count` sessions at the same time, each executing a query."""
    session_factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    results: list[int] = []

    async def one() -> None:
        async with session_factory() as session:
            result = await session.execute(text("select 1"))
            results.append(result.scalar_one())

    await asyncio.gather(*[one() for _ in range(count)])
    assert results == [1] * count  # the queries really ran


async def _hold_sessions(engine, count: int):
    """Open `count` sessions that keep their connection until the barrier is set.

    A checked-out (but idle) connection is what a request holds while it waits
    for a slow query or an external API call.
    """
    session_factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    barrier = asyncio.Event()

    async def one() -> None:
        async with session_factory() as session:
            await session.execute(text("select 1"))
            await barrier.wait()

    tasks = [asyncio.create_task(one()) for _ in range(count)]
    await asyncio.sleep(0)  # let the tasks open their connections
    return barrier, tasks


class TestPoolFootprint:
    """The sizing used by the shared environments keeps pool_size connections."""

    @pytest.mark.parametrize("pool_size", [1, 2, 5])
    @pytest.mark.asyncio
    async def test_pool_keeps_exactly_pool_size_connections_idle(
        self, test_db_session_scope, pool_size
    ):
        """GIVEN pool_size connections were used (2 is the shared environments'
        value, 5 the default)
        WHEN the sessions are closed
        THEN exactly pool_size connections stay idle until the engine is closed
        """
        # GIVEN
        settings = _settings_for(test_db_session_scope, database_pool_size=pool_size)
        engine = _build_engine(settings)

        try:
            # WHEN
            await _run_sessions(engine, count=pool_size)

            # THEN
            backends = await _wait_for_connections(
                test_db_session_scope,
                expected_count=pool_size,
                expected_states={"idle"},
            )
            assert backends

            # WHEN the engine is disposed (application shutdown)
            await engine.dispose()

            # THEN every connection is gone
            await _wait_for_connections(test_db_session_scope, expected_count=0)
        finally:
            await engine.dispose()

    @pytest.mark.asyncio
    async def test_concurrent_sessions_are_capped_by_the_pool(
        self, test_db_session_scope
    ):
        """GIVEN a pool of 1 + 1 overflow
        WHEN 5 sessions ask for a connection at once
        THEN only 2 connections exist: the others wait instead of opening more
        """
        # GIVEN
        settings = _settings_for(
            test_db_session_scope, database_pool_size=1, database_max_overflow=1
        )
        engine = _build_engine(settings)
        barrier, tasks = await _hold_sessions(engine, count=5)

        try:
            # WHEN / THEN
            await _wait_for_connections(test_db_session_scope, expected_count=2)
        finally:
            barrier.set()
            await asyncio.gather(*tasks)
            # the overflow connection is closed on return, the pool_size one stays
            await _wait_for_connections(test_db_session_scope, expected_count=1)
            await engine.dispose()
