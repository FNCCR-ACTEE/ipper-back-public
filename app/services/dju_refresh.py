"""Refresh of the degree-day referential and of the site factors.

Run monthly by the ``refresh_dju`` task (and on the worker's first start),
in five steps:

1. **bootstrap** when no station is in base: load the workbooks of
   ``app/db/data/dju``;
2. **assign**: give a weather station to every site never evaluated
   (``station_affectee_at`` null), so a bootstrap interrupted by the IGN
   service or sites created while the worker was down are caught up at
   the next run;
3. **refresh**: recompute every month of the years covered by the
   Météo-France ``latest`` files (the current and previous year, revised
   a posteriori), with a liveness check of every station;
4. **reconcile**: a year that left the ``latest`` window but whose rows
   still come from a ``latest`` file is reloaded from the consolidated
   ``previous`` files, once;
5. **factors**: recompute the adjustment factors of every site with a
   station and a consumption or a delivery (the only years written are
   those with one).

Steps 3 and 4 commit file by file: a Météo-France file that cannot be read
is skipped, its stations are left out of the liveness check, and the pass
ends by raising ``DjuMeteoFranceFilesError`` so that the job is retried
without losing what the other files gave.
"""

from datetime import UTC, date, datetime, timedelta
import logging

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.dju import DjuMeteoFranceFilesError
from app.models import DjuMensuel, Site, StationMeteo
from app.models.consommation_pdl import ConsommationPDL
from app.models.livraison_pdl import LivraisonPDL
from app.models.pdl import DistributionPDL
from app.services import (
    dju_meteo_france as meteo_france,
    dju_referentiel as referentiel,
    site_climat as site_climat_service,
)
from app.services.ajustement_climatique import compute_site_factors


logger = logging.getLogger(__name__)

LATEST_KIND = "latest"
PREVIOUS_KIND = "previous"


def previous_month_first_day(today: date) -> str:
    """``AAAAMMJJ`` of the first day of the month before ``today``'s."""
    first = today.replace(day=1) - timedelta(days=1)
    return first.replace(day=1).strftime("%Y%m%d")


async def _wanted_stations(session: AsyncSession) -> list[StationMeteo]:
    return list((await session.execute(select(StationMeteo))).scalars())


async def _rows_to_reconcile(
    session: AsyncSession, latest_start: int
) -> dict[str, set[int]]:
    """Per station, the years before the ``latest`` window whose rows still
    come from a ``latest`` file: never reloaded from ``previous``."""
    stmt = (
        select(DjuMensuel.station_meteo_id, DjuMensuel.annee)
        .where(
            DjuMensuel.annee < latest_start,
            DjuMensuel.source_fichier.like(f"{LATEST_KIND}-%"),
        )
        .distinct()
    )
    pending: dict[str, set[int]] = {}
    for numero, annee in (await session.execute(stmt)).all():
        pending.setdefault(numero, set()).add(annee)
    return pending


def _check_liveness(
    stations: list[StationMeteo],
    last_day: dict[str, str],
    today: date,
    unscanned: set[str] = frozenset(),
) -> list[str]:
    """Stations absent from the files or silent since before last month.
    Logged as errors (Sentry) and returned; nothing else happens to them.
    The stations of a file that could not be read (``unscanned``) are not
    silent, they are unknown this time."""
    threshold = previous_month_first_day(today)
    silent = []
    for station in stations:
        if station.date_active_jusqua is not None:
            continue  # known closed station, its fallback carries the actuals
        if station.numero_poste in unscanned:
            continue
        day = last_day.get(station.numero_poste)
        if day is None or day < threshold:
            silent.append(station.numero_poste)
            logger.error(
                "Weather station %s (%s) has no measure since %s: check the "
                "Météo-France files, the station may be closed or renumbered",
                station.numero_poste,
                station.nom_annexe,
                day or "ever",
            )
    return silent


async def refresh_dju(
    session: AsyncSession,
    client: httpx.AsyncClient | None = None,
    today: date | None = None,
) -> dict:
    """Run the five steps; commits after each one (and after each
    Météo-France file) so a failure keeps what was done. Returns the counts
    of what was done; raises ``DjuMeteoFranceFilesError`` at the very end
    when some files could not be read, the counts attached."""
    today = today or datetime.now(UTC).date()
    own_client = client is None
    client = client or httpx.AsyncClient(follow_redirects=True)
    result: dict = {
        "referentiel_workbooks_loaded": None,
        "sites_assigned": 0,
        "assignment_error": None,
        "station_months_refreshed": 0,
        "station_months_reconciled": 0,
        "silent_stations": [],
        "failed_files": {},
        "factor_rows": 0,
    }
    try:
        if not await referentiel.is_loaded(session):
            counts = await referentiel.load_workbooks(session, datetime.now(UTC))
            await session.commit()
            result["referentiel_workbooks_loaded"] = counts
            logger.info("DJU referential bootstrapped: %s", counts)

        # The assignment depends on the IGN elevation service: its failure
        # must not keep the degree-days from being refreshed. The sites left
        # pending are retried by the next refresh (pending_only) or by
        # ``make refresh-dju``.
        try:
            result["sites_assigned"] = await site_climat_service.assign_all_stations(
                session, pending_only=True
            )
        except Exception as error:
            await session.rollback()
            result["assignment_error"] = str(error)
            logger.exception(
                "Station assignment failed, the degree-day refresh goes on"
            )
        if result["sites_assigned"]:
            logger.info(
                "Weather station assigned to %d site(s)", result["sites_assigned"]
            )

        stations = await _wanted_stations(session)
        wanted = {s.numero_poste for s in stations}
        codes = {meteo_france.file_code(n) for n in wanted}
        files = await meteo_france.list_files(client, codes)
        latest = [f for f in files if f.kind == LATEST_KIND]
        if latest:
            years = set(
                range(min(f.start for f in latest), max(f.end for f in latest) + 1)
            )
            outcome = await meteo_france.refresh_from_files(
                session, client, latest, wanted, years
            )
            now = datetime.now(UTC)
            await session.execute(
                update(StationMeteo)
                .where(StationMeteo.numero_poste.in_(list(outcome.last_day)))
                .values(verifiee_at=now)
            )
            result["station_months_refreshed"] = outcome.written
            result["failed_files"].update(outcome.failed_files)
            result["silent_stations"] = _check_liveness(
                stations, outcome.last_day, today, outcome.unscanned_stations
            )
            await session.commit()

            latest_start = min(f.start for f in latest)
            pending = await _rows_to_reconcile(session, latest_start)
            previous = [f for f in files if f.kind == PREVIOUS_KIND]
            if pending and previous:
                years = set.union(*pending.values())
                outcome = await meteo_france.refresh_from_files(
                    session, client, previous, set(pending), years
                )
                result["station_months_reconciled"] = outcome.written
                result["failed_files"].update(outcome.failed_files)
                await session.commit()
                logger.info("Reconciled years %s from previous files", sorted(years))
                still_pending = await _rows_to_reconcile(session, latest_start)
                if still_pending:
                    logger.warning(
                        "%d station(s) keep latest rows for past years, absent from "
                        "the previous files: %s",
                        len(still_pending),
                        ", ".join(sorted(still_pending)),
                    )
        else:
            logger.error(
                "No Météo-France latest file found for codes %s", sorted(codes)
            )

        # Same rule as years_with_consumption: a site is recomputed when a PDL
        # distributed on it has a consumption row or a delivery (a site heated
        # with fuel oil alone has deliveries only).
        with_consumption = (
            select(DistributionPDL.site_id)
            .join(ConsommationPDL, ConsommationPDL.pdl_id == DistributionPDL.pdl_id)
            .where(DistributionPDL.site_id.is_not(None))
        )
        with_delivery = (
            select(DistributionPDL.site_id)
            .join(LivraisonPDL, LivraisonPDL.pdl_id == DistributionPDL.pdl_id)
            .where(DistributionPDL.site_id.is_not(None))
        )
        site_ids = list(
            (
                await session.execute(
                    select(Site.id).where(
                        Site.station_meteo_id.is_not(None),
                        Site.id.in_(with_consumption.union(with_delivery)),
                    )
                )
            ).scalars()
        )
        for index, site_id in enumerate(site_ids, start=1):
            result["factor_rows"] += await compute_site_factors(session, site_id)
            if index % 200 == 0:
                await session.commit()
        await session.commit()
    finally:
        if own_client:
            await client.aclose()
    if result["failed_files"]:
        logger.error("DJU refresh done with unread Météo-France files: %s", result)
        raise DjuMeteoFranceFilesError(result["failed_files"], result)
    return result
