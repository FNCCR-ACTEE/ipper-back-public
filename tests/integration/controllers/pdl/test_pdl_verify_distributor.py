"""Integration tests for GET /pdls/verify-distributor.

Enedis SGE is fully mocked (we patch ``consulter_dtc`` and
``get_last_response_envelope`` at the service layer), and so is the GRDF
ADICT client (``get_grdf_adict_client``). The DB is real so we can exercise
the consent and access-right lookups.
"""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

from lxml import etree

from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.grdf_droit_acces_etat import GrdfDroitAccesEtatEnum
from app.enums.role import RoleEnum
from app.exceptions.enedis import EnedisSgeApiError, EnedisSgeTimeoutError
from app.exceptions.grdf import GrdfApiError, GrdfTimeoutError
from app.integrations.enedis.sge_service import ConsulterDtcResult
from app.integrations.grdf.model import (
    DonneesContractuellesResponse,
    DonneesTechniquesResponse,
)
from app.models.consentement_collecte import ConsentementCollecte
from app.models.grdf_droit_acces import GrdfDroitAcces

from tests.factory.pdl import PDLGazNaturelFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


_CONSULTER_DTC_PATH = "app.services.pdl_enedis.consulter_dtc"
_ENVELOPE_PATH = "app.services.pdl_enedis.get_last_response_envelope"
_GRDF_CLIENT_PATH = "app.services.pdl_grdf.get_grdf_adict_client"
_PCE = "09999999900617"
_GRDF_CONTRACTUELLES = {
    "pce": {"id_pce": _PCE},
    "donnees_contractuelles": {
        "date_mes": "2021-08-02",
        "tarif_acheminement": "T1",
        "car": {"car_actuelle": "2667", "car_future": "2008"},
        "profil": {"profil_type_actuel": "P011", "profil_type_futur": None},
    },
    "statut_restitution": None,
}
_GRDF_TECHNIQUES = {
    "pce": {"id_pce": _PCE},
    "donnees_techniques": {
        "situation_compteur": {
            "numero_rue": "6",
            "nom_rue": "RUE CONDORCET",
            "complement_adresse": None,
            "code_postal": "75009",
            "commune": "PARIS",
        },
        "caracteristiques_compteur": {"frequence": "1M", "matricule_compteur": "117"},
    },
    "statut_restitution": None,
}


def _build_point_envelope(
    *,
    type_comptage_libelle: str = "CCB+",
    type_comptage_code: str = "AMM_OR_AMM",
    segment_code: str = "C5",
    puissance_valeur: str = "9",
    adresse_voie: str = "10 RUE DE LA PAIX",
    adresse_commune: str = "PARIS",
    tic_activee: str = "true",
    include_contractuelle: bool = True,
    puissance_raccordement: str = "9",
):
    """Build a minimal point payload mirroring an SGE consulter-dtc response.

    Mirrors the real Enedis shape: ``<point>`` and its children are in NO
    namespace (only the SOAP response wrapper is namespaced) and the commune
    name is nested in a ``<libelle>`` child. ``situationAlimentation`` (the
    connection power) is always returned by SGE, even without consent.
    """
    point = etree.Element("point", attrib={"id": "12345678901234"})

    donnees = etree.SubElement(point, "donneesGenerales")
    etree.SubElement(donnees, "etatContractuel").text = "SERVC"
    adresse = etree.SubElement(donnees, "adresseInstallation")
    etree.SubElement(adresse, "numeroEtNomVoie").text = adresse_voie
    commune = etree.SubElement(adresse, "commune", attrib={"code": "75056"})
    etree.SubElement(commune, "libelle").text = adresse_commune
    if segment_code is not None:
        etree.SubElement(donnees, "segment", attrib={"code": segment_code})

    if puissance_raccordement is not None:
        alimentation = etree.SubElement(point, "situationAlimentation")
        principale = etree.SubElement(alimentation, "alimentationPrincipale")
        raccordement = etree.SubElement(principale, "puissanceRaccordementSoutirage")
        etree.SubElement(raccordement, "valeur").text = puissance_raccordement
        etree.SubElement(raccordement, "unite").text = "kVA"

    situation_comptage = etree.SubElement(point, "situationComptage")
    dispositif = etree.SubElement(situation_comptage, "dispositifComptage")
    type_comptage = etree.SubElement(
        dispositif, "typeComptage", attrib={"code": type_comptage_code}
    )
    if type_comptage_libelle is not None:
        etree.SubElement(type_comptage, "libelle").text = type_comptage_libelle
    compteurs = etree.SubElement(dispositif, "compteurs")
    compteur = etree.SubElement(compteurs, "compteur")
    etree.SubElement(compteur, "matricule").text = "MAT_001"
    etree.SubElement(compteur, "ticActivee").text = tic_activee

    if include_contractuelle:
        contractuelle = etree.SubElement(point, "situationContractuelle")
        structure = etree.SubElement(contractuelle, "structureTarifaire")
        puissance = etree.SubElement(structure, "puissanceSouscriteMax")
        etree.SubElement(puissance, "valeur").text = puissance_valeur
        etree.SubElement(puissance, "unite").text = "kVA"

    return point


@asynccontextmanager
async def _grdf_client_cm(client):
    yield client


async def _grant_grdf_right(
    integration_db_session, *, op, granted_by_id, etat: GrdfDroitAccesEtatEnum
):
    """Gas PDL of the OP holding ``_PCE``, under an active GRDF consent, with
    an access right in the given state."""
    consent = ConsentementCollecte(
        op_id=op.id,
        provider=ConsentementProviderEnum.grdf.value,
        status=ConsentementCollecteStatutEnum.active.value,
        granted_by_id=granted_by_id,
    )
    integration_db_session.add(consent)
    pdl = await PDLGazNaturelFactory.create(
        session=integration_db_session,
        pdl_identifier=_PCE,
        op=op,
        type_energie="gaz_naturel",
    )
    await integration_db_session.flush()
    integration_db_session.add(
        GrdfDroitAcces(
            pdl_id=pdl.id,
            consentement_id=consent.id,
            id_droit_acces="droit-1",
            etat=etat.value,
        )
    )
    await integration_db_session.commit()


async def _grant_enedis_consent(integration_db_session, *, op_id: str, granted_by_id):
    consent = ConsentementCollecte(
        op_id=op_id,
        provider=ConsentementProviderEnum.enedis.value,
        status=ConsentementCollecteStatutEnum.active.value,
        granted_by_id=granted_by_id,
    )
    integration_db_session.add(consent)
    await integration_db_session.commit()


class TestPDLControllerVerifyDistributor:
    async def test_invalid_format_electricite_returns_400(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        sge_mock = AsyncMock()
        with patch(_CONSULTER_DTC_PATH, sge_mock):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": "abc",
                    "typeEnergie": "electricite",
                    "opId": str(pdl_hierarchy["op"].id),
                },
            )

        assert response.status_code == 400
        sge_mock.assert_not_awaited()

    async def test_gaz_naturel_invalid_pce_returns_400(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        client = AsyncMock()
        with patch(_GRDF_CLIENT_PATH, return_value=_grdf_client_cm(client)):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": "ABC-12345",
                    "typeEnergie": "gaz_naturel",
                    "opId": str(pdl_hierarchy["op"].id),
                },
            )

        assert response.status_code == 400
        client.donnees_contractuelles.assert_not_awaited()
        client.donnees_techniques.assert_not_awaited()

    async def test_gaz_naturel_without_consent_returns_partial_payload(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        client = AsyncMock()
        with patch(_GRDF_CLIENT_PATH, return_value=_grdf_client_cm(client)):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": _PCE,
                    "typeEnergie": "gaz_naturel",
                    "opId": str(pdl_hierarchy["op"].id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is None
        assert body["consentGiven"] is False
        assert body["code"] == "GRDF_DROIT_ACCES_REQUIS"
        assert body["distributeur"] == "grdf"
        assert body["data"] is None
        client.donnees_contractuelles.assert_not_awaited()
        client.donnees_techniques.assert_not_awaited()

    async def test_gaz_naturel_with_consent_but_no_active_right_makes_no_call(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        op_id = pdl_hierarchy["op"].id
        await _grant_grdf_right(
            integration_db_session,
            op=pdl_hierarchy["op"],
            granted_by_id=new_user.id,
            etat=GrdfDroitAccesEtatEnum.a_valider,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        client = AsyncMock()
        with patch(_GRDF_CLIENT_PATH, return_value=_grdf_client_cm(client)):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": _PCE,
                    "typeEnergie": "gaz_naturel",
                    "opId": str(op_id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is None
        assert body["consentGiven"] is False
        client.donnees_contractuelles.assert_not_awaited()

    async def test_gaz_naturel_with_active_right_returns_full_payload(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        op_id = pdl_hierarchy["op"].id
        await _grant_grdf_right(
            integration_db_session,
            op=pdl_hierarchy["op"],
            granted_by_id=new_user.id,
            etat=GrdfDroitAccesEtatEnum.active,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        client = AsyncMock()
        client.donnees_contractuelles.return_value = (
            DonneesContractuellesResponse.model_validate(_GRDF_CONTRACTUELLES)
        )
        client.donnees_techniques.return_value = (
            DonneesTechniquesResponse.model_validate(_GRDF_TECHNIQUES)
        )
        with patch(_GRDF_CLIENT_PATH, return_value=_grdf_client_cm(client)):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": _PCE,
                    "typeEnergie": "gaz_naturel",
                    "opId": str(op_id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is True
        assert body["consentGiven"] is True
        assert body["distributeur"] == "grdf"
        data = body["data"]
        assert data["consommationAnnuelleReference"] == 2667.0
        assert data["profilConsommation"] == "P011"
        assert data["optionTarifaire"] == "T1"
        assert data["dateMes"] == "2021-08-02"
        assert data["frequenceReleve"] == "1M"
        assert data["estCommunicant"] is True
        assert data["matriculeCompteur"] == "117"
        assert data["adresseInstallation"]["commune"] == "PARIS"
        client.donnees_contractuelles.assert_awaited_once_with(_PCE)
        client.donnees_techniques.assert_awaited_once_with(_PCE)

    async def test_gaz_naturel_grdf_timeout_returns_200_with_error_code(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        op_id = pdl_hierarchy["op"].id
        await _grant_grdf_right(
            integration_db_session,
            op=pdl_hierarchy["op"],
            granted_by_id=new_user.id,
            etat=GrdfDroitAccesEtatEnum.active,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        client = AsyncMock()
        client.donnees_contractuelles.side_effect = GrdfTimeoutError()
        with patch(_GRDF_CLIENT_PATH, return_value=_grdf_client_cm(client)):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": _PCE,
                    "typeEnergie": "gaz_naturel",
                    "opId": str(op_id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is None
        assert body["code"] == "GRDF_TIMEOUT"
        assert body["distributeur"] == "grdf"

    async def test_gaz_naturel_grdf_api_error_returns_200_with_error_code(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        op_id = pdl_hierarchy["op"].id
        await _grant_grdf_right(
            integration_db_session,
            op=pdl_hierarchy["op"],
            granted_by_id=new_user.id,
            etat=GrdfDroitAccesEtatEnum.active,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        client = AsyncMock()
        client.donnees_contractuelles.side_effect = GrdfApiError(
            "503", upstream_status=503
        )
        with patch(_GRDF_CLIENT_PATH, return_value=_grdf_client_cm(client)):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": _PCE,
                    "typeEnergie": "gaz_naturel",
                    "opId": str(op_id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is None
        assert body["code"] == "GRDF_ERROR"

    async def test_unknown_prm_returns_exists_false(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        sge_mock = AsyncMock(
            return_value=ConsulterDtcResult(
                exists=False, code="SGT4F8", libelle="Point inconnu"
            )
        )
        with (
            patch(_CONSULTER_DTC_PATH, sge_mock),
            patch(_ENVELOPE_PATH, return_value=None),
        ):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": "99999999999999",
                    "typeEnergie": "electricite",
                    "opId": str(pdl_hierarchy["op"].id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is False
        assert body["consentGiven"] is True
        assert body["code"] == "SGT4F8"
        assert body["data"] is None
        sge_mock.assert_awaited_once_with("99999999999999", autorisation_client=True)

    async def test_known_prm_with_consent_returns_full_payload(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        point = _build_point_envelope(
            type_comptage_libelle="CCB+",
            segment_code="C5",
            puissance_valeur="9",
            tic_activee="true",
            include_contractuelle=True,
        )
        sge_mock = AsyncMock(
            return_value=ConsulterDtcResult(
                exists=True, code="SGT200", libelle="Succès"
            )
        )
        with (
            patch(_CONSULTER_DTC_PATH, sge_mock),
            patch(_ENVELOPE_PATH, return_value=point),
        ):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": "12345678901234",
                    "typeEnergie": "electricite",
                    "opId": str(pdl_hierarchy["op"].id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is True
        assert body["consentGiven"] is True
        assert body["code"] == "SGT200"
        data = body["data"]
        assert data["marqueModele"] == "CCB+"
        assert data["puissanceSouscrite"] == 9.0
        assert data["tarif"] == "C5"
        assert data["estCommunicant"] is True
        assert "10 RUE DE LA PAIX" in (data["description"] or "")
        assert data["adresseInstallation"]["commune"] == "PARIS"
        sge_mock.assert_awaited_once_with("12345678901234", autorisation_client=True)

    async def test_non_communicant_meter(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        point = _build_point_envelope(tic_activee="false", include_contractuelle=True)
        sge_mock = AsyncMock(
            return_value=ConsulterDtcResult(
                exists=True, code="SGT200", libelle="Succès"
            )
        )
        with (
            patch(_CONSULTER_DTC_PATH, sge_mock),
            patch(_ENVELOPE_PATH, return_value=point),
        ):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": "12345678901234",
                    "typeEnergie": "electricite",
                    "opId": str(pdl_hierarchy["op"].id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["data"]["estCommunicant"] is False

    async def test_known_prm_without_consent_returns_partial_payload(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        # Without consent SGE returns the technical block but no
        # situationContractuelle (no puissanceSouscriteMax); the connection
        # power (puissanceRaccordementSoutirage) is still returned.
        point = _build_point_envelope(
            include_contractuelle=False,
            tic_activee="true",
            puissance_raccordement="9",
        )
        sge_mock = AsyncMock(
            return_value=ConsulterDtcResult(
                exists=True, code="SGT200", libelle="Succès"
            )
        )
        with (
            patch(_CONSULTER_DTC_PATH, sge_mock),
            patch(_ENVELOPE_PATH, return_value=point),
        ):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": "12345678901234",
                    "typeEnergie": "electricite",
                    "opId": str(pdl_hierarchy["op"].id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is True
        assert body["consentGiven"] is False
        data = body["data"]
        # No contractual block, so puissance falls back to the connection power.
        assert data["puissanceSouscrite"] == 9.0
        assert data["marqueModele"] == "CCB+"
        assert data["estCommunicant"] is True
        sge_mock.assert_awaited_once_with("12345678901234", autorisation_client=False)

    async def test_sge_timeout_returns_200_with_error_code(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        sge_mock = AsyncMock(side_effect=EnedisSgeTimeoutError())
        with patch(_CONSULTER_DTC_PATH, sge_mock):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": "12345678901234",
                    "typeEnergie": "electricite",
                    "opId": str(pdl_hierarchy["op"].id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is False
        assert body["code"] == "SGE_TIMEOUT"

    async def test_sge_api_error_returns_200_with_error_code(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        sge_mock = AsyncMock(side_effect=EnedisSgeApiError("proxy unreachable"))
        with patch(_CONSULTER_DTC_PATH, sge_mock):
            response = await authenticated_async_client.get(
                build_api_url("pdls/verify-distributor"),
                params={
                    "pdlIdentifier": "12345678901234",
                    "typeEnergie": "electricite",
                    "opId": str(pdl_hierarchy["op"].id),
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["exists"] is False
        assert body["code"] == "SGE_ERROR"
