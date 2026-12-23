"""Routes for managing child-OP perimeter change declarations."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, File, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.core.constants import DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.email import EmailNotQueuedError
from app.ressources.string import NOTIFICATION_ADMINS_MISE_EN_FILE_IMPOSSIBLE
from app.schemas.declaration_op_enfant import (
    DeclarationOpEnfantControleFichierResponse,
    DeclarationOpEnfantCreate,
    DeclarationOpEnfantNotificationAdminsResponse,
    DeclarationOpEnfantResponse,
    DeclarationOpEnfantStatusResponse,
    DeclarationOpEnfantVerificationDetailResponse,
    DeclarationOpEnfantVerificationListParams,
    DeclarationOpEnfantVerificationListResponse,
)
from app.schemas.user import UserResponse
from app.services.authorization import authorize, authorize_authenticated
from app.services.declaration_op_enfant import (
    create_declaration,
    get_declaration_status,
    get_paginated_verifications,
    get_verification_detail,
    notify_admins_declaration_missing,
    verifier_declaration,
)
from app.services.declaration_op_enfant_fichier import (
    validate_file_extension_or_raise,
    validate_file_size_or_raise,
    validate_siren_file,
)
from app.services.organisme_public import get_op_by_siren_or_raise404


router = APIRouter(
    prefix="/declarations-op-enfants",
    dependencies=[Depends(current_user_dependency)],
)


@router.post(
    "",
    response_model=DeclarationOpEnfantResponse,
    status_code=201,
    summary="Create a child-OP perimeter change declaration",
    description=(
        "An administrator of the OP (or an IPPER global admin) declares a target "
        "list of child OPs for the OP (write on `gestion_mandats`). The current "
        "children are captured server-side.\n\n"
        "Whatever the `source` (`banatic`, default: the proposed list confirmed as "
        "is; `import_utilisateur`: the SIRENs retained by `POST "
        "/declarations-op-enfants/{op_id}/controle-fichier`), the declared list "
        "**replaces the whole perimeter of the OP** (`organisme_public_parents`) "
        "immediately, without team review: the declaration is recorded `accepted` "
        "and processed by the declarant, the inherited roles of the users on the "
        "former and new children are recomputed and the favorites on OPs that "
        "became inaccessible are removed, all in the same transaction. Only the "
        "SIRENs known in the database are kept; the former children leave the "
        "perimeter but their data is untouched. A list that keeps no known "
        "collectivité is refused (422): a declaration cannot empty the perimeter. "
        "A list holding an ancestor of the OP (its parent, grand-parent...) is "
        "refused as a whole (422): it would create a cycle in the hierarchy. "
        "Declarations are repeatable (no 409).\n\n"
        "Every declaration is also recorded as a **verification request** for the "
        "CSM (`verificationStatus = a_verifier`), even when the perimeter did not "
        "change, and the support address is notified by email. Access to the new "
        "children is granted immediately, the check happens afterwards (IS-2016, "
        "IS-1625)."
    ),
    responses={
        201: {"description": "Declaration created and perimeter applied"},
        404: {"description": "Organisme public not found"},
        422: {
            "description": "Invalid SIREN, empty or self-referential target list, "
            "declared list with no known collectivité, list holding an "
            "ancestor of the OP, or OP not accessible"
        },
    },
)
async def create_declaration_op_enfant(
    payload: DeclarationOpEnfantCreate = Body(...),
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.gestion_mandats,
        op_from="body:op_id:OrganismePublic",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DeclarationOpEnfantResponse:
    """Create a declaration for the current user's OP and apply it to the perimeter."""
    return await create_declaration(db=db, current_user=current_user, payload=payload)


@router.get(
    "/verifications",
    response_model=DeclarationOpEnfantVerificationListResponse,
    summary="List perimeter verification requests (back-office, paginated)",
    description=(
        "Back-office queue of the perimeter declarations to check (IS-2016), "
        "reserved to IPPER global admins. A request is a declaration made by an "
        "OP member in their flow (Banatic confirmation or import): the perimeter "
        "is already applied, the CSM checks it afterwards. The back-office "
        "imports (`source=import_ipper_hors_plateforme`) are listed too, "
        "already `verifie` by the admin who imported them. Supports a "
        "`verificationStatus` filter (`a_verifier` / `verifie`) and sorting by "
        "confirmation date. The response also carries `counts`: the number of "
        "requests per status over the whole queue, ignoring the filter. Both the "
        "`verifie` filter and `counts.verifie` include the back-office imports; "
        "`source` tells them apart from the requests checked by a CSM."
    ),
    responses={
        200: {"description": "Paginated queue with global per-status counts"},
        403: {"description": "Access denied - must be an IPPER global admin"},
    },
)
async def list_declaration_op_enfant_verifications(
    params: Annotated[DeclarationOpEnfantVerificationListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.administration,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> DeclarationOpEnfantVerificationListResponse:
    """Paginated back-office queue of perimeter verification requests."""
    return await get_paginated_verifications(db=db, params=params)


@router.get(
    "/verifications/{declaration_id}",
    response_model=DeclarationOpEnfantVerificationDetailResponse,
    summary="Get one perimeter verification request",
    description=(
        "Detail of a verification request: the OP parent, who confirmed and when, "
        "and the confirmed children (`enfants`, SIREN + name) next to the "
        "perimeter they replaced (`enfantsActuels`). For a back-office import "
        "it also carries `expediteur`, `commentaire` and `fichierNom`. "
        "Reserved to IPPER global admins. A declaration with nothing to verify "
        "is not found (404)."
    ),
    responses={
        200: {"description": "Verification request detail"},
        403: {"description": "Access denied - must be an IPPER global admin"},
        404: {"description": "Verification request not found"},
    },
)
async def get_declaration_op_enfant_verification(
    declaration_id: UUID,
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.administration,
        op_from="global",
    ),
    db: AsyncSession = Depends(get_db),
) -> DeclarationOpEnfantVerificationDetailResponse:
    """Detail of one verification request with its children names."""
    return await get_verification_detail(db=db, declaration_id=declaration_id)


@router.post(
    "/verifications/{declaration_id}/verifier",
    response_model=DeclarationOpEnfantVerificationDetailResponse,
    summary="Mark a perimeter verification request as verified",
    description=(
        "Records the acting CSM and the date, and moves the request to "
        "`verifie`. Reserved to IPPER global admins. The perimeter was already "
        "replaced at declaration time and is not touched."
    ),
    responses={
        200: {"description": "Request marked as verified"},
        400: {"description": "Request already verified"},
        403: {"description": "Access denied - must be an IPPER global admin"},
        404: {"description": "Verification request not found"},
    },
)
async def verify_declaration_op_enfant(
    declaration_id: UUID,
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.administration,
        op_from="global",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DeclarationOpEnfantVerificationDetailResponse:
    """Mark a verification request as verified by the current global admin."""
    return await verifier_declaration(
        db=db, declaration_id=declaration_id, admin_user=current_user
    )


@router.get(
    "/{op_id}/status",
    response_model=DeclarationOpEnfantStatusResponse,
    summary="Get the declaration status and administrators of an OP",
    description="Returns whether the member collectivities of the OP have been "
    "declared (with their count, list, last update date and author once "
    "declared), whether the current user is an administrator of the OP (direct "
    "or inherited), and the direct administrators of the OP (those inherited "
    "from a parent OP are left out). Readable by every member of the OP.",
    responses={
        200: {"description": "Declaration status"},
        404: {"description": "Organisme public not found"},
    },
)
async def get_declaration_op_enfant_status(
    op_id: str,
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="path:op_id:OrganismePublic",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DeclarationOpEnfantStatusResponse:
    """Get the declaration status and the administrators of an OP."""
    return await get_declaration_status(db=db, op_id=op_id, current_user=current_user)


@router.post(
    "/{op_id}/notify-admins",
    response_model=DeclarationOpEnfantNotificationAdminsResponse,
    status_code=202,
    summary="Ask the administrators of an OP to declare its member collectivities",
    description=(
        "Queues one email per direct administrator of the OP on the worker (those "
        "inherited from a parent OP are not notified), naming the "
        "member who asks and the OP, with a link to the declaration flow (through "
        "the login when needed). Only available while the member "
        "collectivities are not declared and the OP has at least one direct "
        "administrator. No limit: each call sends the emails again. Open to "
        "every member of the OP."
    ),
    responses={
        202: {
            "description": "Notifications queued; `queued < total` means the "
            "queue refused some of them"
        },
        404: {"description": "Organisme public not found"},
        409: {
            "description": "Nothing to declare (collectivities already declared, "
            "or OP without member collectivities), or OP without direct "
            "administrator"
        },
        503: {"description": "Queue unavailable: no notification was queued"},
    },
)
async def create_admins_notification(
    op_id: str,
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="path:op_id:OrganismePublic",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> DeclarationOpEnfantNotificationAdminsResponse:
    """Email the administrators of an OP whose collectivities are not declared."""
    op = await get_op_by_siren_or_raise404(db, op_id)
    result = await notify_admins_declaration_missing(
        db=db, op=op, current_user=current_user
    )
    if not result.queued:
        raise EmailNotQueuedError(NOTIFICATION_ADMINS_MISE_EN_FILE_IMPOSSIBLE)
    return result


@router.post(
    "/{op_id}/controle-fichier",
    response_model=DeclarationOpEnfantControleFichierResponse,
    status_code=200,
    summary="Validate a SIREN file for the child-OP perimeter",
    description=(
        "Reads column A of a `.csv` or `.xlsx` file (1 Mo max) listing the SIREN "
        "of the collectivités the OP wants in its perimeter, and classifies each "
        "line as retained (known collectivité) or ignored with a reason: "
        "`format_incorrect` (not exactly 9 digits), `introuvable` (no known "
        "collectivité with this SIREN) or `op_parent` (the OP itself or one of its "
        "ancestors, which can never be its child).\n\n"
        "The first non-empty row is skipped when it contains letters (a header such "
        "as `SIREN`), empty "
        "rows are skipped, spaces inside a SIREN are tolerated (`200 000 158`) and "
        "a SIREN present several times is retained once and listed in `doublons`. "
        "Only the first worksheet of an `.xlsx` is read; type SIRENs as text so "
        "leading zeros are kept.\n\n"
        "**Nothing is persisted**: the retained SIRENs are submitted later through "
        "`POST /declarations-op-enfants`. Reserved, like that route, to the "
        "administrators of the OP and the IPPER global admins."
    ),
    responses={
        200: {"description": "Check result: retained / ignored lines and duplicates"},
        404: {"description": "Organisme public not found or not accessible"},
        413: {
            "description": (
                "File too large (max 1 Mo, or .xlsx declaring more than 20 Mo "
                "once decompressed)"
            )
        },
        415: {"description": "Unsupported file format (.csv or .xlsx expected)"},
        422: {"description": "Missing `file` field, or unreadable file"},
    },
)
async def validate_declaration_op_enfant_fichier(
    op_id: str,
    file: Annotated[
        UploadFile, File(description="Fichier .csv ou .xlsx, SIREN en colonne A")
    ],
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.gestion_mandats,
        op_from="path:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> DeclarationOpEnfantControleFichierResponse:
    """Check an uploaded SIREN file for the OP's perimeter, without saving."""
    # Reject the format before reading anything, then read at most MAX + 1 bytes
    # so an oversized upload is detected without buffering it entirely.
    validate_file_extension_or_raise(file.filename)
    content = await file.read(DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS + 1)
    validate_file_size_or_raise(len(content))
    return await validate_siren_file(
        db=db, op_id=op_id, filename=file.filename, content=content
    )
