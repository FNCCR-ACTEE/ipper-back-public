"""Service layer for user view filter operations."""

from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.models.user_view_filter import UserViewFilter
from app.schemas.user_view_filter import (
    UserViewFilterCreate,
    UserViewFilterUpdate,
)


async def create_view_filter(
    db: AsyncSession,
    user_id: UUID,
    data: UserViewFilterCreate,
) -> UserViewFilter:
    """Create a new view filter for a user.

    Args:
        db: Database session
        user_id: UUID of the user creating the filter
        data: Filter creation data

    Returns:
        Created UserViewFilter instance

    Raises:
        HTTPException 404: If user or organisation doesn't exist
        HTTPException 409: If filter with same name already exists for user+op
    """
    # Validate user exists
    user_result = await db.execute(select(User).where(User.id == user_id))
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User with id {user_id} not found",
        )

    # Validate organisation exists
    op_result = await db.execute(
        select(OrganismePublic).where(OrganismePublic.id == data.op_id)
    )
    op = op_result.scalar_one_or_none()
    if not op:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Organisation with id {data.op_id} not found",
        )

    # Create the filter
    view_filter = UserViewFilter(
        user_id=user_id,
        op_id=data.op_id,
        name=data.name,
        icon=data.icon,
        filters=data.filters,
        position=data.position,
        is_hidden=data.is_hidden,
    )

    try:
        db.add(view_filter)
        await db.commit()
        await db.refresh(view_filter)
        return view_filter
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Filter with name '{data.name}' already exists for this user and organisation",
        )


async def get_view_filter(
    db: AsyncSession,
    filter_id: UUID,
    user_id: UUID,
) -> UserViewFilter:
    """Get a specific view filter by ID.

    Args:
        db: Database session
        filter_id: UUID of the filter to retrieve
        user_id: UUID of the user (for authorization)

    Returns:
        UserViewFilter instance

    Raises:
        HTTPException 404: If filter not found or user doesn't have access
    """
    result = await db.execute(
        select(UserViewFilter).where(
            and_(
                UserViewFilter.id == filter_id,
                UserViewFilter.user_id == user_id,
            )
        )
    )
    view_filter = result.scalar_one_or_none()

    if not view_filter:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"View filter with id {filter_id} not found or access denied",
        )

    return view_filter


async def list_view_filters(
    db: AsyncSession,
    user_id: UUID,
    op_id: UUID,
) -> list[UserViewFilter]:
    """List all view filters for a user within an organisation.

    Args:
        db: Database session
        user_id: UUID of the user
        op_id: UUID of the organisation

    Returns:
        List of UserViewFilter instances, ordered by position (unordered views
        last), then by name

    Note:
        Returns empty list if no filters found (not an error)
    """
    result = await db.execute(
        select(UserViewFilter)
        .where(
            and_(
                UserViewFilter.user_id == user_id,
                UserViewFilter.op_id == op_id,
            )
        )
        .order_by(UserViewFilter.position.asc().nulls_last(), UserViewFilter.name)
    )
    return list(result.scalars().all())


async def update_view_filter(
    db: AsyncSession,
    filter_id: UUID,
    user_id: UUID,
    data: UserViewFilterUpdate,
) -> UserViewFilter:
    """Update an existing view filter.

    Args:
        db: Database session
        filter_id: UUID of the filter to update
        user_id: UUID of the user (for authorization)
        data: Updated filter data (partial update supported)

    Returns:
        Updated UserViewFilter instance

    Raises:
        HTTPException 404: If filter not found or user doesn't have access
        HTTPException 409: If name conflict with another filter
    """
    # Get existing filter with authorization check
    view_filter = await get_view_filter(db, filter_id, user_id)

    # Update only provided fields
    update_data: dict[str, Any] = data.model_dump(exclude_unset=True)

    for field, value in update_data.items():
        setattr(view_filter, field, value)

    try:
        await db.commit()
        await db.refresh(view_filter)
        return view_filter
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Filter with name '{data.name}' already exists for this user and organisation",
        )


async def delete_view_filter(
    db: AsyncSession,
    filter_id: UUID,
    user_id: UUID,
) -> None:
    """Delete a view filter.

    Args:
        db: Database session
        filter_id: UUID of the filter to delete
        user_id: UUID of the user (for authorization)

    Raises:
        HTTPException 404: If filter not found or user doesn't have access
    """
    # Get filter with authorization check
    view_filter = await get_view_filter(db, filter_id, user_id)

    await db.delete(view_filter)
    await db.commit()
