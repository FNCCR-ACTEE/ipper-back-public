"""Toolbox routes about the statistics (platform-wide and per organisme public).

Same services as the partner API (``/api/partner/v1/stats/*``), so the figures
are identical. Reserved to the global IPPER roles.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.organisme_public import OrganismePublicNotFoundError
from app.schemas.kpi import KPIParams, KPIResponse
from app.schemas.stat import PartnerStatsResponse
from app.schemas.stat_activite import PartnerStatsActiviteResponse, StatsActiviteParams
from app.schemas.stat_organisme import (
    PartnerStatsOrganismesResponse,
    StatsOrganismeSchema,
    StatsOrganismesParams,
)
from app.services import (
    kpi as kpi_service,
    stat as stat_service,
    stat_activite as stat_activite_service,
    stat_organisme as stat_organisme_service,
)
from app.services.authorization import authorize


router = APIRouter(prefix="/statistiques", tags=["statistiques"])


@router.get(
    "",
    operation_id="statistiques_globales",
    response_model=PartnerStatsResponse,
    summary="Statistiques globales de la plateforme IPPER (comptes, OP, sites, bâtiments, PDL)",
    description=(
        "Chiffres bruts à l'instant de l'appel : totaux (organismes, organismes "
        "avec un compte, sites, bâtiments, PDL, membres), répartitions (type "
        "d'organisme, usage des bâtiments, énergie des PDL), complétude des "
        "données, activité des 7 derniers jours, consommations saisies. Réponse "
        "volumineuse : n'en restituer que ce qui répond à la question."
    ),
)
async def get_global_stats(
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsResponse:
    return await stat_service.get_partner_stats(db)


@router.get(
    "/activite",
    operation_id="statistiques_activite",
    response_model=PartnerStatsActiviteResponse,
    summary="Activité de la plateforme sur une période : comptes créés, connexions, actions",
    description=(
        "Comptes (total, actifs, créés, sans action depuis 90 jours, jamais "
        "connectés), connexions par jour et membres les plus actifs, actions "
        "par jour, par type d'entité, par organisme, par membre et par canal (ui, "
        "mcp), agrégés par jour civil (Europe/Paris) sur une plage de dates "
        "incluse. Défaut : les 30 derniers jours. Contient aussi la rétention "
        "(26 cohortes hebdomadaires de comptes, actifs et revenus à S+1, S+4, "
        "S+12, segmenterPar=segment ou origine) et un élément par compte créé sur "
        "la période (segment, origine, premières connexion, site, saisie, mandat). "
        "Réponse volumineuse : n'en restituer que ce qui répond à la question."
    ),
)
async def get_activity_stats(
    params: Annotated[StatsActiviteParams, Query()],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsActiviteResponse:
    return await stat_activite_service.get_partner_stats_activite(db, params)


@router.get(
    "/organismes",
    operation_id="statistiques_par_organisme",
    response_model=PartnerStatsOrganismesResponse,
    summary="Usage et complétude des données, une ligne par organisme public ayant un compte",
    description=(
        "Pour chaque organisme avec au moins un rôle direct : date d'arrivée, "
        "première et dernière action, membres, sites (complets, vérifiés, "
        "avec PDL, modifiés depuis 3/6/12 mois), PDL avec consommation, années de "
        "consommation véhicules et éclairage public. inclureHerites ajoute les "
        "organismes couverts seulement par un rôle hérité. Pour un seul organisme, "
        "préférer statistiques_organisme."
    ),
)
async def get_per_op_stats(
    params: Annotated[StatsOrganismesParams, Query()],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> PartnerStatsOrganismesResponse:
    return await stat_organisme_service.get_partner_stats_organismes(db, params)


@router.get(
    "/organismes/{op_id}",
    operation_id="statistiques_organisme",
    response_model=StatsOrganismeSchema,
    summary="Usage et complétude des données d'un organisme public (SIREN)",
    description=(
        "La ligne de statistiques_par_organisme pour un seul organisme : "
        "membres, dates d'arrivée et d'activité, sites (complets, vérifiés, "
        "avec PDL, récemment modifiés), PDL avec consommation, consommations "
        "véhicules et éclairage public. 404 si l'organisme n'a aucun compte "
        "rattaché (il n'apparaît pas dans les statistiques d'usage)."
    ),
)
async def get_op_stats(
    op_id: str,
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> StatsOrganismeSchema:
    stats = await stat_organisme_service.get_partner_stats_organismes(
        db, StatsOrganismesParams()
    )
    for organisme in stats.organismes:
        if organisme.op_id == op_id:
            return organisme
    raise OrganismePublicNotFoundError(op_id=op_id)


@router.get(
    "/organismes/{op_id}/indicateurs",
    operation_id="indicateurs_organisme",
    response_model=KPIResponse,
    summary="Indicateurs patrimoine d'un organisme : surface de plancher, nombre de sites et de PDL",
    description=(
        "Les indicateurs affichés sur la page d'accueil de l'organisme dans IPPER : "
        "surface de plancher totale (m²), nombre de sites, nombre de PDL, et si des "
        "bâtiments n'ont pas de surface renseignée. Fonctionne pour tout organisme "
        "référencé, même sans compte."
    ),
)
async def get_op_indicators(
    op_id: str,
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="path:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> KPIResponse:
    params = KPIParams(op_id=op_id)
    return KPIResponse(
        surface_plancher_totale=await kpi_service.get_surface_plancher_totale(
            db, params.op_id
        ),
        nombre_sites=await kpi_service.get_nombre_sites(db, params.op_id),
        nombre_pdl=await kpi_service.get_nombre_pdl(db, params.op_id),
        has_batiments_sans_surface=await kpi_service.has_batiments_sans_surface(
            db, params.op_id
        ),
    )
