"""Water meter annual consumptions API endpoints.

Water is entered once per calendar year, in m³, on one or several years at a
time. The history spans from the first entered year to the current one, with
the years left empty shown as such.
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
from app.models.consommation_eau import ConsommationEau
from app.models.site import Site
from app.schemas.consommation_eau import (
    ConsommationEauAnneeResponse,
    ConsommationEauListParams,
    ConsommationEauUpdate,
    ConsommationsEauDeleteParams,
    ConsommationsEauSaisieRequest,
    PDLConsommationsEauSiteResponse,
)
from app.schemas.pagination import ListResponse
from app.schemas.user import UserResponse
from app.services import consommation_eau as consommation_eau_service
from app.services.authorization import (
    authorize,
    authorize_authenticated,
    load_and_authorize,
)


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/consommations-eau",
    dependencies=[Depends(current_user_dependency)],
)

# Site-scoped water view: the site's share of each of its water meters, with
# no identity of its own, nested under the site like the energy views.
site_router = APIRouter(
    prefix="/sites/{site_id}/consommations-eau",
    dependencies=[Depends(current_user_dependency)],
)

saisie_eau_examples: dict[str, Example] = {
    "plusieurs_annees": {
        "summary": "Saisir trois années d'un coup",
        "description": (
            "Une année sans volume (`volume: null`) est ignorée, un volume à 0 "
            "est enregistré ; une année déjà saisie, présente deux fois ou "
            "postérieure à l'année en cours refuse toute la saisie."
        ),
        "value": {
            "pdlId": "550e8400-e29b-41d4-a716-446655440000",
            "annees": [
                {"annee": 2023, "volume": 1250.0},
                {"annee": 2024, "volume": 1310.5},
                {"annee": 2025, "volume": 1288.0},
            ],
        },
    }
}


@router.get(
    "",
    response_model=ListResponse[ConsommationEauAnneeResponse],
    summary="Historique annuel d'un compteur d'eau",
    description="""
Returns the yearly history of a water meter, one entry per year, from the
first entered year to the current one (empty when nothing was ever entered).

A year without a volume is returned with `volume: null` and no `id`: it was
not entered, which is **not** a zero consumption. Each entered year carries
the author and date of its entry or of its last correction.

**Query parameters:**
- `pdlId` (required): UUID of the water meter
    """,
    responses={
        200: {"description": "Historique annuel, trié par année"},
        400: {"description": "Le PDL n'est pas un compteur d'eau"},
        422: {"description": "Compteur inconnu ou accès refusé"},
    },
)
async def list_consommations_eau_annuelles(
    params: Annotated[ConsommationEauListParams, Query()],
    _auth=authorize(
        PermissionEnum.read, ModuleEnum.energies_pdl, op_from="query:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[ConsommationEauAnneeResponse]:
    """Yearly history of a water meter."""
    historique = await consommation_eau_service.get_historique(db, params.pdl_id)
    return ListResponse(items=historique, total=len(historique))


@router.post(
    "",
    response_model=ListResponse[ConsommationEauAnneeResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Saisir la consommation d'une ou plusieurs années d'un compteur d'eau",
    description="""
Records the volumes of one or several calendar years of a water meter, in m³,
in a single action.

**All or nothing:** while one line is refused, nothing is written and every
refused line is reported in `detail[]` with the position of its year in
`annees`. A line is refused when the year is already entered, appears twice in
the same call, or is later than the current year. A negative or non numeric
volume is rejected by the payload validation. A line whose `volume` is null is left
out entirely ("année laissée vide"), while a volume of `0` is a value and is
recorded.

A monthly entry does not exist for water: a line carrying a `mois` (or any
other unknown field) is refused by the payload validation, so a month can
never be stored as the volume of its whole year. Correcting an entered year
goes through `PATCH /consommations-eau/{id}`.

The response is the refreshed yearly history of the meter.
    """,
    responses={
        201: {"description": "Années enregistrées, historique complet en réponse"},
        400: {"description": "Le PDL n'est pas un compteur d'eau"},
        409: {"description": "Une année vient d'être saisie par un autre appel"},
        422: {
            "description": (
                "Paramètres invalides, compteur inconnu, ou au moins une ligne "
                "refusée (année déjà saisie, en double ou postérieure à l'année en "
                "cours) : rien n'est enregistré"
            )
        },
    },
)
async def create_consommations_eau(
    payload: Annotated[
        ConsommationsEauSaisieRequest,
        Body(openapi_examples=saisie_eau_examples),
    ],
    _auth=authorize(
        PermissionEnum.write, ModuleEnum.energies_pdl, op_from="body:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ListResponse[ConsommationEauAnneeResponse]:
    """Record the volumes of several years of a water meter."""
    created = await consommation_eau_service.saisir_annees(
        db, payload.pdl_id, payload.annees, current_user
    )

    logger.info(
        f"Created {len(created)} water consumption year(s) for PDL "
        f"{payload.pdl_id} by user {current_user.email}"
    )

    historique = await consommation_eau_service.get_historique(db, payload.pdl_id)
    return ListResponse(items=historique, total=len(historique))


@router.patch(
    "/{consommation_eau_id}",
    response_model=ConsommationEauAnneeResponse,
    summary="Corriger le volume d'une année d'un compteur d'eau",
    description="""
Corrects the volume of one year, saved immediately. The author and date of the
last modification are updated with those of the caller.

Use `POST /consommations-eau` to enter a year that had no value yet.
    """,
    responses={
        200: {"description": "Année mise à jour"},
        400: {"description": "Le PDL n'est pas un compteur d'eau"},
        404: {"description": "Année de consommation introuvable"},
    },
)
async def update_consommation_eau(
    consommation_eau: Annotated[
        ConsommationEau,
        Depends(
            load_and_authorize(
                "consommation_eau_id",
                ConsommationEau,
                PermissionEnum.write,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    payload: ConsommationEauUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationEauAnneeResponse:
    """Correct the volume of one year."""
    row = await consommation_eau_service.update_volume(
        db, consommation_eau, payload.volume, current_user
    )

    logger.info(
        f"Updated water consumption {row.id} ({row.annee}: {row.volume} m³) "
        f"by user {current_user.email}"
    )

    return ConsommationEauAnneeResponse(
        annee=row.annee,
        id=row.id,
        volume=row.volume,
        saisie_user_name=row.saisie_user_name,
        saisie_at=row.saisie_at,
    )


@router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Supprimer plusieurs années d'un compteur d'eau",
    description="""
Deletes several years of a water meter in one action. Unknown years are
ignored, so deleting an already absent year succeeds.

**Query parameters:**
- `pdlId` (required): UUID of the water meter
- `annees` (required): years to delete, repeated (`annees=2023&annees=2024`)
    """,
    responses={
        204: {"description": "Années supprimées"},
        400: {"description": "Le PDL n'est pas un compteur d'eau"},
        422: {"description": "Paramètres invalides, compteur inconnu ou accès refusé"},
    },
)
async def delete_consommations_eau(
    params: Annotated[ConsommationsEauDeleteParams, Query()],
    _auth=authorize(
        PermissionEnum.delete, ModuleEnum.energies_pdl, op_from="query:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> None:
    """Delete several years of a water meter."""
    count = await consommation_eau_service.delete_annees(
        db, params.pdl_id, params.annees
    )

    logger.info(
        f"Deleted {count} water consumption year(s) for PDL {params.pdl_id} "
        f"by user {current_user.email}"
    )


@site_router.get(
    "",
    response_model=ListResponse[PDLConsommationsEauSiteResponse],
    summary="Part d'eau d'un site, par compteur et par année",
    description="""
Returns, for one site, each water meter attached to it with its yearly volumes
already prorated by its allocation rate. A year without a volume stays null:
it is never read as a zero.

Water is kept apart from the energy views: `GET /sites/{site_id}/consommations`
and its totals only cover energies.

**Path parameter:** `site_id`, UUID of the site.
    """,
    responses={200: {"description": "Compteurs d'eau du site avec leur part annuelle"}},
)
async def list_consommations_eau_by_site(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> ListResponse[PDLConsommationsEauSiteResponse]:
    """Water meters of a site, with their prorated yearly volumes."""
    items = await consommation_eau_service.get_consommations_eau_by_site(db, site.id)
    return ListResponse(items=items, total=len(items))
