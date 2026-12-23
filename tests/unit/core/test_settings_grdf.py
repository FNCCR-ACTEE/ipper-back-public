"""Unit tests of ``GrdfAdictSettings`` (prefix, defaults, secret handling)."""

from datetime import date
from pathlib import Path

from pydantic import SecretStr

from app.core.settings import GrdfAdictSettings


class TestDefaults:
    def test_connection_settings_are_empty_and_mock_disabled(self):
        # ``_env_file=None``: a developer's local .env must not leak in here.
        settings = GrdfAdictSettings(_env_file=None)

        assert settings.client_id == ""
        assert settings.client_secret.get_secret_value() == ""
        assert settings.token_url == settings.api_base_url == settings.scope == ""
        assert settings.mock_enabled is False
        assert settings.sync_enabled is True
        assert settings.timeout_seconds == 30.0

    def test_sync_and_retry_defaults(self):
        settings = GrdfAdictSettings(_env_file=None)

        assert settings.sync_start_date == date(2020, 1, 1)
        assert (settings.sync_window_months, settings.sync_chunk_months) == (6, 12)
        assert settings.sync_defer_spacing_seconds == 2
        assert (settings.retry_max_attempts, settings.retry_exponential_wait) == (3, 8)
        assert settings.droits_sync_cron == "0 2 * * *"
        assert settings.informatives_cron == "0 3 * * *"
        assert settings.publiees_cron == "0 4 1 * *"
        assert settings.ct_cron == "0 5 1 * *"

    def test_default_fixtures_file_exists(self):
        settings = GrdfAdictSettings(_env_file=None)

        assert Path(settings.mock_fixtures_path).is_file()


class TestEnvPrefix:
    def test_reads_prefixed_variables(self, monkeypatch):
        monkeypatch.setenv("GRDF_ADICT_CLIENT_ID", "client")
        monkeypatch.setenv("GRDF_ADICT_CLIENT_SECRET", "s3cret")
        monkeypatch.setenv("GRDF_ADICT_MOCK_ENABLED", "true")
        monkeypatch.setenv(
            "GRDF_ADICT_API_BASE_URL", "https://api.grdf.fr/adict/bas/v6"
        )

        settings = GrdfAdictSettings(_env_file=None)

        assert settings.client_id == "client"
        assert settings.client_secret.get_secret_value() == "s3cret"
        assert settings.mock_enabled is True
        assert settings.api_base_url == "https://api.grdf.fr/adict/bas/v6"

    def test_ignores_unprefixed_or_enedis_variables(self, monkeypatch):
        monkeypatch.setenv("CLIENT_ID", "unprefixed")
        monkeypatch.setenv("ENEDIS_SGE_MOCK_ENABLED", "true")

        settings = GrdfAdictSettings(_env_file=None)

        assert settings.client_id == ""
        assert settings.mock_enabled is False


class TestSecret:
    def test_secret_is_masked_in_repr_and_dump(self, monkeypatch):
        monkeypatch.setenv("GRDF_ADICT_CLIENT_SECRET", "s3cret")

        settings = GrdfAdictSettings(_env_file=None)

        assert isinstance(settings.client_secret, SecretStr)
        assert "s3cret" not in repr(settings)
        assert "s3cret" not in str(settings.model_dump())
        assert settings.client_secret.get_secret_value() == "s3cret"
