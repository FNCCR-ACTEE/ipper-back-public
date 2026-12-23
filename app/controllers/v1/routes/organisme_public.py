import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.organisme_public import OrganismePublicNotFoundError
from app.schemas.organisme_public import (
    OrganismePublicEquipeMembreResponse,
    OrganismePublicEquipeResponse,
    OrganismePublicExternalVerificationResponse,
    OrganismePublicRecursiveChildrenResponse,
    OrganismePublicSearchParams,
    OrganismePublicSimple,
    OrganismePublicSirenVerificationBatchResponse,
    OrganismePublicSirenVerificationRequest,
    OrganismePublicWithChildrenResponse,
)
from app.schemas.user import UserResponse
from app.services import partner_permission
from app.services.authorization import authorize
from app.services.organisme_public import (
    get_op_by_siren,
    resolve_siren_entity_type,
    retrieve_op_by_siren_with_all_descendants,
    retrieve_op_by_siren_with_children,
    search_ops,
    verify_sirens_batch,
)
from app.services.user_role import get_active_team_by_op_id


logger = logging.getLogger(__name__)


# Protected router (authentication required)
router = APIRouter(
    prefix="/organismes-publics", dependencies=[Depends(current_user_dependency)]
)


@router.get(
    "/verify/{siren}",
    response_model=OrganismePublicExternalVerificationResponse,
    summary="Verify SIREN and determine entity type",
    description="Verifies a SIREN number and determines if it's a known OP in database, "
    "a public OP from external API, a private entity, or not found. "
    "Requires authentication (user must be logged in via ProConnect).",
    responses={
        200: {
            "description": "SIREN verification completed successfully",
            "content": {
                "application/json": {
                    "examples": {
                        "known_op": {
                            "summary": "OP exists in IPPER database",
                            "value": {
                                "status": "known_op",
                                "opName": "Métropole du Grand Paris",
                                "type": "public",
                                "source": "database",
                                "siren": "200054781",
                            },
                        },
                        "public_op_external": {
                            "summary": "Public OP found via external API",
                            "value": {
                                "status": "public_op_external",
                                "opName": "MINISTERE DE LA TRANSITION ECOLOGIQUE, DE LA BIODIVERSITE ET DES NEGOCIATIONS INTERNATIONALES SUR LE CLIMAT ET LA NATURE",
                                "type": "public",
                                "source": "external_api",
                                "siren": "110068012",
                            },
                        },
                        "private_entity": {
                            "summary": "Private entity detected",
                            "value": {
                                "status": "private_entity",
                                "opName": "CAPGEMINI TECHNOLOGY SERVICES",
                                "type": "private",
                                "source": "external_api",
                                "siren": "479766842",
                            },
                        },
                        "not_found": {
                            "summary": "SIREN not found anywhere",
                            "value": {
                                "status": "not_found",
                                "opName": "",
                                "type": None,
                                "source": "external_api",
                                "siren": "999999999",
                            },
                        },
                    }
                }
            },
        },
        422: {"description": "Validation error - SIREN parameter is required"},
        503: {"description": "External API unavailable"},
    },
)
async def get_organisme_public_entity_type(
    siren: str,
    db: AsyncSession = Depends(get_db),
) -> OrganismePublicExternalVerificationResponse:
    """
    Verify SIREN and determine entity type (public OP vs private entity).

    This endpoint checks:
    1. If OP exists in IPPER database → status='known_op', source='database'
    2. If not in DB, queries external API (API Recherche Entreprises):
       - Public entity → status='public_op_external', source='external_api'
       - Private entity → status='private_entity', source='external_api'
       - Not found → status='not_found', source='external_api'
    3. If external API fails → raises 503 Service Unavailable

    Used during first connection flow to determine user access permissions.
    """
    # Resolution cascade lives in the service so the login flow can reuse it.
    try:
        return await resolve_siren_entity_type(db, siren)
    except Exception:
        logger.exception(f"External API lookup failed for SIREN {siren}")

        raise HTTPException(
            status_code=503, detail="External verification service unavailable"
        )


@router.post(
    "/verify",
    response_model=OrganismePublicSirenVerificationBatchResponse,
    summary="Verify a list of OP SIRENs against the IPPER database",
    description="Tells, for each submitted SIREN and in the order received, whether "
    "it matches an organisme public known to IPPER. Database only: the API "
    "Recherche Entreprises is never called (use GET /verify/{siren} for that). "
    "Spaces, dashes and dots are removed before validation. Always answers 200 "
    "when the list itself is valid, even if some or all SIRENs are in error. "
    "Requires authentication.",
    responses={
        200: {
            "description": "One result per submitted SIREN, in the same order",
            "content": {
                "application/json": {
                    "examples": {
                        "all_found": {
                            "summary": "Every SIREN is a known OP",
                            "value": {
                                "results": [
                                    {
                                        "input": "200054781",
                                        "siren": "200054781",
                                        "status": "found",
                                        "op": {
                                            "siren": "200054781",
                                            "nom": "Métropole du Grand Paris",
                                            "typeOp": "metro",
                                        },
                                        "error": None,
                                    }
                                ],
                                "summary": {"total": 1, "found": 1, "errors": 0},
                            },
                        },
                        "mixed": {
                            "summary": "Known OP, duplicate, invalid format, unknown",
                            "value": {
                                "results": [
                                    {
                                        "input": "200054781",
                                        "siren": "200054781",
                                        "status": "found",
                                        "op": {
                                            "siren": "200054781",
                                            "nom": "Métropole du Grand Paris",
                                            "typeOp": "metro",
                                        },
                                        "error": None,
                                    },
                                    {
                                        "input": "200 054 781",
                                        "siren": "200054781",
                                        "status": "error",
                                        "op": None,
                                        "error": {
                                            "code": "duplicate",
                                            "message": "SIREN déjà présent dans la liste",
                                        },
                                    },
                                    {
                                        "input": "12345",
                                        "siren": None,
                                        "status": "error",
                                        "op": None,
                                        "error": {
                                            "code": "invalid_format",
                                            "message": "Le SIREN doit contenir 9 chiffres",
                                        },
                                    },
                                    {
                                        "input": "999999999",
                                        "siren": "999999999",
                                        "status": "error",
                                        "op": None,
                                        "error": {
                                            "code": "not_found",
                                            "message": "OP inconnu dans IPPER",
                                        },
                                    },
                                ],
                                "summary": {"total": 4, "found": 1, "errors": 3},
                            },
                        },
                    }
                }
            },
        },
        401: {"description": "Not authenticated"},
        422: {
            "description": "Invalid list: empty, more than 500 SIRENs, "
            "or items that are not strings",
        },
    },
)
async def verify_organismes_publics_sirens(
    payload: OrganismePublicSirenVerificationRequest,
    db: AsyncSession = Depends(get_db),
) -> OrganismePublicSirenVerificationBatchResponse:
    """Verify a list of SIRENs against the organisme_public table."""
    return await verify_sirens_batch(db, payload.sirens)


@router.get(
    "/search",
    response_model=list[OrganismePublicSimple],
    summary="Search organismes publics by name or SIREN (super admin)",
    description="Partial, case-insensitive search on the name, or on the start of "
    "the SIREN. Exact SIREN matches come first, then names alphabetically. "
    "Used by the back-office to pick the OPs covered by an internal API key. "
    "Returns an empty list when nothing matches.",
    responses={
        200: {
            "description": "Matching organismes publics (possibly empty)",
            "content": {
                "application/json": {
                    "examples": {
                        "par_nom": {
                            "summary": "q=vincennes",
                            "value": [
                                {
                                    "id": "219400801",
                                    "nom": "Vincennes",
                                    "typeOp": "commune",
                                    "siren": "219400801",
                                }
                            ],
                        },
                        "par_siren": {
                            "summary": "q=2194 (début de SIREN)",
                            "value": [
                                {
                                    "id": "219400801",
                                    "nom": "Vincennes",
                                    "typeOp": "commune",
                                    "siren": "219400801",
                                },
                                {
                                    "id": "219400819",
                                    "nom": "Vitry-sur-Seine",
                                    "typeOp": "commune",
                                    "siren": "219400819",
                                },
                            ],
                        },
                        "aucun": {"summary": "Aucun résultat", "value": []},
                    }
                }
            },
        },
        403: {"description": "Not a super admin"},
    },
)
async def list_matching_organismes_publics(
    params: Annotated[OrganismePublicSearchParams, Query()],
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> list[OrganismePublicSimple]:
    partner_permission.assert_super_admin(current_user)
    return await search_ops(db, params.q, params.limit)


@router.get(
    "/{siren}",
    response_model=OrganismePublicWithChildrenResponse,
    summary="Get organisme public by SIREN with direct children",
    description="Retrieves an organisme public by its SIREN (9-digit unique identifier). "
    "Returns the OP with its direct children always included in the response. "
    "Use /tree endpoint to get the complete recursive hierarchy. ",
    responses={
        200: {
            "description": "Organisme public with direct children returned successfully"
        },
        404: {"description": "Organisme public not found"},
    },
)
async def get_organisme_public_by_siren(
    siren: str,
    db: AsyncSession = Depends(get_db),
) -> OrganismePublicWithChildrenResponse:
    op = await get_op_by_siren(db, siren)
    if not op:
        raise OrganismePublicNotFoundError(op_id=siren)
    return await retrieve_op_by_siren_with_children(db, op.id)


@router.get(
    "/{siren}/tree",
    response_model=OrganismePublicRecursiveChildrenResponse,
    summary="Get organisme public complete hierarchy tree",
    description="Retrieves an organisme public with ALL its descendants in a recursive tree structure. "
    "Returns the complete hierarchy containing the requested OP and all its descendants "
    "(children, grandchildren, etc.) down to the leaves. "
    "Use this endpoint to get the full organizational hierarchy of a public organization. ",
    responses={
        200: {"description": "Complete OP hierarchy tree returned successfully"},
        404: {"description": "Organisme public not found"},
    },
)
async def get_organisme_public_tree(
    siren: str,
    db: AsyncSession = Depends(get_db),
) -> OrganismePublicRecursiveChildrenResponse:
    op = await get_op_by_siren(db, siren)
    if not op:
        raise OrganismePublicNotFoundError(op_id=siren)
    return await retrieve_op_by_siren_with_all_descendants(db, op.id)


@router.get(
    "/{op_id}/equipe",
    response_model=OrganismePublicEquipeResponse,
    summary="Get the team of an organisme public",
    description="Returns every active user holding a direct role on the OP "
    "(roles inherited from a parent OP excluded) with their first name, last "
    "name and whether they are a direct administrator of the OP, plus the "
    "number of users and of administrators. Not paginated. Readable by every "
    "user holding a role on the OP.",
    responses={
        200: {"description": "Team of the organisme public"},
        404: {"description": "Organisme public not found"},
    },
)
async def get_organisme_public_equipe(
    op_id: str,
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.sites_batiments,
        op_from="path:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> OrganismePublicEquipeResponse:
    """Get the team of an OP."""
    members = await get_active_team_by_op_id(db, op_id)
    items = [
        OrganismePublicEquipeMembreResponse(prenom=prenom, nom=nom, is_admin=is_admin)
        for prenom, nom, is_admin in members
    ]
    return OrganismePublicEquipeResponse(
        items=items,
        total=len(items),
        admin_count=sum(item.is_admin for item in items),
    )
