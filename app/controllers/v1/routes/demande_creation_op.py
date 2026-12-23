"""Routes for organisme public creation requests (IS-1786, IS-1810, IS-1811)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query
from fastapi.openapi.models import Example
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.demande_creation_op import (
    DemandeCreationOpAcceptRequest,
    DemandeCreationOpListParams,
    DemandeCreationOpListResponse,
    DemandeCreationOpRefuseRequest,
    DemandeCreationOpResponse,
    DemandeCreationOpStateResponse,
)
from app.schemas.user import UserResponse
from app.services.authorization import authorize, authorize_authenticated
from app.services.demande_creation_op import (
    accept_demande_creation_op as accept_demande_creation_op_service,
    create_demande_creation_op as create_demande_creation_op_service,
    get_demande_creation_op_state as get_demande_creation_op_state_service,
    get_demandes_creation_op_by_requester,
    get_paginated_demandes_creation_ops,
    refuse_demande_creation_op as refuse_demande_creation_op_service,
)


router = APIRouter(
    prefix="/demandes-creation-op",
    dependencies=[Depends(current_user_dependency)],
)


@router.post(
    "",
    response_model=DemandeCreationOpResponse,
    status_code=201,
    summary="Request the referencing of the current user's organisme public",
    description="Records a creation request for the public SIREN of the "
    "authenticated user (replaces the historical support mailto). Takes no "
    "body: the SIREN is the first 9 characters of the user's ProConnect SIRET "
    "and the organisme name is the one captured on the account at login "
    "(falling back to a best-effort lookup on API Recherche Entreprises). Any "
    "authenticated user may submit one, including pending accounts. The SIREN "
    "must not match an existing organisme public and must not already have a "
    "pending request, whoever submitted it. After a refusal a new request can "
    "be submitted; the refused one is kept. No email is sent.",
    responses={
        201: {"description": "Creation request recorded (pending review)"},
        409: {
            "description": "An organisme public with this SIREN already exists, "
            "or a pending request already exists for this SIREN"
        },
        422: {"description": "No usable SIREN on the user's ProConnect account"},
    },
)
async def create_demande_creation_op(
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DemandeCreationOpResponse:
    """Record a pending creation request for the current user's SIREN."""
    return await create_demande_creation_op_service(db=db, current_user=current_user)


@router.get(
    "/state",
    response_model=DemandeCreationOpStateResponse,
    summary="Referencing state of the current user's organisme public",
    description="Tells the account-creation flow which screen to show for the "
    "SIREN of the authenticated user: `op_referenced` (the organisme public "
    "exists, normal flow; wins over any request status), `no_request` "
    "(unknown organisme, nothing submitted yet), `pending` or `refused` "
    "(status of the most recent request for this SIREN, whoever submitted it). "
    "`requestedByMe` tells whether that request was sent by the current user "
    "or by a colleague of the same organisme; the requester's identity is "
    "never returned.",
    responses={
        200: {"description": "Current state with the organisme name and SIREN"},
        422: {"description": "No usable SIREN on the user's ProConnect account"},
    },
)
async def get_demande_creation_op_state(
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DemandeCreationOpStateResponse:
    """Referencing state of the current user's organisme public."""
    return await get_demande_creation_op_state_service(db=db, current_user=current_user)


@router.get(
    "/mine",
    response_model=list[DemandeCreationOpResponse],
    summary="List my organisme public creation requests",
    description="Returns every creation request submitted by the current user, "
    "most recent first.",
)
async def list_my_demandes_creation_ops(
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> list[DemandeCreationOpResponse]:
    """List the current user's creation requests."""
    return await get_demandes_creation_op_by_requester(db=db, user_id=current_user.id)


@router.get(
    "",
    response_model=DemandeCreationOpListResponse,
    summary="List organisme public creation requests (back-office, paginated)",
    description="Back-office queue of creation requests, reserved to IPPER "
    "global admins. Supports a status filter, a search by SIREN / organisme "
    "name and sorting by request date. The response also carries `counts`: the "
    "number of requests per status over the whole searched set (all pages), "
    "ignoring the status filter, for the badge counters.",
    responses={
        200: {"description": "Paginated queue with global per-status counts"},
        403: {"description": "Access denied - must be an IPPER global admin"},
    },
)
async def list_demandes_creation_ops(
    params: Annotated[DemandeCreationOpListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.administration,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> DemandeCreationOpListResponse:
    """Paginated back-office queue of creation requests."""
    return await get_paginated_demandes_creation_ops(db=db, params=params)


demande_creation_op_accept_examples: dict[str, Example] = {
    "commune": {
        "summary": "Accepter comme commune",
        "description": "Crée l'organisme public avec le nom enregistré sur la demande",
        "value": {"typeOp": "commune"},
    },
    "epci_nom": {
        "summary": "Accepter avec un nom corrigé",
        "description": "Le nom fourni par l'admin prime sur celui de la demande",
        "value": {"typeOp": "cc", "nom": "Communauté de communes du Val"},
    },
}


@router.post(
    "/{demande_id}/accept",
    response_model=DemandeCreationOpResponse,
    summary="Accept an organisme public creation request",
    description="Accept a pending request: creates the organisme public "
    "(source = demande_utilisateur) with the chosen type and closes the "
    "request. Reserved to IPPER global admins.",
    responses={
        200: {"description": "Request accepted, organisme public created"},
        400: {"description": "Request already processed"},
        403: {"description": "Access denied - must be an IPPER global admin"},
        404: {"description": "Request not found"},
        409: {"description": "An organisme public with this SIREN already exists"},
        422: {"description": "Missing type, or no organisme name available"},
    },
)
async def accept_demande_creation_op(
    demande_id: UUID,
    payload: DemandeCreationOpAcceptRequest = Body(
        ..., openapi_examples=demande_creation_op_accept_examples
    ),
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.administration,
        op_from="global",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DemandeCreationOpResponse:
    """Accept a pending creation request and create the organisme public."""
    return await accept_demande_creation_op_service(
        db=db,
        demande_id=demande_id,
        admin_user=current_user,
        type_op=payload.type_op,
        nom=payload.nom,
    )


@router.post(
    "/{demande_id}/refuse",
    response_model=DemandeCreationOpResponse,
    summary="Refuse an organisme public creation request",
    description="Refuse a pending request with a mandatory reason. Reserved to "
    "IPPER global admins.",
    responses={
        200: {"description": "Request refused"},
        400: {"description": "Request already processed"},
        403: {"description": "Access denied - must be an IPPER global admin"},
        404: {"description": "Request not found"},
        422: {"description": "Missing or blank refusal reason"},
    },
)
async def refuse_demande_creation_op(
    demande_id: UUID,
    payload: DemandeCreationOpRefuseRequest = Body(),
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.administration,
        op_from="global",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DemandeCreationOpResponse:
    """Refuse a pending creation request."""
    return await refuse_demande_creation_op_service(
        db=db,
        demande_id=demande_id,
        admin_user=current_user,
        refusal_reason=payload.refusal_reason,
    )
