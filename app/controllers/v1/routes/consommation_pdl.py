"""ConsommationPDL (PDL Consumption) API endpoints.

Provides CRUD operations for energy consumption tracking for network PDLs
(electricity, natural gas, RCU/RFU). All endpoints require authentication.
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
from app.exceptions.consommation_pdl import ConsommationPDLNotFoundError
from app.models import ConsommationPDL, Site
from app.schemas.consommation_pdl import (
    BulkDeleteConsommationPDLParams,
    ConsommationPDLArbitrageRequest,
    ConsommationPDLCreate,
    ConsommationPDLListParams,
    ConsommationPDLReplace,
    ConsommationPDLResponse,
    ConsommationPDLUpdate,
    PDLAgregationsAnnuellesResponse,
    PDLConsommationsMensuellesResponse,
)
from app.schemas.pagination import ListResponse, PaginatedResponse
from app.schemas.pdl_agregation import ConsommationAgregationAnnuelleSchema
from app.schemas.pdl_kpi import PDLKpiParams
from app.schemas.user import UserResponse
from app.services import (
    consommation_pdl as consommation_pdl_service,
)
from app.services.authorization import (
    authorize,
    authorize_authenticated,
    load_and_authorize,
)


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/consommations-pdl",
    dependencies=[Depends(current_user_dependency)],
)

# Site-scoped computed views (monthly / annual consumptions of a site's network
# PDLs). Nested under the site because they have no identity of their own and
# are never listed across sites (see GUIDELINES.md, nesting criteria).
site_router = APIRouter(
    prefix="/sites/{site_id}/consommations-pdl",
    dependencies=[Depends(current_user_dependency)],
)

consommation_pdl_list_examples: dict[str, Example] = {
    "annee_complete": {
        "summary": "Année 2025 complète",
        "description": ("Retourne toutes les consommations de l'année 2025."),
        "value": {
            "pdlId": "550e8400-e29b-41d4-a716-446655440000",
            "annee": 2025,
            "page": 1,
            "pageSize": 50,
        },
    },
    "mois_precis": {
        "summary": "Mois de janvier 2025",
        "description": ("Retourne la consommation de janvier 2025."),
        "value": {
            "pdlId": "550e8400-e29b-41d4-a716-446655440000",
            "annee": 2025,
            "mois": 1,
            "page": 1,
            "pageSize": 50,
        },
    },
    "sans_filtre_periode": {
        "summary": "Sans filtre de période",
        "description": "Liste complète, paginée.",
        "value": {
            "pdlId": "550e8400-e29b-41d4-a716-446655440000",
            "page": 1,
            "pageSize": 50,
        },
    },
}


consommation_pdl_create_example: dict[str, Example] = {
    "electricite": {
        "summary": "Electricite",
        "description": "Electricity consumption",
        "value": {
            "items": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "annee": 2025,
                    "mois": 1,
                    "consommation": 1234.56,
                    "cout": 185.50,
                }
            ]
        },
    },
    "gas": {
        "summary": "Gas",
        "description": "Gas consumption",
        "value": {
            "items": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "annee": 2025,
                    "mois": 1,
                    "consommation": 850.00,
                    "cout": 127.50,
                }
            ]
        },
    },
    "rcu_rfc": {
        "summary": "RCU/RFU",
        "description": "RCU/RFU consumption",
        "value": {
            "items": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "annee": 2025,
                    "mois": 3,
                    "consommation": 5000.00,
                    "cout": 750.00,
                }
            ]
        },
    },
}


@router.get(
    "",
    response_model=PaginatedResponse[ConsommationPDLResponse],
    summary="List consumptions for a PDL",
    description="""
List all consumption records for a specific network PDL.

Results are sorted by year then month descending (most recent first).

**Query parameters:**
- `pdlId` (required): UUID of the network PDL (electricity, gas, or RCU/RFU)
- `annee` (optional): Keeps only records for this year.
- `mois` (optional): Keeps only records for this month (1-12). Requires `annee`.
- `page` (optional): Page number. If provided, enables pagination.
- `pageSize` (optional): Items per page (default: 50, max: 100)

**Example:** `?pdlId=<uuid>&annee=2025` returns every consumption of 2025.

Only months holding at least one value are stored and returned: missing
months of the display window are derived by the front-end.

**Display contract:** each row carries a derived `statut` driving the
front-end "Source" tag; `apiProvider` (`enedis`, `grdf`) drives the tag
wording, the contract being identical for both providers.

| `statut` | Displayed value(s) | Detail fields |
|---|---|---|
| `api` | `consommationApi` | `apiUpdatedAt` ("Télérelevé · date") |
| `conflit` | `conflit.valeurManuelle` + `conflit.valeurApi` | `saisieUserName` |
| `manuelle` | `consommation` | `saisieUserName`, `saisieAt`, `motif` if set |
| `correction_manuelle` | `consommation` (retained) + `consommationApi` (struck) | `selectionUserName`, `selectionAt`, `motif` (+ `motifPrecision`) |

Edge case: a manual value equal to the API value with no arbitration is a
plain `manuelle` row (no conflict), both values staying readable.
    """,
    responses={
        200: {"description": "List of consumption records"},
        422: {"description": "Validation error (missing pdlId or invalid filter)"},
    },
)
async def list_consommations_pdls(
    params: Annotated[
        ConsommationPDLListParams,
        Query(openapi_examples=consommation_pdl_list_examples),
    ],
    _auth=authorize(
        PermissionEnum.read, ModuleEnum.energies_pdl, op_from="query:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[ConsommationPDLResponse]:
    """List consumption records for a PDL."""
    consommations = await consommation_pdl_service.get_consommations_pdl_by_pdl(
        db=db,
        pdl_id=params.pdl_id,
        annee=params.annee,
        mois=params.mois,
        page=params.page,
        page_size=params.page_size,
    )

    items = await consommation_pdl_service.build_responses(
        db, consommations, params.pdl_id
    )

    # Return paginated response
    total = await consommation_pdl_service.count_consommations_pdl_by_pdl(
        db,
        params.pdl_id,
        annee=params.annee,
        mois=params.mois,
    )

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
    response_model=ListResponse[ConsommationAgregationAnnuelleSchema],
    summary="List annual consumption aggregations for a PDL",
    description="""
Returns annual aggregations for a network PDL, computed on the resolved
monthly values (`consommationFinale`):

- years span from 2021 (or the first recorded consumption when earlier) to
  the current year, even when the PDL has no consumption at all;
- each entry contains `annee`, `quantite`, `statut`, `moisManquants` and
  `moisEnConflit`;
- `statut` is `renseignee`, `annee_en_cours`, `conflit` or
  `donnee_manquante` (`donnee_manquante` takes precedence over `conflit`);
- `moisManquants` lists the expected months of the year without a resolved
  value, `moisEnConflit` the months holding an unresolved manual/API
  conflict — both as 1-12 integers sorted ascending, exposed whatever the
  `statut`.
    """,
    responses={
        200: {"description": "Annual consumption aggregations"},
        422: {"description": "Validation error (missing pdlId)"},
    },
)
async def list_consommations_pdl_annuelles(
    params: Annotated[PDLKpiParams, Query()],
    _auth=authorize(
        PermissionEnum.read, ModuleEnum.energies_pdl, op_from="query:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[ConsommationAgregationAnnuelleSchema]:
    """List annual consumption aggregations for a PDL."""
    agregations = await consommation_pdl_service.get_agregations_annuelles(
        db,
        pdl_id=params.pdl_id,
    )
    return ListResponse(items=agregations, total=len(agregations))


@router.get(
    "/{consommation_pdl_id}",
    response_model=ConsommationPDLResponse,
    summary="Get a consumption record by ID",
    description=(
        "Retrieve a specific consumption record by its UUID. The response "
        "follows the same `statut`-driven display contract as the list "
        "endpoint (see its description for the statut → display mapping)."
    ),
    responses={
        200: {"description": "Consumption record data"},
        404: {"description": "Consumption record not found"},
    },
)
async def get_consommation_pdl(
    consommation_pdl: Annotated[
        ConsommationPDL,
        Depends(
            load_and_authorize(
                "consommation_pdl_id",
                ConsommationPDL,
                PermissionEnum.read,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> ConsommationPDLResponse:
    """Get a single consumption record by ID."""
    return await consommation_pdl_service.build_response(db, consommation_pdl)


@router.post(
    "",
    response_model=ConsommationPDLResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new consumption record",
    description="""
Create a new monthly consumption record for a network PDL.

**No merge:** a month already covered — manually or by a telemetered value —
cannot be created again and returns 409. Correcting a telemetered month goes
through `POST /consommations-pdl/{id}/arbitrage` (sourceRetenue "manuelle"
with a consumption value).

**Validation rules:**
- PDL must exist and be of type "network" (electricity, natural gas, or RCU/RFU)
- PDL type "hors_reseau" (off-network) is NOT allowed
- Consumption must be >= 0 (zero is a legitimate value, e.g. unoccupied building)
- Cost is optional; when provided it must be >= 0
- Entry is limited to the month preceding the current one
- Only one consumption per PDL, year and month
- Values are rounded to 2 decimal places
    """,
    responses={
        201: {"description": "Consumption record created"},
        400: {"description": "PDL is not a network type"},
        404: {"description": "PDL not found"},
        409: {
            "description": (
                "A consumption (manual or telemetered) already exists for "
                "this PDL on the declared month"
            )
        },
        422: {"description": "Validation error (including month beyond the limit)"},
    },
)
async def create_consommation_pdl_endpoint(
    payload: Annotated[
        ConsommationPDLCreate,
        Body(openapi_examples=consommation_pdl_create_example),
    ],
    _auth=authorize(
        PermissionEnum.write, ModuleEnum.energies_pdl, op_from="body:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationPDLResponse:
    """Create a new consumption record."""
    consommation = await consommation_pdl_service.create_consommation_pdl(
        db=db, data=payload, current_user=current_user
    )

    logger.info(
        f"Created consumption for PDL {payload.pdl_id} "
        f"({payload.consommation} kWh, "
        f"{f'{payload.cout}€' if payload.cout is not None else 'cout non renseigné'}) "
        f"by user {current_user.email}"
    )

    return await consommation_pdl_service.build_response(db, consommation)


@router.put(
    "/{consommation_pdl_id}",
    response_model=ConsommationPDLResponse,
    summary="Replace a consumption record",
    description="""
Fully replace a consumption record (all fields required except id, timestamps
and cost; omitting the cost clears it).

Use this when you want to completely replace all consumption data.
An omitted `cout` is cleared to null (cost is optional).
For partial updates, use PATCH instead.

**Telemetered months:** writing a manual value on a month already covered by a
telemetered value is accepted here. On a row never arbitrated it leaves the row
in `statut = "conflit"`: PUT cannot carry `sourceRetenue`, so it can never
resolve that conflict; the intended path for correcting a telemetered month is
`POST /consommations-pdl/{id}/arbitrage` (or a PATCH carrying `sourceRetenue`
and `motif`). On a row whose retained source is `api`, the manual entry becomes
a manual correction: `statut = "correction_manuelle"`, `sourceRetenue = "manuelle"`,
`selectionUserName`/`selectionAt` set to the author and the previous `motif`
cleared.

**Organisme public:** the record stays within its own OP. `pdlId` must be a
PDL of that OP the caller may write to: another OP's PDL is rejected (422 on
the body authorization, or 404 when the caller also writes that OP) and the
record is left untouched. Moving the record to another PDL of the same OP
stays possible.
    """,
    responses={
        200: {"description": "Consumption record replaced successfully"},
        400: {"description": "PDL is not a network type"},
        404: {"description": "Consumption record not found (or PDL outside the OP)"},
        409: {
            "description": (
                "A consumption already exists for this PDL on the declared month"
            )
        },
        422: {
            "description": (
                "Validation error (including month beyond the limit, or a "
                "pdlId the caller does not administer)"
            )
        },
    },
)
async def replace_consommation_pdl_endpoint(
    consommation_pdl: Annotated[
        ConsommationPDL,
        Depends(
            load_and_authorize(
                "consommation_pdl_id",
                ConsommationPDL,
                PermissionEnum.write,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    payload: Annotated[
        ConsommationPDLReplace,
        Body(openapi_examples=consommation_pdl_create_example),
    ],
    _auth=authorize(
        PermissionEnum.write, ModuleEnum.energies_pdl, op_from="body:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationPDLResponse:
    """Replace a consumption record completely."""
    updated_consommation = await consommation_pdl_service.replace_consommation_pdl(
        db=db,
        consommation_pdl_id=consommation_pdl.id,
        data=payload,
        current_user=current_user,
    )

    if not updated_consommation:
        raise ConsommationPDLNotFoundError(consommation_pdl_id=consommation_pdl.id)

    logger.info(
        f"Replaced consumption {consommation_pdl.id} by user {current_user.email}"
    )

    return await consommation_pdl_service.build_response(db, updated_consommation)


@router.patch(
    "/{consommation_pdl_id}",
    response_model=ConsommationPDLResponse,
    summary="Partially update a consumption record",
    description="""
Partially update a consumption record (only provided fields are updated).

Use this when you want to update only specific fields.
For complete replacement, use PUT instead.

**Conflict arbitration:** when the record holds both a manual value and an
API-retrieved value (`statut = "conflit"` in responses), `sourceRetenue` lets the
user select which one is used in KPIs and aggregates (`manuelle` or `api`).
The selected source must have a value on the record, and the selection must
be justified by a replacement reason: `motif` is required alongside
`sourceRetenue`, and `motif = "autre"` additionally requires a free-text
`motifPrecision`. The API fields themselves (`consommationApi`,
`apiProvider`...) are never writable here. Prefer the dedicated
`POST /consommations-pdl/{id}/arbitrage` endpoint for conflict arbitration.

**Telemetered months:** unlike `POST /consommations-pdl`, which returns 409 on a
month already covered, sending `consommation` alone on a row holding a
telemetered value is accepted. On a row never arbitrated it puts the row in
`statut = "conflit"`; send `sourceRetenue` and `motif` in the same call to
record a correction instead. On a row whose retained source is `api`, the
manual entry becomes a manual correction on its own: `statut =
"correction_manuelle"`, `sourceRetenue = "manuelle"`, `selectionUserName`/
`selectionAt` set to the author and the previous `motif` cleared (an explicit
`sourceRetenue` in the same call takes precedence).
    """,
    responses={
        200: {"description": "Consumption record updated successfully"},
        404: {"description": "Consumption record not found"},
        409: {
            "description": (
                "A consumption already exists for this PDL on the declared month"
            )
        },
        422: {
            "description": (
                "Validation error (month beyond the limit, sourceRetenue "
                "pointing to a source with no value, or missing motif for "
                "a source selection)"
            )
        },
    },
)
async def update_consommation_pdl_endpoint(
    consommation_pdl: Annotated[
        ConsommationPDL,
        Depends(
            load_and_authorize(
                "consommation_pdl_id",
                ConsommationPDL,
                PermissionEnum.write,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    payload: Annotated[ConsommationPDLUpdate, Body()],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationPDLResponse:
    """Partially update a consumption record."""
    updated_consommation = await consommation_pdl_service.update_consommation_pdl(
        db=db,
        consommation_pdl_id=consommation_pdl.id,
        data=payload,
        current_user=current_user,
    )

    if not updated_consommation:
        raise ConsommationPDLNotFoundError(consommation_pdl_id=consommation_pdl.id)

    logger.info(
        f"Updated consumption {consommation_pdl.id} by user {current_user.email}"
    )

    return await consommation_pdl_service.build_response(db, updated_consommation)


consommation_pdl_arbitrage_examples: dict[str, Example] = {
    "source_api": {
        "summary": "Source API retenue",
        "description": "La valeur Enedis remplace la saisie manuelle erronée.",
        "value": {
            "sourceRetenue": "api",
            "motif": "telereleve_selectionne",
        },
    },
    "source_manuelle_autre": {
        "summary": "Source manuelle, motif libre",
        "description": "La saisie manuelle est retenue avec une justification libre.",
        "value": {
            "sourceRetenue": "manuelle",
            "motif": "autre",
            "motifPrecision": "Relevé Enedis contesté auprès du fournisseur",
        },
    },
    "source_manuelle_valeur_corrigee": {
        "summary": "Source manuelle avec valeur corrigée",
        "description": ("La saisie manuelle est corrigée et retenue en un seul appel."),
        "value": {
            "sourceRetenue": "manuelle",
            "motif": "erreur_compteur",
            "consommation": 1520.50,
        },
    },
}


@router.post(
    "/{consommation_pdl_id}/arbitrage",
    response_model=ConsommationPDLResponse,
    status_code=status.HTTP_200_OK,
    summary="Arbitrate a manual/API conflict",
    description="""
Resolve a manual/API conflict by selecting the retained source.

Selects which value (`manuelle` or `api`) is used in KPIs and aggregates.
The selected source must hold a value on the record, and the choice must be
justified: `motif` is required, and `motif = "autre"` additionally requires
a free-text `motifPrecision`. Re-arbitration is allowed: a new call
overwrites the previous choice.

**Manual value correction:** an optional `consommation` field (only allowed
with `sourceRetenue = "manuelle"`) updates the manual value in the same
call. On an API-only row (no manual value yet), it creates the manual
entry and retains it in one operation.

After a successful arbitration, `statut` leaves `"conflit"` and the `conflit`
block disappears from the response.
    """,
    responses={
        200: {"description": "Conflict arbitrated successfully"},
        404: {"description": "Consumption record not found"},
        422: {
            "description": (
                "Validation error (selected source with no value on the "
                "record, motif 'autre' without motifPrecision, or "
                "consommation provided with sourceRetenue = 'api')"
            )
        },
    },
)
async def arbitrer_consommation_pdl_endpoint(
    consommation_pdl: Annotated[
        ConsommationPDL,
        Depends(
            load_and_authorize(
                "consommation_pdl_id",
                ConsommationPDL,
                PermissionEnum.write,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    payload: Annotated[
        ConsommationPDLArbitrageRequest,
        Body(openapi_examples=consommation_pdl_arbitrage_examples),
    ],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationPDLResponse:
    """Arbitrate a manual/API conflict on a consumption record."""
    consommation = await consommation_pdl_service.arbitrer_consommation_pdl(
        db=db,
        consommation_pdl_id=consommation_pdl.id,
        data=payload,
        current_user=current_user,
    )

    if not consommation:
        raise ConsommationPDLNotFoundError(consommation_pdl_id=consommation_pdl.id)

    logger.info(
        f"Arbitrated consumption {consommation_pdl.id} "
        f"(source retenue: {payload.source_retenue.value}) "
        f"by user {current_user.email}"
    )

    return await consommation_pdl_service.build_response(db, consommation)


@router.delete(
    "/{consommation_pdl_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a consumption record",
    description="""
Delete a specific consumption record by its UUID.

A row holding a telemetered value (`consommationApi`) can never be
deleted: edit the manual correction or restore the telemetered value via
`POST /consommations-pdl/{id}/arbitrage` instead.
    """,
    responses={
        204: {"description": "Consumption record deleted successfully"},
        404: {"description": "Consumption record not found"},
        409: {"description": "The record holds a telemetered value"},
    },
)
async def delete_consommation_pdl_endpoint(
    consommation_pdl: Annotated[
        ConsommationPDL,
        Depends(
            load_and_authorize(
                "consommation_pdl_id",
                ConsommationPDL,
                PermissionEnum.delete,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> None:
    """Delete a single consumption record."""
    deleted = await consommation_pdl_service.delete_consommation_pdl(
        db=db, consommation_pdl_id=consommation_pdl.id
    )

    if not deleted:
        raise ConsommationPDLNotFoundError(consommation_pdl_id=consommation_pdl.id)

    logger.info(
        f"Deleted consumption {consommation_pdl.id} by user {current_user.email}"
    )


@router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Bulk delete the manual consumption records of a PDL",
    description="""
Delete the manual consumption records of a specific PDL.

Rows holding a telemetered value (`consommationApi`) are **preserved**, whether
they are API-only or carry a manual correction on top: a telemetered value is
never deleted by users. Correcting such a month goes through
`POST /consommations-pdl/{id}/arbitrage`.

**Query parameters:**
- `pdlId` (required): UUID of the PDL whose manual consumption records should be deleted

Returns 204 even when nothing was deletable for the PDL.
    """,
    responses={
        204: {"description": "Manual consumption records deleted successfully"},
        422: {"description": "Validation error (missing pdlId)"},
    },
)
async def delete_consommations_pdl_by_pdl_id(
    params: Annotated[BulkDeleteConsommationPDLParams, Query()],
    _auth=authorize(
        PermissionEnum.delete, ModuleEnum.energies_pdl, op_from="query:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> None:
    """Delete all consumption records for a PDL."""
    count = await consommation_pdl_service.delete_consommations_pdl_by_pdl(
        db=db, pdl_id=params.pdl_id
    )

    logger.info(
        f"Deleted {count} consumption records for PDL {params.pdl_id} "
        f"by user {current_user.email}"
    )


@site_router.get(
    "/mensuelles",
    response_model=ListResponse[PDLConsommationsMensuellesResponse],
    summary="List monthly consumptions of a site's network PDLs, prorated by allocation",
    description="""
Returns, for one site, every network PDL (electricity, natural gas, RCU/RFU)
attached to it through a distribution row, each with its stored months already
prorated by the PDL's allocation rate to the site. Off-network PDLs
(deliveries) are excluded, and so is any PDL dissociated from the site.

**Path parameter:** `site_id`, UUID of the site.

**Query parameters:**
- `annee` (optional, >= 2020): keeps only the months of this year; without
  it, every stored month is returned

**Display contract:**
- `tauxAffectation` is the sum in % of the PDL's distribution rows on the
  site (one row in sites mode, one per building in batiments mode); a PDL at
  0 % is still listed with zero quantities;
- `consommations[].quantite` = resolved monthly value (`consommationFinale`
  rule: selected source, else manual, else API) × `tauxAffectation` / 100,
  rounded to 2 decimals, in the PDL `unit`. The raw total of a multi-site PDL
  is never returned by this endpoint;
- `consommations[].statut` is the same derived statut as
  `GET /consommations-pdl` (`api`, `conflit`, `manuelle`,
  `correction_manuelle`);
- only stored months are returned (missing months are derived by the
  front-end); months are sorted by year then month ascending, PDLs by energy
  type then identifier. Aggregation across PDLs is left to the front-end;
- a site without any attached network PDL returns an empty list.
    """,
    responses={
        200: {
            "description": "Network PDLs of the site with prorated monthly consumptions"
        },
        404: {"description": "Site not found or access denied"},
        422: {"description": "Validation error (annee < 2020)"},
    },
)
async def list_consommations_pdl_mensuelles_by_site(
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
                "Filtre sur l'année de consommation (tous les mois stockés si absent)"
            ),
        ),
    ] = None,
    db: AsyncSession = Depends(get_db),
) -> ListResponse[PDLConsommationsMensuellesResponse]:
    """List prorated monthly consumptions of a site's network PDLs."""
    items = await consommation_pdl_service.get_consommations_pdl_mensuelles_by_site(
        db,
        site_id=site.id,
        annee=annee,
    )
    return ListResponse(items=items, total=len(items))


@site_router.get(
    "/annuelles",
    response_model=ListResponse[PDLAgregationsAnnuellesResponse],
    summary="List annual consumptions of a site's network PDLs, prorated by allocation",
    description="""
Returns, for one site, every network PDL (electricity, natural gas, RCU/RFU)
attached to it through a distribution row, each with its annual aggregations
already prorated by the PDL's allocation rate to the site. The PDL selection
and `tauxAffectation` follow the same rules as
`GET /sites/{site_id}/consommations-pdl/mensuelles`.

**Path parameter:** `site_id`, UUID of the site.

**Display contract:**
- `agregations[]` spans, for each PDL, from 2021 (or the first recorded
  consumption when earlier) to the current year, even when the PDL has no
  consumption at all;
- `agregations[].quantite` = sum of the resolved monthly values of the year
  (`consommationFinale` rule) × `tauxAffectation` / 100, rounded once to 2
  decimals, in the PDL `unit`. Summing the rounded prorated months of the
  monthly view may therefore differ by a few cents;
- `agregations[].statut`, `moisManquants` and `moisEnConflit` are exactly
  those of `GET /consommations-pdl/annuelles` for the PDL (they describe the
  PDL and do not depend on the rate): a PDL at 0 % keeps its real statuses
  with zero quantities;
- years are sorted ascending, PDLs by energy type then identifier.
  Aggregation across PDLs is left to the front-end;
- a site without any attached network PDL returns an empty list.
    """,
    responses={
        200: {
            "description": "Network PDLs of the site with prorated annual aggregations"
        },
        404: {"description": "Site not found or access denied"},
    },
)
async def list_consommations_pdl_annuelles_by_site(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> ListResponse[PDLAgregationsAnnuellesResponse]:
    """List prorated annual aggregations of a site's network PDLs."""
    items = await consommation_pdl_service.get_agregations_annuelles_by_site(
        db, site_id=site.id
    )
    return ListResponse(items=items, total=len(items))
