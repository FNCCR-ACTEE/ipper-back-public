"""ADICT request builders (pure, no I/O).

Each function returns a :class:`RequestSpec` describing the HTTP request to
send; the transport belongs to :mod:`app.integrations.grdf.client`. Local
validations (PCE format, proof files) raise ``ValueError`` before any call.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
import re
from typing import Any, Literal

from app.constants.grdf import GRDF_ADICT_MAX_PREUVE_BYTES, GRDF_ADICT_MAX_PREUVES
from app.constants.pattern import GRDF_PCE_PATTERN
from app.integrations.grdf.model import (
    DemandeDroitAcces,
    ListeAccesIn,
    PeriodeQuery,
    PreuveFichier,
)


JSON = "application/json"
NDJSON = "application/x-ndjson"

Method = Literal["GET", "POST", "PUT", "PATCH"]

_PCE_RE = re.compile(GRDF_PCE_PATTERN)


class Endpoint(StrEnum):
    """Endpoint family: a GRDF code is only unambiguous with it and the HTTP status."""

    TOKEN = "token"
    DROITS_ACCES = "droits_acces"
    DROIT_ACCES = "droit_acces"
    PREUVES = "preuves"
    CONSOS_PUBLIEES = "consos_publiees"
    CONSOS_INFORMATIVES = "consos_informatives"
    INJECTIONS_PUBLIEES = "injections_publiees"
    DONNEES_CONTRACTUELLES = "donnees_contractuelles"
    DONNEES_TECHNIQUES = "donnees_techniques"


#: httpx multipart tuple: (field name, (filename, content, content type)).
FilePart = tuple[str, tuple[str, bytes, str]]


@dataclass(frozen=True)
class RequestSpec:
    """Transport-agnostic description of an HTTP request."""

    method: Method
    path: str
    endpoint: Endpoint
    params: tuple[tuple[str, str], ...] = ()
    json_body: dict[str, Any] | None = None
    files: tuple[FilePart, ...] | None = None
    accept: str = JSON
    #: PCE or access-right identifier the request is about (for error messages).
    identifiant: str | None = None

    def params_list(self) -> list[tuple[str, str]]:
        return list(self.params)


def _pce_path(pce: str, suffix: str) -> tuple[str, str]:
    pce = (pce or "").strip()
    if not _PCE_RE.match(pce):
        raise ValueError(
            f"Identifiant PCE invalide : {pce!r} (14 chiffres ou GI suivi de "
            "6 chiffres attendus)."
        )
    return pce, f"/pce/{pce}/{suffix}"


def _droit_path(id_droit_acces: str, suffix: str = "") -> tuple[str, str]:
    id_droit_acces = (id_droit_acces or "").strip()
    if not id_droit_acces:
        raise ValueError("Identifiant de droit d'accès vide.")
    return id_droit_acces, f"/droit_acces/{id_droit_acces}{suffix}"


# -- access rights ----------------------------------------------------------


def lister_droits_acces() -> RequestSpec:
    """``GET /droits_acces``: every access right of the third party (NDJSON)."""
    return RequestSpec(
        method="GET",
        path="/droits_acces",
        endpoint=Endpoint.DROITS_ACCES,
        accept=NDJSON,
    )


def consulter_droits_acces(filtre: ListeAccesIn) -> RequestSpec:
    """``POST /droits_acces``: access rights matching ``filtre`` (NDJSON)."""
    return RequestSpec(
        method="POST",
        path="/droits_acces",
        endpoint=Endpoint.DROITS_ACCES,
        json_body=filtre.to_payload(),
        accept=NDJSON,
    )


def demander_droit_acces(pce: str, demande: DemandeDroitAcces) -> RequestSpec:
    """``PUT /pce/{pce}/droit_acces``: request an access right (201)."""
    pce, path = _pce_path(pce, "droit_acces")
    return RequestSpec(
        method="PUT",
        path=path,
        endpoint=Endpoint.DROIT_ACCES,
        json_body=demande.to_payload(),
        identifiant=pce,
    )


def revoquer_droit_acces(id_droit_acces: str) -> RequestSpec:
    """``PATCH /droit_acces/{id}``: revoke an access right."""
    identifiant, path = _droit_path(id_droit_acces)
    return RequestSpec(
        method="PATCH",
        path=path,
        endpoint=Endpoint.DROIT_ACCES,
        identifiant=identifiant,
    )


def transmettre_preuves(
    id_droit_acces: str, fichiers: Sequence[PreuveFichier]
) -> RequestSpec:
    """``PUT /droit_acces/{id}/preuves``: multipart upload of 1 to 3 proof files
    of at most 4 MiB each (field ``preuves``)."""
    identifiant, path = _droit_path(id_droit_acces, "/preuves")
    if not 1 <= len(fichiers) <= GRDF_ADICT_MAX_PREUVES:
        raise ValueError(f"Transmettre entre 1 et {GRDF_ADICT_MAX_PREUVES} preuves.")
    too_big = [
        f.filename for f in fichiers if len(f.content) > GRDF_ADICT_MAX_PREUVE_BYTES
    ]
    if too_big:
        raise ValueError(f"Preuves de plus de 4 Mo : {too_big!r}.")
    if any(not f.filename.strip() for f in fichiers):
        raise ValueError("Chaque preuve doit avoir un nom de fichier.")
    return RequestSpec(
        method="PUT",
        path=path,
        endpoint=Endpoint.PREUVES,
        files=tuple(
            ("preuves", (f.filename, f.content, f.content_type)) for f in fichiers
        ),
        identifiant=identifiant,
    )


# -- consumption / injection ------------------------------------------------


def _periode_spec(
    pce: str, suffix: str, endpoint: Endpoint, periode: PeriodeQuery
) -> RequestSpec:
    pce, path = _pce_path(pce, suffix)
    return RequestSpec(
        method="GET",
        path=path,
        endpoint=endpoint,
        params=tuple(periode.to_params().items()),
        accept=NDJSON,
        identifiant=pce,
    )


def consos_publiees(pce: str, periode: PeriodeQuery) -> RequestSpec:
    """``GET /pce/{pce}/donnees_consos_publiees`` (NDJSON, 5 years of history)."""
    return _periode_spec(
        pce, "donnees_consos_publiees", Endpoint.CONSOS_PUBLIEES, periode
    )


def consos_informatives(pce: str, periode: PeriodeQuery) -> RequestSpec:
    """``GET /pce/{pce}/donnees_consos_informatives`` (NDJSON, 3 years of history)."""
    return _periode_spec(
        pce, "donnees_consos_informatives", Endpoint.CONSOS_INFORMATIVES, periode
    )


def injections_publiees(pce: str, periode: PeriodeQuery) -> RequestSpec:
    """``GET /pce/{pce}/donnees_injections_publiees`` (NDJSON, 5 years of history)."""
    return _periode_spec(
        pce, "donnees_injections_publiees", Endpoint.INJECTIONS_PUBLIEES, periode
    )


# -- contractual / technical data -------------------------------------------


def donnees_contractuelles(
    pce: str, filtres: Sequence[str] | None = None
) -> RequestSpec:
    """``GET /pce/{pce}/donnees_contractuelles``, optional ``filtre`` (``cja``, ``car``)."""
    pce, path = _pce_path(pce, "donnees_contractuelles")
    return RequestSpec(
        method="GET",
        path=path,
        endpoint=Endpoint.DONNEES_CONTRACTUELLES,
        params=tuple(("filtre", f) for f in (filtres or ())),
        identifiant=pce,
    )


def donnees_techniques(pce: str) -> RequestSpec:
    """``GET /pce/{pce}/donnees_techniques``."""
    pce, path = _pce_path(pce, "donnees_techniques")
    return RequestSpec(
        method="GET", path=path, endpoint=Endpoint.DONNEES_TECHNIQUES, identifiant=pce
    )


# -- OAuth2 -----------------------------------------------------------------


@dataclass(frozen=True)
class TokenRequest:
    """OAuth2 ``client_credentials`` request (form-urlencoded POST)."""

    url: str
    data: dict[str, str]


def token_request(
    token_url: str, client_id: str, client_secret: str, scope: str
) -> TokenRequest:
    return TokenRequest(
        url=token_url,
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": scope,
        },
    )
