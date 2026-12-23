from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.openapi.models import Example
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.status import HTTP_404_NOT_FOUND

from app.controllers.dependencies.authorization import (
    current_user_dependency,
    validate_batch_authorization,
)
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.role import RoleEnum
from app.exceptions.cgu import CguNotAcceptedError
from app.exceptions.user import UserNotFoundError
from app.schemas.user import UserResponse
from app.schemas.user_role import (
    UserRoleBase,
    UserRoleBatchUpdate,
    UserRoleCreate,
    UserRoleFirstConnectionRequest,
    UserRolesFlatResponse,
    UserRolesListParams,
    UserRolesListParamsWithUserId,
    UserRolesResponse,
    UserRoleSyncRequest,
    UserRoleSyncResponse,
    UserRoleUpdate,
)
from app.services.authorization import authorize, authorize_authenticated
from app.services.permission import has_global_ipper_access
from app.services.user import accept_cgu, get_user_by_id
from app.services.user_role import (
    attach_user_to_op_first_connection,
    attach_user_to_ops_batch,
    create_user_role,
    delete_user_role_by_op_and_role,
    get_user_roles as get_user_roles_service,
    sync_user_roles,
    update_user_role,
)


router = APIRouter(
    prefix="/user-roles", dependencies=[Depends(current_user_dependency)]
)


# OpenAPI examples for user role creation
create_user_role_examples: dict[str, Example] = {
    "reader": {
        "summary": "Accès lecture",
        "description": "Donne accès en lecture seule à un utilisateur sur un organisme public",
        "value": {
            "opId": "219400801",
            "role": "reader",
        },
    },
    "editor": {
        "summary": "Accès édition",
        "description": "Donne accès en lecture et écriture à un utilisateur sur un organisme public",
        "value": {
            "opId": "219400801",
            "role": "editor",
        },
    },
    "admin": {
        "summary": "Accès administration",
        "description": "Donne accès administrateur à un utilisateur sur un organisme public",
        "value": {
            "opId": "219400801",
            "role": "admin",
        },
    },
}


# OpenAPI examples for user role update
update_user_role_examples: dict[str, Example] = {
    "upgrade_to_admin": {
        "summary": "Passer en administration",
        "description": "Upgrade un rôle utilisateur vers administrateur",
        "value": {
            "role": "admin",
        },
    },
    "downgrade_to_reader": {
        "summary": "Passer en lecture seule",
        "description": "Downgrade un rôle vers lecteur",
        "value": {
            "role": "reader",
        },
    },
}


# OpenAPI examples for batch attach
batch_attach_examples: dict[str, Example] = {
    "single_op": {
        "summary": "Un seul organisme",
        "description": "Attacher un utilisateur à un organisme public (et ses enfants si SIREN match)",
        "value": {
            "opIds": ["219400801"],
        },
    },
    "multiple_ops": {
        "summary": "Plusieurs organismes",
        "description": "Attacher un utilisateur à plusieurs organismes publics en une seule opération",
        "value": {
            "opIds": [
                "219400801",
                "219200466",
                "237500079",
            ],
        },
    },
}


# OpenAPI examples for first connection
first_connection_response_examples: dict[str, Example] = {
    "success": {
        "summary": "Activation réussie",
        "description": "Utilisateur activé et attaché à son organisme public avec succès",
        "value": {
            "id": "c84fd94b-d08f-4c7f-bf9e-874d76ea4501",
            "nom": "Dupont",
            "prenom": "Marie",
            "email": "marie.dupont@exemple.gouv.fr",
            "proconnectSiret": "13002526500013",
            "isActive": True,
            "isPending": False,
            "createdAt": "2025-04-14T12:00:00+00:00",
            "updatedAt": "2025-04-15T10:30:00+00:00",
            "roles": {
                "130025265": {
                    "role": "editor",
                    "isInherited": False,
                    "opDetail": {
                        "nom": "Ville d'Aix-en-Provence",
                        "typeOp": "commune",
                    },
                }
            },
        },
    },
    "no_siret": {
        "summary": "SIRET ProConnect manquant",
        "description": "L'utilisateur n'a pas de SIRET ProConnect",
        "value": {
            "detail": "User has no ProConnect SIRET - cannot complete first connection"
        },
    },
    "org_not_found": {
        "summary": "Organisation non trouvée",
        "description": "Aucune organisation ne correspond au SIREN ProConnect",
        "value": {"detail": "No organization found for ProConnect SIREN 130025265"},
    },
}


# OpenAPI request examples for first connection
first_connection_request_examples: dict[str, Example] = {
    "op_and_children": {
        "summary": "OP + toutes ses collectivités enfants",
        "description": (
            "Attache l'utilisateur à l'organisme public issu de ProConnect "
            "et à toutes ses collectivités enfants (cascadeToDescendants=true)"
        ),
        "value": {
            "roleChoice": {
                "opId": "219400012",
                "role": "admin",
                "cascadeToDescendants": True,
            },
            "cguAccepted": True,
        },
    },
    "op_only": {
        "summary": "OP seul (sans les collectivités enfants)",
        "description": (
            "Attache l'utilisateur uniquement à l'organisme public issu de "
            "ProConnect, sans ses collectivités enfants (cascadeToDescendants=false)"
        ),
        "value": {
            "roleChoice": {
                "opId": "219400012",
                "role": "admin",
                "cascadeToDescendants": False,
            },
            "cguAccepted": True,
        },
    },
}


@router.post(
    "",
    response_model=UserRoleBase,
    status_code=201,
    summary="Create a user role",
    description="Creates a new role for a user on a specific organisme public. "
    "Idempotent: returns existing role if same role already exists. "
    "Returns 409 Conflict if user has a different role for the same OP.",
    responses={
        201: {"description": "Role created successfully"},
        200: {"description": "Role already exists (idempotent behavior)"},
        404: {"description": "User or organisme public not found"},
        409: {
            "description": "Conflict: User already has a different role for this OP. Use PATCH to update."
        },
        422: {
            "description": "Validation error (e.g. global role with opId, or OP role without opId)"
        },
    },
)
async def create_user_role_endpoint(
    role_data: Annotated[
        UserRoleCreate, Body(openapi_examples=create_user_role_examples)
    ],
    user_id: UUID = Query(..., alias="userId", description="User UUID"),
    cascade_to_descendants: bool = Query(
        True,
        alias="cascadeToDescendants",
        description="Propagate role to all descendant OPs (recursive)",
    ),
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.gestion_equipe,
        op_from="body:op_id:OrganismePublic|global",
    ),
    db: AsyncSession = Depends(get_db),
) -> UserRoleBase:
    """
    ### Description
    Crée un nouveau rôle utilisateur pour un organisme public.

    ### Comportement idempotent:
    - Si l'utilisateur possède déjà exactement le même rôle pour cet OP, retourne le rôle existant sans erreur.
    - Si l'utilisateur possède un rôle différent, retourne une erreur 409 Conflict.

    ### Cascade:
    - Si `cascadeToDescendants=true`, le rôle est propagé à tous les OP descendants (récursif).
    - Les rôles descendants sont marqués `isInherited=true`.

    Args:
    - **user_id** : UUID - ID de l'utilisateur (query param).
    - **role_data** : UserRoleCreate - Données du rôle (op_id et role).
    - **cascadeToDescendants** : bool - Propager aux descendants (défaut: true).

    Returns:
    - **UserRoleBase** : Le rôle créé ou existant (si idempotent).

    Raises:
    - **404** : Si l'utilisateur ou l'organisme public n'existe pas.
    - **409** : Si l'utilisateur possède déjà un rôle différent pour cet OP. Utilisez PATCH pour mettre à jour.
    """
    return await create_user_role(
        user_id=user_id,
        role_data=role_data,
        db=db,
        cascade_to_descendants=cascade_to_descendants,
    )


@router.get(
    "/mine",
    response_model=UserRolesFlatResponse | UserRolesResponse,
    summary="Get my roles",
    description="Returns the roles of the currently authenticated user. "
    "Supports flat (default) or tree format, and parentsOnly filter.",
    responses={
        200: {"description": "User roles returned successfully"},
    },
)
async def list_my_roles(
    params: Annotated[UserRolesListParams, Query()],
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> UserRolesFlatResponse | UserRolesResponse:
    """
    ### Description
    Récupère les rôles de l'utilisateur connecté.

    Args:
    - **parentsOnly** : bool - Exclure les rôles hérités (défaut: true).
    - **format** : str - Format de réponse: 'flat' ou 'tree' (défaut: flat).
    - **childUnderFirstParentOnly** : bool - Format tree uniquement. Si true (défaut),
      un OP multi-parents est rattaché à son premier parent en périmètre ; si false,
      il est rattaché sous chacun de ses parents (n-n / DAG, duplication possible).

    Returns:
    - **UserRolesFlatResponse** (flat) ou **UserRolesResponse** (tree).
    """
    return await get_user_roles_service(
        db=db,
        user_id=current_user.id,
        parents_only=params.parents_only,
        response_format=params.response_format,
        child_under_first_parent_only=params.child_under_first_parent_only,
    )


@router.get(
    "",
    response_model=UserRolesFlatResponse | UserRolesResponse,
    summary="List user roles",
    description="Retrieves all roles for a specific user. "
    "Supports flat (default) or tree format, and parentsOnly filter. "
    "Users can only access their own roles unless they are super admin.",
    responses={
        200: {"description": "User roles returned successfully"},
        404: {
            "description": "User not found or access denied (404 returned for security reasons)"
        },
    },
)
async def list_user_roles(
    params: Annotated[UserRolesListParamsWithUserId, Query()],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = Depends(current_user_dependency),
) -> UserRolesFlatResponse | UserRolesResponse:
    """
    ### Description
    Récupère tous les rôles d'un utilisateur.

    ### Paramètres:
    - **userId** : UUID de l'utilisateur
    - **parentsOnly** : Exclure les rôles hérités (défaut: true)
    - **responseFormat** : Format de réponse: 'flat' (liste plate) ou 'tree' (arbre OP)
    - **childUnderFirstParentOnly** : Format tree uniquement. Si true (défaut), un OP
      multi-parents est rattaché à son premier parent en périmètre ; si false, il est
      rattaché sous chacun de ses parents (n-n / DAG, duplication possible)

    ### Règles d'accès:
    - Un utilisateur peut accéder à ses propres rôles
    - Un super admin peut accéder aux rôles de n'importe quel utilisateur
    - Les autres utilisateurs reçoivent une erreur 404 (pas 403 pour des raisons de sécurité)

    Returns:
    - **UserRolesFlatResponse** (flat) ou **UserRolesResponse** (tree).

    Raises:
    - **404** : Si l'utilisateur n'existe pas OU si l'accès est refusé (sécurité).
    """
    # Self-access or global role (ipper_admin / ipper_editor)
    if not has_global_ipper_access(current_user) and current_user.id != params.user_id:
        raise UserNotFoundError(
            message="Access denied: User attempted to access another user's roles",
            status_code=HTTP_404_NOT_FOUND,
        )
    return await get_user_roles_service(
        db=db,
        user_id=params.user_id,
        parents_only=params.parents_only,
        response_format=params.response_format,
        child_under_first_parent_only=params.child_under_first_parent_only,
    )


@router.put(
    "",
    response_model=UserRoleSyncResponse,
    status_code=status.HTTP_200_OK,
    summary="Declarative role sync",
    description=(
        "Replace the complete role state for a user. "
        "Computes cascade inheritance, diffs against current state, "
        "and applies changes atomically. "
        "Global IPPER admins/editors control every role; OP admins (delete on "
        "gestion_equipe) only control roles of the OPs they administer — roles "
        "outside their perimeter (other OPs, global roles) are preserved."
    ),
    responses={
        200: {"description": "Roles synchronized successfully"},
        403: {
            "description": "Non-global caller sent an empty roles list "
            "(removing every role is reserved to global admins)"
        },
        404: {"description": "User or organisme public not found"},
        422: {
            "description": "Validation error (e.g. global role assigned by an OP admin, "
            "or OP outside the caller's perimeter)"
        },
    },
)
async def replace_user_roles_endpoint(
    payload: UserRoleSyncRequest = Body(...),
    user_id: UUID = Query(..., alias="userId", description="User UUID"),
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> UserRoleSyncResponse:
    """Synchronize a user's roles declaratively.

    Accepts the full desired role state and reconciles with the database.

    Authorization scope (see ``validate_batch_authorization``):
    - global IPPER admin/editor: unrestricted, deletions apply to every role;
    - OP admin: deletions are bounded to the OPs it administers.
    """
    deletable_op_ids = await validate_batch_authorization(current_user, payload.roles)
    result = await sync_user_roles(
        db=db,
        user_id=user_id,
        items=payload.roles,
        deletable_op_ids=deletable_op_ids,
    )
    return UserRoleSyncResponse(**result)


@router.patch(
    "",
    response_model=UserRoleBase,
    status_code=200,
    summary="Update a user role",
    description="Updates the role of a user for a specific organisme public.",
    responses={
        200: {"description": "Role updated successfully"},
        404: {"description": "Role not found"},
        422: {
            "description": "Validation error (e.g. global role with opId, or OP role without opId)"
        },
    },
)
async def update_user_role_endpoint(
    role_data: Annotated[
        UserRoleUpdate, Body(openapi_examples=update_user_role_examples)
    ],
    user_id: UUID = Query(..., alias="userId", description="User UUID"),
    op_id: str | None = Query(
        None,
        alias="opId",
        description="Organisme Public SIREN (optional — omit for global roles)",
    ),
    cascade_to_descendants: bool = Query(
        True,
        alias="cascadeToDescendants",
        description="Propagate role change to all descendant OPs (recursive)",
    ),
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.gestion_equipe,
        op_from="query:op_id:OrganismePublic|global",
    ),
    db: AsyncSession = Depends(get_db),
) -> UserRoleBase:
    """
    ### Description
    Met à jour le rôle d'un utilisateur pour un organisme public ou un rôle global.

    ### Cascade:
    - Si `cascadeToDescendants=true`, le changement de rôle est propagé à tous les OP descendants
      ayant `isInherited=true`.

    Args:
    - **user_id** : UUID - ID de l'utilisateur (query param).
    - **op_id** : str (optional) - SIREN de l'organisme public. Omit for global roles.
    - **role_data** : UserRoleUpdate - Nouveau rôle.
    - **cascadeToDescendants** : bool - Propager aux descendants (défaut: true).

    Returns:
    - **UserRoleBase** : Le rôle mis à jour.

    Raises:
    - **404** : Si le rôle n'existe pas.
    - **422** : Si le rôle et l'opId sont incohérents (rôle global avec opId,
      ou rôle d'OP sans opId).
    """
    return await update_user_role(
        user_id=user_id,
        op_id=op_id,
        role_data=role_data,
        db=db,
        cascade_to_descendants=cascade_to_descendants,
    )


@router.delete(
    "",
    status_code=204,
    summary="Delete a user role",
    description="Deletes a specific role for a user on an organisme public.",
)
async def delete_user_role_endpoint(
    user_id: UUID = Query(..., alias="userId", description="User UUID"),
    op_id: str | None = Query(
        None,
        alias="opId",
        description="Organisme Public SIREN (optional — omit for global roles)",
    ),
    role: str = Query(..., description="Role to delete (e.g., 'admin')"),
    cascade_to_descendants: bool = Query(
        True,
        alias="cascadeToDescendants",
        description="Remove role from all descendant OPs (recursive)",
    ),
    _auth=authorize(
        PermissionEnum.delete,
        ModuleEnum.gestion_equipe,
        op_from="query:op_id:OrganismePublic|global",
    ),
    db: AsyncSession = Depends(get_db),
):
    """
    ### Description
    Supprime un rôle spécifique d'un utilisateur pour un organisme public.

    ### Cascade:
    - Si `cascadeToDescendants=true` (défaut), supprime aussi les rôles descendants
      hérités (`is_inherited=true`). Les overrides explicites (`is_inherited=false`)
      sont préservés.
    - Si `cascadeToDescendants=false`, supprime uniquement le rôle spécifié.

    Args:
    - **user_id** : UUID - ID de l'utilisateur (query param).
    - **op_id** : str - SIREN de l'organisme public (query param).
    - **role** : str - Rôle à supprimer (query param).
    - **cascadeToDescendants** : bool - Supprimer les descendants hérités (défaut: true).

    Raises:
    - **404** : Si le rôle n'existe pas.
    """
    await delete_user_role_by_op_and_role(
        db=db,
        user_id=user_id,
        op_id=op_id,
        role=RoleEnum(role),
        cascade_to_descendants=cascade_to_descendants,
    )


@router.post(
    "/first-connection",
    response_model=UserRolesResponse,
    summary="Complete first connection with single role choice",
    description="Activates user and attaches them to one OP with chosen role. "
    "User ProConnect SIRET must match OP SIREN (validation error 422 otherwise). "
    "The children OPs get the same role when `cascadeToDescendants` is true and "
    "the perimeter of the OP is confirmed (latest declaration accepted); until "
    "then the role is attached to the OP alone and the perimeter declaration "
    "opens the children. "
    "User must be authenticated and can only activate their own account.",
    responses={
        200: {
            "description": "User activated and attached to organization successfully",
        },
        400: {
            "description": "Invalid request (empty role choices, invalid SIREN format, etc.)"
        },
        404: {
            "description": "User not found or access denied (404 returned for security reasons)"
        },
        422: {
            "description": "Validation error - ProConnect SIRET doesn't match OP SIREN or SIRET missing"
        },
    },
)
async def complete_first_connection(
    user_id: UUID = Query(
        ..., alias="userId", description="User UUID completing first connection"
    ),
    payload: UserRoleFirstConnectionRequest = Body(
        openapi_examples=first_connection_request_examples
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = Depends(current_user_dependency),
) -> UserRolesResponse:
    """
    ### Description
    Complete first connection with a SINGLE role choice.

    - User can only activate their own account (unless super_admin)
    - Accepts exactly 1 RoleAssignmentRequest (validated by Pydantic schema)
    - **CRITICAL**: ProConnect SIRET must match OP SIREN (422 error otherwise)
    - Applies chosen role to the OP, and to its children only once the
      perimeter of the OP is confirmed
    - Returns hierarchical tree structure of OPs with roles

    ### Workflow:
    1. Validate self-assignment (user can only activate own account)
    2. Validate SIREN match: user.proconnect_siret must start with OP.siren (422 if not)
    3. Attach user with role choice (parent, + children if the perimeter of
       the OP is confirmed)
    4. Activate user (is_pending=False, is_active=True)
    5. Return tree structure of OPs with roles

    ### Règles d'accès:
    - User can only activate their own account
    - Super admin can activate any user
    - Other users receive 404 (not 403 for security)

    ### SIREN Validation (NEW):
    - ProConnect SIRET must match OP SIREN
    - Raises 422 if SIRET missing or doesn't match
    - This ensures user belongs to the organization they're activating for

    ### Sécurité:
    - Authentication required via ProConnect
    - Self-activation only (except super_admin)
    - ProConnect SIRET is trusted source (government SSO)

    Args:
    - **user_id**: UUID - User ID (query param)
    - **payload**: UserRoleFirstConnectionRequest - Single role choice (Pydantic validates count)

    Returns:
    - **UserRolesResponse**: Tree structure of OPs with assigned roles

    Raises:
    - **400**: Invalid request (empty choices, invalid SIREN format)
    - **404**: User not found OR access denied (security)
    - **422**: ProConnect SIRET doesn't match OP SIREN or SIRET missing
    """
    # 1. Validate self-assignment (self or global role)
    if not has_global_ipper_access(current_user) and current_user.id != user_id:
        raise UserNotFoundError(
            message="Access denied: User attempted to activate another user's account",
            status_code=HTTP_404_NOT_FOUND,
        )

    # 2. Require CGU acceptance before any account mutation (refusal keeps it pending)
    if not payload.cgu_accepted:
        raise CguNotAcceptedError()

    # 3. Get user
    user = await get_user_by_id(db=db, user_id=user_id, error_status=HTTP_404_NOT_FOUND)

    # 4. Attach user with role choice (with strict SIREN validation)
    await attach_user_to_op_first_connection(db, user, payload.role_choice)

    # 5. Record CGU acceptance + activate user atomically
    accept_cgu(user)
    user.is_pending = False  # type: ignore
    user.is_active = True  # type: ignore
    await db.commit()

    # 5. Return tree structure
    return await get_user_roles_service(db, user_id, response_format="tree")


@router.post(
    "/batch",
    response_model=UserRolesResponse,
    summary="Batch assign roles with two-tier authorization",
    description="Super admins can assign any role to any OP. "
    "OP admins can assign roles only for OPs they administer. "
    "Automatically includes children OPs with same role if SIREN matches.",
    responses={
        200: {"description": "User attached to organizations with assigned roles"},
        400: {
            "description": "Invalid request (empty role choices, invalid SIREN format)"
        },
        404: {"description": "User or organisme public not found"},
        422: {
            "description": "Validation error - trying to assign roles for OPs not administered by current user"
        },
    },
)
async def batch_attach_user_to_ops(
    user_id: UUID = Query(..., alias="userId", description="User UUID to attach roles"),
    payload: UserRoleBatchUpdate = Body(...),
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> UserRolesResponse:
    """
    ### Description
    Batch assign roles with two-tier authorization:
    - **Super admin**: Can assign any role for any OP
    - **OP admin**: Can assign roles ONLY for OPs where they are admin

    ### Authorization Tiers:
    **Tier 1 - Super Admin:**
    - Full control over all OPs
    - Can assign any role to any OP
    - No restrictions

    **Tier 2 - OP Admin (Scoped):**
    - Can only assign roles for OPs they administer
    - Must have admin role for each OP in request
    - Receives 422 if trying to assign for non-administered OPs

    ### SIREN Matching:
    - If user.proconnect_siret matches OP.siren
    - Children OPs automatically receive SAME role as parent

    Args:
    - **user_id**: UUID - User ID to attach roles (query param)
    - **payload**: UserRoleBatchUpdate - Role choices per OP

    Returns:
    - **UserRolesResponse**: Tree structure of OPs with assigned roles

    Raises:
    - **400**: Invalid request (empty choices, invalid SIREN)
    - **404**: User or OP not found
    - **422**: Validation error (trying to assign for non-administered OPs)
    """
    # 1. Two-tier authorization validation
    await validate_batch_authorization(current_user, payload.role_choices)

    # 2. Attach user with role choices (batch admin operation)
    await attach_user_to_ops_batch(db, user_id, payload.role_choices)

    # 3. Return tree structure
    return await get_user_roles_service(db, user_id, response_format="tree")
