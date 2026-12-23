"""LivraisonPDL (Delivery) API endpoints.

Provides CRUD operations for fuel/energy delivery tracking for off-network PDLs.
All endpoints require authentication.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.livraison_pdl import LivraisonNotFoundError
from app.models import LivraisonPDL, Site
from app.schemas.livraison_pdl import (
    BulkDeleteLivraisonPDLParams,
    LivraisonCreate,
    LivraisonPDLListParams,
    LivraisonReplace,
    LivraisonResponse,
    LivraisonUpdate,
    PDLLivraisonsAnnuellesResponse,
    PDLLivraisonsMensuellesResponse,
)
from app.schemas.pagination import ListResponse, PaginatedResponse
from app.schemas.pdl_agregation import LivraisonAgregationAnnuelleSchema
from app.schemas.pdl_kpi import PDLKpiParams
from app.schemas.user import UserResponse
from app.services import livraison_pdl as livraison_pdl_service
from app.services.authorization import (
    authorize,
    authorize_authenticated,
    load_and_authorize,
)


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/livraisons-pdl",
    dependencies=[Depends(current_user_dependency)],
)

# Site-scoped computed views (monthly / annual deliveries of a site's
# off-network PDLs). Nested under the site because they have no identity of
# their own and are never listed across sites (see GUIDELINES.md, nesting
# criteria), mirroring /sites/{site_id}/consommations-pdl.
site_router = APIRouter(
    prefix="/sites/{site_id}/livraisons-pdl",
    dependencies=[Depends(current_user_dependency)],
)


@router.get(
    "",
    response_model=PaginatedResponse[LivraisonResponse],
    summary="List deliveries for a PDL",
    description="""
List all deliveries for a specific off-network PDL.

Results are sorted by delivery date descending (most recent first).

**Query parameters:**
- `pdlId` (required): UUID of the off-network PDL
- `page` (optional): Page number. If provided, enables pagination.
- `pageSize` (optional): Items per page (default: 50, max: 100)
    """,
    responses={
        200: {"description": "List of deliveries"},
        422: {"description": "Validation error (missing pdlId)"},
    },
)
async def list_livraisons_by_pdl(
    params: Annotated[LivraisonPDLListParams, Query()],
    _auth=authorize(
        PermissionEnum.read, ModuleEnum.energies_pdl, op_from="query:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[LivraisonResponse]:
    """List deliveries for a PDL."""
    livraisons = await livraison_pdl_service.get_livraisons_by_pdl(
        db=db,
        pdl_id=params.pdl_id,
        page=params.page,
        page_size=params.page_size,
    )

    items = await livraison_pdl_service.build_responses(db, livraisons, params.pdl_id)

    # Return paginated response
    total = await livraison_pdl_service.count_livraisons_by_pdl(db, params.pdl_id)

    return PaginatedResponse(
        items=items,
        total=total,
        page=params.page,
        page_size=params.page_size,
        total_pages=(total + params.page_size - 1) // params.page_size
        if total > 0
        else 0,
    )


@router.get(
    "/annuelles",
    response_model=ListResponse[LivraisonAgregationAnnuelleSchema],
    summary="List annual delivery aggregations for a PDL",
    description="""
Returns annual aggregations for an off-network PDL:

- years span from 2021 (or the first recorded delivery when earlier) to
  the current year, even when the PDL has no delivery at all;
- each entry contains `annee`, `quantite`, `statut` and `nombreLivraisons`;
- `statut` is `renseignee`, `annee_en_cours` or `aucune_livraison`;
- `nombreLivraisons` is the number of deliveries recorded on the year
  (0 for a year without delivery).
    """,
    responses={
        200: {"description": "Annual delivery aggregations"},
        422: {"description": "Validation error (missing pdlId)"},
    },
)
async def list_livraisons_pdl_annuelles(
    params: Annotated[PDLKpiParams, Query()],
    _auth=authorize(
        PermissionEnum.read, ModuleEnum.energies_pdl, op_from="query:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[LivraisonAgregationAnnuelleSchema]:
    """List annual delivery aggregations for a PDL."""
    agregations = await livraison_pdl_service.get_agregations_annuelles(
        db,
        pdl_id=params.pdl_id,
    )
    return ListResponse(items=agregations, total=len(agregations))


@router.get(
    "/{livraison_id}",
    response_model=LivraisonResponse,
    summary="Get a delivery by ID",
    description="Retrieve a specific delivery by its UUID.",
    responses={
        200: {"description": "Delivery data"},
        404: {"description": "Delivery not found"},
    },
)
async def get_livraison_pdl(
    livraison: Annotated[
        LivraisonPDL,
        Depends(
            load_and_authorize(
                "livraison_id",
                LivraisonPDL,
                PermissionEnum.read,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> LivraisonResponse:
    """Get a single delivery by ID."""
    return await livraison_pdl_service.build_response(db, livraison)


@router.post(
    "",
    response_model=LivraisonResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new delivery",
    description="""
Create a new delivery entry for an off-network PDL.

**Validation rules:**
- PDL must exist and be of type "hors_reseau" (off-network)
- Unit must be valid for the PDL's energy type
- If unit is not provided, the PDL's default unit is used
- Quantity must be positive
- Cost is optional; when provided it must be positive
- Stock before delivery (if provided) must be non-negative

**Allowed units by energy type:**
- Propane/Butane/GNL: m³, kg, kWh
- Bois buches: stère, kWh
- Granulés (pellets): kg, kWh
- Fioul: L, kWh
- Charbon/autres fossiles: kWh
    """,
    responses={
        201: {"description": "Delivery created successfully"},
        400: {"description": "PDL not off-network or invalid unit"},
        404: {"description": "PDL not found"},
        422: {"description": "Validation error"},
    },
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "examples": {
                        "fioul": {
                            "summary": "LivraisonPDL fioul (litres)",
                            "description": "LivraisonPDL de fioul domestique avec stock initial",
                            "value": {
                                "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                                "dateLivraison": "2025-01-15",
                                "quantiteLivree": 1000.0,
                                "unit": "litre",
                                "cout": 1250.50,
                                "stockAvantLivraison": 200.0,
                            },
                        },
                        "propane_kg": {
                            "summary": "LivraisonPDL propane (kg)",
                            "description": "LivraisonPDL de propane en kilogrammes",
                            "value": {
                                "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                                "dateLivraison": "2025-02-01",
                                "quantiteLivree": 500.0,
                                "unit": "kg",
                                "cout": 875.00,
                            },
                        },
                        "granules": {
                            "summary": "LivraisonPDL granulés",
                            "description": "LivraisonPDL de granulés de bois (pellets)",
                            "value": {
                                "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                                "dateLivraison": "2025-01-20",
                                "quantiteLivree": 2000.0,
                                "unit": "kg",
                                "cout": 700.00,
                                "stockAvantLivraison": 100.0,
                            },
                        },
                        "bois_buches": {
                            "summary": "LivraisonPDL bois buches",
                            "description": "LivraisonPDL de bois buches en stères",
                            "value": {
                                "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                                "dateLivraison": "2025-01-10",
                                "quantiteLivree": 5.0,
                                "unit": "stere",
                                "cout": 450.00,
                            },
                        },
                        "default_unit": {
                            "summary": "Sans unité (hérite du PDL)",
                            "description": "L'unité sera celle configurée sur le PDL",
                            "value": {
                                "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                                "dateLivraison": "2025-01-25",
                                "quantiteLivree": 800.0,
                                "cout": 1000.00,
                            },
                        },
                    }
                }
            }
        }
    },
)
async def create_livraison_pdl_endpoint(
    payload: Annotated[LivraisonCreate, Body()],
    _auth=authorize(
        PermissionEnum.write, ModuleEnum.energies_pdl, op_from="body:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> LivraisonResponse:
    """Create a new delivery."""
    livraison = await livraison_pdl_service.create_livraison(
        db=db, data=payload, current_user=current_user
    )

    logger.info(
        f"Created delivery for PDL {payload.pdl_id} "
        f"({payload.quantite_livree} {livraison.unit}) "
        f"by user {current_user.email}"
    )

    return await livraison_pdl_service.build_response(db, livraison)


@router.put(
    "/{livraison_id}",
    response_model=LivraisonResponse,
    summary="Replace a delivery",
    description="""
Fully replace a delivery (all fields required except id, timestamps and cost;
omitting the cost clears it).

Use this when you want to completely replace all delivery data.
For partial updates, use PATCH instead.

**Organisme public:** the delivery stays within its own OP. `pdlId` must be a
PDL of that OP the caller may write to: another OP's PDL is rejected (422 on
the body authorization, or 404 when the caller also writes that OP) and the
delivery is left untouched. Moving the delivery to another PDL of the same OP
stays possible.
    """,
    responses={
        200: {"description": "Delivery replaced successfully"},
        400: {"description": "PDL not off-network or invalid unit"},
        404: {"description": "Delivery not found (or PDL outside the OP)"},
        422: {
            "description": (
                "Validation error (including a pdlId the caller does not administer)"
            )
        },
    },
)
async def replace_livraison_pdl_endpoint(
    livraison: Annotated[
        LivraisonPDL,
        Depends(
            load_and_authorize(
                "livraison_id",
                LivraisonPDL,
                PermissionEnum.write,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    payload: Annotated[LivraisonReplace, Body()],
    _auth=authorize(
        PermissionEnum.write, ModuleEnum.energies_pdl, op_from="body:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> LivraisonResponse:
    """Replace a delivery completely."""
    updated_livraison = await livraison_pdl_service.replace_livraison(
        db=db, livraison_id=livraison.id, data=payload
    )

    if not updated_livraison:
        raise LivraisonNotFoundError(livraison_id=livraison.id)

    logger.info(f"Replaced delivery {livraison.id} by user {current_user.email}")

    return await livraison_pdl_service.build_response(db, updated_livraison)


@router.patch(
    "/{livraison_id}",
    response_model=LivraisonResponse,
    summary="Partially update a delivery",
    description="""
Partially update a delivery (only provided fields are updated).

Use this when you want to update only specific fields.
For complete replacement, use PUT instead.
    """,
    responses={
        200: {"description": "Delivery updated successfully"},
        400: {"description": "Invalid unit for energy type"},
        404: {"description": "Delivery not found"},
        422: {"description": "Validation error"},
    },
)
async def update_livraison_pdl_endpoint(
    livraison: Annotated[
        LivraisonPDL,
        Depends(
            load_and_authorize(
                "livraison_id",
                LivraisonPDL,
                PermissionEnum.write,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    payload: Annotated[LivraisonUpdate, Body()],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> LivraisonResponse:
    """Partially update a delivery."""
    updated_livraison = await livraison_pdl_service.update_livraison(
        db=db, livraison_id=livraison.id, data=payload
    )

    if not updated_livraison:
        raise LivraisonNotFoundError(livraison_id=livraison.id)

    logger.info(f"Updated delivery {livraison.id} by user {current_user.email}")

    return await livraison_pdl_service.build_response(db, updated_livraison)


@router.delete(
    "/{livraison_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a delivery",
    description="Delete a specific delivery by its UUID.",
    responses={
        204: {"description": "Delivery deleted successfully"},
        404: {"description": "Delivery not found"},
    },
)
async def delete_livraison_pdl_endpoint(
    livraison: Annotated[
        LivraisonPDL,
        Depends(
            load_and_authorize(
                "livraison_id",
                LivraisonPDL,
                PermissionEnum.delete,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> None:
    """Delete a single delivery."""
    deleted = await livraison_pdl_service.delete_livraison(
        db=db, livraison_id=livraison.id
    )

    if not deleted:
        raise LivraisonNotFoundError(livraison_id=livraison.id)

    logger.info(f"Deleted delivery {livraison.id} by user {current_user.email}")


@router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Bulk delete deliveries for a PDL",
    description="""
Delete all deliveries for a specific PDL.

**Query parameters:**
- `pdlId` (required): UUID of the PDL whose deliveries should be deleted

Returns 204 even if no deliveries existed for the PDL.
    """,
    responses={
        204: {"description": "Deliveries deleted successfully"},
        422: {"description": "Validation error (missing pdlId)"},
    },
)
async def delete_livraisons_pdl_by_pdl_endpoint(
    params: Annotated[BulkDeleteLivraisonPDLParams, Query()],
    _auth=authorize(
        PermissionEnum.delete, ModuleEnum.energies_pdl, op_from="query:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> None:
    """Delete all deliveries for a PDL."""
    count = await livraison_pdl_service.delete_livraisons_by_pdl(
        db=db, pdl_id=params.pdl_id
    )

    logger.info(
        f"Deleted {count} deliveries for PDL {params.pdl_id} "
        f"by user {current_user.email}"
    )


@site_router.get(
    "/mensuelles",
    response_model=ListResponse[PDLLivraisonsMensuellesResponse],
    summary="List monthly deliveries of a site's off-network PDLs, prorated by allocation",
    description="""
Returns, for one site, every off-network PDL (fioul, propane, wood, pellets...)
attached to it through a distribution row, each with its deliveries grouped
by month and already prorated by the PDL's allocation rate to the site.
Network PDLs (consumptions) are excluded, and so is any PDL dissociated from
the site.

**Path parameter:** `site_id`, UUID of the site.

**Query parameters:**
- `annee` (optional, >= 2020): keeps only the months of this year; without
  it, every month holding a delivery is returned

**Display contract:**
- `tauxAffectation` is the sum in % of the PDL's distribution rows on the
  site (one row in sites mode, one per building in batiments mode); a PDL at
  0 % is still listed with zero quantities;
- one entry per month holding at least one delivery (months without
  delivery are derived by the front-end), sorted by year then month
  ascending;
- `livraisons[].quantite` = sum of the month's `quantiteLivree` ×
  `tauxAffectation` / 100 and `livraisons[].cout` = sum of the month's
  recorded costs × `tauxAffectation` / 100 (null when no delivery of the
  month has a cost), both rounded once to 2 decimals, in the PDL `unit`.
  The raw total of a multi-site PDL is never returned by this endpoint;
- `livraisons[].nombreLivraisons` is the number of deliveries of the month
  and does not depend on the rate;
- `stockAvantLivraison` is not exposed (a tank level has no prorated meaning);
  individual deliveries remain available through `GET /livraisons-pdl`;
- PDLs are sorted by energy type then identifier. Aggregation across PDLs
  is left to the front-end;
- a site without any attached off-network PDL returns an empty list.
    """,
    responses={
        200: {
            "description": (
                "Off-network PDLs of the site with prorated monthly deliveries"
            )
        },
        404: {"description": "Site not found or access denied"},
        422: {"description": "Validation error (annee < 2020)"},
    },
)
async def list_livraisons_pdl_mensuelles_by_site(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    annee: Annotated[
        int | None,
        Query(
            ge=2020,
            description=(
                "Filtre sur l'année de livraison (tous les mois livrés si absent)"
            ),
        ),
    ] = None,
    db: AsyncSession = Depends(get_db),
) -> ListResponse[PDLLivraisonsMensuellesResponse]:
    """List prorated monthly deliveries of a site's off-network PDLs."""
    items = await livraison_pdl_service.get_livraisons_mensuelles_by_site(
        db,
        site_id=site.id,
        annee=annee,
    )
    return ListResponse(items=items, total=len(items))


@site_router.get(
    "/annuelles",
    response_model=ListResponse[PDLLivraisonsAnnuellesResponse],
    summary="List annual deliveries of a site's off-network PDLs, prorated by allocation",
    description="""
Returns, for one site, every off-network PDL (fioul, propane, wood, pellets...)
attached to it through a distribution row, each with its annual delivery
aggregations already prorated by the PDL's allocation rate to the site. The
PDL selection and `tauxAffectation` follow the same rules as
`GET /sites/{site_id}/livraisons-pdl/mensuelles`.

**Path parameter:** `site_id`, UUID of the site.

**Display contract:**
- `agregations[]` spans, for each PDL, from 2021 (or the first recorded
  delivery when earlier) to the current year, even when the PDL has no
  delivery at all;
- `agregations[].quantite` = sum of the delivered quantities of the year ×
  `tauxAffectation` / 100, rounded once to 2 decimals, in the PDL `unit`.
  Summing the rounded prorated months of the monthly view may
  therefore differ by a few cents;
- `agregations[].statut` and `nombreLivraisons` are exactly those of
  `GET /livraisons-pdl/annuelles` for the PDL (they describe the PDL and do
  not depend on the rate): a PDL at 0 % keeps its real statuses and counts
  with zero quantities;
- years are sorted ascending, PDLs by energy type then identifier.
  Aggregation across PDLs is left to the front-end;
- a site without any attached off-network PDL returns an empty list.
    """,
    responses={
        200: {
            "description": (
                "Off-network PDLs of the site with prorated annual aggregations"
            )
        },
        404: {"description": "Site not found or access denied"},
    },
)
async def list_livraisons_pdl_annuelles_by_site(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> ListResponse[PDLLivraisonsAnnuellesResponse]:
    """List prorated annual delivery aggregations of a site's off-network PDLs."""
    items = await livraison_pdl_service.get_agregations_annuelles_by_site(
        db, site_id=site.id
    )
    return ListResponse(items=items, total=len(items))
