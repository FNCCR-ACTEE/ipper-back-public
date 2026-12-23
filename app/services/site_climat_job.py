"""The climatic refresh jobs of the sites, as the application sees them in
Procrastinate: the lock keys that identify them, and whether one is pending.

The keys live here, away from the task module, so that the read side of the
adjustment (``app.services.ajustement_climatique``) can ask for pending jobs
without importing the worker.
"""

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import Text, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession


def site_climat_lock(site_id: UUID | str) -> str:
    """Execution lock: one climatic job at a time per site."""
    return f"site-climat-{site_id}"


def site_climat_queueing_lock(site_id: UUID | str, *, relocate: bool) -> str:
    """Debounce key: one pending job per site and per kind, so a pending
    factors-only job never swallows a relocation."""
    kind = "" if relocate else "-facteurs"
    return f"site-climat{kind}-{site_id}"


_PENDING_JOBS = text(
    """
    SELECT DISTINCT (args ->> 'site_id')::uuid
    FROM procrastinate_jobs
    WHERE (status = 'doing' AND lock = ANY(:locks))
       OR (status = 'todo' AND queueing_lock = ANY(:queueing_locks))
    """
).bindparams(
    bindparam("locks", type_=ARRAY(Text)),
    bindparam("queueing_locks", type_=ARRAY(Text)),
)


async def sites_en_recalcul(db: AsyncSession, site_ids: Iterable[UUID]) -> set[UUID]:
    """The sites, among ``site_ids``, whose climatic refresh is waiting or
    running: the stored factors and the reasons derived from the site may be
    stale until it has run.

    One query whatever the number of sites. The jobs are found by their lock
    keys, which Procrastinate indexes for the pending statuses (``queueing_lock``
    while ``todo``, ``lock`` while ``doing``), not by their ``args``. A settled
    job (succeeded, failed, cancelled, aborted) is not a recompute in progress:
    a job that failed for good leaves the state false.
    """
    ids = list(dict.fromkeys(site_ids))
    if not ids:
        return set()
    result = await db.execute(
        _PENDING_JOBS,
        {
            "locks": [site_climat_lock(site_id) for site_id in ids],
            "queueing_locks": [
                site_climat_queueing_lock(site_id, relocate=relocate)
                for site_id in ids
                for relocate in (True, False)
            ],
        },
    )
    return {site_id for (site_id,) in result.all()}
