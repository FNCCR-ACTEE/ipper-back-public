"""Mock implementation of the Enedis SGE consulter-dtc operation.

Reads scenarios from a JSON fixture file and builds real lxml SOAP envelopes
so that downstream parsing in ``pdl_enedis.py`` works identically to the
production path.

Activated by ``ENEDIS_SGE_MOCK_ENABLED=true`` in the environment.
"""

import json
import logging
from pathlib import Path
from typing import Any

from lxml import etree

from app.core.settings import get_enedis_sge_settings
from app.exceptions.enedis import EnedisSgeApiError, EnedisSgeTimeoutError
from app.integrations.enedis.client import _RESPONSE_ENVELOPE
from app.integrations.enedis.sge_service import ConsulterDtcResult


logger = logging.getLogger(__name__)

_SGE_NS = "http://www.enedis.fr/sge/b2b/services/consulterdonneestechniquescontractuelles/v1.0"
_TECH_NS = "http://www.enedis.fr/sge/b2b/technique/v1.0"
_SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"

_SUCCESS_CODE = "SGT200"
_UNKNOWN_CODE = "SGT4F8"

_fixtures_cache: dict | None = None


def _load_fixtures() -> dict:
    global _fixtures_cache
    if _fixtures_cache is not None:
        return _fixtures_cache
    settings = get_enedis_sge_settings()
    path = Path(settings.mock_fixtures_path)
    if not path.exists():
        raise EnedisSgeApiError(f"Fichier fixtures mock introuvable : {path}")
    _fixtures_cache = json.loads(path.read_text(encoding="utf-8"))
    return _fixtures_cache


def _get_scenario(pdl_identifier: str) -> tuple[str, dict[str, Any]]:
    fixtures = _load_fixtures()
    suffix = pdl_identifier[-2:]
    pdl_config = fixtures.get("pdls", {}).get(suffix)
    if pdl_config is not None:
        return pdl_config["scenario"], pdl_config.get("data", {})
    default = fixtures.get("default_scenario", "success")
    return default, {}


def _q(local: str) -> str:
    return f"{{{_SGE_NS}}}{local}"


def _add_code_libelle(
    parent: etree._Element, tag_local: str, data: dict, key: str
) -> None:
    """Emit a ``<tag code="..."><libelle>...</libelle></tag>`` element.

    Driven by the ``{key}_code`` / ``{key}_libelle`` fixture entries; nothing
    is emitted when both are absent (block omitted, like the real SGE).
    """
    code = data.get(f"{key}_code")
    libelle = data.get(f"{key}_libelle")
    if code is None and libelle is None:
        return
    el = etree.SubElement(parent, tag_local, attrib={"code": code} if code else {})
    if libelle:
        etree.SubElement(el, "libelle").text = libelle


def _set_optional(parent: etree._Element, tag_local: str, value: str | None):
    # ``point`` and its children are unprefixed (no namespace) on the real wire.
    if value is not None:
        etree.SubElement(parent, tag_local).text = value


def _build_mock_envelope(
    pdl_identifier: str,
    data: dict[str, Any],
    autorisation_client: bool,
    code: str = _SUCCESS_CODE,
    libelle: str = "Succès",
) -> etree._Element:
    nsmap = {"soap": _SOAP_NS, "tech": _TECH_NS, "sc": _SGE_NS}
    envelope = etree.Element(f"{{{_SOAP_NS}}}Envelope", nsmap=nsmap)

    header = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Header")
    acquittement = etree.SubElement(header, f"{{{_TECH_NS}}}acquittement")
    # Enedis sends ``resultat`` unprefixed (empty namespace); mirror that here
    # so the mock stays faithful to the real wire format.
    resultat = etree.SubElement(acquittement, "resultat")
    resultat.set("code", code)
    resultat.text = libelle

    body = etree.SubElement(envelope, f"{{{_SOAP_NS}}}Body")
    # Only the response wrapper is namespaced; <point> and below are unprefixed.
    response_el = etree.SubElement(
        body, _q("consulterDonneesTechniquesContractuellesResponse")
    )
    point = etree.SubElement(response_el, "point", attrib={"id": pdl_identifier})

    donnees = etree.SubElement(point, "donneesGenerales")
    etree.SubElement(donnees, "etatContractuel").text = data.get(
        "etat_contractuel", "SERVC"
    )

    adresse = etree.SubElement(donnees, "adresseInstallation")
    _set_optional(
        adresse,
        "escalierEtEtageEtAppartement",
        data.get("adresse_escalier_etage_appartement"),
    )
    _set_optional(adresse, "batiment", data.get("adresse_batiment"))
    _set_optional(adresse, "numeroEtNomVoie", data.get("adresse_voie"))
    _set_optional(adresse, "lieuDit", data.get("adresse_lieu_dit"))
    _set_optional(adresse, "codePostal", data.get("adresse_code_postal"))
    # Enedis nests the commune name in a <libelle> child.
    commune_libelle = data.get("adresse_commune")
    if commune_libelle is not None:
        commune_code = data.get("adresse_commune_code")
        attrib = {"code": commune_code} if commune_code else {}
        commune = etree.SubElement(adresse, "commune", attrib=attrib)
        etree.SubElement(commune, "libelle").text = commune_libelle

    segment_code = data.get("segment_code")
    if segment_code:
        etree.SubElement(donnees, "segment", attrib={"code": segment_code})

    # situationAlimentation (connection power) is returned even without consent.
    raccordement_valeur = data.get("puissance_raccordement")
    if raccordement_valeur is not None:
        alimentation = etree.SubElement(point, "situationAlimentation")
        principale = etree.SubElement(alimentation, "alimentationPrincipale")
        raccordement = etree.SubElement(principale, "puissanceRaccordementSoutirage")
        etree.SubElement(raccordement, "valeur").text = str(raccordement_valeur)
        etree.SubElement(raccordement, "unite").text = data.get(
            "puissance_unite", "kVA"
        )

    situation_comptage = etree.SubElement(point, "situationComptage")
    dispositif = etree.SubElement(situation_comptage, "dispositifComptage")

    tc_code = data.get("type_comptage_code", "")
    tc_attrib = {"code": tc_code} if tc_code else {}
    type_comptage = etree.SubElement(dispositif, "typeComptage", attrib=tc_attrib)
    tc_libelle = data.get("type_comptage_libelle")
    if tc_libelle:
        etree.SubElement(type_comptage, "libelle").text = tc_libelle

    tic = data.get("tic_activee")
    tele_acces = data.get("parametres_tele_acces")
    if tic is not None or tele_acces:
        compteurs = etree.SubElement(dispositif, "compteurs")
        compteur = etree.SubElement(compteurs, "compteur")
        etree.SubElement(compteur, "matricule").text = "MOCK_001"
        if tic is not None:
            etree.SubElement(compteur, "ticActivee").text = str(tic).lower()
        # C1-C4 meters read through a tele-access phone line carry a
        # parametresTeleAcces block instead of TIC indicators.
        if tele_acces:
            acces = etree.SubElement(compteur, "parametresTeleAcces")
            etree.SubElement(acces, "numeroTelephone").text = "0102030405"
            # Guide DTC 0464 §4.2.3.1.1.1.1: « Partagée » or « Dédiée ».
            etree.SubElement(acces, "etatLigneTelephonique").text = "Dédiée"

    caracteristiques = etree.SubElement(situation_comptage, "caracteristiquesReleve")
    for tag, key in (
        ("modeTraitement", "mode_traitement"),
        ("periodicite", "periodicite"),
        ("plageReleve", "plage_releve"),
    ):
        _add_code_libelle(caracteristiques, tag, data, key)
    if len(caracteristiques) == 0:
        situation_comptage.remove(caracteristiques)

    _add_code_libelle(situation_comptage, "modeReleve", data, "mode_releve")
    _add_code_libelle(situation_comptage, "mediaReleve", data, "media_releve")

    if autorisation_client:
        puissance = data.get("puissance_valeur")
        if puissance is not None:
            contractuelle = etree.SubElement(point, "situationContractuelle")
            structure = etree.SubElement(contractuelle, "structureTarifaire")
            puissance_el = etree.SubElement(structure, "puissanceSouscriteMax")
            etree.SubElement(puissance_el, "valeur").text = str(puissance)
            etree.SubElement(puissance_el, "unite").text = data.get(
                "puissance_unite", "kVA"
            )

    return envelope


async def mock_consulter_dtc(
    pdl_identifier: str, autorisation_client: bool
) -> ConsulterDtcResult:
    scenario, data = _get_scenario(pdl_identifier)
    logger.info(
        "SGE mock consulter-dtc for PDL %s: scenario=%s, autorisation=%s",
        pdl_identifier,
        scenario,
        autorisation_client,
    )

    if scenario == "timeout":
        raise EnedisSgeTimeoutError()

    if scenario == "api_error":
        detail = data.get("error_detail", "Erreur mock SGE")
        raise EnedisSgeApiError(detail)

    if scenario == "unknown":
        envelope = _build_mock_envelope(
            pdl_identifier,
            data={},
            autorisation_client=autorisation_client,
            code=_UNKNOWN_CODE,
            libelle="Point inconnu dans le SI Enedis",
        )
        _RESPONSE_ENVELOPE.set(envelope)
        return ConsulterDtcResult(
            exists=False,
            code=_UNKNOWN_CODE,
            libelle="Point inconnu dans le SI Enedis",
        )

    if scenario == "success":
        envelope = _build_mock_envelope(
            pdl_identifier,
            data=data,
            autorisation_client=autorisation_client,
            code=_SUCCESS_CODE,
            libelle="Succès",
        )
        _RESPONSE_ENVELOPE.set(envelope)
        return ConsulterDtcResult(
            exists=True,
            code=_SUCCESS_CODE,
            libelle="Succès",
        )

    if scenario == "success_no_consent":
        envelope = _build_mock_envelope(
            pdl_identifier,
            data=data,
            autorisation_client=False,
            code=_SUCCESS_CODE,
            libelle="Succès",
        )
        _RESPONSE_ENVELOPE.set(envelope)
        return ConsulterDtcResult(
            exists=True,
            code=_SUCCESS_CODE,
            libelle="Succès",
        )

    raise EnedisSgeApiError(f"Scénario mock inconnu : {scenario}")


def reset_fixtures_cache() -> None:
    global _fixtures_cache
    _fixtures_cache = None
