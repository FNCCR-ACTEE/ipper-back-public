"""Unit tests for the Enedis SGE mock service.

Validates that the mock produces envelopes identical to what the real zeep
client would return, and that all scenarios behave correctly.
"""

import json
from unittest.mock import patch

import pytest

from app.exceptions.enedis import EnedisSgeApiError, EnedisSgeTimeoutError
from app.integrations.enedis.client import get_last_response_envelope
from app.integrations.enedis.mock.mock_sge_service import (
    ConsulterDtcResult,
    mock_consulter_dtc,
    reset_fixtures_cache,
)
from app.services.pdl_enedis import _parse_point_payload


_FIXTURES = {
    "default_scenario": "success",
    "pdls": {
        "00": {
            "scenario": "success",
            "data": {
                "type_comptage_libelle": "CCB+",
                "type_comptage_code": "AMM_OR_AMM",
                "segment_code": "C5",
                "puissance_valeur": "9",
                "puissance_raccordement": "9",
                "puissance_unite": "kVA",
                "adresse_voie": "10 RUE DE LA PAIX",
                "adresse_code_postal": "75002",
                "adresse_commune": "PARIS",
                "tic_activee": "true",
                "mode_releve_code": "TRLV",
                "mode_releve_libelle": "Télérelevé",
                "media_releve_libelle": "Téléreport",
                "mode_traitement_libelle": "Mesures brutes",
                "periodicite_libelle": "Quotidienne",
                "etat_contractuel": "SERVC",
            },
        },
        "11": {
            "scenario": "success_no_consent",
            "data": {
                "type_comptage_libelle": "CCB+",
                "type_comptage_code": "AMM_OR_AMM",
                "segment_code": "C5",
                "puissance_valeur": "9",
                "puissance_raccordement": "9",
                "puissance_unite": "kVA",
                "adresse_voie": "10 RUE DE LA PAIX",
                "adresse_code_postal": "75002",
                "adresse_commune": "PARIS",
                "tic_activee": "true",
                "etat_contractuel": "SERVC",
            },
        },
        "22": {
            "scenario": "success",
            "data": {
                "type_comptage_libelle": "CBE",
                "type_comptage_code": "AMM",
                "segment_code": "C4",
                "puissance_valeur": "36",
                "puissance_raccordement": "36",
                "adresse_voie": "5 AVENUE DES CHAMPS ELYSEES",
                "adresse_code_postal": "75008",
                "adresse_commune": "PARIS",
                "tic_activee": "false",
                "parametres_tele_acces": True,
                "mode_releve_libelle": "Télérelevé",
                "media_releve_libelle": "Téléaccès",
                "mode_traitement_libelle": "Mesures corrigées",
                "periodicite_libelle": "Hebdomadaire",
                "etat_contractuel": "SERVC",
            },
        },
        "99": {
            "scenario": "success",
            "data": {
                "type_comptage_libelle": "CBE",
                "type_comptage_code": "AMM",
                "segment_code": "C4",
                "puissance_valeur": "36",
                "puissance_raccordement": "36",
                "adresse_voie": "12 RUE DU FAUBOURG",
                "adresse_code_postal": "69001",
                "adresse_commune": "LYON",
                "tic_activee": "false",
                "mode_releve_libelle": "Relevé sur site",
                "media_releve_libelle": "Courrier",
                "periodicite_libelle": "Semestrielle",
                "etat_contractuel": "SERVC",
            },
        },
        "33": {"scenario": "unknown"},
        "44": {"scenario": "timeout"},
        "55": {
            "scenario": "api_error",
            "error_detail": "mock error",
        },
    },
}


@pytest.fixture(autouse=True)
def _mock_settings(tmp_path):
    fixtures_path = tmp_path / "fixtures.json"
    fixtures_path.write_text(json.dumps(_FIXTURES), encoding="utf-8")

    mock_settings = type(
        "FakeSettings",
        (),
        {
            "mock_enabled": True,
            "mock_fixtures_path": str(fixtures_path),
        },
    )()
    with patch(
        "app.integrations.enedis.mock.mock_sge_service.get_enedis_sge_settings",
        return_value=mock_settings,
    ):
        reset_fixtures_cache()
        yield
    reset_fixtures_cache()


class TestMockConsulterDtcSuccess:
    async def test_returns_exists_true(self):
        result = await mock_consulter_dtc("12345678901200", autorisation_client=True)
        assert result == ConsulterDtcResult(
            exists=True, code="SGT200", libelle="Succès"
        )

    async def test_sets_response_envelope(self):
        await mock_consulter_dtc("12345678901200", autorisation_client=True)
        envelope = get_last_response_envelope()
        assert envelope is not None

    async def test_with_consent_includes_puissance(self):
        await mock_consulter_dtc("12345678901200", autorisation_client=True)
        envelope = get_last_response_envelope()
        data = _parse_point_payload(envelope)
        assert data.puissance_souscrite == 9.0

    async def test_without_consent_uses_connection_power(self):
        # Without consent SGE omits the contractual puissanceSouscriteMax but
        # still returns the connection power; the parser falls back to it.
        await mock_consulter_dtc("12345678901200", autorisation_client=False)
        envelope = get_last_response_envelope()
        data = _parse_point_payload(envelope)
        assert data.puissance_souscrite == 9.0

    async def test_envelope_parsed_correctly(self):
        await mock_consulter_dtc("12345678901200", autorisation_client=True)
        envelope = get_last_response_envelope()
        data = _parse_point_payload(envelope)
        assert data.marque_modele == "CCB+"
        assert data.tarif == "C5"
        assert data.est_communicant is True
        assert data.adresse_installation is not None
        assert data.adresse_installation.commune == "PARIS"
        assert data.adresse_installation.numero_et_nom_voie == "10 RUE DE LA PAIX"
        assert data.adresse_installation.code_postal == "75002"
        assert "10 RUE DE LA PAIX" in (data.description or "")


class TestMockConsulterDtcSuccessNoConsent:
    async def test_returns_exists_true(self):
        result = await mock_consulter_dtc("12345678901211", autorisation_client=True)
        assert result.exists is True
        assert result.code == "SGT200"

    async def test_forces_no_contractual_data_even_with_consent(self):
        await mock_consulter_dtc("12345678901211", autorisation_client=True)
        envelope = get_last_response_envelope()
        # The scenario forces the no-consent shape: no situationContractuelle
        # block, so puissance comes from the connection power fallback only.
        assert not list(envelope.iter("{*}situationContractuelle"))
        data = _parse_point_payload(envelope)
        assert data.puissance_souscrite == 9.0

    async def test_technical_data_still_present(self):
        await mock_consulter_dtc("12345678901211", autorisation_client=True)
        envelope = get_last_response_envelope()
        data = _parse_point_payload(envelope)
        assert data.marque_modele == "CCB+"
        assert data.tarif == "C5"
        assert data.est_communicant is True


class TestMockConsulterDtcReleveMetadata:
    """The mock mirrors the SGE relève blocks (modeReleve, mediaReleve,
    caracteristiquesReleve, parametresTeleAcces) driven by fixture keys."""

    @staticmethod
    async def _situation_comptage(pdl_identifier: str):
        await mock_consulter_dtc(pdl_identifier, autorisation_client=True)
        envelope = get_last_response_envelope()
        return envelope.find(".//situationComptage")

    async def test_telereleve_linky_emits_mode_and_media(self):
        situation = await self._situation_comptage("12345678901200")
        mode = situation.find("modeReleve")
        assert mode.get("code") == "TRLV"
        assert mode.findtext("libelle") == "Télérelevé"
        media = situation.find("mediaReleve")
        assert media.get("code") is None
        assert media.findtext("libelle") == "Téléreport"
        caracteristiques = situation.find("caracteristiquesReleve")
        assert caracteristiques.findtext("modeTraitement/libelle") == "Mesures brutes"
        assert caracteristiques.findtext("periodicite/libelle") == "Quotidienne"
        assert caracteristiques.find("plageReleve") is None
        assert situation.find(".//compteur/parametresTeleAcces") is None

    async def test_tele_acces_meter_emits_parametres_tele_acces(self):
        situation = await self._situation_comptage("12345678901222")
        compteur = situation.find(".//compteur")
        assert compteur.findtext("ticActivee") == "false"
        acces = compteur.find("parametresTeleAcces")
        assert acces.findtext("numeroTelephone") == "0102030405"
        assert acces.findtext("etatLigneTelephonique") == "Dédiée"
        assert situation.findtext("mediaReleve/libelle") == "Téléaccès"
        # Tele-access line = remotely read meter (C1-C4).
        data = _parse_point_payload(get_last_response_envelope())
        assert data.est_communicant is True

    async def test_on_site_reading_has_no_remote_signal(self):
        situation = await self._situation_comptage("12345678901299")
        assert situation.findtext("modeReleve/libelle") == "Relevé sur site"
        assert situation.findtext("mediaReleve/libelle") == "Courrier"
        assert situation.find("modeReleve").get("code") is None
        assert situation.find(".//compteur/parametresTeleAcces") is None
        assert situation.findtext(".//compteur/ticActivee") == "false"
        # Relevé sur site (PLAC): no remote-reading signal at all.
        data = _parse_point_payload(get_last_response_envelope())
        assert data.est_communicant is False
        assert data.tarif == "C4"

    async def test_without_releve_keys_blocks_are_omitted(self):
        situation = await self._situation_comptage("99999999999998")
        assert situation.find("modeReleve") is None
        assert situation.find("mediaReleve") is None
        assert situation.find("caracteristiquesReleve") is None


class TestMockConsulterDtcUnknown:
    async def test_returns_exists_false(self):
        result = await mock_consulter_dtc("12345678901233", autorisation_client=True)
        assert result.exists is False
        assert result.code == "SGT4F8"

    async def test_sets_envelope(self):
        await mock_consulter_dtc("12345678901233", autorisation_client=True)
        assert get_last_response_envelope() is not None


class TestMockConsulterDtcTimeout:
    async def test_raises_timeout_error(self):
        with pytest.raises(EnedisSgeTimeoutError):
            await mock_consulter_dtc("12345678901244", autorisation_client=True)


class TestMockConsulterDtcApiError:
    async def test_raises_api_error(self):
        with pytest.raises(EnedisSgeApiError):
            await mock_consulter_dtc("12345678901255", autorisation_client=True)


class TestMockConsulterDtcDefaultScenario:
    async def test_unlisted_pdl_uses_default(self):
        result = await mock_consulter_dtc("99999999999998", autorisation_client=True)
        assert result.exists is True
        assert result.code == "SGT200"

    async def test_unlisted_pdl_has_empty_data(self):
        await mock_consulter_dtc("99999999999998", autorisation_client=True)
        envelope = get_last_response_envelope()
        data = _parse_point_payload(envelope)
        assert data.marque_modele is None
        assert data.puissance_souscrite is None
        assert data.tarif is None
