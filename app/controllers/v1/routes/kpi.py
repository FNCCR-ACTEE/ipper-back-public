"""
KPI endpoints for homepage dashboard.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.consommation_eau import ConsommationEauKPIResponse
from app.schemas.consommation_pdl import ConsommationPDLKPIResponse
from app.schemas.kpi import KPIParams, KPIResponse
from app.schemas.livraison_pdl import LivraisonPDLKPIResponse
from app.schemas.pdl_kpi import PDLKpiParams
from app.services import (
    consommation_eau as consommation_eau_service,
    consommation_pdl as consommation_pdl_service,
    kpi,
    livraison_pdl as livraison_pdl_service,
    pdl as pdl_service,
)
from app.services.authorization import authorize


router = APIRouter(prefix="/kpis", dependencies=[Depends(current_user_dependency)])


@router.get(
    "",
    response_model=KPIResponse,
    summary="Get homepage KPIs",
    description="Returns KPIs for an organisme public: total floor surface, number of sites, number of PDLs",
    responses={
        200: {"description": "Success"},
        403: {"description": "User does not have permission on this OP"},
        404: {"description": "OP does not exist"},
    },
)
async def get_kpis(
    params: Annotated[KPIParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> KPIResponse:
    """Get homepage KPIs for an organisme public."""
    surface = await kpi.get_surface_plancher_totale(db, params.op_id)
    sites = await kpi.get_nombre_sites(db, params.op_id)
    pdls = await kpi.get_nombre_pdl(db, params.op_id)
    pdls_eau = await kpi.get_nombre_pdl_eau(db, params.op_id)
    has_missing_surface = await kpi.has_batiments_sans_surface(db, params.op_id)

    return KPIResponse(
        surface_plancher_totale=surface,
        nombre_sites=sites,
        nombre_pdl=pdls,
        has_batiments_sans_surface=has_missing_surface,
        nombre_pdl_eau=pdls_eau,
    )


@router.get(
    "/consommations-pdl",
    response_model=ConsommationPDLKPIResponse,
    summary="Get consumption KPIs for a PDL",
    description="""
Returns consumption KPIs for a PDL so the frontend can display them
without any computation logic:

- `anneeCourante`: quantity, cost, unit (from the PDL) and coverage period of
  the reference period (January 1st → end of the previous month; in January it
  falls back to the previous full year)
- `dernierReleve`: quantity, cost, unit and month/year label of the latest entry
  (every stored row holds a value)
- `conflits`: number and list of months with an unresolved manual/API conflict
  (all years)
- `couvertureMois`: reference-year coverage breakdown (months with a value,
  manual entries)

`anneeCourante` and `dernierReleve` are null when the PDL has no consumption
value (no 500 error); `conflits` and `couvertureMois` are always present.
    """,
    responses={
        200: {"description": "Consumption KPIs (null fields if no entry)"},
        422: {"description": "PDL not found or access denied"},
    },
)
async def get_consommations_pdl_kpi(
    params: Annotated[PDLKpiParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:pdl_id:PDL",
    ),
    db: AsyncSession = Depends(get_db),
) -> ConsommationPDLKPIResponse:
    """Get consumption KPIs for a PDL."""
    pdl = await pdl_service.get_pdl(db, params.pdl_id)
    return await consommation_pdl_service.get_consommation_pdl_kpi(db, pdl)


@router.get(
    "/livraisons-pdl",
    response_model=LivraisonPDLKPIResponse,
    summary="Get delivery KPIs for a PDL",
    description="""
Returns delivery KPIs for an off-network PDL so the frontend can display
them without any computation logic:

- `anneeCourante`: quantity, cost, unit (from the PDL) and coverage period of
  the current year (January 1st of the current year → today)
- `dernierReleve`: quantity, cost, unit, month/year label and exact date of
  the latest delivery

Both fields are null when the PDL has no delivery (no 500 error).
    """,
    responses={
        200: {"description": "Delivery KPIs (null fields if no delivery)"},
        422: {"description": "PDL not found or access denied"},
    },
)
async def get_livraisons_pdl_kpi(
    params: Annotated[PDLKpiParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:pdl_id:PDL",
    ),
    db: AsyncSession = Depends(get_db),
) -> LivraisonPDLKPIResponse:
    """Get delivery KPIs for a PDL."""
    pdl = await pdl_service.get_pdl(db, params.pdl_id)
    return await livraison_pdl_service.get_livraison_pdl_kpi(db, pdl)


@router.get(
    "/consommations-eau",
    response_model=ConsommationEauKPIResponse,
    summary="Get the annual consumption KPIs of a water meter",
    description="""
Returns the indicators of a water meter so the frontend can display them
without any computation logic:

- `anneeDerniereConsommation`: volume of the last entered year, its unit (m³)
  and its period (01/01 → 31/12 of that year)
- `derniereDonnee`: year, author and date of the last entry or correction
- `repartitionParSite`: that volume split over the meter's sites with the
  distribution percentages

Every field is null (and the split empty) when the meter has no volume at all;
no 500 error. The last entered year is not necessarily the current one: a
volume is known once its calendar year is over, and a year without a value is
never counted as zero.
    """,
    responses={
        200: {"description": "Consumption KPIs (null fields if no entry)"},
        400: {"description": "Le PDL n'est pas un compteur d'eau"},
        422: {"description": "Compteur introuvable ou accès refusé"},
    },
)
async def get_consommations_eau_kpi(
    params: Annotated[PDLKpiParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:pdl_id:PDL",
    ),
    db: AsyncSession = Depends(get_db),
) -> ConsommationEauKPIResponse:
    """Get the annual consumption KPIs of a water meter."""
    pdl = await consommation_eau_service.get_pdl_eau(db, params.pdl_id)
    return await consommation_eau_service.get_consommation_eau_kpi(db, pdl)
