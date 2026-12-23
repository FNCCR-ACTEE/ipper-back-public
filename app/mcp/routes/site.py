"""Toolbox routes about the sites: search or listing, detail, the creation
flow, the partial update and the deletion.

The creation flow has three tools, to be called in this order:
``localiser_parcelles`` (place → parcels), ``preparer_site`` (parcels → RNB
buildings, proposed grouping, addresses), ``creer_site``.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.site import SiteNomMismatchError
from app.models.site import Site
from app.schemas.pagination import ListResponse
from app.schemas.site import SiteSimpleWithBatimentsResponse, SiteUpdate
from app.schemas.site_preparation import (
    LocalisationCandidatResponse,
    LocalisationParams,
    SiteMcpCreate,
    SiteMcpRechercheItemResponse,
    SiteMcpRechercheParams,
    SiteMcpUpdate,
    SitePreparationParams,
    SitePreparationResponse,
    SiteSuppressionParams,
    SiteSuppressionResponse,
)
from app.services import (
    site as site_service,
    site_preparation as site_preparation_service,
    site_search as site_search_service,
)
from app.services.authorization import (
    authorize,
    authorize_authenticated,
    load_and_authorize,
)


router = APIRouter(prefix="/sites", tags=["sites"])


@router.get(
    "",
    operation_id="rechercher_site",
    response_model=ListResponse[SiteMcpRechercheItemResponse],
    summary="Lister les sites d'un organisme public, ou les rechercher par nom, adresse ou numéro de PDL",
    description=(
        "Sans `q` : tous les sites de l'organisme (`opId` obligatoire, obtenu via "
        "rechercher_organisme), triés par nom, `limit` au plus (50 par défaut). "
        "Avec `q` : chaque mot doit commencer un mot du nom ou de l'adresse du "
        "site, ou le numéro d'un PDL rattaché, résultats classés par pertinence. "
        "Les filtres usages, types d'énergie et surface s'appliquent dans les deux "
        "cas. Renvoie l'identifiant de chaque site pour detail_site."
    ),
)
async def search_sites(
    params: Annotated[SiteMcpRechercheParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[SiteMcpRechercheItemResponse]:
    if params.q:
        found = await site_search_service.search_sites(db, params, params.limit)
    else:
        found = await site_search_service.list_sites(db, params, params.limit)
    items = [
        SiteMcpRechercheItemResponse.model_validate(item.model_dump()) for item in found
    ]
    return ListResponse[SiteMcpRechercheItemResponse](items=items, total=len(items))


@router.get(
    "/localiser",
    operation_id="localiser_parcelles",
    response_model=ListResponse[LocalisationCandidatResponse],
    summary="Étape 1 de la création d'un site : retrouver les parcelles cadastrales d'une adresse ou d'un lieu",
    description=(
        "Géocode une adresse postale ou un nom de lieu (IGN Géoplateforme) et "
        "renvoie, pour chaque lieu candidat, les parcelles cadastrales les plus "
        "proches (la première contient généralement le lieu). Donner une adresse "
        "postale précise plutôt qu'un nom d'équipement, et le code INSEE de la "
        "commune (`citycode`) quand il est connu. Une adresse à numéro de voie "
        "fournit aussi sa clé BAN (`cleInteropBan`), utilisable comme adresse du "
        "site. Vérifier avec le membre le lieu retenu quand plusieurs candidats "
        "sont plausibles, puis passer les références à preparer_site."
    ),
)
async def locate_parcelles(
    params: Annotated[LocalisationParams, Query()],
    _auth=authorize_authenticated(),
) -> ListResponse[LocalisationCandidatResponse]:
    items = await site_preparation_service.localiser_parcelles(
        params.q, params.citycode, params.limit
    )
    return ListResponse[LocalisationCandidatResponse](items=items, total=len(items))


@router.get(
    "/preparer",
    operation_id="preparer_site",
    response_model=SitePreparationResponse,
    summary="Étape 2 de la création d'un site : bâtiments RNB et adresses des parcelles choisies",
    description=(
        "À partir des références cadastrales, calcule l'emprise du site, "
        "retrouve les bâtiments RNB qui s'y trouvent (au moins 25 % de leur "
        "emprise sur les parcelles, comme la carte d'IPPER), leurs adresses BAN, "
        "et propose un regroupement des RNB contigus en bâtiments, comme le "
        "formulaire de création. Présenter la proposition au membre, qui "
        "peut fusionner, séparer ou écarter des RNB, avant creer_site. 422 si "
        "une référence est inconnue du référentiel."
    ),
)
async def prepare_site(
    params: Annotated[SitePreparationParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> SitePreparationResponse:
    return await site_preparation_service.preparer_site(params.parcelles, session=db)


@router.post(
    "",
    operation_id="creer_site",
    response_model=SiteSimpleWithBatimentsResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Étape 3 de la création d'un site : créer le site et ses bâtiments à partir des RNB",
    description=(
        "Crée le site sur l'organisme avec ses parcelles et ses bâtiments, chaque "
        "bâtiment étant décrit par ses RNB (issus de preparer_site) : son emprise "
        "est calculée automatiquement, comme dans le formulaire. Mêmes validations, "
        "calculs (surfaces, complétude) et historique que la création depuis "
        "l'interface. Récapituler le site (nom, usage, adresse, parcelles, "
        "bâtiments) et obtenir l'accord du membre avant d'appeler cet outil. "
        "Renvoie le site créé avec son identifiant."
    ),
)
async def create_site(
    payload: SiteMcpCreate,
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.sites_batiments,
        op_from="body:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> Site:
    site_create = await site_preparation_service.construire_site_create(
        payload, session=db
    )
    site = await site_service.create_site_with_batiments(db, site_create)
    return await site_service.get_site_by_id(db, site.id)


@router.get(
    "/{site_id}",
    operation_id="detail_site",
    response_model=SiteSimpleWithBatimentsResponse,
    summary="Fiche complète d'un site : bâtiments, parcelles, adresse, PDL rattachés",
    description=(
        "Renvoie le site avec son emprise, ses parcelles cadastrales, ses "
        "bâtiments (usage, surfaces, année, RNB) et les PDL rattachés. 404 si "
        "le site n'existe pas ou n'est pas accessible."
    ),
)
async def get_site(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.read, ModuleEnum.sites_batiments
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> Site:
    return await site_service.get_site_by_id(db, site.id)


@router.patch(
    "/{site_id}",
    operation_id="modifier_site",
    response_model=SiteSimpleWithBatimentsResponse,
    summary="Modifier un site existant : nom, usage, adresse, parcelles",
    description=(
        "Modification partielle d'un site : seuls les champs fournis changent "
        "(nom, usage principal, adresse BAN ou manuelle, liste des parcelles). "
        "Mêmes validations, recalculs et historique que la modification depuis "
        "l'interface ; remplacer les parcelles recalcule l'emprise et remet la "
        "vérification du site à zéro. Les bâtiments ne sont pas touchés : les "
        "modifier un par un avec modifier_batiment. Récapituler les changements "
        "(ancienne et nouvelle valeur) et obtenir l'accord du membre avant "
        "d'appeler cet outil. Renvoie le site mis à jour."
    ),
)
async def update_site(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.write, ModuleEnum.sites_batiments
            )
        ),
    ],
    payload: SiteMcpUpdate,
    db: AsyncSession = Depends(get_db),
) -> Site:
    # Only the fields the model actually sent reach the service (partial update).
    site_update = SiteUpdate.model_validate(payload.model_dump(exclude_unset=True))
    await site_service.update_site(db, site, site_update)
    return await site_service.get_site_by_id(db, site.id)


@router.delete(
    "/{site_id}",
    operation_id="supprimer_site",
    response_model=SiteSuppressionResponse,
    summary="Supprimer un site et ses bâtiments",
    description=(
        "Suppression définitive d'un site, de ses bâtiments et de leur "
        "historique de rattachement. Les PDL rattachés sont dissociés et "
        "conservés, sauf ceux listés dans `supprimerPdlIds` (refusé si l'un d'eux "
        "est partagé avec un autre site). `nom` doit être le nom exact du site : "
        "récupérer l'identifiant et le nom avec rechercher_site ou detail_site, "
        "présenter au membre ce qui va être supprimé (nom, nombre de "
        "bâtiments, PDL rattachés) et obtenir son accord explicite avant "
        "d'appeler cet outil. Irréversible."
    ),
)
async def delete_site(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.delete, ModuleEnum.sites_batiments
            )
        ),
    ],
    params: Annotated[SiteSuppressionParams, Query()],
    db: AsyncSession = Depends(get_db),
) -> SiteSuppressionResponse:
    if _normalized_name(params.nom) != _normalized_name(site.nom):
        raise SiteNomMismatchError(site.id, params.nom, site.nom)
    site = await site_service.get_site_by_id(db, site.id)
    nombre_batiments = len(site.batiments)
    result = await site_service.delete_site(
        db, site.id, delete_pdl_ids=params.supprimer_pdl_ids
    )
    return SiteSuppressionResponse(
        site_id=site.id,
        nom=site.nom,
        nombre_batiments_supprimes=nombre_batiments,
        nombre_pdls_supprimes=len(result.pdls_supprimes),
        nombre_pdls_dissocies=len(result.plans) + len(result.pdls_mode_sites_dissocies),
        nombre_pdls_orphelins=len(result.pdls_mode_sites_orphelins),
    )


def _normalized_name(nom: str) -> str:
    """Compare site names ignoring case and blank runs, nothing more: the
    safeguard must stay strict enough to catch a wrong identifier."""
    return " ".join(nom.split()).casefold()
