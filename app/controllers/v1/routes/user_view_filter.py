"""API routes for user view filters (Flat Design)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.openapi.models import Example
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.user import UserResponse
from app.schemas.user_view_filter import (
    UserViewFilterCreate,
    UserViewFilterListParams,
    UserViewFilterResponse,
    UserViewFilterUpdate,
)
from app.services import user_view_filter
from app.services.authorization import authorize, authorize_authenticated


router = APIRouter(prefix="/user-view-filters")


# OpenAPI examples for view filter creation
create_view_filter_examples: dict[str, Example] = {
    "site_administrative_verified": {
        "summary": "Filtre Sites administratifs vérifiés",
        "description": "Démontre opérateurs: in (liste), gte (numérique), is (booléen), is_not_empty",
        "value": {
            "name": "Sites administratifs vérifiés",
            "icon": "business",
            "opId": "219400801",
            "filters": {
                "usagePrincipal": {
                    "operator": "in",
                    "value": ["administratif", "ENSEIGNEMENT"],
                },
                "surfaceTotale": {"operator": "gte", "value": 500},
                "estVerifie": {"operator": "is", "value": True},
                "adresse": {"operator": "is_not_empty"},
            },
        },
    },
    "site_contains_paris": {
        "summary": "Sites avec commune contenant 'Paris'",
        "description": "Démontre opérateurs: contains (texte), is_not_empty",
        "value": {
            "name": "Sites parisiens",
            "icon": "location_city",
            "opId": "219400801",
            "filters": {
                "commune": {"operator": "contains", "value": "Paris"},
                "adresse": {"operator": "is_not_empty"},
            },
        },
    },
    "pdl_active": {
        "summary": "PDL actifs avec identifiant",
        "description": "Démontre opérateurs: in (liste), is_not (exclusion), is_not_empty, gte (numérique)",
        "value": {
            "name": "PDL Gaz actifs",
            "icon": "local_fire_department",
            "opId": "219400801",
            "filters": {
                "typeEnergie": {"operator": "in", "value": ["gaz_naturel"]},
                "consommationAnnuelle": {"operator": "gte", "value": 50000},
                "mandatStatus": {"operator": "is_not", "value": "REFUSE"},
                "identifiantInterne": {"operator": "is_not_empty"},
            },
        },
    },
    "site_missing_address": {
        "summary": "Sites sans adresse",
        "description": "Démontre opérateur: is_empty (champ vide)",
        "value": {
            "name": "Sites sans adresse",
            "icon": "location_off",
            "opId": "219400801",
            "filters": {
                "adresse": {"operator": "is_empty"},
            },
        },
    },
}


# OpenAPI examples for view filter update
update_view_filter_examples: dict[str, Example] = {
    "update_name": {
        "summary": "Renommer filtre",
        "description": "Modifier uniquement le nom du filtre",
        "value": {
            "name": "Sites prioritaires",
        },
    },
    "update_with_operators": {
        "summary": "Ajouter opérateurs is, gte et is_not_empty",
        "description": "Mettre à jour avec opérateurs booléen, numérique et vide",
        "value": {
            "filters": {
                "estVerifie": {"operator": "is", "value": True},
                "surfaceTotale": {"operator": "gte", "value": 1000},
                "adresse": {"operator": "is_not_empty"},
            },
        },
    },
    "update_text_operators": {
        "summary": "Utiliser opérateurs de texte",
        "description": "Filtrage avec contains et doesn't_contain",
        "value": {
            "filters": {
                "commune": {"operator": "contains", "value": "Lyon"},
                "adresse": {"operator": "doesnt_contain", "value": "Rue"},
            },
        },
    },
    "update_all_operators": {
        "summary": "Mise à jour avec tous types d'opérateurs",
        "description": "Exemple combinant in, is_not, contains, is_not_empty, gte",
        "value": {
            "name": "PDL Électricité actifs avec identifiant",
            "icon": "electric_bolt",
            "filters": {
                "typeEnergie": {"operator": "in", "value": ["electricite"]},
                "mandatStatus": {"operator": "is_not", "value": "REFUSE"},
                "identifiantInterne": {"operator": "contains", "value": "PDL"},
                "siteRattachement": {"operator": "is_not_empty"},
                "puissanceSouscrite": {"operator": "gte", "value": 9},
            },
        },
    },
}


@router.get(
    "",
    response_model=list[UserViewFilterResponse],
    status_code=status.HTTP_200_OK,
    summary="List all view filters for user in organisation",
    description="Retrieves all saved view filters for the current user within a specific organisation. "
    "Filters are ordered by name.",
    responses={
        200: {"description": "List of view filters returned successfully"},
        404: {"description": "Organisation not found or access denied"},
    },
)
async def list_view_filters(
    params: Annotated[UserViewFilterListParams, Query()],
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="query:op_id:OrganismePublic",
    ),
) -> list[UserViewFilterResponse]:
    """
    ### Description
    Liste tous les filtres de vues sauvegardés pour l'utilisateur courant dans un organisme public.

    Args:
    - **opId** : UUID - ID de l'organisme public (query param).

    Returns:
    - **list[UserViewFilterResponse]** : Liste des filtres de vues.

    Raises:
    - **404** : Si l'organisme public n'existe pas ou accès refusé.
    """
    filters = await user_view_filter.list_view_filters(
        db=db,
        user_id=current_user.id,
        op_id=params.op_id,
    )

    return [UserViewFilterResponse.model_validate(f) for f in filters]


@router.post(
    "",
    response_model=UserViewFilterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new view filter",
    description="Creates a new saved view filter for the current user within an organisation. "
    "The filter name must be unique per user and organisation.",
    responses={
        201: {"description": "View filter created successfully"},
        404: {"description": "User or organisation not found"},
        409: {"description": "Filter with same name already exists"},
    },
)
async def create_view_filter(
    request: UserViewFilterCreate = Body(openapi_examples=create_view_filter_examples),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="body:op_id:OrganismePublic",
    ),
) -> UserViewFilterResponse:
    """
    ### Description
    Crée un nouveau filtre de vue sauvegardé pour l'utilisateur courant.

    Args:
    - **request** : UserViewFilterCreate - Données du filtre à créer.

    Returns:
    - **UserViewFilterResponse** : Le filtre créé.

    Raises:
    - **404** : Si l'utilisateur ou l'organisme public n'existe pas.
    - **409** : Si un filtre avec le même nom existe déjà pour cet utilisateur+OP.
    """
    view_filter = await user_view_filter.create_view_filter(
        db=db,
        user_id=current_user.id,
        data=request,
    )

    return UserViewFilterResponse.model_validate(view_filter)


@router.get(
    "/{filter_id}",
    response_model=UserViewFilterResponse,
    status_code=status.HTTP_200_OK,
    summary="Get a specific view filter by ID",
    description="Retrieves details of a specific view filter. "
    "Users can only access their own filters.",
    responses={
        200: {"description": "View filter returned successfully"},
        404: {"description": "Filter not found or access denied"},
    },
)
async def get_view_filter(
    filter_id: UUID,
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> UserViewFilterResponse:
    """
    ### Description
    Récupère les détails d'un filtre de vue spécifique.

    Args:
    - **filter_id** : UUID - ID du filtre à récupérer.

    Returns:
    - **UserViewFilterResponse** : Détails du filtre.

    Raises:
    - **404** : Si le filtre n'existe pas ou accès refusé.
    """
    view_filter = await user_view_filter.get_view_filter(
        db=db,
        filter_id=filter_id,
        user_id=current_user.id,
    )

    return UserViewFilterResponse.model_validate(view_filter)


@router.patch(
    "/{filter_id}",
    response_model=UserViewFilterResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a view filter",
    description="Updates an existing view filter with partial data. "
    "Users can only update their own filters.",
    responses={
        200: {"description": "View filter updated successfully"},
        404: {"description": "Filter not found or access denied"},
        409: {"description": "Name conflict with another filter"},
    },
)
async def update_view_filter(
    filter_id: UUID,
    request: UserViewFilterUpdate = Body(openapi_examples=update_view_filter_examples),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> UserViewFilterResponse:
    """
    ### Description
    Met à jour un filtre de vue existant (mise à jour partielle supportée).

    Args:
    - **filter_id** : UUID - ID du filtre à mettre à jour.
    - **request** : UserViewFilterUpdate - Données à mettre à jour (champs optionnels).

    Returns:
    - **UserViewFilterResponse** : Le filtre mis à jour.

    Raises:
    - **404** : Si le filtre n'existe pas ou accès refusé.
    - **409** : Si le nouveau nom entre en conflit avec un autre filtre.
    """
    view_filter = await user_view_filter.update_view_filter(
        db=db,
        filter_id=filter_id,
        user_id=current_user.id,
        data=request,
    )

    return UserViewFilterResponse.model_validate(view_filter)


@router.delete(
    "/{filter_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a view filter",
    description="Permanently deletes a view filter. "
    "Users can only delete their own filters.",
    responses={
        204: {"description": "View filter deleted successfully (no content returned)"},
        404: {"description": "Filter not found or access denied"},
    },
)
async def delete_view_filter(
    filter_id: UUID,
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> None:
    """
    ### Description
    Supprime définitivement un filtre de vue.

    Args:
    - **filter_id** : UUID - ID du filtre à supprimer.

    Returns:
    - Pas de contenu (204 No Content).

    Raises:
    - **404** : Si le filtre n'existe pas ou accès refusé.
    """
    await user_view_filter.delete_view_filter(
        db=db,
        filter_id=filter_id,
        user_id=current_user.id,
    )
