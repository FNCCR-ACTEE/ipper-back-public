"""Mapping of the GRDF ADICT answers to the typed exceptions.

Source: « API GRDF ADICT_Messages erreurs B2B_PROD_v1.10.xlsx » and the sandbox
dataset (JDD BAS v1.4). A 7-digit code is only unambiguous together with the
endpoint family and the HTTP status: ``1000010`` is « date_debut older than 5
years » on a 400 of the published data, but « perimeter does not cover the
informative data » on a 200 of the informative data.
"""

from typing import NoReturn

from app.exceptions.grdf import (
    GrdfApiError,
    GrdfAuthError,
    GrdfDroitAccesConflictError,
    GrdfDroitAccesNotFoundError,
    GrdfDroitAccesRequiredError,
    GrdfHistoryDepthError,
    GrdfInvalidPeriodError,
    GrdfInvalidRequestError,
    GrdfPceNotFoundError,
    GrdfRateLimitError,
    GrdfRestitutionRetryError,
)
from app.integrations.grdf.request import Endpoint


#: HTTP statuses retried as transient besides every 5xx.
TRANSIENT_HTTP = frozenset({408, 429, 502, 503, 504})
#: 200 block GRDF asks to replay (« Veuillez retenter votre appel »).
RETRY_RESTITUTION_CODES = frozenset({"2000100"})
#: 200 block without data on the period: not an error, the block is dropped.
NO_DATA_CODES = frozenset({"1000008"})
#: No usable access right: none (1000002), expired (1000001), revoked by the
#: holder (1000003, 1000014) or by the third party (1000005), set to obsolete
#: by GRDF (1000012, meter out of service).
DROIT_REQUIRED_CODES = frozenset(
    {"1000001", "1000002", "1000003", "1000005", "1000012", "1000014"}
)
#: Perimeter of the access right does not cover the requested data (200 only).
HORS_PERIMETRE_CODES = frozenset({"1000009", "1000010", "1000020", "1000021"})
#: 400: ``date_debut`` older than 5 years (publiées) / 3 years (informatives).
HISTORY_DEPTH_400 = frozenset({"1000010", "1000030"})
#: 400: ``date_fin`` after today.
INVALID_PERIOD_400 = frozenset({"1000016"})
#: ``code_statut_traitement`` of a successful operation (trailer of the
#: ``/droits_acces`` streams, body of the 201 of PUT droit_acces).
SUCCESS_TRAITEMENT_CODES = frozenset({"0000000000", "0000000002"})

_DROIT_ENDPOINTS = frozenset({Endpoint.DROIT_ACCES, Endpoint.PREUVES})


def is_definitive_restitution_code(code: str | None) -> bool:
    """True when a 200 ``statut_restitution`` code maps to a typed error."""
    return code in DROIT_REQUIRED_CODES or code in HORS_PERIMETRE_CODES


def raise_for_statut_restitution(
    endpoint: Endpoint,
    http_status: int,
    code: str | None,
    message: str | None,
    *,
    identifiant: str | None = None,
) -> NoReturn:
    """Raise the typed exception for a GRDF answer (``http_status``, ``code``).

    ``identifiant`` is the PCE (data endpoints) or the access-right id
    (revocation, proofs) the request was about. The order matters: transient
    statuses first, then the ``2000100`` replay, the access-right refusals,
    the 400 period errors, 404, 409, and finally a definitive
    ``GrdfInvalidRequestError`` for everything else.
    """
    code = str(code) if code not in (None, "") else None
    detail = message or f"HTTP {http_status}"
    if http_status == 429:
        raise GrdfRateLimitError(message)
    if http_status in TRANSIENT_HTTP or http_status >= 500:
        raise GrdfApiError(detail, upstream_status=http_status, code=code)
    if http_status == 401:
        raise GrdfAuthError(detail, upstream_status=http_status, code=code)
    if code in RETRY_RESTITUTION_CODES:
        raise GrdfRestitutionRetryError(pce=identifiant, message=message)
    if (
        code in DROIT_REQUIRED_CODES
        or (http_status in (200, 403) and code in HORS_PERIMETRE_CODES)
        or http_status == 403
    ):
        raise GrdfDroitAccesRequiredError(
            pce=identifiant, code=code, message=message, upstream_status=http_status
        )
    if http_status == 400 and code in HISTORY_DEPTH_400:
        raise GrdfHistoryDepthError(code=code, libelle=message)
    if http_status == 400 and code in INVALID_PERIOD_400:
        raise GrdfInvalidPeriodError(detail, code=code)
    if http_status == 404:
        if endpoint in _DROIT_ENDPOINTS and endpoint is not Endpoint.DROIT_ACCES:
            raise GrdfDroitAccesNotFoundError(
                identifiant or "?", code=code, message=message
            )
        if (
            endpoint is Endpoint.DROIT_ACCES
            and identifiant
            and not _looks_like_pce(identifiant)
        ):
            raise GrdfDroitAccesNotFoundError(identifiant, code=code, message=message)
        raise GrdfPceNotFoundError(identifiant or "?", code=code, message=message)
    if http_status == 409:
        raise GrdfDroitAccesConflictError(code=code, message=message)
    raise GrdfInvalidRequestError(detail, upstream_status=http_status, code=code)


def _looks_like_pce(identifiant: str) -> bool:
    # ``Endpoint.DROIT_ACCES`` serves both PUT /pce/{pce}/droit_acces (404 =
    # unknown PCE) and PATCH /droit_acces/{id} (404 = unknown right): the
    # identifier tells them apart (a PCE is 14 digits or GI + 6 digits, an
    # access-right id is a UUID).
    return identifiant.isdigit() or identifiant.startswith("GI")
