"""Routes for managing data-collection consents (Enedis and GRDF)."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.models.consentement_collecte import ConsentementCollecte
from app.schemas.consentement import (
    ConsentementBandeauParams,
    ConsentementBandeauResponse,
    ConsentementCollecteCreate,
    ConsentementCollecteCreateParams,
    ConsentementCollecteListParams,
    ConsentementCollecteListResponse,
    ConsentementCollecteResponse,
    ConsentementRevocationRequest,
)
from app.schemas.session import RequestMetadata
from app.schemas.user import UserResponse
from app.services.authorization import (
    authorize,
    authorize_authenticated,
    load_and_authorize,
)
from app.services.consentement import (
    create_consentement,
    get_bandeau_consentement,
    list_consentements as list_consentements_service,
    revoke_consentement,
)
from app.services.grdf_preuve import generer_preuve
from app.utils.session import extract_request_metadata


router = APIRouter(
    prefix="/consentements",
    dependencies=[Depends(current_user_dependency)],
)


@router.post(
    "/collecte",
    response_model=ConsentementCollecteResponse,
    status_code=201,
    summary="Grant data-collection consent for an organisme public",
    description=(
        "Creates an active consent for the given OP and provider "
        "(passed as `?provider=enedis` or `?provider=grdf`). The caller must "
        "have write permission on the OP. Both checkboxes in the request body "
        "must be true — Pydantic rejects the request with 422 otherwise. "
        "The `titulaire` block (contract holder, end of validity, consent text "
        "version) is required for `provider=grdf` (422 if missing). Its "
        "`dateFin` is mandatory and chosen by the holder, with no maximum "
        "duration (422 if missing or not after today); the consent starts "
        "today and every access right declared under it ends at `dateFin`. The "
        "caller's IP and user-agent are stored as the proof trace of the "
        "grant, and a GRDF consent keeps a frozen snapshot of what was "
        "granted (signer, holder, meters, period). Returns 409 if an active consent already exists for this "
        "(OP, provider) pair."
    ),
    responses={
        201: {"description": "Consent granted"},
        403: {"description": "Caller has no access to this OP"},
        404: {"description": "Organisme public not found"},
        409: {
            "description": "An active consent already exists for this (OP, provider)"
        },
        422: {
            "description": (
                "Missing/invalid provider, at least one checkbox is not ticked, "
                "missing/invalid `titulaire` block for GRDF, or `dateFin` "
                "missing or not after today"
            )
        },
    },
)
async def create_consentement_endpoint(
    query: Annotated[ConsentementCollecteCreateParams, Query()],
    payload: ConsentementCollecteCreate = Body(...),
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.gestion_mandats,
        op_from="body:op_id:OrganismePublic",
    ),
    current_user: UserResponse = authorize_authenticated(),
    metadata: RequestMetadata = Depends(extract_request_metadata),
    db: AsyncSession = Depends(get_db),
) -> ConsentementCollecteResponse:
    """Grant data-collection consent for the given (organisme public, provider).

    Provider is read from the query string. The body is validated by Pydantic
    (both checkboxes must be true, holder block well-formed); the service
    requires the holder block for GRDF and records the request metadata as
    the proof trace.
    """
    return await create_consentement(
        db=db,
        op_id=payload.op_id,
        granted_by_id=current_user.id,
        provider=query.provider,
        titulaire=payload.titulaire,
        metadata=metadata,
    )


@router.get(
    "/bandeau",
    response_model=ConsentementBandeauResponse,
    summary="Electricity-consent banner status for the current user on an OP",
    description=(
        "Everything the front needs to show the right electricity-consent "
        "banner to the caller for the given `opId`: whether an Enedis consent "
        "is active, whether the caller can grant it, whether the OP has at "
        "least one active admin and their emails, and the resulting variant. "
        "Open to every member of the OP (any role), unlike the consent listing."
    ),
    responses={
        200: {"description": "Banner status returned"},
        422: {
            "description": "Missing or malformed opId, unknown OP, or caller "
            "without any role on it (the two last cases share the same answer)"
        },
    },
)
async def get_consentement_bandeau(
    query: Annotated[ConsentementBandeauParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:op_id:OrganismePublic",
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> ConsentementBandeauResponse:
    """Return the banner variant and its inputs for the caller on this OP."""
    return await get_bandeau_consentement(db, current_user, query.op_id)


@router.get(
    "/collecte",
    response_model=ConsentementCollecteListResponse,
    summary="List data-collection consents (admin)",
    description=(
        "Lists every consent row (active, revoked and expired) from oldest to most "
        "recent. Accessible only to super-admins. Optionally filtered by "
        "`opId` and/or `provider`; when no filter is set, both Enedis and "
        "GRDF consents are returned. A GRDF consent carries its contract "
        "holder and its validity period (`dateDebut`, `dateFin`)."
    ),
    responses={
        200: {"description": "Consents returned"},
        403: {"description": "Access denied - superadmin required"},
        422: {"description": "Invalid provider value"},
    },
)
async def list_consentements(
    query: Annotated[ConsentementCollecteListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.gestion_mandats,
        op_from="query:op_id:OrganismePublic|global",
    ),
    db: AsyncSession = Depends(get_db),
) -> ConsentementCollecteListResponse:
    """Return the consent history, optionally filtered by op_id and/or provider."""
    items = await list_consentements_service(
        db=db, op_id=query.op_id, provider=query.provider
    )
    return ConsentementCollecteListResponse(items=items, total=len(items))


@router.post(
    "/collecte/{consentement_id}/revoke",
    response_model=ConsentementCollecteResponse,
    summary="Revoke a data-collection consent",
    description=(
        "Revokes an existing active consent (Enedis or GRDF — the provider is "
        "carried on the consent row itself). Triggered by an admin in response "
        "to a revocation email. The body must carry the id of the user who "
        "requested the revocation; that user must belong to the consent's "
        "organisme public."
    ),
    responses={
        200: {"description": "Consent revoked"},
        403: {"description": "Access denied"},
        404: {"description": "Consent not found"},
        409: {"description": "Consent has already been revoked or has expired"},
        422: {
            "description": (
                "Revoke requestor does not belong to the same OP as the consent, or references an unknown user"
            )
        },
    },
)
async def revoke_consentement_endpoint(
    payload: ConsentementRevocationRequest = Body(...),
    consentement: ConsentementCollecte = Depends(
        load_and_authorize(
            "consentement_id",
            ConsentementCollecte,
            PermissionEnum.delete,
            ModuleEnum.gestion_mandats,
        )
    ),
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> ConsentementCollecteResponse:
    """Revoke a data-collection consent (admin of the OP or platform admin).

    The consent is identified by its globally-unique UUID, which already
    pinpoints the provider via the row itself — no need to repeat it in the
    URL.
    """
    return await revoke_consentement(
        db=db,
        consentement_id=consentement.id,
        revoked_by_id=current_user.id,
        revoke_requested_by_id=payload.revoke_requested_by_id,
    )


@router.get(
    "/collecte/{consentement_id}/grdf/preuve",
    response_class=Response,
    summary="Download the proof document of a GRDF consent",
    description=(
        "Returns the PDF proof of a GRDF consent: the consent form of the "
        "GRDF ADICT contract filled with what was granted (holder, meters and "
        "their postal codes, period, data perimeter), followed by the trace of "
        "the electronic consent (signer, date and time, IP, ticked boxes, text "
        "version). The document is generated on each call from the snapshot "
        "frozen when the consent was granted: later changes of the organisme "
        "public or of the signer do not alter it. Meters declared to GRDF "
        "after the signature are listed apart with their declaration date."
    ),
    responses={
        200: {
            "description": "PDF proof document",
            "content": {"application/pdf": {}},
        },
        403: {"description": "Access denied"},
        404: {
            "description": (
                "Consent not found, or consent without a proof (Enedis consent, "
                "GRDF consent granted before the proof was recorded)"
            )
        },
    },
)
async def get_grdf_preuve_endpoint(
    consentement: ConsentementCollecte = Depends(
        load_and_authorize(
            "consentement_id",
            ConsentementCollecte,
            PermissionEnum.read,
            ModuleEnum.gestion_mandats,
        )
    ),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Serve the proof of a GRDF consent as a PDF attachment."""
    pdf = await generer_preuve(db, consentement)
    filename = f"consentement-grdf-{consentement.id}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
