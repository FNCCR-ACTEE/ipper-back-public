"""Refresh of the climatic data of a site: weather station, altitude and
adjustment factors.

Queued by ``recompute_site_computed_fields`` after every mutation of a site,
its buildings or its RNB links (``relocate=True``: altitude from the IGN,
station rule, factors), and after every consumption or delivery write on
one of its PDLs (``relocate=False``: factors only, the station of an already
located site is kept, so a bulk load of consumptions does not hammer the IGN).
The job is delayed a few seconds and debounced per site and per kind
(``queueing_lock``), and the two kinds never run concurrently on one site
(``lock``): the request that queued it has committed by the time it runs,
and a burst of edits on one site yields a single refresh. The IGN altitude
call is the reason it lives on the worker and not in the request. The lock
keys are defined in ``app.services.site_climat_job``, which also tells the
consumption views that a refresh is pending.
"""

import logging
from uuid import UUID

from procrastinate import RetryStrategy

from app.exceptions.site import SiteClimatSiteNotFoundError
from app.models import Site, StationMeteo
from app.services import (
    ajustement_climatique as ajustement_service,
    station_meteo as station_meteo_service,
)
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

SITE_CLIMAT_QUEUE = "site_climat"
SITE_CLIMAT_DELAY_SECONDS = 5


@procrastinate_app.task(
    queue=SITE_CLIMAT_QUEUE,
    retry=RetryStrategy(max_attempts=3, exponential_wait=10),  # 10 s, 100 s, 17 min
)
async def refresh_site_climat(*, site_id: str, relocate: bool = True) -> dict:
    """Recompute the adjustment factors of a site, after assigning its station
    (IGN altitude + rule) when ``relocate`` is set or when the site was never
    located."""
    session_factory = require_session_factory()
    async with session_factory() as session:
        site = await session.get(Site, UUID(site_id))
        if site is None:
            # Queued by a transaction that has not committed yet (or rolled
            # back): fail so the retries pick the site up once it exists.
            raise SiteClimatSiteNotFoundError(site_id)
        if relocate or site.station_affectee_at is None:
            station = await station_meteo_service.refresh_site_station(session, site.id)
        elif site.station_meteo_id is not None:
            station = await session.get(StationMeteo, site.station_meteo_id)
        else:
            station = None
        rows = await ajustement_service.compute_site_factors(session, UUID(site_id))
        await session.commit()
    result = {
        "site_id": site_id,
        "station": station.numero_poste if station else None,
        "facteurs": rows,
        "relocated": site is not None
        and (relocate or site.station_affectee_at is None),
    }
    logger.info("Site climat refreshed: %s", result)
    return result
