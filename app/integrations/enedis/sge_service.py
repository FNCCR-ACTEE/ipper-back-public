"""Enedis SGE business operations.

Wraps the zeep async client behind a small, typed API. Errors are translated
to ``BaseError`` subclasses so the global FastAPI handler maps them to HTTP
responses.
"""

from dataclasses import dataclass
import logging

import httpx
import zeep.exceptions

from app.core.settings import get_enedis_sge_settings
from app.exceptions.enedis import EnedisSgeApiError, EnedisSgeTimeoutError
from app.integrations.enedis.client import (
    get_last_response_envelope,
    get_sge_client,
)


logger = logging.getLogger(__name__)

_TECH_NS = "http://www.enedis.fr/sge/b2b/technique/v1.0"
_SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
_ENTETE_QNAME = f"{{{_TECH_NS}}}entete"

_SUCCESS_CODE = "SGT200"

#: ``consulter-dtc`` acquittement codes that definitively reject the point
#: itself (Enedis GUI.0464 catalogue): point inexistant, critères de
#: recherche insuffisants, trop de résultats. Any other non-success outcome
#: (SOAP fault, missing acquittement, ``SGT4G2`` autorisation manquante,
#: ``SGT5xx`` provider-side errors…) says nothing definitive about the point.
DTC_REJECTION_CODES: frozenset[str] = frozenset({"SGT4F6", "SGT4F7", "SGT4F8"})


@dataclass(frozen=True)
class ConsulterDtcResult:
    """Outcome of a ``consulter-dtc`` SOAP call.

    ``exists`` is True iff SGE returned the success code. Business errors
    (point inconnu, point hors périmètre, …) are exposed via ``code``/``libelle``
    so callers can log or display them; they do not raise.
    """

    exists: bool
    code: str | None
    libelle: str | None


def _extract_acquittement(envelope) -> tuple[str | None, str | None]:
    if envelope is None:
        return None, None
    # Enedis returns ``acquittement`` in the technique namespace but its child
    # ``resultat`` unprefixed (empty namespace). Match both segments with the
    # ``{*}`` namespace wildcard so we tolerate either shape; keep the SOAP
    # ``Header`` scoping so we never pick up a ``resultat`` from the body.
    resultat = envelope.find(f"{{{_SOAP_NS}}}Header/{{*}}acquittement/{{*}}resultat")
    if resultat is None:
        return None, None
    return resultat.get("code"), resultat.text


async def consulter_dtc(
    pdl_identifier: str, autorisation_client: bool
) -> ConsulterDtcResult:
    """Call SGE ``consulterDonneesTechniquesContractuelles`` for one PDL.

    Returns a ``ConsulterDtcResult`` describing whether the point exists in
    Enedis. Network/protocol failures raise ``EnedisSgeTimeoutError`` (504)
    or ``EnedisSgeApiError`` (502).
    """
    settings = get_enedis_sge_settings()
    if settings.mock_enabled:
        from app.integrations.enedis.mock.mock_sge_service import mock_consulter_dtc

        return await mock_consulter_dtc(pdl_identifier, autorisation_client)

    client = await get_sge_client()
    entete_element = client.get_element(_ENTETE_QNAME)
    entete = entete_element(
        infoDemandeur={"loginDemandeur": settings.login_demandeur},
    )
    try:
        await client.service.consulterDonneesTechniquesContractuelles(
            pointId=pdl_identifier,
            loginUtilisateur=settings.login_utilisateur,
            autorisationClient=autorisation_client,
            _soapheaders=[entete],
        )
    except (httpx.TimeoutException, httpx.ConnectTimeout) as exc:
        logger.warning("SGE consulter-dtc timeout for PDL %s", pdl_identifier)
        raise EnedisSgeTimeoutError() from exc
    except zeep.exceptions.Fault as exc:
        # Some SGT errors are reported as SOAP Faults (e.g. unhandled cases).
        # We surface them as a non-existence outcome rather than a 502 so the
        # validation endpoint can still answer the caller.
        logger.info(
            "SGE consulter-dtc fault for PDL %s: %s", pdl_identifier, exc.message
        )
        envelope = get_last_response_envelope()
        code, libelle = _extract_acquittement(envelope)
        return ConsulterDtcResult(
            exists=False,
            code=code,
            libelle=libelle or exc.message,
        )
    except (httpx.HTTPError, zeep.exceptions.TransportError) as exc:
        logger.error(
            "SGE consulter-dtc transport error for PDL %s: %s",
            pdl_identifier,
            exc,
        )
        raise EnedisSgeApiError(str(exc)) from exc

    envelope = get_last_response_envelope()
    code, libelle = _extract_acquittement(envelope)
    if code is None:
        # No acquittement readable in the envelope. Treat as protocol error.
        raise EnedisSgeApiError("Réponse SGE invalide : acquittement absent.")
    return ConsulterDtcResult(
        exists=(code == _SUCCESS_CODE),
        code=code,
        libelle=libelle,
    )
