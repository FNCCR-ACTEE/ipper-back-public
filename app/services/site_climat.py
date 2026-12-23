"""Climatic refresh of the sites: queue one site on the worker, or process
the whole stock inline (catch-up command, referential bootstrap)."""

import logging
from uuid import UUID

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Site
from app.models.pdl import DistributionPDL
from app.services import (
    ajustement_climatique as ajustement_service,
    station_meteo as station_meteo_service,
)
from app.services.site_climat_job import site_climat_lock, site_climat_queueing_lock
from app.worker.tasks.site_climat import SITE_CLIMAT_DELAY_SECONDS, refresh_site_climat


logger = logging.getLogger(__name__)

COMMIT_EVERY = 200
ASSIGN_CHUNK = 1_000  # sites per IGN round trip and commit: progress survives a restart


async def queue_site_climat_refresh(site_id: UUID, *, relocate: bool = True) -> bool:
    """Defer ``refresh_site_climat`` for a site; ``False`` when a refresh of
    that kind is already queued (the queued job will read the latest state)
    or when the connector is unavailable (logged, the request goes on).

    ``relocate=False`` recomputes the factors only, keeping the station of an
    already located site: the kind to queue after a consumption or delivery
    write."""
    try:
        await refresh_site_climat.configure(
            lock=site_climat_lock(site_id),
            queueing_lock=site_climat_queueing_lock(site_id, relocate=relocate),
            schedule_in={"seconds": SITE_CLIMAT_DELAY_SECONDS},
        ).defer_async(site_id=str(site_id), relocate=relocate)
    except AlreadyEnqueued:
        return False
    except Exception:
        logger.exception("Could not queue the climat refresh of site %s", site_id)
        return False
    return True


async def queue_pdl_sites_climat_refresh(session: AsyncSession, pdl_id: UUID) -> int:
    """After a consumption or delivery write on a PDL, queue the climatic
    refresh of every site it is distributed on (a new year of consumption or
    delivery needs its factors).
    Returns the number of sites queued; never raises."""
    try:
        site_ids = set(
            (
                await session.execute(
                    select(DistributionPDL.site_id)
                    .where(
                        DistributionPDL.pdl_id == pdl_id,
                        DistributionPDL.site_id.is_not(None),
                    )
                    .distinct()
                )
            ).scalars()
        )
    except Exception:
        logger.exception(
            "Could not list the sites of PDL %s for the climat refresh", pdl_id
        )
        return 0
    queued = 0
    for site_id in site_ids:
        queued += await queue_site_climat_refresh(site_id, relocate=False)
    return queued


async def assign_all_stations(
    session: AsyncSession, *, pending_only: bool = False
) -> int:
    """Assign a station to every site; returns the number of sites that got one.

    Works by chunks of ``ASSIGN_CHUNK`` sites (locate, IGN altitudes, rule,
    commit), so a worker restarted mid-way keeps what was done and the next
    ``pending_only`` run resumes with the sites never evaluated
    (``station_affectee_at`` null): the monthly refresh uses it to finish an
    interrupted bootstrap or to catch the sites created while the worker was
    down, without redoing the whole stock."""
    stmt = select(Site.id).order_by(Site.id)
    if pending_only:
        stmt = stmt.where(Site.station_affectee_at.is_(None))
    site_ids = list((await session.execute(stmt)).scalars())
    assigned = 0
    for start in range(0, len(site_ids), ASSIGN_CHUNK):
        chunk = site_ids[start : start + ASSIGN_CHUNK]
        points = [
            await station_meteo_service.site_point(session, site_id)
            for site_id in chunk
        ]
        located = [
            (index, point) for index, point in enumerate(points) if point is not None
        ]
        altitudes = await station_meteo_service.fetch_altitudes([p for _, p in located])
        altitude_by_index = dict(zip([i for i, _ in located], altitudes, strict=True))
        for index, site_id in enumerate(chunk):
            site = await session.get(Site, site_id)
            station = await station_meteo_service.assign_station(
                session,
                site,
                altitude_by_index.get(index),
                located=index in altitude_by_index,
            )
            assigned += station is not None
        await session.commit()
    return assigned


async def recompute_all_factors(session: AsyncSession) -> int:
    """Recompute the factors of every site; returns the row count."""
    site_ids = list(
        (await session.execute(select(Site.id).order_by(Site.id))).scalars()
    )
    rows = 0
    for index, site_id in enumerate(site_ids):
        rows += await ajustement_service.compute_site_factors(session, site_id)
        if (index + 1) % COMMIT_EVERY == 0:
            await session.commit()
    await session.commit()
    return rows
