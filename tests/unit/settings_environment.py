"""The environment variables the unit suite declares for the settings.

The settings classes read the environment when they are built, and
``get_settings`` keeps its instance cached for the whole process, so a test that
removes or overrides one of these variables outlives itself: whatever test
builds the settings next gets what the previous one left behind. The variables
are therefore declared once, when ``tests/unit/conftest.py`` is imported, and
restored around every unit test.

Only the declared variables are covered; a test that removes a variable from
outside this set is left alone.
"""

from collections.abc import Iterator
from contextlib import contextmanager
import os


# Imported by ``tests/unit/conftest.py`` before the application modules: an
# ``app.*`` import here would build the settings before the variables exist.
SETTINGS_ENVIRONMENT: dict[str, str] = {
    "ENVIRONMENT": os.getenv("ENVIRONMENT", "local"),
    "OIDC_PROVIDER_NAME": "ProConnect",
    "OIDC_DISCOVERY_URL": "https://idp.test/.well-known/openid-configuration",
    "OIDC_CLIENT_ID": "test_id",
    "OIDC_CLIENT_SECRET": "test_secret",  # pragma: allowlist secret
    "SECRET_KEY": "test_secret_key_for_testing_only",  # pragma: allowlist secret
    "DATABASE_USER": "test_user",
    "DATABASE_PASSWORD": "test_password",  # pragma: allowlist secret
    "DATABASE_HOST": "localhost",
    "DATABASE_PORT": "5432",
    "DATABASE_NAME": "test_db",
    # The OAuth proxy of the MCP server fetches the provider discovery
    # document when the app is built; the unit suite runs without network.
    "MCP_OAUTH_ENABLED": "false",
    # Kill switches of the collections: a developer's .env may turn them off,
    # while the tests that do not patch the settings expect the code default.
    "ENEDIS_SGE_SYNC_ENABLED": "true",
    "GRDF_ADICT_SYNC_ENABLED": "true",
}


def restore_settings_environment() -> None:
    """Put back every declared variable a test removed or overrode."""
    for variable, value in SETTINGS_ENVIRONMENT.items():
        if os.environ.get(variable) != value:
            os.environ[variable] = value


@contextmanager
def isolated_settings_environment() -> Iterator[None]:
    """Hand out the declared variables and a settings cache to build them from.

    ``get_settings`` is a process-wide ``lru_cache`` singleton, so a block that
    drops its cache — to make the settings re-read ``ENVIRONMENT`` — builds
    them again from whatever the environment holds at that moment. Restoring
    the declared variables and clearing the cache around the block keeps a
    variable left behind by one test from failing another one, which would
    otherwise depend on the xdist distribution.
    """
    # Local import: the settings must not be built before the declaring code
    # wrote the variables above into the environment.
    from app.core.settings import get_settings

    restore_settings_environment()
    get_settings.cache_clear()
    try:
        yield
    finally:
        restore_settings_environment()
        get_settings.cache_clear()
