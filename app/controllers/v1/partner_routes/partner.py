"""Partner sub-API — API-key authenticated, OP-confined "deep data" surface.

Curated endpoints for third-party tools holding an OP's API key: read access to
the data surface, plus the site import (the one write endpoint, gated by the
``administration:write`` scope). Mounted on the **public partner sub-app**
(``/api/partner/v1/*``, see ``app/partner_api.py``), not on the internal JWT
app — hence the router carries no ``/partners`` prefix here (the mount point
provides it).

Every route reuses the same service-layer functions as the JWT routes; the only
difference is the auth/authorization layer:

- router-level ``current_partner_dependency``;
- per-route ``authorize_api(permission, module, op_from=...)`` which checks the
  ``module:permission`` scope on the request's OP (or "global"). Territory
  confinement is implicit — the key only reaches OPs it carries a scope on.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.partner_auth import (
    ANY_OP,
    RequiredScope,
    authorize_api,
    current_partner_dependency,
)
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.batiment import (
    BatimentListParams,
    BatimentResponse,
    BatimentSimpleResponse,
    UsageBatimentResponse,
)
from app.schemas.consommation_eclairage_public import (
    ConsommationEclairagePublicListParams,
    ConsommationEclairagePublicResponse,
)
from app.schemas.consommation_pdl import (
    ConsommationPDLListParams,
    ConsommationPDLResponse,
)
from app.schemas.consommation_vehicule import (
    ConsommationVehiculeListParams,
    ConsommationVehiculeResponse,
)
from app.schemas.livraison_pdl import LivraisonPDLListParams, LivraisonResponse
from app.schemas.pagination import ListResponse, PaginatedResponse
from app.schemas.partner import PartnerMeResponse, PartnerResponse
from app.schemas.pdl import (
    PDLEauResponse,
    PDLElectriciteResponse,
    PDLGazNaturelResponse,
    PDLListParams,
    PDLOffNetworkResponse,
    PDLRCURFUResponse,
)
from app.schemas.site import (
    SiteDetailedResponse,
    SiteListParams,
    SiteListResponseUnion,
    SiteResponse,
    SiteSimpleResponse,
    SiteSimpleWithBatimentsResponse,
)
from app.schemas.site_import import SiteImportResponse
from app.schemas.stat import PartnerStatsResponse
from app.schemas.stat_activite import PartnerStatsActiviteResponse, StatsActiviteParams
from app.schemas.stat_collecte import PartnerStatsCollecteResponse
from app.schemas.stat_compte import PartnerStatsComptesResponse, StatsComptesParams
from app.schemas.stat_croisement import PartnerStatsCroisementsResponse
from app.schemas.stat_flotte import PartnerStatsFlottesResponse
from app.schemas.stat_intensite import PartnerStatsIntensiteResponse
from app.schemas.stat_organisme import (
    PartnerStatsOrganismesResponse,
    StatsOrganismesParams,
)
from app.schemas.stat_territoire import PartnerStatsTerritoiresResponse
from app.services import (
    batiment as batiment_service,
    consommation_eclairage_public as consommation_eclairage_public_service,
    consommation_pdl as consommation_pdl_service,
    consommation_vehicule as consommation_vehicule_service,
    livraison_pdl as livraison_pdl_service,
    partner as partner_service,
    pdl as pdl_service,
    site as site_service,
    stat as stats_service,
    stat_activite as stat_activite_service,
    stat_collecte as stat_collecte_service,
    stat_compte as stat_compte_service,
    stat_croisement as stat_croisement_service,
    stat_flotte as stat_flotte_service,
    stat_intensite as stat_intensite_service,
    stat_organisme as stat_organisme_service,
    stat_territoire as stat_territoire_service,
)
from app.services.kpi import get_nombre_sites
from app.services.permission import is_allowed_api
from app.services.site_import import import_sites_from_csv, read_import_upload


logger = logging.getLogger(__name__)

PDLResponseUnion = (
    PDLElectriciteResponse
    | PDLGazNaturelResponse
    | PDLRCURFUResponse
    | PDLOffNetworkResponse
    | PDLEauResponse
)

router = APIRouter(
    dependencies=[Depends(current_partner_dependency)],
)


# ---------------------------------------------------------------------------
# Global statistics
# ---------------------------------------------------------------------------


@router.get(
    "/stats",
    tags=["stats"],
    response_model=PartnerStatsResponse,
    summary="[Partner] Global platform statistics",
)
async def get_partner_stats(
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.stats,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsResponse:
    """Platform-wide raw aggregates (counts, repartitions, completion, top
    sites) for partner reporting tools. Requires a "global" ``stats:read``
    scope — per-OP keys are denied."""
    return await stats_service.get_partner_stats(db)


@router.get(
    "/stats/activite",
    tags=["stats"],
    response_model=PartnerStatsActiviteResponse,
    summary="[Partner] Platform usage statistics over a period",
)
async def get_partner_stats_activite(
    params: Annotated[StatsActiviteParams, Query()],
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.stats,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsActiviteResponse:
    """Accounts, logins and user actions aggregated per civil day
    (Europe/Paris) over an inclusive date range, defaulting to the last 30
    days. Requires a "global" ``stats:read`` scope — per-OP keys are denied."""
    return await stat_activite_service.get_partner_stats_activite(db, params)


@router.get(
    "/stats/organismes",
    tags=["stats"],
    response_model=PartnerStatsOrganismesResponse,
    summary="[Partner] Usage and data completion per organisme public",
)
async def get_partner_stats_organismes(
    params: Annotated[StatsOrganismesParams, Query()],
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.stats,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsOrganismesResponse:
    """One line per organisme public with at least one direct role: arrival
    date, first and last user action, sites (complete, verified, with a PDL),
    PDLs with data and years of vehicle / public lighting consumption.
    ``inclureHerites=true`` adds the OPs only reached through an inherited role. A
    snapshot at request time, no personal data. Requires a "global"
    ``stats:read`` scope — per-OP keys are denied."""
    return await stat_organisme_service.get_partner_stats_organismes(db, params)


@router.get(
    "/stats/comptes",
    tags=["stats"],
    response_model=PartnerStatsComptesResponse,
    summary="[Partner] Account list with their action days",
)
async def get_partner_stats_comptes(
    params: Annotated[StatsComptesParams, Query()],
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.stats,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsComptesResponse:
    """Every account, with its email, main OP, login counter and the civil days
    (Europe/Paris) it acted on since ``actionsDepuis``. Carries personal data.
    Requires a "global" ``stats:read`` scope — per-OP keys are denied."""
    return await stat_compte_service.get_partner_stats_comptes(db, params)


@router.get(
    "/stats/croisements",
    tags=["stats"],
    response_model=PartnerStatsCroisementsResponse,
    summary="[Partner] Site and building counters per combination of criteria",
)
async def get_partner_stats_croisements(
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.stats,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsCroisementsResponse:
    """Counters per observed combination of criteria, so that a caller can cross
    them: sites per OP, buildings over the whole platform. No list of sites or
    buildings. Requires a "global" ``stats:read`` scope — per-OP keys are denied."""
    return await stat_croisement_service.get_partner_stats_croisements(db)


@router.get(
    "/stats/collecte",
    tags=["stats"],
    response_model=PartnerStatsCollecteResponse,
    summary="[Partner] Automatic consumption collection (Enedis, GRDF)",
)
async def get_partner_stats_collecte(
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.stats,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsCollecteResponse:
    """Data-collection consents per provider, electricity PDLs along the
    Enedis collection chain, last-attempt failures per SGE code and readings
    written by the collection per week. Requires a "global" ``stats:read``
    scope — per-OP keys are denied."""
    return await stat_collecte_service.get_partner_stats_collecte(db)


@router.get(
    "/stats/territoires",
    tags=["stats"],
    response_model=PartnerStatsTerritoiresResponse,
    summary="[Partner] Platform deployment per département",
)
async def get_partner_stats_territoires(
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.stats,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsTerritoiresResponse:
    """Sites, floor area, OPs with an account, their PDLs and consents per
    département, sites placed by their main address. Requires a "global"
    ``stats:read`` scope — per-OP keys are denied."""
    return await stat_territoire_service.get_partner_stats_territoires(db)


@router.get(
    "/stats/flottes",
    tags=["stats"],
    response_model=PartnerStatsFlottesResponse,
    summary="[Partner] Declared vehicle fleets per year",
)
async def get_partner_stats_flottes(
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.stats,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsFlottesResponse:
    """Vehicles and kWh per motorisation and year, for all declarants and for
    the OPs that declared every year. Requires a "global" ``stats:read``
    scope — per-OP keys are denied."""
    return await stat_flotte_service.get_partner_stats_flottes(db)


@router.get(
    "/stats/intensite",
    tags=["stats"],
    response_model=PartnerStatsIntensiteResponse,
    summary="[Partner] Energy intensity (kWh/m²) per site usage",
)
async def get_partner_stats_intensite(
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.stats,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsIntensiteResponse:
    """Quartiles of the yearly consumption per m² of the measurable sites,
    per usage, over the last complete calendar year. Requires a "global"
    ``stats:read`` scope — per-OP keys are denied."""
    return await stat_intensite_service.get_partner_stats_intensite(db)


# ---------------------------------------------------------------------------
# Sites & buildings
# ---------------------------------------------------------------------------


PDLS_DOC_NOTE = (
    "Le champ `pdls` n'est renseigné que si la clé porte `energies_pdl:read` sur "
    "l'organisme public ; sinon il est vide. `GET /me` liste les droits de la clé."
)


def _can_read_pdls(partner: PartnerResponse, op_id: str) -> bool:
    """Whether the key may see PDL identifiers of this OP's sites.

    The site routes only require ``sites_batiments:read``; the PDL identifiers
    they embed belong to the ``energies_pdl`` module, so a key without that
    scope on the OP (or globally) gets an empty ``pdls`` list instead.
    """
    return is_allowed_api(partner, op_id, PermissionEnum.read, ModuleEnum.energies_pdl)


def _without_pdls[T: BaseModel](item: T) -> T:
    """Return the validated site item with its ``pdls`` list emptied."""
    return item.model_copy(update={"pdls": []})


@router.get(
    "/sites",
    tags=["sites"],
    response_model=ListResponse[SiteListResponseUnion],
    summary="[Partner] List sites for the key's OP",
    description=PDLS_DOC_NOTE,
)
async def list_partner_sites(
    params: Annotated[SiteListParams, Query()],
    partner: PartnerResponse = authorize_api(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[SiteListResponseUnion]:
    # PDLs are always loaded: the response schemas read ``Site.pdls`` during
    # validation, so the masking happens on the validated items below.
    filters = site_service.SiteFilterCriteria(
        op_id=params.op_id,
        with_batiments=params.with_batiments,
        with_pdls=True,
        include_emprises=params.include_emprises,
    )
    sites = await site_service.list_sites(db, filters)
    total_count = await get_nombre_sites(db, params.op_id)
    if params.with_batiments:
        item_schema = (
            SiteDetailedResponse
            if params.include_emprises
            else SiteSimpleWithBatimentsResponse
        )
    else:
        item_schema = SiteResponse if params.include_emprises else SiteSimpleResponse
    items = [item_schema.model_validate(site) for site in sites]
    if not _can_read_pdls(partner, params.op_id):
        items = [_without_pdls(item) for item in items]
    return ListResponse[item_schema](items=items, total=total_count)


@router.post(
    "/sites/import",
    tags=["sites"],
    response_model=SiteImportResponse,
    status_code=200,
    summary="[Partner] Import sites and buildings from a CSV",
    description=(
        "Partner counterpart of `POST /api/v1/sites/import`: same input, same "
        "response and same behaviour, authenticated with an API key carrying "
        "the **global** `administration:write` scope instead of a JWT.\n\n"
        "Replaces, for every organisme public present in the file, all of its "
        "sites and buildings; its water meters are kept, detached from the "
        "replaced sites, since a file does not describe them.\n\n"
        "**Format**: `;` separator, one row per building.\n\n"
        "**Required columns**: `batiment_nom`, `siren`, `site_nom`, "
        "`site_adresse`, `site_code_postal`\n\n"
        "**Behaviour**:\n"
        "- Grouping by `siren` → `(site_nom, site_adresse, site_code_postal)` → "
        "`site_source_id`\n"
        "- `site_source_id` is the uniqueness key of a building within a site\n"
        "- Delete-all then insert for each OP present in the file; the water "
        "meters of the OP survive, without their former distribution\n"
        "- Transaction per OP: a failure rolls back that OP only\n\n"
        "**Maximum size**: 50 MB."
    ),
    responses={
        200: {"description": "Import succeeded"},
        401: {
            "description": "Missing, unknown, revoked or expired API key",
        },
        403: {"description": "Global administration:write scope required"},
        422: {
            "description": (
                "File too large (max 50 MB), required columns missing or empty CSV"
            )
        },
    },
)
async def import_partner_sites(
    file: Annotated[UploadFile, File(description="Fichier CSV, séparateur ;")],
    _auth=authorize_api(
        PermissionEnum.write,
        ModuleEnum.administration,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> SiteImportResponse:
    """Import sites and batiments from a CSV file (API-key authenticated).

    Same service call as the JWT route, so the size budget, the CSV validation
    and the per-OP behaviour are identical. The import is platform-wide (the
    file itself drives which OPs are touched), hence the global scope.

    Args:
        file: CSV file with `;` separator (max 50 Mo).
        db: Database session.

    Returns:
        SiteImportResponse with summary statistics.

    Raises:
        SiteImportValidationError (422): CSV malformed or missing columns, or
            file bigger than the size budget.
    """
    return await import_sites_from_csv(db, await read_import_upload(file))


@router.get(
    "/sites/{site_id}",
    tags=["sites"],
    response_model=SiteDetailedResponse,
    summary="[Partner] Get a site by id",
    description=PDLS_DOC_NOTE,
)
async def get_partner_site(
    site_id: str,
    partner: PartnerResponse = authorize_api(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="path:site_id:Site",
    ),
    db: AsyncSession = Depends(get_db),
) -> SiteDetailedResponse:
    site = await site_service.get_site_by_id(db, site_id)
    item = SiteDetailedResponse.model_validate(site)
    if not _can_read_pdls(partner, site.op_id):
        item = _without_pdls(item)
    return item


@router.get(
    "/batiments",
    tags=["batiments"],
    response_model=ListResponse[BatimentResponse | BatimentSimpleResponse],
    summary="[Partner] List buildings of a site",
)
async def list_partner_batiments(
    params: Annotated[BatimentListParams, Query()],
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:site_id:Site",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[BatimentResponse | BatimentSimpleResponse]:
    filters = batiment_service.BatimentFilterCriteria(
        site_id=params.site_id, include_emprises=params.include_emprises
    )
    batiments = await batiment_service.list_batiments(db, filters=filters)
    item_schema = (
        BatimentResponse if params.include_emprises else BatimentSimpleResponse
    )
    return ListResponse[item_schema](
        items=[item_schema.model_validate(bat) for bat in batiments],
        total=len(batiments),
    )


@router.get(
    "/batiments/usages",
    tags=["batiments"],
    response_model=ListResponse[UsageBatimentResponse],
    summary="[Partner] List the building usages",
)
async def list_partner_usages(
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from=ANY_OP,
    ),
) -> ListResponse[UsageBatimentResponse]:
    """Referentiel of the building usages: for each usage, the value stored in
    database (the one carried by ``usagePrincipal``) and its official display
    label. Static list, no OP scoping: any ``sites_batiments:read`` key may
    read it."""
    return batiment_service.list_usages()


# ---------------------------------------------------------------------------
# Routes PDLs (compteurs)
# ---------------------------------------------------------------------------


@router.get(
    "/pdl",
    tags=["pdls"],
    response_model=ListResponse[PDLResponseUnion],
    summary="[Partner] List PDLs for the key's OP or a site",
)
async def list_partner_pdls(
    params: Annotated[PDLListParams, Query()],
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:op_id:OrganismePublic|query:site_id:Site",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[PDLResponseUnion]:
    """PDLs of an OP (``opId``) or of a site (``siteId``), optionally of one
    attachment type (``typeRattachement``). Filtered by OP, the list includes
    orphan PDLs — attached to sites but left with no distribution, e.g. after
    the deletion of their last site — flagged by ``estOrphelin=true``, and the
    public lighting PDLs (``typeRattachement=armoire_eclairage``), never
    distributed over a site; filtered by site, it cannot contain either."""
    filters = pdl_service.PDLFilterCriteria(
        site_id=params.site_id,
        op_id=params.op_id,
        type_rattachement=params.type_rattachement,
        type_energie=params.type_energie,
    )
    pdls = await pdl_service.get_pdls(db, filters=filters)
    latest_dates = await pdl_service.get_latest_data_dates(db, pdls)
    return ListResponse(
        items=[
            await pdl_service.build_pdl_response(pdl, latest_dates.get(pdl.id))
            for pdl in pdls
        ],
        total=len(pdls),
    )


@router.get(
    "/pdl/{pdl_id}",
    tags=["pdls"],
    response_model=PDLResponseUnion,
    summary="[Partner] Get a PDL by id",
)
async def get_partner_pdl(
    pdl_id: str,
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="path:pdl_id:PDL",
    ),
    db: AsyncSession = Depends(get_db),
) -> PDLResponseUnion:
    """A PDL by id. ``estOrphelin=true`` means a PDL attached to sites has no
    distribution left, e.g. after the deletion of its last site; a public
    lighting PDL (``typeRattachement=armoire_eclairage``) has no distribution
    and is never an orphan."""
    pdl = await pdl_service.get_pdl(db, pdl_id)
    latest_dates = await pdl_service.get_latest_data_dates(db, [pdl])
    return await pdl_service.build_pdl_response(pdl, latest_dates.get(pdl.id))


# ---------------------------------------------------------------------------
# Consumptions & deliveries
# ---------------------------------------------------------------------------


@router.get(
    "/consommations-pdl",
    tags=["consommations et livraisons"],
    response_model=PaginatedResponse[ConsommationPDLResponse],
    summary="[Partner] List consumptions for a PDL",
)
async def list_partner_consommations_pdls(
    params: Annotated[ConsommationPDLListParams, Query()],
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:pdl_id:PDL",
    ),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[ConsommationPDLResponse]:
    consommations = await consommation_pdl_service.get_consommations_pdl_by_pdl(
        db=db,
        pdl_id=params.pdl_id,
        annee=params.annee,
        mois=params.mois,
        page=params.page,
        page_size=params.page_size,
    )
    items = [ConsommationPDLResponse.model_validate(c) for c in consommations]
    total = await consommation_pdl_service.count_consommations_pdl_by_pdl(
        db, params.pdl_id, annee=params.annee, mois=params.mois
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
    "/livraisons-pdl",
    tags=["consommations et livraisons"],
    response_model=PaginatedResponse[LivraisonResponse],
    summary="[Partner] List deliveries for a PDL",
)
async def list_partner_livraisons_pdls(
    params: Annotated[LivraisonPDLListParams, Query()],
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:pdl_id:PDL",
    ),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[LivraisonResponse]:
    livraisons = await livraison_pdl_service.get_livraisons_by_pdl(
        db=db,
        pdl_id=params.pdl_id,
        page=params.page,
        page_size=params.page_size,
    )
    items = [LivraisonResponse.model_validate(liv) for liv in livraisons]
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


# ---------------------------------------------------------------------------
# Vehicle fleet & public lighting
# ---------------------------------------------------------------------------


@router.get(
    "/consommations-vehicules",
    tags=["vehicules"],
    response_model=ListResponse[ConsommationVehiculeResponse],
    summary="[Partner] List the vehicle fleet consumptions of an OP",
    description=(
        "Une ligne par année : pour chacune des quatre énergies (essence, "
        "diesel, gaz, électrique), la quantité saisie, son unité, le nombre de "
        "véhicules et l'équivalent en kWh tel qu'enregistré dans IPPER, plus le "
        "total en kWh. Aucun calcul supplémentaire côté API. `annee` restreint "
        "à une année ; sinon toutes les années, la plus récente en premier."
    ),
    responses={
        401: {"description": "Clé absente, inconnue, révoquée ou expirée"},
        403: {"description": "La clé ne porte pas `flotte_vehicules:read` sur cet OP"},
        422: {
            "description": (
                "`opId` absent ou inconnu (un organisme référencé en paramètre de "
                "requête est une erreur de validation), ou `annee` invalide"
            )
        },
    },
)
async def list_partner_consommations_vehicules(
    params: Annotated[ConsommationVehiculeListParams, Query()],
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.flotte_vehicules,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[ConsommationVehiculeResponse]:
    """Same service call as the JWT route; the key's scope confines the OP."""
    consumptions = await consommation_vehicule_service.list_by_op(
        db, params.op_id, params.annee
    )
    return ListResponse(
        items=[ConsommationVehiculeResponse.model_validate(c) for c in consumptions],
        total=len(consumptions),
    )


@router.get(
    "/consommations-eclairage-public",
    tags=["eclairage public"],
    response_model=ListResponse[ConsommationEclairagePublicResponse],
    summary="[Partner] List the public lighting consumptions of an OP",
    description=(
        "Une ligne par année : nombre de points lumineux et consommation "
        "globale saisis dans IPPER, sans calcul. `annee` restreint à une "
        "année ; sinon toutes les années, la plus récente en premier."
    ),
    responses={
        401: {"description": "Clé absente, inconnue, révoquée ou expirée"},
        403: {"description": "La clé ne porte pas `eclairage_public:read` sur cet OP"},
        422: {
            "description": (
                "`opId` absent ou inconnu (un organisme référencé en paramètre de "
                "requête est une erreur de validation), ou `annee` invalide"
            )
        },
    },
)
async def list_partner_consommations_eclairage_public(
    params: Annotated[ConsommationEclairagePublicListParams, Query()],
    _auth=authorize_api(
        PermissionEnum.read,
        ModuleEnum.eclairage_public,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[ConsommationEclairagePublicResponse]:
    """Same service call as the JWT route; the key's scope confines the OP."""
    consumptions = await consommation_eclairage_public_service.list_by_op(
        db, params.op_id, params.annee
    )
    return ListResponse(
        items=[
            ConsommationEclairagePublicResponse.model_validate(c) for c in consumptions
        ],
        total=len(consumptions),
    )


# ---------------------------------------------------------------------------
# The key itself
# ---------------------------------------------------------------------------


@router.get(
    "/me",
    tags=["cle"],
    response_model=PartnerMeResponse,
    summary="[Partner] Describe the calling key",
    description=(
        "Renvoie le nom et le préfixe de la clé, son usage (interne ou "
        "collectivité), les données accessibles avec leur mode (lecture ou "
        "écriture), sa date d'expiration (`null` = sans expiration) et sa "
        "portée : `tous_les_op` sans liste, ou `op_choisis` avec les organismes "
        "couverts (SIREN et nom). Le secret n'est jamais renvoyé."
    ),
    responses={
        401: {"description": "Clé absente, inconnue, révoquée ou expirée"},
    },
)
async def get_partner_me(
    partner: PartnerResponse = Depends(current_partner_dependency),
    db: AsyncSession = Depends(get_db),
) -> PartnerMeResponse:
    """Self-description of the authenticated key (metadata only)."""
    return await partner_service.get_partner_me(db, partner.id)


# ---------------------------------------------------------------------------
# OpenAPI: state the required scope on every route
# ---------------------------------------------------------------------------

INTERNAL_ONLY_SUMMARY_SUFFIX = " — réservé aux clés internes"


def _required_scope(route: APIRoute) -> RequiredScope | None:
    """The scope demanded by the route's ``authorize_api`` dependency, if any."""
    for dependant in route.dependant.dependencies:
        required = getattr(dependant.call, "required_scope", None)
        if required is not None:
            return required
    return None


RATE_LIMIT_RESPONSE = {
    "description": (
        "Limite de requêtes par minute de la clé dépassée ; réessayer après le "
        "nombre de secondes de l'en-tête `Retry-After`"
    )
}


def _document_required_scopes(router: APIRouter) -> None:
    """Prepend « Droit requis : … » to every operation description and declare
    the 429 every operation may return.

    Derived from the ``authorize_api`` dependency so the documentation can
    never drift from the enforced rule. Routes gated by a global-only scope
    (statistics, import) are also flagged in their summary: a collectivité
    key can never carry such a scope, they are internal-key territory. The
    rate limit is enforced by the router-level auth dependency, hence on every
    operation alike.
    """
    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        route.responses.setdefault(429, RATE_LIMIT_RESPONSE)
        required = _required_scope(route)
        if required is None:
            line = "Droit requis : aucun, toute clé valide."
        elif required.reach == "global":
            line = (
                f"Droit requis : `{required.scope}` sur « Tous les OP ». "
                "**Réservé aux clés internes** : une clé de collectivité ne peut "
                "pas porter ce droit."
            )
            route.summary = f"{route.summary}{INTERNAL_ONLY_SUMMARY_SUFFIX}"
        elif required.reach == ANY_OP:
            line = (
                f"Droit requis : `{required.scope}` sur au moins un organisme "
                "public (référentiel commun, aucun confinement)."
            )
        else:
            line = (
                f"Droit requis : `{required.scope}` sur chaque organisme public "
                "concerné par la requête."
            )
        route.description = f"{line}\n\n{route.description or ''}".rstrip()


_document_required_scopes(router)
