"""Routes for managing access requests (demandes d'acces)."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query
from fastapi.openapi.models import Example
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.core.settings import EmailSettings, get_email_settings
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.models.demande_acces import DemandeAcces
from app.schemas.demande_acces import (
    DemandeAccesAcceptRequest,
    DemandeAccesCreate,
    DemandeAccesListParams,
    DemandeAccesListResponse,
    DemandeAccesRefuseRequest,
    DemandeAccesResponse,
)
from app.schemas.user import UserResponse
from app.services.authorization import (
    authorize,
    authorize_authenticated,
    load_and_authorize,
)
from app.services.demande_acces import (
    accept_demande_acces,
    create_demandes_acces,
    get_paginated_demandes_acces,
    get_user_demandes_acces,
    refuse_demande_acces,
)


router = APIRouter(
    prefix="/demandes-acces",
    dependencies=[Depends(current_user_dependency)],
)


@router.post(
    "",
    response_model=list[DemandeAccesResponse],
    status_code=201,
    summary="Create access request(s)",
    description="User selects one or more OPs to request access to. "
    "Creates one request per OP. Returns 409 if a pending request already exists "
    "or if the user already has a role on the OP.",
    responses={
        201: {"description": "Access request(s) created successfully"},
        404: {"description": "Organisme public not found"},
        409: {"description": "Duplicate pending request or user already has a role"},
    },
)
async def create_demande_acces_endpoint(
    payload: DemandeAccesCreate = Body(...),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
    email_settings: EmailSettings = Depends(get_email_settings),
) -> list[DemandeAccesResponse]:
    """Create access request(s) for the currently authenticated user."""
    return await create_demandes_acces(
        db=db,
        current_user=current_user,
        demandes=payload.demandes,
        email_settings=email_settings,
        cgu_accepted=payload.cgu_accepted,
    )


@router.get(
    "/mine",
    response_model=list[DemandeAccesResponse],
    summary="List my access requests",
    description="Returns all access requests for the currently authenticated user.",
)
async def list_my_demandes_acces(
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> list[DemandeAccesResponse]:
    """Get all access requests for the current user."""
    return await get_user_demandes_acces(db=db, user_id=current_user.id)


@router.get(
    "",
    response_model=DemandeAccesListResponse,
    summary="List access requests (admin, paginated)",
    description="Paginated table of access requests, one row per demande "
    "(a single user may have several distinct demandes). "
    "Super admin sees all requests. OP admin sees only requests targeting "
    "their OPs (pass their opId). "
    "Supports: status filter, search by SIREN / collectivité name, filter by "
    "the requester organisation type (private / public), filter by requester "
    "(userId, used by the user fiche) and sorting on every table column. "
    "The response also carries `counts`: the number of requests per status, "
    "computed globally over the whole filtered + permission-scoped set (all "
    "pages) and ignoring the status filter, so the badge counters stay "
    "comparable even when the table is filtered by status. "
    "Used for the menu 'Demandes d'ajouts' badge (pending count) and the "
    "'Organisme privé' tab badge (pending count with typeOrganisation=private).",
    responses={
        200: {"description": "Paginated list of access requests with global counts"},
        403: {"description": "Access denied - must be admin"},
    },
)
async def list_demandes_acces(
    params: Annotated[DemandeAccesListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.gestion_equipe,
        op_from="query:op_id:OrganismePublic|global",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DemandeAccesListResponse:
    """List access requests scoped by admin role, with search/sort/filters."""
    return await get_paginated_demandes_acces(
        db=db,
        current_user=current_user,
        params=params,
    )


# OpenAPI request examples for accepting an access request
demande_acces_accept_examples: dict[str, Example] = {
    "editor": {
        "summary": "Accepter en édition",
        "description": "Attribue le rôle éditeur (lecture et écriture)",
        "value": {"role": "editor"},
    },
    "reader": {
        "summary": "Accepter en lecture seule",
        "description": "Attribue le rôle lecteur",
        "value": {"role": "reader"},
    },
    "admin": {
        "summary": "Accepter en administration",
        "description": "Attribue le rôle administrateur",
        "value": {"role": "admin"},
    },
}


@router.post(
    "/{demande_id}/accept",
    response_model=DemandeAccesResponse,
    summary="Accept an access request",
    description="Accept a pending request: assigns the chosen role and activates the "
    "user. The decision is notified in the next recap email (periodic digest, one "
    "email per user).",
    responses={
        200: {"description": "Request accepted successfully"},
        400: {"description": "Request already processed"},
        403: {"description": "Access denied"},
        404: {"description": "Request not found"},
    },
)
async def accept_demande_acces_endpoint(
    demande: DemandeAcces = Depends(
        load_and_authorize(
            "demande_id", DemandeAcces, PermissionEnum.write, ModuleEnum.gestion_equipe
        )
    ),
    payload: DemandeAccesAcceptRequest = Body(
        default=DemandeAccesAcceptRequest(),
        openapi_examples=demande_acces_accept_examples,
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DemandeAccesResponse:
    """Accept a pending access request."""
    return await accept_demande_acces(
        db=db,
        demande_id=demande.id,
        admin_user=current_user,
        role=payload.role,
    )


@router.post(
    "/{demande_id}/refuse",
    response_model=DemandeAccesResponse,
    summary="Refuse an access request",
    description="Refuse a pending request. The refusal reason is mandatory "
    "(kept for the fiche history view) and is notified to the user in the next "
    "recap email (periodic digest, one email per user).",
    responses={
        200: {"description": "Request refused successfully"},
        400: {"description": "Request already processed"},
        403: {"description": "Access denied"},
        404: {"description": "Request not found"},
        422: {"description": "Missing or blank refusal reason"},
    },
)
async def refuse_demande_acces_endpoint(
    demande: DemandeAcces = Depends(
        load_and_authorize(
            "demande_id", DemandeAcces, PermissionEnum.write, ModuleEnum.gestion_equipe
        )
    ),
    payload: DemandeAccesRefuseRequest = Body(),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DemandeAccesResponse:
    """Refuse a pending access request with a mandatory refusal reason."""
    return await refuse_demande_acces(
        db=db,
        demande_id=demande.id,
        admin_user=current_user,
        refusal_reason=payload.refusal_reason,
    )
