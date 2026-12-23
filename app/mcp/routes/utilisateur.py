"""Toolbox routes about the user accounts (search, detail, activation)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.status import HTTP_404_NOT_FOUND

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.pagination import PaginatedResponse
from app.schemas.user import UserListParams, UserResponse
from app.services.authorization import authorize
from app.services.user import (
    activate_pending_user,
    build_user_response,
    get_paginated_users_query,
    load_principal,
    load_roles_with_organisme_details,
)


router = APIRouter(prefix="/utilisateurs", tags=["utilisateurs"])


@router.get(
    "",
    operation_id="rechercher_utilisateur",
    response_model=PaginatedResponse[UserResponse],
    summary="Rechercher des comptes membres (nom, email, statut, organisme)",
    description=(
        "Liste paginée des comptes. Filtres combinables : `search` (fragment du "
        "nom, prénom ou email), `isPending` (true = compte en attente de validation "
        "par l'équipe IPPER), `activated`, `apiEntrepriseStatut` (known_op = agent "
        "d'un organisme référencé dans IPPER, public_op_external = administration "
        "publique non référencée, private_entity = entité privée, not_found = SIREN "
        "inconnu), `opId` (membres de l'équipe d'un organisme), `role`. "
        "Exemple « comptes privés en attente » : isPending=true et "
        "apiEntrepriseStatut=private_entity."
    ),
)
async def search_users(
    params: Annotated[UserListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.gestion_equipe,
        op_from="query:op_id:OrganismePublic|global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[UserResponse]:
    return await get_paginated_users_query(
        db=db,
        activated=params.activated,
        is_pending=params.is_pending,
        op_id=params.op_id,
        role=params.role,
        order_by=params.order_by,
        order_direction=params.order_direction,
        page=params.page,
        page_size=params.page_size,
        parents_only=params.parents_only,
        search=params.search,
        api_entreprise_statut=params.api_entreprise_statut,
    )


@router.get(
    "/{user_id}",
    operation_id="detail_utilisateur",
    response_model=UserResponse,
    summary="Fiche d'un compte membre avec tous ses rôles",
    description=(
        "Renvoie le compte (identité, statut, SIRET ProConnect, résolution du "
        "SIREN) et ses rôles, hérités compris (clé = SIREN de l'organisme, ou "
        "« global »)."
    ),
)
async def get_user(
    user_id: UUID,
    _auth=authorize(PermissionEnum.read, ModuleEnum.gestion_equipe, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    return await load_principal(user_id, db, error_status=HTTP_404_NOT_FOUND)


@router.post(
    "/{user_id}/activer",
    operation_id="activer_utilisateur",
    response_model=UserResponse,
    summary="Activer un compte en attente de validation",
    description=(
        "Active un compte (isActive=true, isPending=false). Le rôle présélectionné "
        "à l'inscription est conservé, aucun email n'est envoyé. 400 si le compte "
        "n'est pas en attente. Vérifier d'abord la fiche du compte (organisme, "
        "statut du SIREN) et confirmer avec le membre avant d'activer."
    ),
)
async def activate_user(
    user_id: UUID,
    _auth=authorize(PermissionEnum.write, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    user = await activate_pending_user(user_id=user_id, db=db)
    roles = await load_roles_with_organisme_details(user=user, db=db)
    return build_user_response(user, roles)
