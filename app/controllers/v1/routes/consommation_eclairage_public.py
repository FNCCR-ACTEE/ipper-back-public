"""Public lighting consumption API endpoints.

CRUD operations for public lighting consumption with validation.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.openapi.models import Example
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.consommation_eclairage_public import (
    ConsommationEclairagePublicNotFoundByIdError,
)
from app.models import ConsommationEclairagePublic
from app.schemas.consommation_eclairage_public import (
    ConsommationEclairagePublicCreate,
    ConsommationEclairagePublicListParams,
    ConsommationEclairagePublicResponse,
    ConsommationEclairagePublicUpdate,
)
from app.schemas.pagination import ListResponse
from app.schemas.user import UserResponse
from app.services.authorization import (
    authorize,
    authorize_authenticated,
    load_and_authorize,
)
from app.services.consommation_eclairage_public import (
    create_or_replace,
    delete_one,
    list_by_op,
    patch,
)


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/consommations-eclairage-public",
    dependencies=[Depends(current_user_dependency)],
)


# OpenAPI examples for consumption creation
create_consommation_examples: dict[str, Example] = {
    "full_data": {
        "summary": "Complete data entry",
        "description": "Create consumption with all fields",
        "value": {
            "opId": "219400801",
            "annee": 2024,
            "nombrePointsLumineux": 150,
            "donneePointsLumineux": 250.5,
        },
    },
    "next_year": {
        "summary": "Next year data entry",
        "description": "Create consumption for upcoming year",
        "value": {
            "opId": "219400801",
            "annee": 2027,
            "nombrePointsLumineux": 200,
            "donneePointsLumineux": 300.75,
        },
    },
}

# OpenAPI examples for PATCH partial updates
patch_consommation_examples: dict[str, Example] = {
    "update_nombre_points": {
        "summary": "Update number of lighting points",
        "description": "Partial update - only nombrePointsLumineux modified",
        "value": {
            "nombrePointsLumineux": 160,
        },
    },
    "update_donnee_points": {
        "summary": "Update data points",
        "description": "Partial update - only donneePointsLumineux modified",
        "value": {
            "donneePointsLumineux": 275.25,
        },
    },
    "update_both": {
        "summary": "Update both fields",
        "description": "Partial update - both fields modified",
        "value": {
            "nombrePointsLumineux": 170,
            "donneePointsLumineux": 280.5,
        },
    },
}


@router.get(
    "",
    response_model=ListResponse[ConsommationEclairagePublicResponse],
    summary="List public lighting consumptions",
    description="""
List all public lighting consumption records for an organization.

- Results sorted by year descending (most recent first)
- Optional year filter via query parameter
- **Example**: /consommations-eclairage-public?opId=219400801
    """,
    responses={
        200: {"description": "List of consumptions"},
        404: {"description": "Organization not found"},
    },
)
async def list_public_lighting_consumptions(
    params: Annotated[ConsommationEclairagePublicListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.eclairage_public,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[ConsommationEclairagePublicResponse]:
    """List all public lighting consumptions for an organization (with optional year filter)."""
    consumptions = await list_by_op(db, params.op_id, params.annee)
    return ListResponse(
        items=[
            ConsommationEclairagePublicResponse.model_validate(c) for c in consumptions
        ],
        total=len(consumptions),
    )


@router.get(
    "/{consumption_id}",
    response_model=ConsommationEclairagePublicResponse,
    summary="Get public lighting consumption by UUID",
    description="""
Retrieve public lighting consumption data by UUID.

**Example**: /consommations-eclairage-public/d5f7e8a9-1b2c-3d4e-5f6a-7b8c9d0e1f2a
    """,
    responses={
        200: {"description": "Consumption data"},
        404: {"description": "Consumption not found"},
    },
)
async def get_public_lighting_consumption(
    consumption: Annotated[
        ConsommationEclairagePublic,
        Depends(
            load_and_authorize(
                "consumption_id",
                ConsommationEclairagePublic,
                PermissionEnum.read,
                ModuleEnum.eclairage_public,
            )
        ),
    ],
) -> ConsommationEclairagePublic:
    """Get consumption by UUID."""
    return consumption


@router.post(
    "",
    response_model=ConsommationEclairagePublicResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create or replace public lighting consumption",
    description="""
Create or replace a public lighting consumption record.

- **CREATE OR REPLACE pattern**: If consumption exists for (op_id, annee), it will be deleted and replaced
- **Automatic rounding**: donneePointsLumineux rounded to 2 decimal places
- **Validation**: All fields validated (year >= 2021, values >= 0)

**Example**: POST /consommations-eclairage-public with opId in request body
    """,
    responses={
        201: {"description": "Consumption created successfully"},
        404: {"description": "Organization not found"},
        422: {"description": "Validation error"},
    },
)
async def create_public_lighting_consumption(
    data: Annotated[
        ConsommationEclairagePublicCreate,
        Body(openapi_examples=create_consommation_examples),
    ],
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.eclairage_public,
        op_from="body:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationEclairagePublicResponse:
    """Create or replace a public lighting consumption record."""
    consumption = await create_or_replace(db=db, op_id=data.op_id, data=data)

    logger.info(
        f"Created public lighting consumption for OP {data.op_id}, year {data.annee} "
        f"({consumption.nombre_points_lumineux} points) by user {current_user.email}"
    )

    return ConsommationEclairagePublicResponse.model_validate(consumption)


@router.patch(
    "/{consumption_id}",
    response_model=ConsommationEclairagePublicResponse,
    summary="Partially update public lighting consumption",
    description="""
Partially update a public lighting consumption record.

- **Only provided fields are updated**, others remain unchanged
- **Automatic rounding**: donneePointsLumineux rounded to 2 decimal places
- At least one field must be provided

**Example**: Update only nombrePointsLumineux, leave donneePointsLumineux unchanged
    """,
    responses={
        200: {"description": "Consumption updated successfully"},
        404: {"description": "Consumption not found"},
        422: {"description": "Validation error (no fields provided)"},
    },
)
async def update_public_lighting_consumption(
    consumption: Annotated[
        ConsommationEclairagePublic,
        Depends(
            load_and_authorize(
                "consumption_id",
                ConsommationEclairagePublic,
                PermissionEnum.write,
                ModuleEnum.eclairage_public,
            )
        ),
    ],
    data: Annotated[
        ConsommationEclairagePublicUpdate,
        Body(openapi_examples=patch_consommation_examples),
    ],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationEclairagePublicResponse:
    """Partially update a public lighting consumption record."""
    # Apply partial update (consumption already validated by load_and_authorize)
    updated_consumption = await patch(db=db, consumption_id=consumption.id, data=data)

    logger.info(
        f"Updated public lighting consumption {consumption.id} (OP {updated_consumption.op_id}, year {updated_consumption.annee}) "
        f"by user {current_user.email}"
    )

    return ConsommationEclairagePublicResponse.model_validate(updated_consumption)


@router.delete(
    "/{consumption_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete public lighting consumption",
    description="""
Delete public lighting consumption record by UUID.

- Deletes entire consumption row
- Returns 204 No Content on success
- Returns 404 if consumption does not exist

**Example**: DELETE /consommations-eclairage-public/d5f7e8a9-1b2c-3d4e-5f6a-7b8c9d0e1f2a
    """,
    responses={
        204: {"description": "Consumption deleted successfully"},
        404: {"description": "Consumption not found"},
    },
)
async def delete_public_lighting_consumption(
    consumption: Annotated[
        ConsommationEclairagePublic,
        Depends(
            load_and_authorize(
                "consumption_id",
                ConsommationEclairagePublic,
                PermissionEnum.write,
                ModuleEnum.eclairage_public,
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> None:
    """Delete consumption by UUID."""
    deleted = await delete_one(db=db, consumption=consumption)

    if not deleted:
        raise ConsommationEclairagePublicNotFoundByIdError(consumption.id)

    logger.info(
        f"Deleted public lighting consumption {consumption.id} (OP {consumption.op_id}, year {consumption.annee}) "
        f"by user {current_user.email}"
    )
