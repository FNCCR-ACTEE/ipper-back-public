"""Mock of the GRDF ADICT API, served as an ``httpx.MockTransport``.

Activated by ``GRDF_ADICT_MOCK_ENABLED=true``: the real client, parsing,
error mapping and token refresh run unchanged, only the network is replaced.
The scenario of a call is chosen per endpoint family by the last two
characters of the PCE (data endpoints, PUT droit_acces) or of the
``id_droit_acces`` (revocation, proofs); ``fixtures.json`` holds the bodies,
taken from the sandbox dataset (JDD BAS v1.4), and its ``ids`` maps list the
suffixes of each scenario.

A scenario is ``{"status", "ndjson": [records]}``, ``{"status", "json": body}``
or ``{"timeout": true}``. The ``{pce}`` placeholders of the bodies are
replaced by the requested identifier.

Access rights are stateful, within the process (the worker runs the
declaration, the revocation and the sync): a 201 on ``PUT droit_acces``
registers the right under an id derived from the PCE; ``/droits_acces``
returns the canned list plus the registered rights, shown ``Active`` (the
tacit activation GRDF applies to a legal entity after 2 days), ``Révoquée``
once a ``PATCH`` revoked them or ``Obsolète`` once their end date has passed.
``reset_fixtures_cache`` clears the registry.
"""

from datetime import date, datetime
import json
import logging
from pathlib import Path
import re
from typing import Any
import uuid

import httpx

from app.constants.grdf import (
    GRDF_ADICT_HISTORY_YEARS_INFORMATIVES,
    GRDF_ADICT_HISTORY_YEARS_PUBLIEES,
)
from app.core.settings import get_grdf_adict_settings
from app.exceptions.grdf import GrdfApiError


logger = logging.getLogger(__name__)

_fixtures_cache: dict | None = None
#: Access rights declared through the mock, by ``id_droit_acces``.
_droits_registry: dict[str, dict[str, Any]] = {}
_DROIT_ID_NAMESPACE = uuid.UUID("5b0c6d1e-2f1c-4c55-9d0a-6f3a1c0e2a51")

_PCE_ROUTE = re.compile(
    r"/pce/(?P<pce>[^/]+)/(?P<resource>donnees_consos_publiees|"
    r"donnees_consos_informatives|donnees_injections_publiees|"
    r"donnees_contractuelles|donnees_techniques|droit_acces)$"
)
_DROIT_ROUTE = re.compile(r"/droit_acces/(?P<id>[^/]+)(?P<preuves>/preuves)?$")

_RESOURCE_FAMILY = {
    "donnees_consos_publiees": "consos_publiees",
    "donnees_consos_informatives": "consos_informatives",
    "donnees_injections_publiees": "injections_publiees",
    "donnees_contractuelles": "donnees_contractuelles",
    "donnees_techniques": "donnees_techniques",
    "droit_acces": "droit_acces",
}


def _load_fixtures() -> dict:
    global _fixtures_cache
    if _fixtures_cache is not None:
        return _fixtures_cache
    settings = get_grdf_adict_settings()
    path = Path(settings.mock_fixtures_path)
    if not path.exists():
        raise GrdfApiError(f"Fichier fixtures mock GRDF introuvable : {path}")
    _fixtures_cache = json.loads(path.read_text(encoding="utf-8"))
    return _fixtures_cache


def reset_fixtures_cache() -> None:
    """Drop the cached fixtures and the registered access rights."""
    global _fixtures_cache
    _fixtures_cache = None
    _droits_registry.clear()


def mock_droit_id(pce: str) -> str:
    """Deterministic ``id_droit_acces`` of the right declared on ``pce``."""
    return str(uuid.uuid5(_DROIT_ID_NAMESPACE, pce))


def _register_droit(
    pce: str, request: httpx.Request, response: httpx.Response
) -> httpx.Response:
    """Give the right of a 201 its own id and remember it for the listing."""
    try:
        demande = json.loads(request.content or b"{}")
    except json.JSONDecodeError:
        demande = {}
    body = response.json()
    droit_id = mock_droit_id(pce)
    body["id_droit_acces"] = droit_id
    # The canned 201 carries the dates of the GRDF test set: answer with the
    # period that was asked, as GRDF does.
    for champ in ("date_debut_droit_acces", "date_fin_droit_acces"):
        if demande.get(champ):
            body[champ] = demande[champ]
    _droits_registry[droit_id] = {
        "id_droit_acces": droit_id,
        "id_pce": pce,
        "role_tiers": demande.get("role_tiers"),
        "raison_sociale_du_titulaire": demande.get("raison_sociale"),
        "courriel_titulaire": demande.get("courriel_titulaire"),
        "numero_telephone_mobile_titulaire": demande.get(
            "numero_telephone_mobile_titulaire"
        ),
        "code_postal": demande.get("code_postal"),
        "date_debut_droit_acces": demande.get("date_debut_droit_acces"),
        "date_fin_droit_acces": demande.get("date_fin_droit_acces"),
        "perim_donnees_conso_debut": demande.get("perim_donnees_conso_debut"),
        "perim_donnees_conso_fin": demande.get("perim_donnees_conso_fin"),
        "perim_donnees_contractuelles": demande.get("perim_donnees_contractuelles"),
        "perim_donnees_techniques": demande.get("perim_donnees_techniques"),
        "perim_donnees_informatives": demande.get("perim_donnees_informatives"),
        "perim_donnees_publiees": demande.get("perim_donnees_publiees"),
        "date_creation": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "etat_droit_acces": "Active",
        "date_revocation": None,
        "source_revocation": None,
        "parcours": "TIERS_DIRECT",
        "statut_controle_preuve": None,
    }
    return httpx.Response(response.status_code, json=body)


def _revoke_registered(droit_id: str) -> httpx.Response:
    droit = _droits_registry[droit_id]
    droit["etat_droit_acces"] = "Révoquée"
    droit["date_revocation"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    droit["source_revocation"] = "Tiers"
    return httpx.Response(
        200,
        json={
            "code_statut_traitement": "0000000000",
            "message_retour_traitement": "L'opération s'est déroulée avec succès.",
        },
    )


#: States of a registered right that its end date turns into ``Obsolète``.
_ETATS_VIVANTS = frozenset({"Active", "A valider"})


def _listed_droit(droit: dict[str, Any]) -> dict[str, Any]:
    """The registered right as ``/droits_acces`` lists it: a live right whose
    end date has passed is shown ``Obsolète``, as GRDF ends it by itself."""
    listed = dict(droit)
    date_fin = listed.get("date_fin_droit_acces")
    if (
        listed.get("etat_droit_acces") in _ETATS_VIVANTS
        and date_fin
        and date_fin < date.today().isoformat()
    ):
        listed["etat_droit_acces"] = "Obsolète"
    return listed


def get_scenario(family: str, identifiant: str) -> tuple[str, dict[str, Any]]:
    """Scenario name and definition of ``family`` for ``identifiant``."""
    fixtures = _load_fixtures()
    config = fixtures.get(family)
    if config is None:
        raise GrdfApiError(f"Famille mock GRDF inconnue : {family}")
    name = config.get("ids", {}).get(identifiant[-2:], config.get("default_scenario"))
    scenario = config.get("scenarios", {}).get(name)
    if scenario is None:
        raise GrdfApiError(f"Scénario mock GRDF inconnu : {family}/{name}")
    return name, scenario


def build_mock_transport() -> httpx.MockTransport:
    """The transport answering every ADICT and token call from the fixtures."""
    return httpx.MockTransport(handle_request)


def handle_request(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.endswith("/token"):
        return httpx.Response(200, json=_load_fixtures()["token"])

    match = _PCE_ROUTE.search(path)
    if match:
        family = _RESOURCE_FAMILY[match["resource"]]
        response = _render(family, match["pce"], request)
        if (
            family == "droit_acces"
            and request.method == "PUT"
            and response.status_code == 201
        ):
            return _register_droit(match["pce"], request, response)
        return response

    if path.endswith("/droits_acces"):
        return _render_droits_liste(request)

    match = _DROIT_ROUTE.search(path)
    if match:
        family = "preuves" if match["preuves"] else "revocation"
        if family == "revocation" and match["id"] in _droits_registry:
            return _revoke_registered(match["id"])
        return _render(family, match["id"], request)

    logger.warning("GRDF mock: route inconnue %s %s", request.method, path)
    return httpx.Response(
        404,
        json={"code": "0000000404", "message": f"Route mock inconnue : {path}"},
    )


#: History depth of the data endpoints (years), checked on ``date_debut`` like the BAS.
_HISTORY_YEARS = {
    "consos_publiees": GRDF_ADICT_HISTORY_YEARS_PUBLIEES,
    "consos_informatives": GRDF_ADICT_HISTORY_YEARS_INFORMATIVES,
    "injections_publiees": GRDF_ADICT_HISTORY_YEARS_PUBLIEES,
}
#: « Today » of the sandbox dataset: its passing cases (2021-2023) stay within
#: the 5 / 3 years of history from this date, its depth cases (2018, 2020) do
#: not. The real BAS keeps answering them whatever the current date.
MOCK_REFERENCE_DATE = date(2023, 10, 20)


def _period_scenario(family: str, request: httpx.Request) -> str | None:
    """The 400 scenario a period parameter triggers on the BAS, if any."""
    if family not in _HISTORY_YEARS:
        return None
    params = request.url.params
    date_debut, date_fin = params.get("date_debut"), params.get("date_fin")
    try:
        if date_fin and date.fromisoformat(date_fin) > date.today():
            return "future_end"
        if date_debut:
            years = _HISTORY_YEARS[family]
            floor = MOCK_REFERENCE_DATE.replace(year=MOCK_REFERENCE_DATE.year - years)
            if date.fromisoformat(date_debut) < floor:
                return "history_depth"
    except ValueError:
        return None
    return None


#: Postal code that the mock, like the BAS for a wrong one, refuses (409 1000000005).
MISMATCH_CODE_POSTAL = "00000"


def _droit_scenario(family: str, request: httpx.Request) -> str | None:
    """``cp_mismatch`` when a PUT droit_acces carries the mismatching postal code."""
    if family != "droit_acces" or request.method != "PUT":
        return None
    try:
        body = json.loads(request.content or b"{}")
    except json.JSONDecodeError:
        return None
    return "cp_mismatch" if body.get("code_postal") == MISMATCH_CODE_POSTAL else None


#: 200 block codes that still count as a passing answer (no data on the period).
_PASSING_CODES = frozenset({"1000008"})


def _is_passing(scenario: dict[str, Any]) -> bool:
    """True for a scenario that answers data (or « no data »), not a refusal."""
    if scenario.get("timeout") or int(scenario.get("status", 200)) >= 400:
        return False
    body = scenario.get("ndjson", scenario.get("json"))
    first = body[0] if isinstance(body, list) and body else body
    if not isinstance(first, dict):
        return True
    code = (first.get("statut_restitution") or {}).get("code")
    return not code or code in _PASSING_CODES


def _render(family: str, identifiant: str, request: httpx.Request) -> httpx.Response:
    """Answer from the suffix scenario, or from a forced one on a passing suffix.

    Like the BAS: a « non passant » PCE of the JDD answers its canned refusal
    whatever the parameters; the period rules (history depth, end in the
    future) and the postal code rule only replace a passing scenario.
    """
    name, scenario = get_scenario(family, identifiant)
    forced = _period_scenario(family, request) or _droit_scenario(family, request)
    if forced is not None and _is_passing(scenario):
        forced_scenario = _load_fixtures()[family].get("scenarios", {}).get(forced)
        if forced_scenario is not None:
            name, scenario = forced, forced_scenario
    logger.debug(
        "GRDF mock: %s %s -> %s/%s", request.method, request.url.path, family, name
    )
    if scenario.get("timeout"):
        raise httpx.ReadTimeout("GRDF mock timeout", request=request)
    status = int(scenario.get("status", 200))
    if "ndjson" in scenario:
        records = [_fill(record, identifiant) for record in scenario["ndjson"]]
        return httpx.Response(
            status,
            text="\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
            headers={"content-type": "application/x-ndjson"},
        )
    return httpx.Response(status, json=_fill(scenario.get("json", {}), identifiant))


def _render_droits_liste(request: httpx.Request) -> httpx.Response:
    _, scenario = get_scenario("droits_acces", "")
    canned = list(scenario["ndjson"])
    # Registered rights go before the trailer (the record without an id).
    trailer = [r for r in canned if "id_droit_acces" not in r]
    records = (
        [r for r in canned if "id_droit_acces" in r]
        + [_listed_droit(r) for r in _droits_registry.values()]
        + trailer
    )
    if request.method == "POST":
        try:
            filtre = json.loads(request.content or b"{}")
        except json.JSONDecodeError:
            filtre = {}
        wanted = set(filtre.get("id_pce") or [])
        if wanted:
            records = [r for r in records if "id_pce" not in r or r["id_pce"] in wanted]
    return httpx.Response(
        200,
        text="\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        headers={"content-type": "application/x-ndjson"},
    )


def _fill(obj: Any, identifiant: str) -> Any:
    if isinstance(obj, dict):
        return {k: _fill(v, identifiant) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fill(v, identifiant) for v in obj]
    if obj == "{pce}":
        return identifiant
    return obj
