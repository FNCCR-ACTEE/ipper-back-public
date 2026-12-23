"""Service layer of the front feature flags.

The backend stores the *state* of the flags only; the catalog (which flags
exist, what they switch) is owned by the front. ``update_feature_flag`` is
therefore an upsert: the first switch of a flag creates its row, and a flag
removed from the front leaves an orphan row that the admin deletes explicitly.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.feature_flag import FeatureFlag


async def get_feature_flags(db: AsyncSession) -> list[FeatureFlag]:
    """Return every stored flag, ordered by name."""
    result = await db.execute(select(FeatureFlag).order_by(FeatureFlag.name))
    return list(result.scalars().all())


async def get_enabled_feature_flag_names(db: AsyncSession) -> list[str]:
    """Return the names of the enabled flags, ordered, for the public config."""
    stmt = (
        select(FeatureFlag.name)
        .where(FeatureFlag.is_enabled.is_(True))
        .order_by(FeatureFlag.name)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def update_feature_flag(
    db: AsyncSession,
    name: str,
    is_enabled: bool,
    updated_by_name: str | None = None,
) -> FeatureFlag:
    """Switch a flag on or off, creating its row on first use (uncommitted).

    ``updated_by_name`` is the denormalized name of the admin, kept for the
    admin UI (survives user deletion, like ``admin_task_run.triggered_by_name``).
    """
    flag = await db.get(FeatureFlag, name)
    if flag is None:
        flag = FeatureFlag(name=name)
        db.add(flag)
    flag.is_enabled = is_enabled
    flag.updated_by_name = updated_by_name
    await db.flush()
    return flag


async def delete_feature_flag(db: AsyncSession, name: str) -> bool:
    """Delete a stored flag (uncommitted); return False when it does not exist.

    Used to clean up the flags removed from the front catalog: an orphan row
    would otherwise hand its old state to a future flag reusing the name.
    """
    flag = await db.get(FeatureFlag, name)
    if flag is None:
        return False
    await db.delete(flag)
    await db.flush()
    return True
