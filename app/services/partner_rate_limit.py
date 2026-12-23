"""Per-key rate limiting of the partner API — fixed one-minute windows in Postgres.

Why Postgres: the API runs on several pods and workers without a shared cache,
and every one of them must see the same count for a key. One row per
``(partner, minute)`` is upserted atomically (``INSERT … ON CONFLICT DO UPDATE
… RETURNING count``), so concurrent requests never under-count. A fixed window
keeps the rule easy to explain and lets the client know exactly when to retry
(the next minute boundary); the burst it tolerates across a boundary (up to
twice the limit over two adjacent seconds) is acceptable for this API.

The counter goes through the request's session and commits at once, so the
increment survives a later rollback of the route and the integration tests
(which only redirect ``get_db``) exercise it for real.
"""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import PartnerKeySettings
from app.models.partner import PartnerRateLimitWindow


WINDOW_SECONDS = 60
# A window is never read again after its minute; one day of history is kept
# so a contested 429 can still be inspected in the database.
WINDOW_RETENTION = timedelta(days=1)


def effective_limit(
    rate_limit_per_min: int | None, settings: PartnerKeySettings
) -> int:
    """The key's own limit when set, else the configured default (``0`` = none)."""
    if rate_limit_per_min is not None:
        return rate_limit_per_min
    return settings.default_rate_limit_per_min


def window_start(now: datetime) -> datetime:
    """Start of the fixed window containing ``now`` (the current minute)."""
    return now.replace(second=0, microsecond=0)


def retry_after_seconds(now: datetime) -> int:
    """Seconds until the next window opens, at least 1 (``Retry-After`` value)."""
    return max(1, WINDOW_SECONDS - now.second)


async def consume(db: AsyncSession, partner_id: UUID, now: datetime) -> int:
    """Count one request of the key in the current window and return the new count.

    Commits immediately: the count must not be rolled back with the route's
    own transaction, and other sessions must see it right away.
    """
    stmt = (
        pg_insert(PartnerRateLimitWindow)
        .values(partner_id=partner_id, window_started_at=window_start(now), count=1)
        .on_conflict_do_update(
            index_elements=[
                PartnerRateLimitWindow.partner_id,
                PartnerRateLimitWindow.window_started_at,
            ],
            set_={"count": PartnerRateLimitWindow.count + 1},
        )
        .returning(PartnerRateLimitWindow.count)
    )
    count = (await db.execute(stmt)).scalar_one()
    await db.commit()
    return count


async def delete_windows_before(db: AsyncSession, before: datetime) -> int:
    """Delete the counter rows of the windows started before ``before``.

    Called by the daily purge task; the volume is small (one row per key and
    per active minute), a single statement on the ``window_started_at`` index
    is enough. Returns the number of deleted rows.
    """
    result = await db.execute(
        delete(PartnerRateLimitWindow).where(
            PartnerRateLimitWindow.window_started_at < before
        )
    )
    await db.commit()
    return result.rowcount
