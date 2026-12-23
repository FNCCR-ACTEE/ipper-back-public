"""Tests for the engine pool configuration built by app.db.database.

Regression context: ``create_async_engine`` was called without any pool
argument, which silently applied ``pool_size=5``/``max_overflow=10`` in every
process and kept 5 idle connections per process open forever. The pool
configuration is now derived from the settings.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.settings import PostgresSettings
from app.db.database import (
    DataBase,
    check_postgres_connection,
    close_postgres_connection,
    connect_to_postgres,
    describe_postgres_pool,
    postgres_pool_kwargs,
)


def _settings(**overrides) -> PostgresSettings:
    """A PostgresSettings pointed at a throwaway database."""
    values = {
        "database_user": "user",
        "database_password": "password",  # pragma: allowlist secret
        "database_host": "localhost",
        "database_port": 5432,
        "database_name": "gis",
        **overrides,
    }
    return PostgresSettings(**values)


def _fake_engine() -> MagicMock:
    """Engine mock whose connect() works as an async context manager."""
    engine = MagicMock()
    engine.connect.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
    engine.connect.return_value.__aexit__ = AsyncMock(return_value=False)
    engine.dispose = AsyncMock()
    return engine


class TestPostgresPoolKwargs:
    """Tests for postgres_pool_kwargs()."""

    def test_every_sizing_argument_is_forwarded(self):
        """GIVEN custom pool values
        WHEN postgres_pool_kwargs is called
        THEN every pool argument is forwarded to the engine
        """
        # GIVEN
        settings = _settings(
            database_pool_size=2,
            database_max_overflow=3,
            database_pool_recycle=1800,
            database_pool_timeout=10,
            database_pool_pre_ping=True,
            database_pool_use_lifo=True,
        )

        # WHEN
        kwargs = postgres_pool_kwargs(settings)

        # THEN
        assert kwargs == {
            "pool_size": 2,
            "max_overflow": 3,
            "pool_recycle": 1800,
            "pool_timeout": 10,
            "pool_pre_ping": True,
            "pool_use_lifo": True,
        }

    @pytest.mark.parametrize("pool_size", [1, 2])
    def test_shared_environments_pool_size_is_forwarded(self, monkeypatch, pool_size):
        """GIVEN a DATABASE_POOL_SIZE of 1 or 2 (2 is the shared environments' value)
        WHEN the settings are turned into engine arguments
        THEN the engine keeps exactly that many connections
        """
        # GIVEN
        monkeypatch.setenv("DATABASE_POOL_SIZE", str(pool_size))

        # WHEN
        kwargs = postgres_pool_kwargs(_settings())

        # THEN
        assert kwargs["pool_size"] == pool_size

    def test_engine_never_gets_a_zero_pool_size(self):
        """GIVEN the default settings
        WHEN postgres_pool_kwargs is called
        THEN pool_size is >= 1 (SQLAlchemy reads 0 as "no limit")
        """
        # GIVEN / WHEN
        kwargs = postgres_pool_kwargs(_settings())

        # THEN
        assert kwargs["pool_size"] >= 1


class TestDescribePostgresPool:
    """Tests for the startup log summary."""

    def test_every_sizing_knob_is_described(self):
        """GIVEN pooling values
        WHEN describe_postgres_pool is called
        THEN every knob shows up in the summary
        """
        # GIVEN / WHEN
        description = describe_postgres_pool(
            _settings(database_pool_size=2, database_max_overflow=3)
        )

        # THEN
        assert "pool_size=2" in description
        assert "max_overflow=3" in description
        assert "pool_recycle=-1s" in description


class TestCheckPostgresConnection:
    """Tests for the startup connectivity probe."""

    @pytest.mark.asyncio
    async def test_probe_runs_a_select_one(self, monkeypatch):
        """GIVEN an initialized engine
        WHEN check_postgres_connection runs
        THEN a cheap SELECT 1 is executed on one connection
        """
        # GIVEN
        engine = _fake_engine()
        database = DataBase()
        database.engine = engine
        monkeypatch.setattr("app.db.database.db", database)

        # WHEN
        await check_postgres_connection()

        # THEN
        connection = await engine.connect.return_value.__aenter__()
        connection.execute.assert_awaited_once()
        assert "SELECT 1" in str(connection.execute.await_args.args[0])

    @pytest.mark.asyncio
    async def test_probe_without_engine_raises(self, monkeypatch):
        """GIVEN no engine (startup order mistake)
        WHEN check_postgres_connection runs
        THEN it fails loudly
        """
        # GIVEN
        monkeypatch.setattr("app.db.database.db", DataBase())

        # WHEN / THEN
        with pytest.raises(Exception, match="session_factory"):
            await check_postgres_connection()


class TestConnectToPostgres:
    """Tests for connect_to_postgres()/close_postgres_connection()."""

    @pytest.mark.asyncio
    async def test_engine_is_built_with_the_configured_pool(self, monkeypatch):
        """GIVEN pooling enabled with custom sizes
        WHEN connect_to_postgres runs
        THEN create_async_engine receives the configured pool arguments
        """
        # GIVEN
        settings = _settings(
            database_pool_size=2,
            database_max_overflow=3,
            database_pool_recycle=1800,
            database_pool_timeout=10,
            database_pool_pre_ping=True,
            database_pool_use_lifo=True,
        )
        database = DataBase()
        monkeypatch.setattr("app.db.database.get_postgres_settings", lambda: settings)
        monkeypatch.setattr("app.db.database.db", database)

        with (
            patch(
                "app.db.database.create_async_engine", return_value=_fake_engine()
            ) as create_engine,
            patch("app.db.database.SQLAlchemyInstrumentor"),
        ):
            # WHEN
            await connect_to_postgres()

        # THEN
        create_engine.assert_called_once_with(
            settings.database_url,
            echo=False,
            pool_size=2,
            max_overflow=3,
            pool_recycle=1800,
            pool_timeout=10,
            pool_pre_ping=True,
            pool_use_lifo=True,
        )
        assert database.engine is create_engine.return_value
        assert database.session_factory is not None

    @pytest.mark.asyncio
    async def test_unreachable_database_fails_at_startup(self, monkeypatch):
        """GIVEN an unreachable database
        WHEN connect_to_postgres runs
        THEN the startup probe raises instead of starting a broken API
        """
        # GIVEN
        engine = MagicMock()
        engine.connect.return_value.__aenter__ = AsyncMock(
            side_effect=OSError("connection refused")
        )
        engine.connect.return_value.__aexit__ = AsyncMock(return_value=False)
        monkeypatch.setattr(
            "app.db.database.get_postgres_settings", lambda: _settings()
        )
        monkeypatch.setattr("app.db.database.db", DataBase())

        with (
            patch("app.db.database.create_async_engine", return_value=engine),
            patch("app.db.database.SQLAlchemyInstrumentor"),
        ):
            # WHEN / THEN
            with pytest.raises(OSError, match="connection refused"):
                await connect_to_postgres()

    @pytest.mark.asyncio
    async def test_engine_is_disposed_on_close(self, monkeypatch):
        """GIVEN a connected database
        WHEN close_postgres_connection runs
        THEN every pooled connection is released through dispose()
        """
        # GIVEN
        engine = MagicMock()
        engine.dispose = AsyncMock()
        database = DataBase()
        database.engine = engine
        monkeypatch.setattr("app.db.database.db", database)

        # WHEN
        await close_postgres_connection()

        # THEN
        engine.dispose.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_connection_failure_is_raised(self, monkeypatch):
        """GIVEN a database the engine cannot even be created for
        WHEN connect_to_postgres runs
        THEN the failure is raised instead of being swallowed
        """
        # GIVEN
        monkeypatch.setattr("app.db.database.db", DataBase())
        with patch(
            "app.db.database.create_async_engine", side_effect=RuntimeError("boom")
        ):
            # WHEN / THEN
            with pytest.raises(RuntimeError, match="boom"):
                await connect_to_postgres()
