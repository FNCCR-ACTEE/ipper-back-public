"""Admin management of the front feature flags.

Reading the list needs the administration read permission, switching a flag
the write permission and deleting one the delete permission (global roles only). The enabled names are also exposed
to anonymous users through ``GET /config`` (see ``configuration.py``): a flag
is not a security boundary, the feature behind it keeps its own permissions.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.feature_flag import (
    FEATURE_FLAG_NAME_PATTERN,
    FeatureFlagListResponse,
    FeatureFlagReplace,
    FeatureFlagResponse,
)
from app.schemas.user import UserResponse
from app.services.authorization import authorize
import app.services.feature_flag as feature_flag_service


router = APIRouter(
    prefix="/admin/feature-flags", dependencies=[Depends(current_user_dependency)]
)

FeatureFlagNamePath = Annotated[
    str,
    Path(
        pattern=FEATURE_FLAG_NAME_PATTERN,
        description="Identifiant du flag, partagé avec le front (ex. siteTableInlineEdit)",
    ),
]


def _user_display_name(user: UserResponse) -> str:
    """'Prenom Nom' when both are known, email otherwise (denormalized on the flag)."""
    full_name = f"{user.prenom} {user.nom}".strip() if user.prenom and user.nom else ""
    return full_name or user.email


@router.get(
    "",
    response_model=FeatureFlagListResponse,
    summary="List the front feature flags",
    description=(
        "State of every front feature flag stored by the backend. A flag the "
        "front knows but that has no row here is off. Administration read "
        "permission required."
    ),
)
async def list_feature_flags(
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
) -> FeatureFlagListResponse:
    flags = await feature_flag_service.get_feature_flags(db)
    return FeatureFlagListResponse(
        items=[FeatureFlagResponse.model_validate(flag) for flag in flags]
    )


@router.put(
    "/{feature_flag_name}",
    response_model=FeatureFlagResponse,
    summary="Switch a front feature flag on or off",
    description=(
        "Set the state of a flag for every user of this environment, creating "
        "it on first use. Takes effect on the next load of the front "
        "configuration, no deployment needed. Administration write permission "
        "required."
    ),
)
async def replace_feature_flag(
    feature_flag_name: FeatureFlagNamePath,
    payload: FeatureFlagReplace,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserResponse, Depends(current_user_dependency)],
    _auth=authorize(PermissionEnum.write, ModuleEnum.administration, op_from="global"),
) -> FeatureFlagResponse:
    flag = await feature_flag_service.update_feature_flag(
        db,
        feature_flag_name,
        is_enabled=payload.is_enabled,
        updated_by_name=_user_display_name(current_user),
    )
    await db.commit()
    await db.refresh(flag)
    return FeatureFlagResponse.model_validate(flag)


@router.delete(
    "/{feature_flag_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a front feature flag",
    description=(
        "Delete the stored state of a flag, typically one removed from the front "
        "catalog. A flag the front still knows simply goes back to off. "
        "Administration delete permission required."
    ),
    responses={404: {"description": "Feature flag not found"}},
)
async def delete_feature_flag(
    feature_flag_name: FeatureFlagNamePath,
    db: Annotated[AsyncSession, Depends(get_db)],
    _auth=authorize(PermissionEnum.delete, ModuleEnum.administration, op_from="global"),
) -> Response:
    deleted = await feature_flag_service.delete_feature_flag(db, feature_flag_name)
    if not deleted:
        raise HTTPException(status_code=404, detail="Feature flag not found")
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
