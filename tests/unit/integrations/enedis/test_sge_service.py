"""Unit tests for the Enedis SGE service wrapper.

The zeep ``AsyncClient`` is fully mocked: we never instantiate the real
client during unit tests, so the WSDL is not parsed and no I/O is attempted.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from lxml import etree
import pytest
import zeep.exceptions

from app.exceptions.enedis import EnedisSgeApiError, EnedisSgeTimeoutError
from app.integrations.enedis.sge_service import (
    ConsulterDtcResult,
    consulter_dtc,
)


_TECH_NS = "http://www.enedis.fr/sge/b2b/technique/v1.0"
_SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"


def _build_envelope(code: str, libelle: str = "Succès"):
    """Build a minimal SOAP envelope carrying a given acquittement code.

    Faithful to the real Enedis wire format: ``acquittement`` is in the
    technique namespace but its child ``resultat`` is unprefixed (empty
    namespace). See traces/dtc_25946599093143_proxy.xml in the ipper-enedis repo.
    """
    nsmap = {"soap": _SOAP_NS, "tech": _TECH_NS}
    envelope = etree.Element(f"{{{_SOAP_NS}}}Envelope", nsmap=nsmap)
    header = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Header")
    acquittement = etree.SubElement(header, f"{{{_TECH_NS}}}acquittement")
    resultat = etree.SubElement(acquittement, "resultat")
    resultat.set("code", code)
    resultat.text = libelle
    return envelope


def _fake_settings():
    settings = MagicMock()
    settings.mock_enabled = False
    settings.login_demandeur = "test-demandeur@example.com"
    settings.login_utilisateur = "test-utilisateur@example.com"
    return settings


def _patch_client(envelope, raise_on_call=None):
    """Patch the lazily-built zeep client and the ContextVar capture.

    Returns the AsyncMock used for the SOAP operation so callers can assert.
    """
    operation = AsyncMock()
    if raise_on_call is not None:
        operation.side_effect = raise_on_call
    fake_client = MagicMock()
    fake_client.service.consulterDonneesTechniquesContractuelles = operation
    fake_client.get_element.return_value = lambda **_: MagicMock()
    return fake_client, operation


class TestConsulterDtc:
    @pytest.mark.asyncio
    async def test_parses_unprefixed_resultat_as_enedis_sends_it(self):
        # Regression: Enedis returns <resultat> in the empty namespace, nested
        # under a tech-namespaced <acquittement>. A parser that looks for
        # {tech}resultat misses it and raises "acquittement absent" (HTTP 502).
        nsmap = {"soap": _SOAP_NS}
        envelope = etree.Element(f"{{{_SOAP_NS}}}Envelope", nsmap=nsmap)
        header = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Header")
        acquittement = etree.SubElement(
            header, f"{{{_TECH_NS}}}acquittement", nsmap={"ns4": _TECH_NS}
        )
        resultat = etree.SubElement(acquittement, "resultat")
        resultat.set("code", "SGT200")
        resultat.text = "Succès"

        fake_client, _ = _patch_client(envelope)
        with (
            patch(
                "app.integrations.enedis.sge_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_sge_client",
                AsyncMock(return_value=fake_client),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_last_response_envelope",
                return_value=envelope,
            ),
        ):
            result = await consulter_dtc("25946599093143", autorisation_client=True)

        assert result == ConsulterDtcResult(
            exists=True, code="SGT200", libelle="Succès"
        )

    @pytest.mark.asyncio
    async def test_returns_exists_true_for_sgt200(self):
        envelope = _build_envelope(code="SGT200", libelle="Succès")
        fake_client, operation = _patch_client(envelope)
        with (
            patch(
                "app.integrations.enedis.sge_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_sge_client",
                AsyncMock(return_value=fake_client),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_last_response_envelope",
                return_value=envelope,
            ),
        ):
            result = await consulter_dtc("25946599093143", autorisation_client=True)

        assert result == ConsulterDtcResult(
            exists=True, code="SGT200", libelle="Succès"
        )
        operation.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_returns_exists_false_for_business_error_code(self):
        envelope = _build_envelope(code="SGT4F8", libelle="Point inconnu")
        fake_client, _ = _patch_client(envelope)
        with (
            patch(
                "app.integrations.enedis.sge_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_sge_client",
                AsyncMock(return_value=fake_client),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_last_response_envelope",
                return_value=envelope,
            ),
        ):
            result = await consulter_dtc("00000000000000", autorisation_client=True)

        assert result.exists is False
        assert result.code == "SGT4F8"
        assert result.libelle == "Point inconnu"

    @pytest.mark.asyncio
    async def test_timeout_raises_timeout_error(self):
        fake_client, _ = _patch_client(
            envelope=None,
            raise_on_call=httpx.TimeoutException("read timeout"),
        )
        with (
            patch(
                "app.integrations.enedis.sge_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_sge_client",
                AsyncMock(return_value=fake_client),
            ),
        ):
            with pytest.raises(EnedisSgeTimeoutError):
                await consulter_dtc("25946599093143", autorisation_client=True)

    @pytest.mark.asyncio
    async def test_transport_error_raises_api_error(self):
        fake_client, _ = _patch_client(
            envelope=None,
            raise_on_call=httpx.ConnectError("proxy unreachable"),
        )
        with (
            patch(
                "app.integrations.enedis.sge_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_sge_client",
                AsyncMock(return_value=fake_client),
            ),
        ):
            with pytest.raises(EnedisSgeApiError):
                await consulter_dtc("25946599093143", autorisation_client=True)

    @pytest.mark.asyncio
    async def test_soap_fault_returns_non_existence_with_code(self):
        envelope = _build_envelope(code="SGT401", libelle="Habilitation refusée")
        fault = zeep.exceptions.Fault(
            message="Habilitation refusée", code="soap:Server"
        )
        fake_client, _ = _patch_client(envelope=envelope, raise_on_call=fault)
        with (
            patch(
                "app.integrations.enedis.sge_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_sge_client",
                AsyncMock(return_value=fake_client),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_last_response_envelope",
                return_value=envelope,
            ),
        ):
            result = await consulter_dtc("25946599093143", autorisation_client=True)

        assert result.exists is False
        assert result.code == "SGT401"

    @pytest.mark.asyncio
    async def test_missing_acquittement_raises_api_error(self):
        # Envelope without a <resultat> element: protocol is broken.
        nsmap = {"soap": _SOAP_NS}
        envelope = etree.Element(f"{{{_SOAP_NS}}}Envelope", nsmap=nsmap)
        etree.SubElement(envelope, f"{{{_SOAP_NS}}}Header")

        fake_client, _ = _patch_client(envelope)
        with (
            patch(
                "app.integrations.enedis.sge_service.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_sge_client",
                AsyncMock(return_value=fake_client),
            ),
            patch(
                "app.integrations.enedis.sge_service.get_last_response_envelope",
                return_value=envelope,
            ),
        ):
            with pytest.raises(EnedisSgeApiError):
                await consulter_dtc("25946599093143", autorisation_client=True)
