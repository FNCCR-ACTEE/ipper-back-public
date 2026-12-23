"""Grouped site view of PDL consumptions and deliveries.

Site-scoped computed view nested under the site because it has no identity
of its own and is never listed across sites (see GUIDELINES.md, nesting
criteria), like /sites/{site_id}/consommations-pdl and /livraisons-pdl.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.models import Site
from app.schemas.pagination import ListResponse
from app.schemas.site_consommation import (
    PDLConsommationsSiteResponse,
    SiteTotalAnnuelResponse,
)
from app.services import site_consommation as site_consommation_service
from app.services.authorization import load_and_authorize


router = APIRouter(
    prefix="/sites/{site_id}/consommations",
    dependencies=[Depends(current_user_dependency)],
)


@router.get(
    "",
    response_model=ListResponse[PDLConsommationsSiteResponse],
    summary="List monthly and annual consumptions and deliveries of a site's PDLs, prorated by allocation",
    description="""
Returns, for one site, every PDL attached to it through a distribution row,
each with its monthly and annual views already prorated by the PDL's
allocation rate to the site. This is the composition of the four dedicated
site views in a single call; every value is exactly the one they expose.

**Path parameter:** `site_id`, UUID of the site.

**Query parameters:**
- `annee` (optional, >= 2020): keeps only the months of this year in
  `mensuelles`; `annuelles` always spans the whole window

**Display contract:**
- items are discriminated by `energyClass`:
  - `electricite`, `gaz_naturel`, `rcu_rfu` (network PDL): `mensuelles[]`
    and `annuelles[]` are those of
    `GET /sites/{site_id}/consommations-pdl/mensuelles` and `/annuelles`;
  - `hors_reseau` (off-network PDL): `mensuelles[]` and `annuelles[]` are
    those of `GET /sites/{site_id}/livraisons-pdl/mensuelles` and
    `/annuelles`;
- `tauxAffectation`, proration and rounding follow the rules of those views;
  a PDL at 0 % is still listed with zero quantities;
- PDLs are sorted by energy type then identifier, network and off-network
  PDLs mixed. Aggregation across PDLs is left to the front-end;
- a site without any attached PDL returns an empty list.
    """,
    responses={
        200: {
            "description": ("PDLs of the site with prorated monthly and annual views")
        },
        404: {"description": "Site not found or access denied"},
        422: {"description": "Validation error (annee < 2020)"},
    },
)
async def list_consommations_by_site(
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
                "Filtre sur l'année des vues mensuelles (toutes les années si absent)"
            ),
        ),
    ] = None,
    db: AsyncSession = Depends(get_db),
) -> ListResponse[PDLConsommationsSiteResponse]:
    """List prorated monthly and annual views of every PDL attached to a site."""
    items = await site_consommation_service.get_consommations_by_site(
        db, site_id=site.id, annee=annee
    )
    return ListResponse(items=items, total=len(items))


@router.get(
    "/totaux-annuels",
    response_model=ListResponse[SiteTotalAnnuelResponse],
    summary="Annual totals of a site across every energy, in kWh of final energy",
    description="""
Returns, for one site and each year of the window of the annual views, the
total of every attached PDL in **kWh of final energy** (`quantiteKwh`), its
climate-adjusted twin (`quantiteKwhAjustee`) and the detail per energy.
It is the sum of the `annuelles` of `GET /sites/{site_id}/consommations`:
same PDLs, same allocation rates, same year window.

**Path parameter:** `site_id`, UUID of the site.

**Display contract:**
- `quantiteKwh` sums the PDLs that have a conversion rate; `complet` is
  `false` as soon as a PDL has none (GNL in m³) or has a year in
  `donnee_manquante` or `conflit`, the total then covers the convertible part;
- `quantiteKwhAjustee` is `null` as soon as one PDL has no adjusted value on
  the year (site without weather station, month without factor…);
- `parEnergie[]` gives, per energy type, the number of attached PDLs (0 %
  included) and both sums, `null` when one PDL of the energy lacks the value;
- a site without any attached PDL returns an empty list.
    """,
    responses={
        200: {"description": "Annual totals of the site, one item per year"},
        404: {"description": "Site not found or access denied"},
    },
)
async def list_totaux_annuels_by_site(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> ListResponse[SiteTotalAnnuelResponse]:
    """List the annual totals of a site across every energy."""
    items = await site_consommation_service.get_totaux_annuels_by_site(
        db, site_id=site.id
    )
    return ListResponse(items=items, total=len(items))
