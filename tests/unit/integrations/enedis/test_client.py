"""Unit tests for the Enedis SGE zeep client factory.

The vendored WSDL/XSD trees are parsed for real (local files, no network);
only the mTLS context is stubbed so no PEM material is needed.
"""

import os
import ssl
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from zeep import AsyncClient

from app.core.settings import EnedisSgeSettings
from app.integrations.enedis.client import (
    DTC_WSDL_PATH,
    MESURES_WSDL_PATH,
    get_sge_client,
    get_sge_mesures_client,
    reset_client_for_tests,
)


_BASE_URL = "https://sge-homologation.example.fr"


@pytest.fixture(autouse=True)
def _reset_clients():
    reset_client_for_tests()
    yield
    reset_client_for_tests()


def _fake_settings() -> SimpleNamespace:
    return SimpleNamespace(
        base_url=_BASE_URL,
        login_demandeur="demandeur@example.fr",
        login_utilisateur="utilisateur@example.fr",
        consulter_dtc_endpoint=(
            f"{_BASE_URL}/ConsultationDonneesTechniquesContractuelles/v1.0"
        ),
        consulter_mesures_endpoint=f"{_BASE_URL}/ConsultationMesuresDetaillees/v3.0",
        timeout_seconds=30.0,
    )


def _patched_factory_env():
    return (
        patch(
            "app.integrations.enedis.client.get_enedis_sge_settings",
            return_value=_fake_settings(),
        ),
        patch(
            "app.integrations.enedis.client._build_ssl_context",
            return_value=ssl.create_default_context(),
        ),
    )


class TestMesuresClient:
    def test_vendored_wsdl_parses_and_exposes_operation(self):
        client = AsyncClient(MESURES_WSDL_PATH)
        assert "consulterMesuresDetailleesV3" in client.service._binding._operations

    async def test_binding_address_overridden_to_configured_endpoint(self):
        settings_patch, ssl_patch = _patched_factory_env()
        with settings_patch, ssl_patch:
            client = await get_sge_mesures_client()
        assert (
            client.service._binding_options["address"]
            == f"{_BASE_URL}/ConsultationMesuresDetaillees/v3.0"
        )

    async def test_client_is_cached_until_reset(self):
        settings_patch, ssl_patch = _patched_factory_env()
        with settings_patch, ssl_patch:
            first = await get_sge_mesures_client()
            second = await get_sge_mesures_client()
            assert second is first
            reset_client_for_tests()
            rebuilt = await get_sge_mesures_client()
        assert rebuilt is not first


class TestDtcClientNonRegression:
    async def test_binding_address_overridden_to_dtc_endpoint(self):
        settings_patch, ssl_patch = _patched_factory_env()
        with settings_patch, ssl_patch:
            client = await get_sge_client()
        assert (
            client.service._binding_options["address"]
            == f"{_BASE_URL}/ConsultationDonneesTechniquesContractuelles/v1.0"
        )
        assert (
            "consulterDonneesTechniquesContractuelles"
            in client.service._binding._operations
        )

    async def test_both_clients_are_distinct_instances(self):
        settings_patch, ssl_patch = _patched_factory_env()
        with settings_patch, ssl_patch:
            dtc = await get_sge_client()
            mesures = await get_sge_mesures_client()
        assert dtc is not mesures


class TestMissingConnectionSettings:
    async def test_client_build_raises_clear_error_without_base_url(self):
        """
        GIVEN connection settings left empty (allowed for mock-only envs)
        WHEN a real SOAP client is requested
        THEN a RuntimeError names the missing variables instead of a cryptic
             httpx/zeep failure downstream
        """
        incomplete = _fake_settings()
        incomplete.base_url = ""
        with (
            patch(
                "app.integrations.enedis.client.get_enedis_sge_settings",
                return_value=incomplete,
            ),
            pytest.raises(RuntimeError, match="ENEDIS_SGE_BASE_URL"),
        ):
            await get_sge_mesures_client()


class TestEnedisSgeSettings:
    def test_instantiates_without_connection_env(self, monkeypatch):
        """
        GIVEN no ENEDIS_SGE_* connection variables in the environment
        WHEN the settings are instantiated (as the worker does at import time)
        THEN construction succeeds with empty connection fields, mock off
        """
        for var in [k for k in os.environ if k.startswith("ENEDIS_SGE_")]:
            monkeypatch.delenv(var, raising=False)

        settings = EnedisSgeSettings(_env_file=None)

        assert settings.base_url == ""
        assert settings.login_demandeur == ""
        assert settings.login_utilisateur == ""
        assert settings.mock_enabled is False

    def test_consulter_mesures_endpoint_derives_from_base_url(self):
        settings = EnedisSgeSettings(
            base_url="https://sge.example.fr",
            login_demandeur="demandeur@example.fr",
            login_utilisateur="utilisateur@example.fr",
        )
        assert (
            settings.consulter_mesures_endpoint
            == "https://sge.example.fr/ConsultationMesuresDetaillees/v3.0"
        )

    def test_wsdl_constants_point_to_vendored_files(self):
        assert os.path.isfile(DTC_WSDL_PATH)
        assert os.path.isfile(MESURES_WSDL_PATH)
