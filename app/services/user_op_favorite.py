"""Service layer for user-OP favorite operations."""

from collections.abc import Iterable
import logging
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import and_, delete, exists, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organisme_public import OrganismePublic
from app.models.user_op_favorite import UserOpFavorite
from app.models.user_role import UserRole


logger = logging.getLogger(__name__)


async def add_user_favorites_batch(
    db: AsyncSession,
    user_id: UUID,
    op_ids: list[str],
) -> int:
    """Add multiple organizations to user's favorites in batch.

    Args:
        db: Database session
        user_id: UUID of the user
        op_ids: List of organization SIRENs to add

    Returns:
        Number of favorites actually added (excluding duplicates)

    Raises:
        HTTPException: 404 if user doesn't exist or if ANY organization doesn't exist

    Note:
        This is a fail-fast operation - if any organization is missing, the entire
        operation is rolled back. Existing favorites are silently skipped.

    Assumptions:
        - User existence is validated elsewhere before calling this function.
        - op_ids is expected to be a non-empty list.
        - The ids in op_ids are supposed to exist in the OrganismePublic table.
    """
    # Validate all organization IDs exist
    result = await db.execute(
        select(OrganismePublic.id).where(OrganismePublic.id.in_(op_ids))
    )
    existing_op_ids = {row[0] for row in result.all()}

    # Check if any requested org doesn't exist
    missing_op_ids = set(op_ids) - existing_op_ids
    if missing_op_ids:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Organizations not found: {', '.join(str(op_id) for op_id in missing_op_ids)}",
        )

    # Get previously added favorites to avoid duplicates
    result = await db.execute(
        select(UserOpFavorite.op_id).where(UserOpFavorite.user_id == user_id)
    )

    existing_fav_op_ids = {row[0] for row in result.all()}
    new_op_ids = [op_id for op_id in op_ids if op_id not in existing_fav_op_ids]

    # Only insert if there are new favorites to add
    if new_op_ids:
        rows = [{"op_id": op_id, "user_id": user_id} for op_id in new_op_ids]
        stmt = insert(UserOpFavorite).values(rows).on_conflict_do_nothing()
        _ = await db.execute(stmt)
        await db.commit()

    return len(new_op_ids)


async def replace_user_favorites_batch(
    db: AsyncSession,
    user_id: UUID,
    op_ids: list[str],
) -> tuple[int, int]:
    """Replace user's favorites to match exactly the provided list.

    Args:
        db: Database session
        user_id: UUID of the user
        op_ids: List of organization SIRENs to set as favorites

    Returns:
        Tuple of (added_count, deleted_count)

    Note:
        Existing favorites not in op_ids are removed.
        New favorites in op_ids are added.
        This is a complete replacement operation (PUT semantic).
    """
    # Get current favorites
    current_favorites = await get_user_favorites(db, user_id)
    current_op_ids = {fav.id for fav in current_favorites}

    # Determine which to add and which to remove
    op_ids_set = set(op_ids)
    to_add = list(op_ids_set - current_op_ids)
    to_remove = list(current_op_ids - op_ids_set)

    # Add new favorites
    added_count = 0
    if to_add:
        added_count = await add_user_favorites_batch(db, user_id, to_add)

    # Remove unwanted favorites
    deleted_count = 0
    if to_remove:
        deleted_count = await delete_user_favorites_batch(db, user_id, to_remove)

    return added_count, deleted_count


async def get_user_favorites(
    db: AsyncSession,
    user_id: UUID,
) -> list[OrganismePublic]:
    """Get all favorite organizations for a user.

    Args:
        db: Database session
        user_id: UUID of the user

    Returns:
        List of OrganismePublic objects that are favorited by the user
    """
    result = await db.execute(
        select(OrganismePublic)
        .join(
            UserOpFavorite,
            OrganismePublic.id == UserOpFavorite.op_id,
        )
        .where(UserOpFavorite.user_id == user_id)
        .order_by(OrganismePublic.nom)
    )
    return list(result.scalars().all())


async def delete_user_favorites_batch(
    db: AsyncSession,
    user_id: UUID,
    op_ids: list[str],
) -> int:
    """Delete multiple organizations from user's favorites in batch.

    Args:
        db: Database session
        user_id: UUID of the user
        op_ids: List of organization SIRENs to remove

    Returns:
        Number of favorites actually deleted

    Note:
        Non-existent favorites are silently skipped.
    """
    result = await db.execute(
        select(UserOpFavorite).where(
            and_(
                UserOpFavorite.user_id == user_id,
                UserOpFavorite.op_id.in_(op_ids),
            )
        )
    )
    favorites = result.scalars().all()
    deleted_count = len(favorites)

    for favorite in favorites:
        await db.delete(favorite)

    await db.commit()
    return deleted_count


async def delete_favorites_for_unauthorized_ops(
    db: AsyncSession,
    user_id: UUID,
) -> int:
    """Delete favorites for OPs the user no longer has any role for.

    When a user's role is removed from an OP (explicitly or via cascade),
    their favorites pointing to that OP should be cleaned up to prevent
    stale references to inaccessible organizations.

    Args:
        db: Database session
        user_id: UUID of the user

    Returns:
        Number of favorites deleted
    """
    # Get all favorite OP ids for this user
    result = await db.execute(
        select(UserOpFavorite.op_id).where(UserOpFavorite.user_id == user_id)
    )
    favorite_op_ids = {row[0] for row in result.all()}

    if not favorite_op_ids:
        return 0

    # Get all OP ids the user has roles for (excluding global roles)
    result = await db.execute(
        select(UserRole.op_id).where(
            and_(UserRole.user_id == user_id, UserRole.op_id.is_not(None))
        )
    )
    authorized_op_ids = {row[0] for row in result.all()}

    # Find favorites for OPs the user no longer has access to
    unauthorized_favorites = favorite_op_ids - authorized_op_ids

    if not unauthorized_favorites:
        return 0

    logger.info(
        f"Cleaning up {len(unauthorized_favorites)} stale favorites for user {user_id}"
    )

    # Delete them
    return await delete_user_favorites_batch(db, user_id, list(unauthorized_favorites))


async def delete_favorites_on_lost_roles(
    db: AsyncSession,
    lost_roles: Iterable[tuple[UUID, str]],
) -> int:
    """Delete the favorites that followed role rows removed by a hierarchy change.

    ``lost_roles`` lists the ``(user_id, op_id)`` pairs whose ``user_op_role``
    row was just deleted. The favorite of that user on that OP is deleted unless
    the user still holds another row on the OP (direct or inherited). A global
    role does not protect it: the favorite came with the perimeter the user just
    lost (IS-2158). Favorites on OPs where the user lost no row are never
    touched. Nothing is committed, the caller owns the transaction.

    Args:
        db: Database session (flushed, not committed)
        lost_roles: ``(user_id, op_id)`` pairs of the deleted role rows

    Returns:
        Number of favorites deleted
    """
    pairs = list(set(lost_roles))
    if not pairs:
        return 0

    has_role_on_op = exists().where(
        UserRole.user_id == UserOpFavorite.user_id,
        UserRole.op_id == UserOpFavorite.op_id,
    )
    stmt = (
        delete(UserOpFavorite)
        .where(
            tuple_(UserOpFavorite.user_id, UserOpFavorite.op_id).in_(pairs),
            ~has_role_on_op,
        )
        .execution_options(synchronize_session="fetch")
    )
    result = await db.execute(stmt)
    await db.flush()
    deleted = result.rowcount or 0
    if deleted:
        logger.info(
            "Removed %d favorites following %d deleted role rows",
            deleted,
            len(pairs),
        )
    return deleted
