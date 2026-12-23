"""Enedis SGE detailed-measures business operations (ConsulterMesuresDetaillees v3).

Wraps the zeep async client behind a single typed function returning monthly
energy measures normalized to kWh. Production SGE serves ENERGIE as *daily*
points only (``mesuresPas`` is rejected for this type), so monthly values are
aggregated client-side, keeping complete calendar months only. SGE functional
errors are translated to ``BaseError`` subclasses so the global FastAPI
handler maps them to HTTP responses.

Unlike the DTC service, the ADAM measures service does not use the
``tec:entete`` SOAP header: the caller identity travels in the request body
as ``initiateurLogin`` (Pattern B).
"""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
import logging

import httpx
import zeep.exceptions

from app.core.settings import get_enedis_sge_settings
from app.enums.enedis_mesure_type import EnedisMesureTypeEnum
from app.exceptions.enedis import (
    EnedisSgeApiError,
    EnedisSgeConsentRefusedError,
    EnedisSgeHistoryDepthError,
    EnedisSgeInvalidPeriodError,
    EnedisSgeInvalidRequestError,
    EnedisSgeMeasureUnavailableError,
    EnedisSgePointNotFoundError,
    EnedisSgeTimeoutError,
)
from app.integrations.enedis.client import (
    get_last_response_envelope,
    get_sge_mesures_client,
)


logger = logging.getLogger(__name__)

_SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"

_SUCCESS_CODE = "SGT200"
# "No measure of this type on this point" answers (SGT4G3 « Aucune mesure
# trouvée sur ce point. », SGT4M9 index/PMAX not consultable on this point
# type, SGT4N8 segment incompatible, SGT4Q1 measure type not conforming):
# final for the request, and the trigger of the INDEX fallback for ENERGIE.
_MEASURE_UNAVAILABLE_CODES = frozenset({"SGT4G3", "SGT4M9", "SGT4N8", "SGT4Q1"})
# Verified against production (2026-08): a 12-month window of daily ENERGIE
# points is accepted and returned in full (365 points).
_MAX_WINDOW_MONTHS = 12
_WH_PER_KWH = 1000

# Production SGE serves daily ENERGIE data over a strict rolling window: any
# request window starting before (today - HISTORY_DEPTH_MONTHS) is rejected
# as a whole ("La durée demandée n'est pas compatible avec le type de mesure
# demandé.", without SGT code).
HISTORY_DEPTH_MONTHS = 36

# Production faults observed without any SGT code in their detail, mapped by
# libellé (lowercase containment) as a fallback of ``_raise_for_sge_code``.
_FAULT_HISTORY_DEPTH_LIBELLE = "durée demandée n'est pas compatible"
_FAULT_INVALID_PAS_LIBELLE = "pas de puissances demandés sont incorrects"


def history_floor(today: date) -> date:
    """First day of the earliest complete month within the SGE history depth.

    The SGE bound is day-precise: a window may not start before
    ``today - HISTORY_DEPTH_MONTHS``. Since partial months are dropped by the
    monthly aggregation anyway, the floor is aligned on the first month fully
    inside the depth, which also keeps a safety margin from the exact bound.
    """
    year, month_index = divmod(
        today.year * 12 + (today.month - 1) - HISTORY_DEPTH_MONTHS, 12
    )
    boundary_month_start = date(year, month_index + 1, 1)
    if today.day == 1:
        return boundary_month_start
    return _add_months(boundary_month_start, 1)


@dataclass(frozen=True)
class _PointJournalier:
    """One daily energy point normalized from a SGE ``points`` element (kWh).

    ``jour`` is the measured day itself: for daily ENERGIE data, ``<d>`` is
    the start of the measured day (a window ``[06-01, 07-01)`` returns points
    dated 06-01 to 06-30), unlike the exclusive-end convention of the
    homologation P1M traces.
    """

    jour: date
    valeur_kwh: float
    nature: str | None


@dataclass(frozen=True)
class MesureMensuelle:
    """One monthly energy measure aggregated from SGE daily points.

    ``nature`` summarizes the daily SGE ``<n>`` codes: "B" when every day is
    réel, "E" when at least one day is estimé, ``None`` when SGE sent no
    nature (production sends none for daily ENERGIE). ``date_fin`` is the
    exclusive end of the measured month (first day of the following month).
    ``source`` tells which SGE measure type produced the value
    (``EnedisMesureTypeEnum``): ENERGIE daily points, or INDEX readings
    differenced by ``app.integrations.enedis.index_service``.
    """

    annee: int
    mois: int
    valeur_kwh: float
    unite: str
    nature: str | None
    date_debut: date
    date_fin: date
    source: str = EnedisMesureTypeEnum.energie.value


def _add_months(d: date, months: int) -> date:
    """Return the first day of the month ``months`` after ``d``'s month."""
    year, month_index = divmod(d.year * 12 + (d.month - 1) + months, 12)
    return date(year, month_index + 1, 1)


def _split_windows(date_debut: date, date_fin: date) -> list[tuple[date, date]]:
    """Split ``[date_debut, date_fin]`` into contiguous windows of at most
    ``_MAX_WINDOW_MONTHS`` months. Boundary months are deduplicated on merge."""
    windows: list[tuple[date, date]] = []
    start = date_debut
    while start < date_fin:
        end = min(date_fin, _add_months(start, _MAX_WINDOW_MONTHS))
        windows.append((start, end))
        start = end
    return windows


def _extract_acquittement(envelope) -> tuple[str | None, str | None]:
    if envelope is None:
        return None, None
    # Enedis returns ``acquittement`` in the technique namespace but its child
    # ``resultat`` unprefixed. Unlike the DTC service, ADAM may carry the
    # acquittement in the Fault detail (Body) rather than the Header, so
    # search the whole envelope.
    resultat = envelope.find(".//{*}acquittement/{*}resultat")
    if resultat is None:
        return None, None
    return resultat.get("code"), resultat.text


def _raise_for_sge_code(code: str, libelle: str | None, pdl_identifier: str) -> None:
    """Map a SGE functional code to the corresponding exception.

    Used for both error channels: SOAP Faults and OK responses carrying a
    functional code in the acquittement.
    """
    if code == "SGT4G2":
        raise EnedisSgeConsentRefusedError(pdl_identifier)
    if code in ("SGT4L8", "SGT5O9"):
        raise EnedisSgeHistoryDepthError(code, libelle)
    if code == "SGT4K4":
        raise EnedisSgeInvalidPeriodError(libelle or "dates incohérentes (SGT4K4)")
    if code == "SGT4F6":
        raise EnedisSgePointNotFoundError(pdl_identifier)
    if code in _MEASURE_UNAVAILABLE_CODES:
        raise EnedisSgeMeasureUnavailableError(code, libelle)
    raise EnedisSgeApiError(f"{code} : {libelle or 'erreur SGE non détaillée'}")


def _raise_for_fault_message(message: str | None) -> None:
    """Map SGT-code-less production faults to typed errors by libellé.

    Returns silently when the message matches nothing, letting the caller
    fall back to the generic ``EnedisSgeApiError``.
    """
    lowered = (message or "").lower()
    if _FAULT_HISTORY_DEPTH_LIBELLE in lowered:
        raise EnedisSgeHistoryDepthError(libelle=message)
    if _FAULT_INVALID_PAS_LIBELLE in lowered:
        raise EnedisSgeInvalidRequestError(message or "paramètres de mesure refusés")


def _parse_point_date(raw: str) -> date:
    # ``<d>`` is local Europe/Paris time, "YYYY-MM-DD" or "YYYY-MM-DD HH:MM:SS".
    # Only the date part matters at the P1M step.
    return date.fromisoformat(raw[:10])


def _parse_envelope(envelope, pdl_identifier: str) -> list[_PointJournalier]:
    """Extract daily energy points from a consulterMesuresDetailleesV3 envelope.

    ``v``/``d``/``n`` are child elements of each ``points`` node (not XML
    attributes); production omits ``<n>`` and any step element for daily
    ENERGIE data. Values in Wh are converted to kWh; an unexpected unit
    raises rather than risking silently mis-scaled values.
    """
    response = envelope.find(
        f"{{{_SOAP_NS}}}Body//{{*}}consulterMesuresDetailleesResponseV3"
    )
    if response is None:
        raise EnedisSgeApiError(
            "Réponse SGE invalide : corps consulterMesuresDetailleesResponseV3 absent."
        )

    points: list[_PointJournalier] = []

    for grandeur in response.findall("{*}grandeur"):
        # Direct children only: ``grandeur`` nodes nested under ``contexte``
        # belong to the INDEX branch and are out of scope here.
        unite = grandeur.findtext("{*}unite")
        if unite == "Wh":
            divisor = _WH_PER_KWH
        elif unite == "kWh":
            divisor = 1
        else:
            raise EnedisSgeApiError(f"Unité inattendue dans la réponse SGE : {unite}")

        for point in grandeur.findall("{*}points"):
            valeur_txt = point.findtext("{*}v")
            d_txt = point.findtext("{*}d")
            nature = point.findtext("{*}n")

            if not valeur_txt or not d_txt:
                logger.warning(
                    "SGE mesures point ignoré pour le PDL %s : v=%r, d=%r",
                    pdl_identifier,
                    valeur_txt,
                    d_txt,
                )
                continue

            points.append(
                _PointJournalier(
                    jour=_parse_point_date(d_txt),
                    valeur_kwh=float(valeur_txt) / divisor,
                    nature=nature,
                )
            )

    return points


def _aggregate_nature(points: list[_PointJournalier]) -> str | None:
    """Monthly nature from the daily ones: "B" only when every day is réel,
    "E" as soon as one day is estimé, ``None`` when SGE sent no nature or an
    unknown code."""
    natures = {p.nature for p in points if p.nature is not None}
    if natures == {"B"}:
        return "B"
    if natures and natures <= {"B", "E"}:
        return "E"
    return None


def _aggregate_mensuel(
    points_by_day: dict[date, _PointJournalier], pdl_identifier: str
) -> list[MesureMensuelle]:
    """Aggregate daily points into complete calendar months, sorted.

    Months missing at least one day — typically gaps in the meter data or a
    month truncated by the request bounds — are dropped: a partial sum would
    understate the monthly consumption.
    """
    by_month: dict[tuple[int, int], list[_PointJournalier]] = defaultdict(list)
    for point in points_by_day.values():
        by_month[(point.jour.year, point.jour.month)].append(point)

    mesures: list[MesureMensuelle] = []
    for (annee, mois), points in sorted(by_month.items()):
        expected_days = monthrange(annee, mois)[1]
        if len(points) < expected_days:
            logger.info(
                "SGE mesures : mois incomplet ignoré pour le PDL %s : "
                "%04d-%02d (%s/%s jours)",
                pdl_identifier,
                annee,
                mois,
                len(points),
                expected_days,
            )
            continue
        premier_jour = date(annee, mois, 1)
        mesures.append(
            MesureMensuelle(
                annee=annee,
                mois=mois,
                # Rounded to the Wh (float sum artifacts otherwise persist
                # values like 1582.9769999999999).
                valeur_kwh=round(sum(p.valeur_kwh for p in points), 3),
                unite="kWh",
                nature=_aggregate_nature(points),
                date_debut=premier_jour,
                date_fin=_add_months(premier_jour, 1),
            )
        )
    return mesures


async def _request_window(
    client,
    settings,
    pdl_identifier: str,
    date_debut: date,
    date_fin: date,
    cadre_acces: str,
    corrigees: bool,
    mesures_type_code: str,
):
    """Issue one consulterMesuresDetailleesV3 call and return the raw
    response envelope (lxml), after mapping SOAP faults and functional codes.

    Shared by the ENERGIE path (``_call_window``) and the INDEX fallback
    (``app.integrations.enedis.index_service``): the two measure types only
    differ by ``mesuresTypeCode`` and by the response branch they read.
    """
    # ``mesuresPas`` must NOT be sent: production rejects any value of it for
    # ENERGIE with "Les pas de puissances demandés sont incorrects." and serves
    # daily points when the field is omitted; on C1-C4 points its mere
    # presence is blocking for INDEX too.
    demande = {
        "initiateurLogin": settings.login_demandeur,
        "pointId": pdl_identifier,
        "mesuresTypeCode": mesures_type_code,
        "grandeurPhysique": "EA",
        "dateDebut": date_debut,
        "dateFin": date_fin,
        "mesuresCorrigees": corrigees,
        "sens": "SOUTIRAGE",
        "cadreAcces": cadre_acces,
    }
    try:
        await client.service.consulterMesuresDetailleesV3(demande=demande)
    except httpx.TimeoutException as exc:
        logger.warning("SGE consulter-mesures timeout for PDL %s", pdl_identifier)
        raise EnedisSgeTimeoutError() from exc
    except zeep.exceptions.Fault as exc:
        # SGE functional errors arrive as SOAP Faults carrying the SGT code
        # in the acquittement; unlike the DTC service they always raise.
        logger.info(
            "SGE consulter-mesures fault for PDL %s: %s", pdl_identifier, exc.message
        )
        envelope = get_last_response_envelope()
        code, libelle = _extract_acquittement(envelope)
        if code is not None:
            _raise_for_sge_code(code, libelle or exc.message, pdl_identifier)
        _raise_for_fault_message(exc.message)
        raise EnedisSgeApiError(exc.message) from exc
    except (httpx.HTTPError, zeep.exceptions.TransportError) as exc:
        logger.error(
            "SGE consulter-mesures transport error for PDL %s: %s",
            pdl_identifier,
            exc,
        )
        raise EnedisSgeApiError(str(exc)) from exc

    envelope = get_last_response_envelope()
    code, libelle = _extract_acquittement(envelope)
    # An OK response can still carry a functional error code. A missing
    # acquittement is not fatal here: parsing fails loudly if the body is
    # absent anyway.
    if code is not None and code != _SUCCESS_CODE:
        _raise_for_sge_code(code, libelle, pdl_identifier)
    return envelope


async def _call_window(
    client,
    settings,
    pdl_identifier: str,
    date_debut: date,
    date_fin: date,
    cadre_acces: str,
    corrigees: bool,
) -> list[_PointJournalier]:
    envelope = await _request_window(
        client,
        settings,
        pdl_identifier,
        date_debut,
        date_fin,
        cadre_acces,
        corrigees,
        mesures_type_code="ENERGIE",
    )
    return _parse_envelope(envelope, pdl_identifier)


async def consulter_mesures_mensuelles(
    pdl_identifier: str,
    date_debut: date,
    date_fin: date,
    cadre_acces: str = "ACCORD_CLIENT",
    corrigees: bool = False,
) -> list[MesureMensuelle]:
    """Fetch monthly energy measures (soutirage, EA) for one PDL.

    SGE returns daily points (production rejects ``mesuresPas`` for ENERGIE);
    they are aggregated here into complete calendar months — incomplete
    months are dropped. Ranges longer than ``_MAX_WINDOW_MONTHS`` months are
    transparently split into several SGE calls and merged. Measures are
    returned sorted by ``(annee, mois)``, values normalized to kWh. SGE
    functional errors raise the matching ``BaseError`` subclass; any failing
    window aborts the whole call (no silent partial result) — in particular
    a window starting before ``today - HISTORY_DEPTH_MONTHS`` (see
    ``history_floor``).

    ``corrigees`` maps to the SGE ``mesuresCorrigees`` request flag: ``False``
    requests données brutes (raw meter series), ``True`` requests données
    corrigées (after Enedis' quality pipeline). Keep ``False``: Enedis
    confirmed (IS-1681) that corrections only apply to the load curve of
    C1-C4 / P1-P3 points, never to Linky data, and no load curve is read here.
    """
    if date_debut >= date_fin:
        raise EnedisSgeInvalidPeriodError(
            f"la date de début ({date_debut}) doit être antérieure à la date "
            f"de fin ({date_fin})."
        )

    settings = get_enedis_sge_settings()
    if settings.mock_enabled:
        from app.integrations.enedis.mock.mock_mesures_service import (
            mock_consulter_mesures_mensuelles,
        )

        return await mock_consulter_mesures_mensuelles(
            pdl_identifier, date_debut, date_fin, cadre_acces, corrigees
        )

    client = await get_sge_mesures_client()
    # Deduplicate by day (first window wins) in case contiguous windows both
    # return a boundary point, then aggregate into complete months.
    points_by_day: dict[date, _PointJournalier] = {}
    for start, end in _split_windows(date_debut, date_fin):
        for point in await _call_window(
            client, settings, pdl_identifier, start, end, cadre_acces, corrigees
        ):
            points_by_day.setdefault(point.jour, point)

    return _aggregate_mensuel(points_by_day, pdl_identifier)
