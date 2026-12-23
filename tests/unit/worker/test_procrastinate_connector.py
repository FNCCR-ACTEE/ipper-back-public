"""Tests for the Procrastinate connector pool sizing.

Regression context: the connector was built with ``min_size=1`` and no
``max_size``, and since psycopg_pool defaults ``max_size`` to ``min_size``, every
API worker process pinned one idle Postgres connection for its whole lifetime
(4 extra idle connections on a 4-worker deployment). The sizing is now a
setting (``PROCRASTINATE_POOL_MIN_SIZE``/``PROCRASTINATE_POOL_MAX_SIZE``), set
per environment in the env files.
"""

from unittest.mock import patch

import pytest

from app.core.settings import get_procrastinate_settings
from app.worker.app import build_connector


POOL_VARIABLES = (
    "PROCRASTINATE_POOL_MIN_SIZE",
    "PROCRASTINATE_POOL_MAX_SIZE",
)


@pytest.fixture(autouse=True)
def _clear_settings_cache(monkeypatch):
    """The settings factory is lru_cached: refresh it around each test."""
    for variable in POOL_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    get_procrastinate_settings.cache_clear()
    yield
    get_procrastinate_settings.cache_clear()


class TestBuildConnector:
    """Tests for build_connector()."""

    def test_default_sizing_keeps_the_single_connection(self):
        """GIVEN no connector pool variable
        WHEN build_connector runs
        THEN the historical 1/1 sizing is used
        """
        # GIVEN / WHEN
        with patch("app.worker.app.PsycopgConnector") as connector_cls:
            build_connector()

        # THEN
        kwargs = connector_cls.call_args.kwargs
        assert kwargs["min_size"] == 1
        assert kwargs["max_size"] == 1
        assert "conninfo" in kwargs

    def test_no_permanent_connection_is_configurable(self, monkeypatch):
        """GIVEN PROCRASTINATE_POOL_MIN_SIZE=0 (what the shared env files set)
        WHEN build_connector runs
        THEN the connector pool keeps no connection open
        """
        # GIVEN
        monkeypatch.setenv("PROCRASTINATE_POOL_MIN_SIZE", "0")
        monkeypatch.setenv("PROCRASTINATE_POOL_MAX_SIZE", "2")

        with patch("app.worker.app.PsycopgConnector") as connector_cls:
            # WHEN
            build_connector()

        # THEN
        kwargs = connector_cls.call_args.kwargs
        assert kwargs["min_size"] == 0
        assert kwargs["max_size"] == 2

    def test_explicit_variables_win(self, monkeypatch):
        """GIVEN an explicit connector pool sizing
        WHEN build_connector runs
        THEN the explicit values are used
        """
        # GIVEN
        monkeypatch.setenv("PROCRASTINATE_POOL_MIN_SIZE", "2")
        monkeypatch.setenv("PROCRASTINATE_POOL_MAX_SIZE", "6")

        with patch("app.worker.app.PsycopgConnector") as connector_cls:
            # WHEN
            build_connector()

        # THEN
        kwargs = connector_cls.call_args.kwargs
        assert kwargs["min_size"] == 2
        assert kwargs["max_size"] == 6


class TestProcrastinateAppConnector:
    """The module-level app must use the same sizing."""

    def test_module_singleton_connector_uses_the_settings(self):
        """GIVEN the procrastinate app singleton
        WHEN its connector pool sizing is inspected
        THEN it matches the settings (nobody re-hardcoded min_size)

        ``_pool_args`` is the kwargs dict procrastinate keeps before building
        the psycopg pool: the only way to check the sizing without connecting.
        """
        # GIVEN
        from app.worker.app import procrastinate_app

        settings = get_procrastinate_settings()

        # WHEN / THEN
        assert (
            procrastinate_app.connector._pool_args["min_size"] == settings.pool_min_size
        )
        assert (
            procrastinate_app.connector._pool_args["max_size"] == settings.pool_max_size
        )
