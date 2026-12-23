"""Unit tests of the S3 client factory and its settings."""

from pydantic import SecretStr
import pytest

from app.core.settings import ObjectStorageSettings
from app.exceptions.object_storage import ObjectStorageNotConfiguredError
from app.integrations.object_storage import factory
from app.integrations.object_storage.client import ObjectStorageClient


def configured() -> ObjectStorageSettings:
    return ObjectStorageSettings(
        _env_file=None,
        endpoint_url="http://s3:9000",
        bucket="ipper-local",
        access_key="ipper-local",
        secret_key=SecretStr("ipper-local-secret"),
    )


class TestSettings:
    def test_defaults(self):
        """GIVEN no S3_* variable
        WHEN the settings are built
        THEN the connection is empty, the region is fr-par and the secret hidden."""
        settings = ObjectStorageSettings(_env_file=None)

        assert settings.endpoint_url == settings.bucket == settings.access_key == ""
        assert settings.secret_key.get_secret_value() == ""
        assert settings.region == "fr-par"
        assert settings.timeout_seconds == 30.0

    def test_prefix_and_secret(self, monkeypatch: pytest.MonkeyPatch):
        """GIVEN S3_* variables
        WHEN the settings are built
        THEN they are read with that prefix and the secret never shows in repr."""
        monkeypatch.setenv("S3_ENDPOINT_URL", "https://s3.fr-par.scw.cloud")
        monkeypatch.setenv("S3_BUCKET", "ipper-develop")
        monkeypatch.setenv("S3_SECRET_KEY", "not-to-be-logged")

        settings = ObjectStorageSettings(_env_file=None)

        assert settings.endpoint_url == "https://s3.fr-par.scw.cloud"
        assert settings.bucket == "ipper-develop"
        assert settings.secret_key.get_secret_value() == "not-to-be-logged"
        assert "not-to-be-logged" not in repr(settings)


class TestRequireConnectionSettings:
    def test_names_every_missing_setting(self):
        """GIVEN empty settings
        WHEN the connection settings are checked
        THEN ObjectStorageNotConfiguredError names each missing variable."""
        with pytest.raises(ObjectStorageNotConfiguredError) as exc_info:
            factory.require_connection_settings(ObjectStorageSettings(_env_file=None))

        assert exc_info.value.missing == [
            "S3_ENDPOINT_URL",
            "S3_BUCKET",
            "S3_ACCESS_KEY",
            "S3_SECRET_KEY",
        ]
        assert exc_info.value.status_code == 503

    def test_complete(self):
        """GIVEN complete settings
        WHEN they are checked
        THEN nothing is raised."""
        factory.require_connection_settings(configured())


class TestGetObjectStorageClient:
    def test_builds_a_client_on_the_configured_bucket(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """GIVEN configured settings
        WHEN a client is requested
        THEN it targets the configured bucket and endpoint."""
        monkeypatch.setattr(factory, "get_object_storage_settings", configured)

        client = factory.get_object_storage_client()

        assert isinstance(client, ObjectStorageClient)
        assert client.bucket == "ipper-local"
        assert client._client_kwargs["endpoint_url"] == "http://s3:9000"

    def test_refuses_without_settings(self, monkeypatch: pytest.MonkeyPatch):
        """GIVEN no S3 configuration
        WHEN a client is requested
        THEN ObjectStorageNotConfiguredError is raised."""
        monkeypatch.setattr(
            factory,
            "get_object_storage_settings",
            lambda: ObjectStorageSettings(_env_file=None),
        )

        with pytest.raises(ObjectStorageNotConfiguredError):
            factory.get_object_storage_client()
