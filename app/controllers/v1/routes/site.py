from typing import Annotated

from fastapi import APIRouter, Body, Depends, File, Query, UploadFile
from fastapi.openapi.models import Example
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.core.constants import MEDIA_TYPE, SITE_BATCH_DELETE_MAX_SITES
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.site_avertissement import SiteAvertissementCodeEnum
from app.exceptions.site import SiteNotFoundError
from app.models import Site
from app.models.adresse import Adresse
from app.models.organisme_public import OrganismePublic
from app.schemas.adresse import AdresseResponse
from app.schemas.error import FieldValidationErrorResponse
from app.schemas.pagination import ListResponse
from app.schemas.site import (
    SiteBatchDeleteRequest,
    SiteBatchDeleteResponse,
    SiteCreate,
    SiteDeleteParams,
    SiteDetailedResponse,
    SiteExportParams,
    SiteListInternalParams,
    SiteListResponseUnion,
    SiteResponse,
    SiteSimpleResponse,
    SiteSimpleWithBatimentsResponse,
    SiteUpdate,
    SiteUpdateResponse,
)
from app.schemas.site_import import SiteImportResponse
from app.schemas.site_parcelle import (
    SiteParcellesImpactParams,
    SiteParcellesImpactResponse,
)
from app.schemas.site_verification import (
    SiteVerificationAvertissementResponse,
    SiteVerifierResponse,
)
from app.schemas.user import UserResponse
from app.services.ajustement_climatique import ajustement_climatique_du_site
from app.services.authorization import authorize, load_and_authorize
from app.services.kpi import get_nombre_sites
from app.services.organisme_public import get_op_by_siren
import app.services.site as site_service
from app.services.site_export import build_export_rows
from app.services.site_import import import_sites_from_csv, read_import_upload
import app.services.site_verification as site_verification_service
from app.utils.excel import export_to_excel, make_excel_filename


router = APIRouter(prefix="/sites", dependencies=[Depends(current_user_dependency)])


create_site_examples: dict[str, Example] = {
    "with_existing_addresses": {
        "summary": "Avec adresses existantes (cle_interop_ban)",
        "description": "Utilise des cle_interop_ban déjà présentes en base ou importées automatiquement",
        "value": {
            "opId": "219400801",
            "nom": "Nouveau Site",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "adressePrincipale": "92040_0000_9999",
            "parcelles": ["920400000AB0123", "920400000AB0124"],
            "batiments": [
                {
                    "nom": "Bâtiment A",
                    "usagePrincipal": "ecole",
                    "anneeConstruction": 1980,
                    "sirenProprietaire": "123456789",
                    "sirenOccupant": "123456789",
                    "estOccupationTotale": True,
                    "surfacePlancher": 500.0,
                    "estChauffeRefroidi": True,
                    "adressePrincipale": "92040_0000_9999",
                    "rnbs": ["RNB001", "RNB002"],
                }
            ],
        },
    },
    "with_new_addresses_from_ban": {
        "summary": "Avec nouvelles adresses (objet complet)",
        "description": "Crée automatiquement les adresses depuis les données fournies",
        "value": {
            "opId": "219400801",
            "nom": "Nouveau Site",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "adressePrincipale": {
                "cleInteropBan": "94033_6216_00009",
                "numero": 9,
                "nomVoie": "Rue Michelet",
                "codePostal": "94120",
                "codeInsee": "94033",
                "nomCommune": "Fontenay-sous-Bois",
                "position": {"type": "Point", "coordinates": [2.471817, 48.852802]},
            },
            "parcelles": ["940330000AB0100", "940330000AB0101"],
            "batiments": [
                {
                    "nom": "Bâtiment A",
                    "usagePrincipal": "ecole",
                    "surfacePlancher": 500.0,
                    "adressePrincipale": {
                        "cleInteropBan": "94033_6216_00010",
                        "numero": 10,
                        "nomVoie": "Rue Michelet",
                        "codePostal": "94120",
                        "codeInsee": "94033",
                        "nomCommune": "Fontenay-sous-Bois",
                        "position": {
                            "type": "Point",
                            "coordinates": [2.471900, 48.852900],
                        },
                    },
                    "rnbs": ["RNB003", "RNB004"],
                }
            ],
        },
    },
    "complete_example_with_parcelles_and_rnbs": {
        "summary": "Exemple complet avec parcelles et RNBs",
        "description": "Crée un site avec parcelles cadastrales et bâtiments associés à des RNBs",
        "value": {
            "opId": "219400801",
            "nom": "Site Complet avec Parcelles et RNBs",
            "estVerifie": False,
            "usagePrincipal": "ecole",
            "adressePrincipale": "75056_1234_00123",
            "parcelles": ["750560000AB0001", "750560000AB0002", "750560000AB0003"],
            "batiments": [
                {
                    "nom": "Bâtiment Principal",
                    "usagePrincipal": "ecole",
                    "anneeConstruction": 1950,
                    "sirenProprietaire": "123456789",
                    "sirenOccupant": "123456789",
                    "estOccupationTotale": True,
                    "surfacePlancher": 800.0,
                    "estChauffeRefroidi": True,
                    "adressePrincipale": "75056_1234_00123",
                    "rnbs": ["RNBPARIS001", "RNBPARIS002"],
                },
                {
                    "nom": "Bâtiment Annexe",
                    "usagePrincipal": "administratif",
                    "anneeConstruction": 1975,
                    "sirenProprietaire": "123456789",
                    "sirenOccupant": "123456789",
                    "estOccupationTotale": True,
                    "surfacePlancher": 300.0,
                    "estChauffeRefroidi": True,
                    "adressePrincipale": "75056_1234_00125",
                    "rnbs": ["RNBPARIS003"],
                },
            ],
        },
    },
    "without_address": {
        "summary": "Sans adresse principale",
        "description": (
            "L'adresse principale est facultative : le site est créé avec "
            "estIncomplet à true tant qu'aucune adresse n'est renseignée. "
            "estNonLocalise ne dépend que des parcelles, pas de l'adresse"
        ),
        "value": {
            "opId": "219400801",
            "nom": "Site sans adresse",
            "estVerifie": False,
            "usagePrincipal": "administratif",
            "parcelles": ["920400000AB0123"],
            "batiments": [],
        },
    },
}


@router.post(
    "",
    summary="Créer un site avec bâtiments",
    description=(
        "Crée un site avec ses bâtiments en une seule opération transactionnelle.\n\n"
        "**Gestion des adresses (optionnelles)** :\n"
        "- adressePrincipale est facultative pour le site comme pour chaque bâtiment\n"
        "- Si fournie, c'est une cle_interop_ban (string) :\n"
        "  - Si la cle_interop_ban existe en base locale → utilisée directement\n"
        "  - Sinon → le backend la cherche dans le référentiel pour l'importer automatiquement\n"
        "  - Si le référentiel ne trouve pas l'adresse → 422 AdresseNotFoundError\n"
        "- adresseManuelle (texte libre) remplace adressePrincipale quand aucune adresse BAN ne convient ;\n"
        "  les deux ne peuvent pas être envoyées ensemble (422)\n"
        "- Sans adresse, le site est créé avec estIncomplet à true ; estNonLocalise ne\n"
        "  dépend que des parcelles (false dès qu'une parcelle est rattachée)\n\n"
        "**Gestion des parcelles (obligatoire, >= 1)** :\n"
        "- parcelles : liste de références cadastrales (ex: ['920400000AB0123', '920400000AB0124'])\n"
        "- Les associations SiteParcelle sont créées automatiquement\n"
        "- L'emprise du site est calculée automatiquement côté backend à partir de ces\n"
        "  parcelles (union géométrique) : elle n'est pas un champ d'entrée\n\n"
        "**Gestion des RNB (optionnel)** :\n"
        "- rnbs : liste d'identifiants RNB pour chaque bâtiment (ex: ['RNB001', 'RNB002'])\n"
        "- Les associations BatimentRNB sont créées automatiquement\n\n"
        "**Autres automatisations** :\n"
        "- surface_totale du site = somme des surfaces connues (ignore NULL, NULL si aucun bâtiment)\n"
        "- surfaces_manquantes = nombre de bâtiments sans surface définie\n"
        "- id_metier auto-généré (UUID) si non fourni pour chaque bâtiment\n"
    ),
    responses={
        201: {"description": "Site créé avec succès"},
        404: {"description": "Organisme public non trouvé"},
        422: {
            "description": (
                "Erreur de validation d'un champ, avec `detail[].loc` et "
                "`detail[].type` : adressePrincipale inconnue du référentiel "
                "(AdresseNotFoundError), référence cadastrale inconnue "
                "(ParcelleNotFoundError), SIREN inconnu (SirenNotFoundError), "
                "surface chauffée ou refroidie supérieure à la surface "
                "plancher de l'item de `batiments`, adresses BAN et manuelle "
                "ensemble."
            )
        },
        503: {
            "description": (
                "ReferentielUnavailableError: les tables référentielles ne "
                "peuvent pas être lues (emprises des parcelles non "
                "vérifiables)"
            )
        },
    },
    status_code=201,
    response_model=SiteDetailedResponse,
)
async def create_site(
    payload: Annotated[
        SiteCreate,
        Body(openapi_examples=create_site_examples),
    ],
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.sites_batiments,
        op_from="body:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> Site:
    """
    Crée un nouveau site avec ses bâtiments.

    **Transaction atomique** : Tous les bâtiments sont créés dans la même transaction.
    Si une erreur survient, rien n'est créé (rollback automatique).

    **Validation des adresses** :
    - adressePrincipale est facultative pour le site et chaque bâtiment
    - Si fournie : cle_interop_ban (string) → import automatique depuis le référentiel si inexistante
    - Si le référentiel ne trouve pas l'adresse → 422 sur `adressePrincipale`

    **Calculs automatiques** :
    - surface_totale du site est calculée à la volée (somme des surfaces connues, NULL si aucun bâtiment)
    - id_metier généré automatiquement (UUID) si non fourni

    Args:
        payload: Données de création du site avec bâtiments imbriqués
        db: Session de base de données

    Returns:
        Site créé avec tous les bâtiments et relations chargées

    Raises:
        OrganismePublicNotFoundError (404): Si l'op_id fourni n'existe pas en base
        AdresseNotFoundError (422): Si une cle_interop_ban fournie n'existe ni en base ni dans le référentiel
        SurfaceChauffeeValidationError / SurfaceRefroidieValidationError (422):
            Si la surface chauffée ou refroidie d'un bâtiment dépasse sa
            surface plancher (contrôlé avant toute écriture)
        ParcelleNotFoundError (422): Si une référence cadastrale est inconnue du référentiel
        ReferentielUnavailableError (503): Si les tables référentielles ne sont pas lisibles
        ValidationError (422): Si des champs requis sont manquants ou invalides
    """
    site = await site_service.create_site_with_batiments(db, payload)
    # Reload with all relationships for detailed response
    site = await site_service.get_site_by_id(db, site.id)
    return site


@router.get(
    "",
    summary="List Sites",
    description="Return list of Sites",
    responses={
        200: {"description": "Success"},
        404: {"description": "OP does not exist"},
    },
    status_code=200,
    response_model=ListResponse[SiteListResponseUnion],
)
async def list_sites(
    params: Annotated[SiteListInternalParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[SiteListResponseUnion]:
    """
    Get sites list for an organisme public.

    Args:
        params: query parameters
        db: Database session

    Returns:
        ListResponse[SiteListResponseUnion] - Sites with surface and usage data.
            ``withBatiments=true`` embeds each site's batiments;
            ``includeEmprises=false`` omits the ``emprise`` key (site and
            embedded batiments).

    ``includeEmprises=false`` defers the emprise column at the DB layer and
    returns the simple schemas (no ``emprise`` key); ``withBatiments=true``
    embeds the batiments. Both toggles mirror the partner ``/sites`` endpoint.
    """
    filters = site_service.SiteFilterCriteria(
        op_id=params.op_id,
        with_batiments=params.with_batiments,
        with_pdls=True,
        include_emprises=params.include_emprises,
        motif_ajustement=params.motif_ajustement,
    )
    sites = await site_service.list_sites(db, filters)

    # Use KPI count for consistency with dashboard, narrowed like the list
    total_count = await get_nombre_sites(db, params.op_id, params.motif_ajustement)

    # Validate the items with the matching schema up-front: raw ORM rows would
    # let the union resolution read a deferred ``emprise`` (lazy load error) or,
    # when the attribute is already loaded, pick a richer schema and leak it.
    if params.with_batiments:
        item_schema = (
            SiteDetailedResponse
            if params.include_emprises
            else SiteSimpleWithBatimentsResponse
        )
    else:
        item_schema = SiteResponse if params.include_emprises else SiteSimpleResponse
    return ListResponse[item_schema](items=sites, total=total_count)


@router.post(
    "/import",
    summary="Importer des sites et bâtiments depuis un CSV",
    description=(
        "Import super-admin permettant de remplacer intégralement les données "
        "(sites + bâtiments) de chaque organisme public présent dans le fichier CSV.\\n\\n"
        "**Format** : séparateur `;`, une ligne par bâtiment.\\n\\n"
        "**Colonnes obligatoires** : `batiment_nom`, `siren`, `site_nom`, "
        "`site_adresse`, `site_code_postal`\\n\\n"
        "**Fonctionnement** :\\n"
        "- Regroupement par `siren` → `(site_nom, site_adresse, site_code_postal)` → `site_source_id`\\n"
        "- `site_source_id` est la clé d'unicité d'un bâtiment au sein d'un site\\n"
        "- Delete-all puis insert pour chaque OP présent dans le fichier ; les "
        "compteurs d'eau de l'OP sont conservés (un fichier ne les décrit pas) et "
        "détachés des sites remplacés\\n"
        "- Transaction par OP : échec → rollback de cet OP uniquement\\n\\n"
        "**Taille maximale** : 50 Mo.\\n\\n"
        "**Réservé aux administrateurs (permission administration.write)**."
    ),
    responses={
        200: {"description": "Import réussi"},
        403: {"description": "Permission administration.write requise"},
        422: {
            "description": (
                "Colonnes obligatoires manquantes, CSV vide, ou fichier trop "
                "volumineux (max 50 Mo)"
            )
        },
    },
    status_code=200,
    response_model=SiteImportResponse,
)
async def import_sites(
    file: Annotated[UploadFile, File(description="Fichier CSV, séparateur ;")],
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.administration,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> SiteImportResponse:
    """Import sites and batiments from a CSV file.

    Replaces all data for each OP present in the file.
    Only accessible to users with administration.write permission.
    Maximum file size: 50 MB.

    Args:
        file: CSV file with `;` separator (max 50 Mo).
        db: Database session.

    Returns:
        SiteImportResponse with summary statistics.

    Raises:
        SiteImportValidationError (422): CSV malformed, missing columns, or
            file bigger than the size budget (50 Mo).
    """
    # Size budget + CSV validation live in the service, shared with the partner
    # counterpart of this route (POST /api/partner/v1/sites/import).
    file_content = await read_import_upload(file)
    return await import_sites_from_csv(db, file_content)


@router.get(
    "/export",
    summary="Export Sites to Excel",
    description="Export detailed sites data for an organisme public to Excel format",
    response_class=StreamingResponse,
    responses={
        200: {"description": "Excel file download"},
        404: {"description": "OP not found"},
    },
    status_code=200,
)
async def export_sites_xlsx(
    params: Annotated[SiteExportParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
):
    """
    Export sites data to Excel format.

    Returns an Excel file with site and batiment details.
    """
    filters = site_service.SiteFilterCriteria(op_id=params.op_id, with_batiments=True)
    sites = await site_service.list_sites(db, filters)
    rows = build_export_rows(sites)
    buffer = export_to_excel(rows)

    organisme_public: OrganismePublic | None = await get_op_by_siren(db, params.op_id)
    filename = make_excel_filename(
        getattr(organisme_public, "nom", None) if organisme_public else None
    )

    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}

    return StreamingResponse(
        buffer,
        media_type=MEDIA_TYPE,
        headers=headers,
    )


@router.post(
    "/batch-delete",
    summary="Supprimer plusieurs sites",
    description=(
        "Supprime plusieurs sites en une requête, **site par site et de façon "
        "non atomique** : l'échec d'un site n'empêche pas la suppression des "
        "autres (un commit par site, pas de rollback global). Le traitement est "
        "séquentiel : le temps de réponse croît avec le nombre de sites, limité à "
        f"{SITE_BATCH_DELETE_MAX_SITES} par requête.\n\n"
        "Les PDL rattachés ne sont **jamais supprimés** (ni leurs consommations) : "
        "ils sont dissociés selon les règles de `DELETE /sites/{id}` "
        "(mode sites : ligne retirée ; mode bâtiments mono-site : ligne retirée, "
        "orphelin si plus aucune ligne ; mode bâtiments multi-site : bascule en "
        "mode sites sur les sites restants). Les PDL concernés sont listés par "
        "site dans la réponse.\n\n"
        "Autorisation par site : un site inconnu ou sans droit `delete` sur son OP "
        "est renvoyé en échec (`Ressource introuvable.`) sans bloquer la requête. "
        "Les audits standards de suppression sont émis pour chaque site supprimé."
    ),
    responses={
        200: {"description": "Résultat par site (succès et échecs), toujours 200"},
        422: {
            "description": (
                "siteIds vide, invalide ou supérieur à "
                f"{SITE_BATCH_DELETE_MAX_SITES} éléments"
            )
        },
    },
    status_code=200,
    response_model=SiteBatchDeleteResponse,
)
async def batch_delete_sites(
    payload: SiteBatchDeleteRequest,
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> SiteBatchDeleteResponse:
    return await site_service.batch_delete_sites(db, payload.site_ids, current_user)


@router.get(
    "/{site_id}",
    summary="Get a single Site",
    description="Get a single Site",
    responses={
        200: {"description": "Success"},
        404: {"description": "Site not found"},
    },
    status_code=200,
    response_model=SiteDetailedResponse,
)
async def get_site_details(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.read, ModuleEnum.sites_batiments
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> SiteDetailedResponse:
    """
    Get a single site by ID with its geometry and details, and the state of
    its climatic adjustment (a refresh may be pending after a modification).
    """
    site = await site_service.get_site_by_id(db, site.id)
    response = SiteDetailedResponse.model_validate(site)
    response.ajustement_climatique = await ajustement_climatique_du_site(db, site)
    response.motif_ajustement = response.ajustement_climatique.motif_absence
    return response


@router.get(
    "/{site_id}/adresses",
    summary="List site building addresses",
    description="Returns the deduplicated list of BAN addresses from all buildings of a site",
    responses={
        200: {"description": "Success"},
        404: {"description": "Site not found"},
    },
    status_code=200,
    response_model=list[AdresseResponse],
)
async def list_site_adresses(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.read, ModuleEnum.sites_batiments
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> list[Adresse]:
    return await site_service.get_site_adresses(db, site.id)


@router.get(
    "/{site_id}/parcelles/impact",
    summary="Impact d'une modification des parcelles d'un site",
    description=(
        "Simulation (dry-run) d'un `PATCH /sites/{id}` avec la liste cible de "
        "parcelles, sans rien modifier :\n"
        "- références retirées / ajoutées par rapport à l'état actuel ;\n"
        "- emprise prévisionnelle (union des parcelles cibles) ;\n"
        "- bâtiments que cette emprise ne couvrirait plus (`partielle` ou `aucune`) "
        "avec leurs PDL rattachés ;\n"
        "- avertissement `parcelle_deja_rattachee` quand une référence ajoutée est "
        "déjà portée par un autre site du même organisme (jamais bloquant).\n\n"
        "Mêmes erreurs que le PATCH : 422 référence inconnue, 503 tables "
        "référentielles illisibles."
    ),
    responses={
        200: {"description": "Success"},
        404: {"description": "Site not found"},
        422: {"description": "ParcelleNotFoundError ou paramètre invalide"},
        503: {"description": "ReferentielUnavailableError"},
    },
    status_code=200,
    response_model=SiteParcellesImpactResponse,
)
async def get_site_parcelles_impact(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.read, ModuleEnum.sites_batiments
            )
        ),
    ],
    params: Annotated[SiteParcellesImpactParams, Query()],
    db: AsyncSession = Depends(get_db),
) -> SiteParcellesImpactResponse:
    return await site_service.get_site_parcelles_impact(db, site, params.parcelles)


update_site_examples: dict[str, Example] = {
    "update_site": {
        "summary": "Mise à jour d'un site",
        "value": {
            "nom": "Site Inventaire A",
            "usagePrincipal": "ecole",
            "adressePrincipale": "92040_0000_9999",
        },
    },
    "update_parcelles": {
        "summary": "Mise à jour des parcelles",
        "description": (
            "L'emprise du site est recalculée automatiquement côté backend "
            "à partir des parcelles."
        ),
        "value": {
            "parcelles": ["920400000AB0123", "920400000AB0124"],
        },
    },
    "reconfigure_batiments": {
        "summary": "Reconfiguration des bâtiments (liste cible)",
        "description": (
            "Le premier item (avec `id`) met à jour un bâtiment existant, le "
            "second (sans `id`) en crée un. Tout bâtiment du site absent de la "
            "liste est supprimé et ses PDL sont dissociés (jamais supprimés)."
        ),
        "value": {
            "batiments": [
                {
                    "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                    "nom": "Bâtiment A rénové",
                    "surfacePlancher": 520.0,
                },
                {
                    "nom": "Bâtiment C",
                    "usagePrincipal": "ecole",
                    "rnbs": ["RNB009"],
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [
                                [
                                    [-0.570280, 44.840770],
                                    [-0.570266, 44.840786],
                                    [-0.570216, 44.840840],
                                    [-0.570280, 44.840770],
                                ]
                            ]
                        ],
                    },
                },
            ],
        },
    },
}


@router.patch(
    "/{site_id}",
    summary="Update a single Site",
    description=(
        "Update a single Site.\n\n"
        "Si les parcelles sont mises à jour, l'emprise du site est recalculée "
        "automatiquement côté backend à partir des données référentielles :\n"
        "- une référence cadastrale inconnue du référentiel → 422 ParcelleNotFoundError\n"
        "- les tables référentielles illisibles → 503 ReferentielUnavailableError\n"
        "Dans tous les cas, le site reste inchangé.\n\n"
        "Enregistrer une `adresseManuelle` vide `adressePrincipale` et "
        "`adresseImport` : c'est ainsi qu'une adresse d'import non reconnue "
        "est reconfirmée.\n\n"
        "Les parcelles ne peuvent pas être vidées : `parcelles: null` ou une "
        "liste vide renvoie 422. Omettre le champ laisse les parcelles "
        "inchangées.\n\n"
        "Tout changement effectif de l'ensemble des parcelles remet `est_verifie` à "
        "false et trace un LINK/UNLINK par parcelle dans l'audit "
        "(`parcellesImport` n'est jamais modifié). Voir "
        "`GET /sites/{id}/parcelles/impact` pour simuler avant.\n\n"
        "**Reconfiguration des bâtiments** : `batiments` est la liste cible "
        "complète des bâtiments du site, traitée dans la même transaction :\n"
        "- item avec `id` → bâtiment existant mis à jour partiellement "
        "(mêmes règles que `PATCH /batiments/{id}`) ;\n"
        "- item sans `id` → bâtiment créé (mêmes règles que `POST /sites`) ;\n"
        "- bâtiment du site absent de la liste → supprimé ; ses PDL sont "
        "dissociés selon les règles de `DELETE /batiments/{id}` (ligne retirée, "
        "bascule en mode sites, orphelin) et **jamais supprimés**. Voir "
        "`GET /batiments/{id}/impact` pour simuler avant.\n"
        "- champ omis → bâtiments inchangés ; `[]` → tous retirés ; `null` → 422 ; "
        "`id` inconnu ou d'un autre site → 422 ; `id` en double → 422.\n"
        "Toute création, suppression, ou changement d'emprise/RNB d'un bâtiment "
        "remet `estVerifie` à false. Le bilan est renvoyé dans "
        "`batimentsReconfiguration` (null si le champ était omis).\n\n"
        "**Erreurs de validation (422)** : chaque erreur de champ porte le "
        "champ fautif et un code stable, sous deux formes complémentaires. "
        "Une erreur de schéma (valeur d'énumération, `null` explicite, "
        "adresses BAN et manuelle ensemble) répond "
        '`{"detail": [{"type", "loc", "msg", "input"}]}`, plus `url` et '
        "`ctx` pour les erreurs des validateurs natifs de Pydantic. Une "
        "erreur métier (référence cadastrale inconnue, SIREN inconnu, "
        "adresse BAN inconnue, surface chauffée supérieure à la surface "
        "plancher, `id` de bâtiment inconnu ou en double) conserve "
        "`message`, `name` et `status_code` et ajoute ce même `detail`. `loc` "
        "suit le corps de la requête, index d'item compris "
        '(`["body", "batiments", 1, "surfaceChauffee"]`), et `type` vaut '
        "`value_error.<règle>` pour les règles de l'application."
    ),
    responses={
        200: {"description": "Site updated successfully"},
        422: {
            "model": FieldValidationErrorResponse,
            "description": (
                "Erreur de validation d'un champ : `detail[].loc` et "
                "`detail[].type` désignent le champ et la règle, index de "
                "l'item de `batiments` compris. ParcelleNotFoundError: une "
                "référence cadastrale est inconnue du référentiel ; parcelles "
                "null/vide (un site doit toujours avoir au moins une parcelle) ; "
                "BatimentNotOnSiteError / DuplicateBatimentIdError sur un item ; "
                "SurfaceChauffeeValidationError / SurfacePlancherValidationError ; "
                "SirenNotFoundError ; AdresseNotFoundError."
            ),
        },
        503: {
            "description": (
                "ReferentielUnavailableError: les tables référentielles ne "
                "peuvent pas être lues (emprises des parcelles non "
                "vérifiables)"
            )
        },
    },
    status_code=200,
    response_model=SiteUpdateResponse,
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
    payload: Annotated[SiteUpdate, Body(openapi_examples=update_site_examples)],
    db: AsyncSession = Depends(get_db),
) -> SiteUpdateResponse:
    result = await site_service.update_site(db, site, payload)

    site = await site_service.get_site_by_id(db, site.id)
    response = SiteUpdateResponse.model_validate(site)
    response.batiments_reconfiguration = result.batiments_reconfiguration
    response.ajustement_climatique = await ajustement_climatique_du_site(db, site)
    response.motif_ajustement = response.ajustement_climatique.motif_absence

    return response


@router.delete(
    "/{site_id}",
    summary="Delete a Site",
    description=(
        "Supprime un site et gère les PDLs associés.\n\n"
        "Les PDLs dont l'ID est listé dans `deletePdlIds` sont supprimés "
        "(bloqué si un PDL est partagé avec d'autres sites). "
        "Tous les autres PDLs associés sont dissociés par défaut."
    ),
    responses={
        204: {"description": "Site supprimé avec succès"},
        404: {"description": "Site non trouvé"},
        409: {"description": "Un PDL à supprimer est partagé avec d'autres sites"},
    },
    status_code=204,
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
    params: Annotated[SiteDeleteParams, Query()],
    db: AsyncSession = Depends(get_db),
):
    result = await site_service.delete_site(
        db, site.id, delete_pdl_ids=params.delete_pdl_ids
    )
    if not result.deleted:
        raise SiteNotFoundError(site.id)


@router.post(
    "/{site_id}/verifier",
    summary="Vérifier un site",
    description=(
        "Vérifie qu'un site et tous ses bâtiments ont tous les champs obligatoires renseignés.\n\n"
        "**Champs obligatoires du site**:\n"
        "- Adresse principale (BAN ou saisie manuelle)\n"
        "- Usage principal\n\n"
        "**Champs obligatoires par bâtiment**:\n"
        "- Usage\n"
        "- Adresse (BAN ou saisie manuelle)\n"
        "- RNB(s) (au moins 1)\n"
        "- Surface de plancher\n"
        "- Chauffé ou refroidi\n\n"
        "**Comportement**:\n"
        "- Si tous les champs sont remplis: le statut `est_verifie` passe à `true` et le site est retourné (200)\n"
        "- Si des champs manquent: le statut reste `false` et la liste des champs manquants est retournée (422)\n"
        "- L'opération est idempotente: appeler plusieurs fois ne modifie pas le comportement\n"
        "- `avertissements` (non bloquants) : `batiment_hors_emprise` pour chaque bâtiment "
        "que l'emprise du site ne couvre pas (`partielle` ou `aucune`)"
    ),
    responses={
        200: {"description": "Site vérifié avec succès"},
        404: {"description": "Site non trouvé"},
        422: {"description": "Champs manquants (site et/ou bâtiments)"},
    },
    status_code=200,
    response_model=SiteVerifierResponse,
)
async def verifier_site(
    site: Annotated[
        Site,
        Depends(
            load_and_authorize(
                "site_id", Site, PermissionEnum.write, ModuleEnum.sites_batiments
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> SiteVerifierResponse | JSONResponse:
    """
    Vérifie qu'un site et tous ses bâtiments ont tous les champs obligatoires renseignés.

    **Champs obligatoires du site**:
    - Adresse principale (`adresse_principale_id != None` ou `adresse_manuelle != None`)
    - Usage principal (`usage_principal != None`)

    **Champs obligatoires par bâtiment**:
    - Usage (`usage_principal != None`)
    - Adresse (`adresse_principale_id != None` ou `adresse_manuelle != None`)
    - RNB(s) (`batiment_rnbs` count >= 1)
    - Surface de plancher (`surface_plancher != None`)
    - Chauffé/Refroidi (`est_chauffe_refroidi != None`)

    **Comportement**:
    - Si tous les champs sont remplis: le statut `est_verifie` passe à `true` (200)
    - Si des champs manquent: le statut reste `false` et la liste des champs manquants est retournée (422)
    - L'opération est idempotente

    Args:
        site: Site à vérifier (injecté via dependency)
        db: Session de base de données

    Returns:
        SiteDetailedResponse si la vérification réussit
        JSONResponse avec les champs manquants si la vérification échoue

    Raises:
        SiteNotFoundError: Si le site n'existe pas
    """
    # Vérifier les champs requis
    verification_result = await site_verification_service.verifier_site(db, site.id)

    if verification_result.is_valid:
        # Activation du statut vérifié
        updated_site = await site_verification_service.activate_site_verification(
            db, site.id
        )

        # Recharger avec toutes les relations pour la réponse détaillée
        site_with_relations = await site_service.get_site_by_id(db, updated_site.id)
        response = SiteVerifierResponse.model_validate(site_with_relations)
        response.ajustement_climatique = await ajustement_climatique_du_site(
            db, site_with_relations
        )
        response.motif_ajustement = response.ajustement_climatique.motif_absence
        response.avertissements = [
            SiteVerificationAvertissementResponse(
                code=SiteAvertissementCodeEnum.batiment_hors_emprise,
                batiment_id=warning.batiment_id,
                batiment_nom=warning.nom,
                intersection=warning.intersection,
            )
            for warning in verification_result.avertissements
        ]
        return response
    else:
        # Retourner les erreurs avec status 422
        error_detail = site_verification_service.build_verification_error_response(
            verification_result
        )
        return JSONResponse(
            status_code=422,
            content={"detail": error_detail.model_dump(by_alias=True)},
        )
