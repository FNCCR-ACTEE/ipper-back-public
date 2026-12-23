"""API routes for user-OP favorites."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.user import UserResponse
from app.schemas.user_op_favorite import (
    ReplaceUserFavoritesBatch,
    ReplaceUserFavoritesBatchResponse,
    UserFavoriteBase,
    UserFavoriteResponse,
)
from app.services import user_op_favorite
from app.services.authorization import authorize, authorize_authenticated


router = APIRouter(prefix="/user-favorites")


@router.get(
    "/mine",
    response_model=UserFavoriteResponse,
    status_code=status.HTTP_200_OK,
    summary="Get all favorite organizations for current user",
)
async def list_user_favorites(
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> UserFavoriteResponse:
    """Get all favorite organizations for the current user.

    Args:
        current_user: Currently authenticated user
        db: Database session

    Returns:
        List of favorite organizations
    """
    favorites = await user_op_favorite.get_user_favorites(
        db=db,
        user_id=current_user.id,
    )

    return UserFavoriteResponse(
        user_id=current_user.id,
        favorites=[
            UserFavoriteBase(
                id=op.id,
                nom=op.nom,
                siren=op.siren,
            )
            for op in favorites
        ],
        total=len(favorites),
    )


@router.put(
    "/mine",
    response_model=ReplaceUserFavoritesBatchResponse,
    status_code=status.HTTP_200_OK,
    summary="Replace all favorite organizations (complete sync)",
)
async def batch_replace_user_favorites(
    request: ReplaceUserFavoritesBatch,
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="body:op_ids:OrganismePublic",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> ReplaceUserFavoritesBatchResponse:
    """Replace user's favorites to match exactly the provided list.

    This operation synchronizes the user's favorites to match the provided list:
    - Organizations not in the list are removed
    - Organizations in the list are added
    - Empty list removes all favorites

    Args:
        request: Request containing list of organization IDs
        current_user: Currently authenticated user
        db: Database session

    Returns:
        Operation success response with counts of added/deleted favorites
    """
    (
        added_count,
        deleted_count,
    ) = await user_op_favorite.replace_user_favorites_batch(
        db=db,
        user_id=current_user.id,
        op_ids=request.op_ids,
    )
    return ReplaceUserFavoritesBatchResponse(
        success=True,
        added_count=added_count,
        deleted_count=deleted_count,
    )
