"""Unit tests of the settings-driven construction of the ADICT client."""

from unittest.mock import patch

from pydantic import SecretStr
import pytest

from app.core.settings import GrdfAdictSettings
from app.exceptions.grdf import GrdfNotConfiguredError
from app.integrations.grdf import factory
from app.integrations.grdf.model import PeriodeQuery


def _settings(**overrides) -> GrdfAdictSettings:
    return GrdfAdictSettings(_env_file=None, **overrides)


def _with_settings(settings: GrdfAdictSettings):
    return patch(
        "app.integrations.grdf.factory.get_grdf_adict_settings", return_value=settings
    )


def test_real_mode_requires_the_connection_settings():
    with _with_settings(_settings()):
        with pytest.raises(GrdfNotConfiguredError) as exc_info:
            factory.get_grdf_adict_client()

    assert exc_info.value.status_code == 503
    assert "GRDF_ADICT_CLIENT_ID" in exc_info.value.missing
    assert "GRDF_ADICT_CLIENT_SECRET" in exc_info.value.missing


async def test_real_mode_builds_a_client_sharing_the_token_provider():
    settings = _settings(
        api_base_url="https://api.test/adict/bas/v6",
        token_url="https://token.test/t",
        client_id="id",
        client_secret=SecretStr("s"),
        scope="/adict/bas/v6",
    )
    with _with_settings(settings):
        first = factory.get_grdf_adict_client()
        second = factory.get_grdf_adict_client()
        provider = factory.get_token_provider()

    assert first is not second
    assert first._tokens is second._tokens is provider  # noqa: SLF001
    assert first._limiter is second._limiter  # noqa: SLF001
    await first.aclose()
    await second.aclose()


async def test_mock_mode_needs_no_credentials_and_serves_the_fixtures():
    settings = _settings(mock_enabled=True)
    with (
        _with_settings(settings),
        patch(
            "app.integrations.grdf.mock.mock_grdf_service.get_grdf_adict_settings",
            return_value=settings,
        ),
    ):
        async with factory.get_grdf_adict_client() as client:
            releves = await client.consos_publiees(
                "09999999900617", PeriodeQuery(periode="2024")
            )

    assert len(releves) == 6
