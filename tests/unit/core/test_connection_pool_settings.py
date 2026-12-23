"""Tests for the connection-pool settings (Postgres and Procrastinate).

The pool sizing is per process, so the settings are the single place where the
application's Postgres footprint is decided. These tests pin down the defaults
(unchanged historical values), the values the environment files actually set,
and the validation that keeps a misconfiguration from reaching
SQLAlchemy/psycopg.
"""

from pydantic import ValidationError
import pytest

from app.core.settings import PostgresSettings, ProcrastinateSettings


POOL_VARIABLES = (
    "DATABASE_POOL_SIZE",
    "DATABASE_MAX_OVERFLOW",
    "DATABASE_POOL_RECYCLE",
    "DATABASE_POOL_TIMEOUT",
    "DATABASE_POOL_PRE_PING",
    "DATABASE_POOL_USE_LIFO",
    "PROCRASTINATE_POOL_MIN_SIZE",
    "PROCRASTINATE_POOL_MAX_SIZE",
)


@pytest.fixture(autouse=True)
def _no_ambient_pool_variables(monkeypatch):
    """Isolate the tests from a developer .env or shell exporting pool values."""
    for variable in POOL_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    yield


def _postgres_settings() -> PostgresSettings:
    """Build PostgresSettings from the environment (no .env file, no cache)."""
    return PostgresSettings(
        _env_file=None,
        database_user="user",
        database_password="password",  # pragma: allowlist secret
        database_host="localhost",
        database_port=5432,
        database_name="gis",
    )


def _procrastinate_settings() -> ProcrastinateSettings:
    """Build ProcrastinateSettings from the environment (no .env file, no cache)."""
    return ProcrastinateSettings(_env_file=None)


class TestPostgresPoolSettings:
    """Tests for PostgresSettings pool fields."""

    def test_defaults_are_the_historical_values(self):
        """GIVEN no pool variable
        WHEN PostgresSettings is built
        THEN the pre-change sizing is applied (pool_size 5, overflow 10)
        """
        # GIVEN / WHEN
        settings = _postgres_settings()

        # THEN
        assert settings.database_pool_size == 5
        assert settings.database_max_overflow == 10
        assert settings.database_pool_recycle == -1
        assert settings.database_pool_timeout == 30.0
        assert settings.database_pool_pre_ping is True
        assert settings.database_pool_use_lifo is False

    @pytest.mark.parametrize("pool_size", ["1", "2"])
    def test_shared_environments_sizing_is_accepted(self, monkeypatch, pool_size):
        """GIVEN a DATABASE_POOL_SIZE of 1 or 2 (2 is the shared environments' value)
        WHEN PostgresSettings is built
        THEN only the pool size changes, the other knobs keep their defaults
        """
        # GIVEN
        monkeypatch.setenv("DATABASE_POOL_SIZE", pool_size)

        # WHEN
        settings = _postgres_settings()

        # THEN
        assert settings.database_pool_size == int(pool_size)
        assert settings.database_max_overflow == 10
        assert settings.database_pool_recycle == -1

    @pytest.mark.parametrize(
        ("variable", "value", "attribute", "expected"),
        [
            ("DATABASE_POOL_SIZE", "2", "database_pool_size", 2),
            ("DATABASE_MAX_OVERFLOW", "3", "database_max_overflow", 3),
            ("DATABASE_POOL_RECYCLE", "1800", "database_pool_recycle", 1800),
            ("DATABASE_POOL_TIMEOUT", "10", "database_pool_timeout", 10.0),
            ("DATABASE_POOL_PRE_PING", "false", "database_pool_pre_ping", False),
            ("DATABASE_POOL_USE_LIFO", "true", "database_pool_use_lifo", True),
        ],
    )
    def test_every_pool_variable_is_honoured(
        self, monkeypatch, variable, value, attribute, expected
    ):
        """GIVEN an explicit pool variable
        WHEN PostgresSettings is built
        THEN the variable wins over the default
        """
        # GIVEN
        monkeypatch.setenv(variable, value)

        # WHEN
        settings = _postgres_settings()

        # THEN
        assert getattr(settings, attribute) == expected

    def test_pool_size_must_not_be_zero(self, monkeypatch):
        """GIVEN DATABASE_POOL_SIZE=0
        WHEN PostgresSettings is built
        THEN it fails: 0 means "no size limit" in SQLAlchemy, not "no pool"
        """
        # GIVEN
        monkeypatch.setenv("DATABASE_POOL_SIZE", "0")

        # WHEN / THEN
        with pytest.raises(ValidationError):
            _postgres_settings()


class TestProcrastinatePoolSettings:
    """Tests for ProcrastinateSettings pool fields."""

    def test_single_connection_is_the_default(self):
        """GIVEN no connector pool variable
        WHEN ProcrastinateSettings is built
        THEN the historical 1/1 sizing is applied
        """
        # GIVEN / WHEN
        settings = _procrastinate_settings()

        # THEN
        assert settings.pool_min_size == 1
        assert settings.pool_max_size == 1
        assert settings.concurrency == 8

    def test_shared_environments_keep_no_connection_at_rest(self, monkeypatch):
        """GIVEN the PROCRASTINATE_POOL_* values of develop/staging
        WHEN ProcrastinateSettings is built
        THEN the connector holds no connection open at rest
        """
        # GIVEN
        monkeypatch.setenv("PROCRASTINATE_POOL_MIN_SIZE", "0")
        monkeypatch.setenv("PROCRASTINATE_POOL_MAX_SIZE", "5")

        # WHEN
        settings = _procrastinate_settings()

        # THEN
        assert settings.pool_min_size == 0
        assert settings.pool_max_size == 5

    def test_prefixed_variables_are_honoured(self, monkeypatch):
        """GIVEN explicit connector variables
        WHEN ProcrastinateSettings is built
        THEN they win over the defaults
        """
        # GIVEN
        monkeypatch.setenv("PROCRASTINATE_POOL_MIN_SIZE", "1")
        monkeypatch.setenv("PROCRASTINATE_POOL_MAX_SIZE", "4")
        monkeypatch.setenv("PROCRASTINATE_CONCURRENCY", "3")

        # WHEN
        settings = _procrastinate_settings()

        # THEN
        assert settings.pool_min_size == 1
        assert settings.pool_max_size == 4
        assert settings.concurrency == 3

    def test_max_size_below_min_size_is_rejected(self, monkeypatch):
        """GIVEN a max size below the min size
        WHEN ProcrastinateSettings is built
        THEN it fails fast instead of failing when the pool opens
        """
        # GIVEN
        monkeypatch.setenv("PROCRASTINATE_POOL_MIN_SIZE", "3")
        monkeypatch.setenv("PROCRASTINATE_POOL_MAX_SIZE", "2")

        # WHEN / THEN
        with pytest.raises(ValidationError, match="POOL_MAX_SIZE"):
            _procrastinate_settings()
