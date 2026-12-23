# routers/batiment.py
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query
from fastapi.openapi.models import Example
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.batiment import BatimentNotFoundError
from app.models import Batiment
from app.schemas.batiment import (
    BatimentDeleteParams,
    BatimentDeleteResponse,
    BatimentImpactResponse,
    BatimentListParams,
    BatimentResponse,
    BatimentSimpleResponse,
    BatimentUpdate,
    UsageBatimentResponse,
)
from app.schemas.error import FieldValidationErrorResponse
from app.schemas.pagination import ListResponse
from app.services import batiment as batiment_service
from app.services.authorization import authorize, load_and_authorize


router = APIRouter(prefix="/batiments", dependencies=[Depends(current_user_dependency)])


@router.get(
    "",
    summary="List Batiments",
    description=(
        "Returns list of Batiments.\n\n"
        "`raisonSocialeProprietaire` et `raisonSocialeOccupant` sont dérivées "
        "en lecture du référentiel des organismes publics à partir des SIREN "
        "enregistrés (jamais fournies par le client) ; elles valent `null` "
        "lorsque le SIREN est absent ou inconnu du référentiel."
    ),
    responses={
        200: {"description": "Success"},
        404: {"description": "Site does not exist"},
    },
    status_code=200,
)
async def list_batiments(
    params: Annotated[BatimentListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:site_id:Site",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[BatimentResponse | BatimentSimpleResponse]:
    """List the batiments of a site.

    ``includeEmprises=false`` defers the emprise column at the DB layer and
    returns ``BatimentSimpleResponse`` items (no ``emprise`` key), mirroring the
    partner ``/batiments`` endpoint.
    """
    filters = batiment_service.BatimentFilterCriteria(
        site_id=params.site_id, include_emprises=params.include_emprises
    )

    batiments = await batiment_service.list_batiments(db, filters=filters)
    count = len(batiments)

    # Validate the items with the matching schema up-front: raw ORM rows would
    # let the union resolution read a deferred ``emprise`` (lazy load error) or,
    # when the attribute is already loaded, pick ``BatimentResponse`` and leak it.
    item_schema = (
        BatimentResponse if params.include_emprises else BatimentSimpleResponse
    )
    return ListResponse[item_schema](
        items=batiments,
        total=count,
    )


update_batiment_examples: dict[str, Example] = {
    "update_batiment_fields": {
        "summary": "Mise à jour informations d'un bâtiment",
        "description": "Mets à jour les informations standard d'un bâtiment",
        "value": {
            "nom": "Bâtiment A",
            "usagePrincipal": "ecole",
            "anneeConstruction": 1980,
            "sirenProprietaire": "123456789",
            "sirenOccupant": "123456789",
            "estOccupationTotale": True,
            "surfacePlancher": 100,
            "estChauffeRefroidi": True,
            "adressePrincipale": "94033_6216_00009",
        },
    },
    "update_batiment_hpe_en_cours": {
        "summary": "Mise à jour avec données HPE 'en cours'",
        "description": "Audit réalisé, rénovation en cours",
        "value": {
            "nom": "Bâtiment A",
            "hpe": {
                "niveauHpe": "en_cours",
                "referenceAudit": "AUDIT-2024-001",
                "dateRealisationAudit": "2024-01-15",
                "dateEnvisageeAtteinteHpe": "2025-06-30",
            },
        },
    },
    "update_batiment_hpe_atteint": {
        "summary": "Mise à jour avec données HPE 'atteint'",
        "description": "Objectif HPE atteint",
        "value": {
            "nom": "Bâtiment A",
            "hpe": {
                "niveauHpe": "atteint",
                "dateAtteinteHpe": "2025-01-10",
            },
        },
    },
}


@router.get(
    "/usages",
    response_model=ListResponse[UsageBatimentResponse],
    summary="Lister les usages de bâtiment",
    description=(
        "Référentiel des usages de bâtiment : pour chaque usage, la valeur "
        "stockée en base (attendue par l'API sur `usagePrincipal`) et son "
        "libellé officiel d'affichage.\n\n"
        "Liste figée côté back : elle alimente les listes déroulantes du front "
        "et la colonne « Typologie » du modèle d'import, sans dupliquer les "
        "libellés dans chaque client."
    ),
)
async def list_usages() -> ListResponse[UsageBatimentResponse]:
    return batiment_service.list_usages()


@router.patch(
    "/{bat_id}",
    response_model=BatimentResponse,
    summary="Update a single batiment",
    description=(
        "Updates data for a single batiment.\n\n"
        "`emprise` et `rnbs` se mettent à jour ensemble (les deux présents ou "
        "les deux absents). Tout changement effectif de l'emprise ou de "
        "l'ensemble des RNB remet `estVerifie` du site à false et trace un "
        "LINK/UNLINK par identifiant RNB dans l'audit.\n\n"
        "Enregistrer une `adresseManuelle` vide `adressePrincipale` et "
        "`adresseImport` : c'est ainsi qu'une adresse d'import non reconnue "
        "est reconfirmée.\n\n"
        "`raisonSocialeProprietaire` et `raisonSocialeOccupant` sont en lecture "
        "seule : elles sont recalculées à partir des SIREN enregistrés et "
        "renvoyées à jour dans la réponse.\n\n"
        "**Erreurs de validation (422)** : chaque erreur de champ porte le "
        "champ fautif et un code stable, sous deux formes complémentaires. "
        "Une erreur de schéma (valeur d'énumération, format de SIREN, `null` "
        "explicite, adresses BAN et manuelle ensemble) répond "
        '`{"detail": [{"type", "loc", "msg", "input"}]}`, plus `url` et '
        "`ctx` pour les erreurs des validateurs natifs de Pydantic. Une "
        "erreur métier (SIREN inconnu, surface chauffée supérieure à la "
        "surface plancher, surface plancher inférieure à une surface "
        "enregistrée, adresse BAN inconnue) conserve `message`, `name` et "
        "`status_code` et ajoute ce même `detail`. `loc` suit le corps de "
        'la requête (`["body", "surfaceChauffee"]`) et `type` vaut '
        "`value_error.<règle>` pour les règles de l'application."
    ),
    responses={
        200: {"description": "Batiment updated successfully"},
        422: {
            "model": FieldValidationErrorResponse,
            "description": (
                "Erreur de validation d'un champ : `detail[].loc` et "
                "`detail[].type` désignent le champ et la règle. Les codes de "
                "l'application sont `value_error.siren_format`, "
                "`value_error.siren_not_found`, "
                "`value_error.surface_chauffee_gt_surface_plancher`, "
                "`value_error.surface_refroidie_gt_surface_plancher`, "
                "`value_error.surface_plancher_lt_surface_chauffee` / "
                "`_refroidie`, `value_error.none_forbidden`, "
                "`value_error.multiple_adresse_types`, "
                "`value_error.adresse_not_found`, "
                "`value_error.emprise_rnbs_mismatch`."
            ),
        },
    },
    status_code=200,
)
async def update_batiment(
    batiment: Annotated[
        Batiment,
        Depends(
            load_and_authorize(
                "bat_id", Batiment, PermissionEnum.write, ModuleEnum.sites_batiments
            )
        ),
    ],
    payload: Annotated[BatimentUpdate, Body(openapi_examples=update_batiment_examples)],
    db: AsyncSession = Depends(get_db),
) -> Batiment:
    await batiment_service.update_batiment(db, batiment, payload)

    # Re-query the newly updated batiment to have the full context with linked tables.
    # Mandatory for `raisonSocialeProprietaire` / `raisonSocialeOccupant`: they are
    # derived at read time and invalidated by the flush, so they must be re-read
    # (never read the instance straight after a flush in an async session).
    batiment = await batiment_service.get_batiment_by_id(db, batiment.id)

    return batiment


@router.get(
    "/{bat_id}/impact",
    summary="Get the deletion impact of a batiment on its PDLs",
    description=(
        "Récapitulatif avant suppression d'un bâtiment : pour chaque PDL rattaché "
        "au bâtiment, la règle qui s'appliquera (`effet`) et s'il deviendra orphelin."
    ),
    responses={
        200: {"description": "Success"},
        404: {"description": "Batiment not found"},
    },
    status_code=200,
)
async def get_batiment_impact(
    batiment: Annotated[
        Batiment,
        Depends(
            load_and_authorize(
                "bat_id", Batiment, PermissionEnum.read, ModuleEnum.sites_batiments
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> BatimentImpactResponse:
    return await batiment_service.get_batiment_deletion_impact(db, batiment)


@router.delete(
    "/{bat_id}",
    summary="Delete a single batiment",
    description=(
        "Supprime un bâtiment et dissocie explicitement ses PDLs.\n\n"
        "Les PDLs listés dans `deletePdlIds` sont supprimés (bloqué si un PDL est "
        "rattaché à d'autres bâtiments ou sites). Pour les autres : un PDL mono-site "
        "perd uniquement la ligne du bâtiment (il peut devenir orphelin) ; un PDL "
        "multi-site en mode bâtiments bascule en mode sites, une ligne par site "
        "avec la somme de ses bâtiments."
    ),
    responses={
        200: {"description": "Batiment deleted successfully"},
        404: {"description": "Batiment not found"},
        409: {
            "description": "Un PDL à supprimer est rattaché à d'autres bâtiments ou sites"
        },
    },
    status_code=200,
)
async def delete_batiment(
    batiment: Annotated[
        Batiment,
        Depends(
            load_and_authorize(
                "bat_id", Batiment, PermissionEnum.delete, ModuleEnum.sites_batiments
            )
        ),
    ],
    params: Annotated[BatimentDeleteParams, Query()],
    db: AsyncSession = Depends(get_db),
) -> BatimentDeleteResponse:
    outcome = await batiment_service.delete_batiment(
        db, batiment, delete_pdl_ids=params.delete_pdl_ids
    )

    if outcome is None:
        raise BatimentNotFoundError(batiment.id)

    return outcome
