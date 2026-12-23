"""Unit tests for the settings environment the unit suite runs with.

The settings read the environment when they are built and ``get_settings``
caches its instance for the process, while tests clear that cache to make the
settings re-read ``ENVIRONMENT``. The variables the settings need are declared
by ``tests/unit/conftest.py`` and restored around every test; these tests pin
that contract down.
"""

import os

from pydantic import ValidationError
import pytest

from app.core.settings import (
    CryptographySettings,
    OidcSettings,
    PostgresSettings,
    Settings,
    get_settings,
)

from tests.unit.settings_environment import (
    SETTINGS_ENVIRONMENT,
    isolated_settings_environment,
)


class TestDeclaredSettingsEnvironment:
    """The environment the unit suite declares for the settings."""

    def test_the_declared_variables_are_enough_to_build_the_settings(self):
        """GIVEN the declared variables and no `.env` file, as on a CI runner
        WHEN each settings class is built from the environment
        THEN every required field is there."""
        assert (
            Settings(_env_file=None).environment == SETTINGS_ENVIRONMENT["ENVIRONMENT"]
        )
        assert (
            PostgresSettings(_env_file=None).database_name
            == SETTINGS_ENVIRONMENT["DATABASE_NAME"]
        )
        assert (
            OidcSettings(_env_file=None).client_id
            == SETTINGS_ENVIRONMENT["OIDC_CLIENT_ID"]
        )
        assert (
            CryptographySettings(_env_file=None).secret_key
            == SETTINGS_ENVIRONMENT["SECRET_KEY"]
        )

    def test_a_leaked_variable_is_restored_around_a_unit_test(
        self, request, monkeypatch
    ):
        """GIVEN a test that left ENVIRONMENT missing and the settings cache
        cold, as a leaked test does
        WHEN the isolation every unit test runs around it is entered
        THEN the declared variables are back and the settings build again."""
        monkeypatch.delenv("ENVIRONMENT", raising=False)
        get_settings.cache_clear()

        with isolated_settings_environment():
            assert get_settings().environment == SETTINGS_ENVIRONMENT["ENVIRONMENT"]
            # The isolation is autouse: it is part of this test's own setup.
            assert "isolate_settings_environment" in request.fixturenames

        assert os.environ["ENVIRONMENT"] == SETTINGS_ENVIRONMENT["ENVIRONMENT"]


class TestEnvironmentName:
    """The canonical environment names accepted by the settings."""

    def test_the_removed_data_dev_environment_is_rejected(self):
        """GIVEN the retired data-dev environment name
        WHEN Settings is built with it
        THEN it is rejected like any unknown environment."""
        with pytest.raises(ValidationError) as rejected:
            Settings(_env_file=None, environment="data-dev")

        errors = rejected.value.errors()
        assert [error["loc"] for error in errors] == [("environment",)]
        assert errors[0]["type"] == "literal_error"
