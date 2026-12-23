"""Unit tests of the av-scanner client factory and its settings."""

import pytest

from app.core.settings import AvScannerSettings
from app.exceptions.av_scanner import AvScannerNotConfiguredError
from app.integrations.av_scanner import factory
from app.integrations.av_scanner.client import AvScannerClient


class TestSettings:
    def test_defaults(self):
        """GIVEN no AV_SCANNER_* variable
        WHEN the settings are built
        THEN the URL is empty and the Application header defaults to IPPER."""
        settings = AvScannerSettings(_env_file=None)

        assert settings.url == ""
        assert settings.application == "IPPER"
        assert settings.timeout_seconds == 60.0

    def test_prefix(self, monkeypatch: pytest.MonkeyPatch):
        """GIVEN AV_SCANNER_* variables
        WHEN the settings are built
        THEN they are read with that prefix."""
        monkeypatch.setenv("AV_SCANNER_URL", "http://av-api-httpd")
        monkeypatch.setenv("AV_SCANNER_APPLICATION", "IPPER-TEST")
        monkeypatch.setenv("AV_SCANNER_TIMEOUT_SECONDS", "12.5")

        settings = AvScannerSettings(_env_file=None)

        assert settings.url == "http://av-api-httpd"
        assert settings.application == "IPPER-TEST"
        assert settings.timeout_seconds == 12.5


class TestRequireConnectionSettings:
    def test_missing_url(self):
        """GIVEN an empty AV_SCANNER_URL
        WHEN the connection settings are checked
        THEN AvScannerNotConfiguredError names it."""
        with pytest.raises(AvScannerNotConfiguredError) as exc_info:
            factory.require_connection_settings(AvScannerSettings(_env_file=None))

        assert exc_info.value.missing == ["AV_SCANNER_URL"]
        assert exc_info.value.status_code == 503

    def test_complete(self):
        """GIVEN a URL and an application name
        WHEN the connection settings are checked
        THEN nothing is raised."""
        factory.require_connection_settings(
            AvScannerSettings(_env_file=None, url="http://av-api-httpd")
        )


class TestGetAvScannerClient:
    async def test_builds_a_client_from_the_settings(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """GIVEN configured settings
        WHEN a client is requested
        THEN it targets the configured URL with the Application header."""
        monkeypatch.setattr(
            factory,
            "get_av_scanner_settings",
            lambda: AvScannerSettings(_env_file=None, url="http://av-api-httpd/"),
        )

        async with factory.get_av_scanner_client() as client:
            assert isinstance(client, AvScannerClient)
            assert str(client._http.base_url) == "http://av-api-httpd"
            assert client._http.headers["Application"] == "IPPER"

    def test_refuses_without_settings(self, monkeypatch: pytest.MonkeyPatch):
        """GIVEN no av-scanner URL
        WHEN a client is requested
        THEN AvScannerNotConfiguredError is raised."""
        monkeypatch.setattr(
            factory,
            "get_av_scanner_settings",
            lambda: AvScannerSettings(_env_file=None),
        )

        with pytest.raises(AvScannerNotConfiguredError):
            factory.get_av_scanner_client()
