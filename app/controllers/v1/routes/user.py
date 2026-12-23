import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.openapi.models import Example
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.status import HTTP_404_NOT_FOUND

from app.constants.email import ADMIN_PROPOSITION_MAX_EMAILS
from app.constants.user_export import (
    EXPORT_FILENAME_PREFIX as USER_EXPORT_FILENAME_PREFIX,
    EXPORT_HEADERS as USER_EXPORT_HEADERS,
    SHEET_TITLE,
)
from app.controllers.dependencies.authorization import (
    current_user_dependency,
)
from app.core.constants import MEDIA_TYPE
from app.core.settings import (
    EmailSettings,
    Settings,
    get_email_settings,
    get_settings,
)
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.email import EmailNotQueuedError
from app.exceptions.user import UserNotFoundError
from app.models.user import User
from app.ressources.string import (
    INVITATION_MISE_EN_FILE_IMPOSSIBLE,
    PROPOSITION_ADMIN_MISE_EN_FILE_IMPOSSIBLE,
)
from app.schemas.admin_proposition import (
    AdminPropositionBatchCreate,
    AdminPropositionBatchResponse,
    AdminPropositionListParams,
    AdminPropositionResponse,
)
from app.schemas.pagination import ListResponse, PaginatedResponse
from app.schemas.user import (
    UserListParams,
    UserOrganisationResponse,
    UserResponse,
    UserUpdate,
)
from app.schemas.user_invitation import (
    UserInvitationBatchCreate,
    UserInvitationBatchResponse,
    UserInvitationCreate,
    UserInvitationResponse,
)
from app.services.admin_proposition import (
    get_admin_propositions,
    send_admin_proposition_emails_batch,
)
from app.services.authorization import (
    authorize,
    authorize_authenticated,
)
from app.services.organisme_public import get_op_by_siren_or_raise404
from app.services.permission import has_global_ipper_access
from app.services.user import (
    activate_pending_user,
    delete_user_by_user_id,
    get_paginated_users_query,
    get_user_by_id,
    get_user_organisation,
    load_roles_with_organisme_details,
)
from app.services.user_export import build_export_rows, get_users_for_export
from app.services.user_invitation import (
    send_invitation_email,
    send_invitation_emails_batch,
)
from app.services.user_role import update_user
from app.utils.excel import export_rows_to_simple_excel, make_export_filename


logger = logging.getLogger(__name__)


router = APIRouter(prefix="/users", dependencies=[Depends(current_user_dependency)])


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get my profile",
    description="Returns the profile of the currently authenticated user with roles.",
    responses={
        200: {"description": "User profile returned successfully"},
    },
)
async def list_my_informations(
    parents_only: bool = Query(
        True,
        alias="parentsOnly",
        description="Only return direct roles (exclude inherited)",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """Get the current user's profile with roles and OP details."""
    user = await get_user_by_id(user_id=current_user.id, db=db)
    roles_with_details = await load_roles_with_organisme_details(
        user, db, parents_only=parents_only
    )
    return UserResponse.model_validate({**user.__dict__, "roles": roles_with_details})


# OpenAPI examples for user update
update_user_examples: dict[str, Example] = {
    "simple_update": {
        "summary": "Mise à jour simple",
        "description": "Mise à jour des informations basiques de l'utilisateur (nom, prénom, activation)",
        "value": {
            "nom": "Dupont",
            "prenom": "Marie",
            "isActive": True,
        },
    },
    "activation_only": {
        "summary": "Activation uniquement",
        "description": "Active ou désactive un compte utilisateur",
        "value": {
            "isActive": False,
        },
    },
}


@router.get(
    "",
    response_model=PaginatedResponse[UserResponse],
    summary="List all users with pagination, sorted by last login",
    description="Retrieves a paginated list of users sorted by last login date (most recent first). "
    "Can be filtered by activation status. "
    "Users without sessions appear last, sorted by creation date. "
    "last_login_at shows the most recent session creation time, regardless of session state.",
    responses={
        200: {
            "description": "Paginated list of users returned successfully",
        },
    },
)
async def list_users(
    params: Annotated[UserListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.gestion_equipe,
        op_from="query:op_id:OrganismePublic|global",
    ),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[UserResponse]:
    """
    ### Description
    Récupère la liste paginée des utilisateurs.

    **Scoping:**
    - Global admin (ipper_editor/ipper_admin): voit tous les utilisateurs, filtre opId optionnel
    - OP admin: doit fournir opId, ne voit que les utilisateurs de son OP

    **Tri par défaut:** nom/prénom alphabétique (orderBy=name).
    Peut être changé en dernière connexion (orderBy=lastLogin).

    Args:
    - **activated** : bool (optional) - Filtrer par statut d'activation.
    - **pending** : bool (optional) - Filtrer par statut en attente.
    - **opId** : str (optional) - Filtrer par OP SIREN (obligatoire pour les OP admins).
    - **role** : RoleEnum (optional) - Filtrer par rôle.
    - **orderBy** : str (default "name") - Champ de tri: "name" ou "lastLogin".
    - **parentsOnly** : bool (default true) - Exclure les rôles hérités par utilisateur.
    - **page** : int (default 1) - Numéro de la page.
    - **pageSize** : int (default 10) - Nombre d'éléments par page.
    - **orderDirection** : str (default "asc") - Direction du tri.

    Returns:
    - **PaginatedResponse[UserResponse]** : Liste paginée des utilisateurs.
    """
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
    "/export",
    summary="Export all users to Excel (global IPPER roles)",
    description="Exports the full users listing as an Excel file. "
    "Requires read permission on the administration module, "
    "held by the global ipper_editor and ipper_admin roles.",
    response_class=StreamingResponse,
    responses={
        200: {"description": "Excel file download"},
        403: {"description": "User lacks read permission on the administration module"},
    },
    status_code=200,
)
async def export_users_xlsx(
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """
    ### Description
    Exporte la liste complète des utilisateurs au format Excel (.xlsx).

    **Accès:** réservé aux rôles globaux IPPER (`ipper_editor`, `ipper_admin`),
    via la permission `read` sur le module `administration`. Les rôles
    rattachés à un OP (dont `admin`) reçoivent un 403.

    Une ligne par utilisateur, rôles directs concaténés dans la colonne
    "Rôles". L'identifiant technique (UUID) est exclu.

    Returns:
    - **StreamingResponse** : fichier `export_utilisateurs_{JJ-MM-AAAA}.xlsx`.
    """
    users_with_login = await get_users_for_export(db)
    rows = build_export_rows(users_with_login)
    buffer = export_rows_to_simple_excel(rows, USER_EXPORT_HEADERS, SHEET_TITLE)
    filename = make_export_filename(USER_EXPORT_FILENAME_PREFIX)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return StreamingResponse(buffer, media_type=MEDIA_TYPE, headers=headers)


def _ensure_self_or_global(current_user: UserResponse, user_id: UUID) -> None:
    """Allow self-access or global role (ipper_admin / ipper_editor) only.

    Raises a 404 (not a 403) to avoid user enumeration.
    """
    if not has_global_ipper_access(current_user) and current_user.id != user_id:
        raise UserNotFoundError(
            message="Access denied: User attempted to access another user's information",
            status_code=HTTP_404_NOT_FOUND,
        )


@router.get(
    "/admin-propositions",
    response_model=ListResponse[AdminPropositionResponse],
    summary="List the administrator propositions sent for an organisme public",
    description=(
        "Every proposition queued by `POST /users/propose-admin` for the OP, "
        "newest first, with its author, address and date. Not paginated. "
        "Readable by every member of the OP."
    ),
    responses={
        200: {"description": "Propositions of the OP, newest first"},
        422: {
            "description": "Missing or malformed `opId`, unknown OP, or caller "
            "without any role on it"
        },
    },
)
async def list_admin_propositions(
    params: Annotated[AdminPropositionListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[AdminPropositionResponse]:
    """List the administrator propositions sent for an OP."""
    return await get_admin_propositions(db, params.op_id)


@router.get(
    "/{user_id}",
    response_model=UserResponse,
    summary="Get a single user by ID",
    description="Retrieves detailed information about a specific user. "
    "Users can only access their own information unless they are super admin.",
    responses={
        200: {"description": "User information returned successfully"},
        404: {
            "description": "User not found or access denied (404 returned for security reasons)"
        },
    },
)
async def get_user(
    user_id: UUID,
    parents_only: bool = Query(
        True,
        alias="parentsOnly",
        description="Only return direct roles (exclude inherited)",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = Depends(current_user_dependency),
) -> UserResponse:
    """
    ### Description
    Récupère un utilisateur par son ID.

    ### Règles d'accès:
    - Un utilisateur peut accéder à ses propres informations
    - Un super admin peut accéder aux informations de n'importe quel utilisateur
    - Les autres utilisateurs reçoivent une erreur 404 (pas 403 pour des raisons de sécurité)

    ### Sécurité:
    Pour éviter l'énumération des utilisateurs, une erreur 404 est renvoyée dans tous les cas
    où l'accès est refusé, au lieu d'un 403 qui révélerait l'existence de l'utilisateur.

    Args:
    - **user_id** : UUID - ID de l'utilisateur.
    - **parentsOnly** : bool - Exclure les rôles hérités (défaut: true).

    Returns:
    - **UserResponse** : Détails de l'utilisateur.

    Raises:
    - **404** : Si l'utilisateur n'existe pas OU si l'accès est refusé (sécurité).
    """
    # Self-access or global role (ipper_admin / ipper_editor)
    _ensure_self_or_global(current_user, user_id)
    user = await get_user_by_id(user_id=user_id, db=db)
    roles_with_details = await load_roles_with_organisme_details(
        user, db, parents_only=parents_only
    )
    return UserResponse.model_validate({**user.__dict__, "roles": roles_with_details})


@router.get(
    "/{user_id}/organisation",
    response_model=UserOrganisationResponse,
    summary="Get the organisation of a user",
    description="Retrieves the organisation of a user for the fiche view: "
    "name, SIRET, SIREN and type. For a public-org user, the info comes from "
    "the organisme_public matching the user's SIREN; for a private-org user, "
    "from the ProConnect declared fields when populated. "
    "Self-access or super admin only (404 otherwise).",
    responses={
        200: {"description": "User organisation returned successfully"},
        404: {
            "description": "User not found or access denied (404 returned for security reasons)"
        },
    },
)
async def get_user_organisation_endpoint(
    user_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = Depends(current_user_dependency),
) -> UserOrganisationResponse:
    """
    ### Description
    Récupère l'organisation d'un utilisateur (nom, SIRET, SIREN, type) pour la
    fiche utilisateur d'une demande de rattachement (IS-1491).

    ### Règles d'accès:
    - Un utilisateur peut accéder à sa propre organisation
    - Un super admin peut accéder à l'organisation de n'importe quel utilisateur
    - Les autres utilisateurs reçoivent une erreur 404 (pas 403, pour éviter
      l'énumération des utilisateurs)
    """
    _ensure_self_or_global(current_user, user_id)
    return await get_user_organisation(db=db, user_id=user_id)


@router.patch(
    "/{user_id}",
    response_model=UserResponse,
    summary="Update a user",
    description="Updates user information (name, email, activation status). "
    "Role management is handled via /user-roles endpoints.",
    responses={
        200: {"description": "User updated successfully"},
        404: {"description": "User not found"},
    },
)
async def update_user_endpoint(
    user_id: UUID,
    user_update: Annotated[UserUpdate, Body(openapi_examples=update_user_examples)],
    _auth=authorize(PermissionEnum.write, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """
    ### Description
    Met à jour les informations d'un utilisateur.

    Pour la gestion des rôles, utiliser les endpoints /user-roles.

    Args:
    - **user_id** : UUID - ID de l'utilisateur.
    - **user_update** : UserUpdate - Données à mettre à jour.

    Returns:
    - **UserResponse** : Utilisateur mis à jour.

    Raises:
    - **404** : Si l'utilisateur n'existe pas.
    """
    user: User = await update_user(user_id=user_id, user_update=user_update, db=db)
    roles_with_details = await load_roles_with_organisme_details(user, db)
    return UserResponse.model_validate({**user.__dict__, "roles": roles_with_details})


@router.post(
    "/{user_id}/activate",
    response_model=UserResponse,
    summary="Activate a pending user",
    description="Activates a user whose account is awaiting validation "
    "(is_active=true, is_pending=false). Roles are left untouched and no email is sent.",
    responses={
        200: {"description": "User activated successfully"},
        400: {"description": "User is not awaiting validation"},
        404: {"description": "User not found"},
    },
)
async def activate_user_endpoint(
    user_id: UUID,
    _auth=authorize(PermissionEnum.write, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """
    ### Description
    Active un utilisateur en attente de validation (is_active=true, is_pending=false).

    Le rôle présélectionné est conservé tel quel ; aucun email n'est envoyé.

    Args:
    - **user_id** : UUID - ID de l'utilisateur à activer.

    Returns:
    - **UserResponse** : Utilisateur activé.

    Raises:
    - **400** : Si l'utilisateur n'est pas en attente de validation.
    - **404** : Si l'utilisateur n'existe pas.
    """
    user: User = await activate_pending_user(user_id=user_id, db=db)
    roles_with_details = await load_roles_with_organisme_details(user, db)
    return UserResponse.model_validate({**user.__dict__, "roles": roles_with_details})


@router.delete(
    "/{user_id}",
    status_code=204,
    summary="Delete a user",
    description="Permanently deletes a user from the system. Requires super admin privileges.",
)
async def delete_user(
    user_id: UUID,
    _auth=authorize(PermissionEnum.delete, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
):
    """
    ### Description
    Supprime un utilisateur du système.

    Args:
    - **user_id** : UUID - ID de l'utilisateur à supprimer.

    Raises:
    - **404** : Si l'utilisateur n'existe pas.
    """
    await delete_user_by_user_id(user_id=user_id, db=db)


@router.post(
    "/invite",
    response_model=UserInvitationResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Invite a user to the platform",
    description="Queues an invitation email on the worker. No database record is created.",
    responses={
        202: {"description": "Invitation queued on the worker (not sent yet)"},
        503: {
            "description": "Queue unavailable: nothing was queued, no email will be sent"
        },
    },
)
async def invite_user(
    data: UserInvitationCreate,
    settings: Settings = Depends(get_settings),
    current_user: UserResponse = Depends(current_user_dependency),
) -> UserInvitationResponse:
    """
    ### Description
    Met en file l'email d'invitation d'un utilisateur, envoyé ensuite par le worker.

    **Important**: Aucun enregistrement n'est créé en base de données.
    L'invitation est uniquement envoyée par email.

    Returns:
    - **UserInvitationResponse** : l'email invité. Le 202 signifie que le job
      est dans la file, pas que Brevo a envoyé le mail.

    Raises:
    - **422** : Si l'email est invalide
    - **503** : Si la file est indisponible (aucun email ne partira)
    """
    result = await send_invitation_email(
        settings,
        data,
        inviter_nom=current_user.nom or "",
        inviter_prenom=current_user.prenom or "",
    )
    if not result.is_queued:
        raise EmailNotQueuedError(INVITATION_MISE_EN_FILE_IMPOSSIBLE)

    logger.info(
        "Invitation email to %s %s by user %s", data.email, result, current_user.id
    )
    return UserInvitationResponse(email=data.email)


@router.post(
    "/invite/batch",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=UserInvitationBatchResponse,
    summary="Invite multiple users to the platform",
    description="Queues one invitation email per address on the worker. "
    "No database records are created.",
    responses={
        202: {
            "description": "Invitations queued; `queued < total` means a partial "
            "failure, the refused addresses are in `failed_emails`"
        },
        503: {
            "description": "Queue unavailable: no invitation of the batch was queued"
        },
    },
)
async def invite_users_batch(
    data: UserInvitationBatchCreate,
    settings: Settings = Depends(get_settings),
    current_user: UserResponse = Depends(current_user_dependency),
) -> UserInvitationBatchResponse:
    """
    ### Description
    Met en file un email d'invitation par adresse, envoyés ensuite par le worker.

    **Important**: Aucun enregistrement n'est créé en base de données.

    Returns:
    - **UserInvitationBatchResponse** : `queued` compte les jobs mis en file ;
      `queued < total` signale un connecteur worker indisponible (loggé) et
      `failed_emails` liste les adresses refusées, à réessayer seules.

    Raises:
    - **422** : Si un email est invalide
    - **503** : Si aucun email n'a pu être mis en file
    """
    result = await send_invitation_emails_batch(
        settings,
        data.emails,
        inviter_nom=current_user.nom or "",
        inviter_prenom=current_user.prenom or "",
    )
    if data.emails and not result.queued:
        raise EmailNotQueuedError(INVITATION_MISE_EN_FILE_IMPOSSIBLE)

    logger.info(
        "Batch invitation: %s/%s emails queued by user %s",
        result.queued,
        result.total,
        current_user.id,
    )
    return result


@router.post(
    "/propose-admin",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AdminPropositionBatchResponse,
    summary="Propose one or more administrators for an organisme public",
    description=(
        "Queues one email per address on the worker: a person who "
        "already has an IPPER account is told to ask the CSM for the admin role, "
        "a person without one is sent to the account creation where the role is "
        "chosen. No role is granted. Each queued proposition is recorded (author, "
        "address, date) and listed by `GET /users/admin-propositions`; the same "
        "address can be proposed again. Only available while the OP has no "
        "direct administrator (one inherited from a parent OP does not count). "
        "Open to every member of the OP."
    ),
    responses={
        202: {
            "description": "Propositions queued; `queued < total` means a partial "
            "failure, the refused addresses are in `failed_emails`"
        },
        409: {"description": "The OP already has a direct administrator"},
        422: {
            "description": "Invalid email, empty list or more than "
            f"{ADMIN_PROPOSITION_MAX_EMAILS} addresses, unknown OP, or caller "
            "without any role on it (the two last cases share the same answer)"
        },
        503: {
            "description": "Queue unavailable: no proposition of the batch was queued"
        },
    },
)
async def create_admin_propositions(
    data: AdminPropositionBatchCreate,
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="body:op_id:OrganismePublic",
    ),
    current_user: UserResponse = authorize_authenticated(),
    settings: Settings = Depends(get_settings),
    email_settings: EmailSettings = Depends(get_email_settings),
    db: AsyncSession = Depends(get_db),
) -> AdminPropositionBatchResponse:
    """
    ### Description
    Met en file un email de proposition par adresse, envoyés ensuite par le worker :
    compte IPPER existant (y compris le sien) → invitation à demander le rôle au
    CSM ; pas de compte → orientation vers la création de compte avec le rôle
    « Administrateur ».

    **Important**: Aucun rôle n'est attribué. Chaque proposition mise en file est
    enregistrée (auteur, adresse, date) ; une même adresse peut être reproposée.

    Returns:
    - **AdminPropositionBatchResponse** : `total` compte les adresses distinctes,
      `queued` les jobs mis en file ; `failed_emails` liste les adresses refusées.

    Raises:
    - **409** : Si l'organisme a déjà un administrateur
    - **422** : Si un email est invalide, la liste vide ou trop longue, l'organisme inconnu ou
      l'utilisateur sans rôle dessus (même réponse pour ces deux derniers cas)
    - **503** : Si aucun email n'a pu être mis en file
    """
    op = await get_op_by_siren_or_raise404(db, data.op_id)
    result = await send_admin_proposition_emails_batch(
        db,
        settings,
        email_settings,
        emails=list(data.emails),
        op=op,
        proposer=current_user,
    )
    if not result.queued:
        raise EmailNotQueuedError(PROPOSITION_ADMIN_MISE_EN_FILE_IMPOSSIBLE)

    logger.info(
        "Admin proposition for OP %s: %s/%s emails queued by user %s",
        op.id,
        result.queued,
        result.total,
        current_user.id,
    )
    return result
