"""Service for organisme public creation requests (IS-1786, IS-1810, IS-1811).

Replaces the historical "mailto support" circuit: a user whose public SIREN is
not referenced submits a request, an IPPER global admin reviews it from the
back-office queue and, on acceptance, the ``organisme_public`` row is created
with ``source = demande_utilisateur``.

The SIREN and the organisme name of a request are never client-supplied: they
come from the authenticated user's ProConnect context (``proconnect_siret``
and the ``api_entreprise_nom`` snapshot taken at login), see IS-1810.

Follow-ups (out of scope here): requester notification on decision, audit
entry for the OP creation.
"""

from datetime import UTC, datetime
import logging
from uuid import UUID

from sqlalchemy import Select, asc, desc, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.enums.demande_creation_op_source import DemandeCreationOpSourceEnum
from app.enums.demande_creation_op_state import DemandeCreationOpStateEnum
from app.enums.demande_creation_op_status import DemandeCreationOpStatusEnum
from app.enums.organisme_public_source import OrganismePublicSourceEnum
from app.enums.type_op import TypeOpEnum
from app.exceptions.demande_creation_op import (
    DemandeCreationOpAlreadyProcessedError,
    DemandeCreationOpDuplicateError,
    DemandeCreationOpNomRequisError,
    DemandeCreationOpNotFoundError,
    DemandeCreationOpSirenIndisponibleError,
)
from app.exceptions.organisme_public import OrganismePublicAlreadyExistsError
from app.models.demande_creation_op import DemandeCreationOp
from app.models.organisme_public import OrganismePublic
from app.schemas.demande_creation_op import (
    DemandeCreationOpCountsResponse,
    DemandeCreationOpListParams,
    DemandeCreationOpListResponse,
    DemandeCreationOpResponse,
    DemandeCreationOpStateResponse,
)
from app.schemas.organisme_public import validate_siren_format
from app.schemas.user import UserResponse

# Module import (not ``from ... import``) so the integration test suite's
# autouse patch of ``lookup_siren_external`` applies to this service too.
from app.services import organisme_public as organisme_public_service


logger = logging.getLogger(__name__)


def _demande_to_response(demande: DemandeCreationOp) -> DemandeCreationOpResponse:
    """Convert a DemandeCreationOp model instance to its response schema."""
    requester = demande.requested_by
    return DemandeCreationOpResponse(
        id=demande.id,
        siren=demande.siren,
        nom=demande.nom,
        source=demande.source,
        status=demande.status,
        requested_by_id=demande.requested_by_id,
        requested_by_email=requester.email if requester else None,
        requested_by_prenom=requester.prenom if requester else None,
        requested_by_nom=requester.nom if requester else None,
        requested_at=demande.created_at,
        processed_by_id=demande.processed_by_id,
        processed_by_email=(
            demande.processed_by_user.email if demande.processed_by_user else None
        ),
        processed_at=demande.processed_at,
        refusal_reason=demande.refusal_reason,
        created_op_id=demande.created_op_id,
    )


def _base_stmt() -> Select:
    """Base select with the relationships needed by the response schema."""
    return select(DemandeCreationOp).options(
        selectinload(DemandeCreationOp.requested_by),
        selectinload(DemandeCreationOp.processed_by_user),
    )


def _siren_from_user(current_user: UserResponse) -> str:
    """SIREN of the current user's organisme, taken from the ProConnect SIRET.

    The SIREN is the first 9 characters of the SIRET. A missing or too short
    SIRET raises a 422 (``DemandeCreationOpSirenIndisponibleError``); a
    malformed one goes through ``validate_siren_format`` and raises the usual
    ``InvalidSirenError`` (422, SIREN_NON_VALIDE).
    """
    siret = (current_user.proconnect_siret or "").strip()
    if len(siret) < 9:
        raise DemandeCreationOpSirenIndisponibleError()
    return validate_siren_format(siret[:9])


async def _get_pending_demande_by_siren(
    db: AsyncSession, siren: str
) -> DemandeCreationOp | None:
    """Return the pending creation request for a SIREN, if any."""
    stmt = select(DemandeCreationOp).where(
        DemandeCreationOp.siren == siren,
        DemandeCreationOp.status == DemandeCreationOpStatusEnum.pending,
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def _get_latest_demande_by_siren(
    db: AsyncSession, siren: str
) -> DemandeCreationOp | None:
    """Return the most recent creation request for a SIREN, whoever asked."""
    stmt = (
        select(DemandeCreationOp)
        .where(DemandeCreationOp.siren == siren)
        .order_by(DemandeCreationOp.created_at.desc(), DemandeCreationOp.id)
        .limit(1)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def _fetch_nom_snapshot(siren: str) -> str | None:
    """Best-effort name lookup from API Recherche Entreprises.

    Any failure (network, unexpected payload) is logged and swallowed: the
    request must be recorded even when the external API is unavailable.
    """
    try:
        external = await organisme_public_service.lookup_siren_external(siren)
    except Exception:
        logger.warning(
            "External SIREN lookup failed for %s; nom snapshot left empty",
            siren,
            exc_info=True,
        )
        return None
    if external is None:
        return None
    return external.nom_complet or None


async def get_demande_creation_op_by_id(
    db: AsyncSession, demande_id: UUID
) -> DemandeCreationOp:
    """Fetch a single creation request with relationships loaded (404 if missing).

    ``populate_existing`` matters when the instance is already in the session:
    with ``expire_on_commit=False`` a previously loaded ``processed_by_user``
    (``None`` while pending) would otherwise stay cached after the accept /
    refuse commit even though ``processed_by_id`` has just been set.
    """
    stmt = (
        _base_stmt()
        .where(DemandeCreationOp.id == demande_id)
        .execution_options(populate_existing=True)
    )
    result = await db.execute(stmt)
    demande = result.scalar_one_or_none()
    if not demande:
        raise DemandeCreationOpNotFoundError(demande_id=demande_id)
    return demande


async def create_demande_creation_op(
    db: AsyncSession,
    current_user: UserResponse,
) -> DemandeCreationOpResponse:
    """Record a pending organisme public creation request for the current user.

    The SIREN is derived from the user's ProConnect SIRET (IS-1810): the
    client never supplies it, so a user cannot request an arbitrary SIREN.

    Validation order:
    1. A usable SIREN on the ProConnect account (422, clear message)
    2. No organisme public already exists with this SIREN (409)
    3. No pending request already exists for this SIREN, any requester (409)

    The ``nom`` is the organisme name captured on the user at login
    (``api_entreprise_nom``), otherwise a best-effort snapshot from API
    Recherche Entreprises (may stay NULL).
    """
    siren = _siren_from_user(current_user)

    if await organisme_public_service.get_op_by_siren(db, siren):
        raise OrganismePublicAlreadyExistsError(siren=siren)

    if await _get_pending_demande_by_siren(db, siren):
        raise DemandeCreationOpDuplicateError(siren=siren)

    nom = current_user.api_entreprise_nom or await _fetch_nom_snapshot(siren)

    demande = DemandeCreationOp(
        siren=siren,
        nom=nom,
        source=DemandeCreationOpSourceEnum.web_service.value,
        status=DemandeCreationOpStatusEnum.pending,
        requested_by_id=current_user.id,
    )
    db.add(demande)
    try:
        await db.commit()
    except IntegrityError:
        # Race on the partial unique index (concurrent request for the SIREN)
        await db.rollback()
        raise DemandeCreationOpDuplicateError(siren=siren) from None

    demande = await get_demande_creation_op_by_id(db, demande.id)
    return _demande_to_response(demande)


async def get_demande_creation_op_state(
    db: AsyncSession,
    current_user: UserResponse,
) -> DemandeCreationOpStateResponse:
    """Referencing state of the current user's organisme public (IS-1811).

    Priority rule: an OP present in ``organisme_public`` wins over any request
    status (that is how an accepted request is surfaced). Otherwise the state
    follows the most recent request for the SIREN, whoever submitted it, and
    ``requested_by_me`` tells the requester from a colleague (IS-1814). The
    requester's identity is never returned.

    The OP check is live (not the ``api_entreprise_statut`` login snapshot) so
    that the next call after an acceptance already sees ``op_referenced``.
    """
    siren = _siren_from_user(current_user)

    op = await organisme_public_service.get_op_by_siren(db, siren)
    if op:
        return DemandeCreationOpStateResponse(
            state=DemandeCreationOpStateEnum.op_referenced,
            siren=siren,
            nom=op.nom,
        )

    demande = await _get_latest_demande_by_siren(db, siren)
    if demande is None or demande.status == DemandeCreationOpStatusEnum.accepted:
        # Accepted but no OP row anymore: the OP was removed since, a new
        # request is possible.
        return DemandeCreationOpStateResponse(
            state=DemandeCreationOpStateEnum.no_request,
            siren=siren,
            nom=current_user.api_entreprise_nom,
        )

    state = (
        DemandeCreationOpStateEnum.pending
        if demande.status == DemandeCreationOpStatusEnum.pending
        else DemandeCreationOpStateEnum.refused
    )
    return DemandeCreationOpStateResponse(
        state=state,
        siren=siren,
        nom=demande.nom or current_user.api_entreprise_nom,
        requested_at=demande.created_at,
        requested_by_me=demande.requested_by_id == current_user.id,
    )


async def get_demandes_creation_op_by_requester(
    db: AsyncSession, user_id: UUID
) -> list[DemandeCreationOpResponse]:
    """All creation requests submitted by a user, most recent first."""
    stmt = (
        _base_stmt()
        .where(DemandeCreationOp.requested_by_id == user_id)
        .order_by(DemandeCreationOp.created_at.desc())
    )
    result = await db.execute(stmt)
    return [_demande_to_response(d) for d in result.scalars().all()]


def _apply_search_filter(stmt: Select, search: str | None) -> Select:
    """Filter on SIREN (spaces/dashes ignored) or organisme name."""
    if search is None:
        return stmt
    term = search.strip()
    if not term:
        return stmt
    siren_term = term.replace(" ", "").replace("-", "")
    return stmt.where(
        or_(
            DemandeCreationOp.siren.ilike(f"%{siren_term}%"),
            DemandeCreationOp.nom.ilike(f"%{term}%"),
        )
    )


async def _get_status_counts(
    db: AsyncSession, stmt: Select
) -> DemandeCreationOpCountsResponse:
    """Per-status conditional aggregation over the given (filtered) statement."""
    sub = stmt.subquery()
    counts_stmt = select(
        func.count()
        .filter(sub.c.status == DemandeCreationOpStatusEnum.pending)
        .label("pending_count"),
        func.count()
        .filter(sub.c.status == DemandeCreationOpStatusEnum.accepted)
        .label("accepted_count"),
        func.count()
        .filter(sub.c.status == DemandeCreationOpStatusEnum.refused)
        .label("refused_count"),
    ).select_from(sub)
    row = (await db.execute(counts_stmt)).one()
    return DemandeCreationOpCountsResponse(
        pending=row.pending_count,
        accepted=row.accepted_count,
        refused=row.refused_count,
    )


async def get_paginated_demandes_creation_ops(
    db: AsyncSession, params: DemandeCreationOpListParams
) -> DemandeCreationOpListResponse:
    """Paginated back-office queue of creation requests.

    Only IPPER global admins reach this listing (route-level permission), so
    there is no OP scoping. ``counts`` covers the whole searched set (all
    pages) and ignores the ``status`` filter.
    """
    stmt = _apply_search_filter(select(DemandeCreationOp), params.search)
    counts = await _get_status_counts(db, stmt)

    if params.status is not None:
        stmt = stmt.where(DemandeCreationOp.status == params.status)

    total = (
        await db.execute(select(func.count()).select_from(stmt.subquery()))
    ).scalar_one()

    dir_fn = asc if params.order_direction == "asc" else desc
    rows_stmt = (
        stmt.options(
            selectinload(DemandeCreationOp.requested_by),
            selectinload(DemandeCreationOp.processed_by_user),
        )
        .order_by(dir_fn(DemandeCreationOp.created_at), DemandeCreationOp.id)
        .offset((params.page - 1) * params.page_size)
        .limit(params.page_size)
    )
    result = await db.execute(rows_stmt)
    demandes = result.scalars().all()

    return DemandeCreationOpListResponse(
        items=[_demande_to_response(d) for d in demandes],
        total=total,
        page=params.page,
        page_size=params.page_size,
        total_pages=(total + params.page_size - 1) // params.page_size,
        counts=counts,
    )


def _ensure_pending(demande: DemandeCreationOp) -> None:
    if demande.status != DemandeCreationOpStatusEnum.pending:
        raise DemandeCreationOpAlreadyProcessedError(
            demande_id=demande.id, status=demande.status
        )


async def accept_demande_creation_op(
    db: AsyncSession,
    demande_id: UUID,
    admin_user: UserResponse,
    type_op: TypeOpEnum,
    nom: str | None = None,
) -> DemandeCreationOpResponse:
    """Accept a pending request: create the organisme public and close the request.

    The OP is created with ``source = demande_utilisateur``. The name is the
    admin's value when given, otherwise the one recorded on the request; if
    neither is available the acceptance is rejected (422) since
    ``organisme_public.nom`` is mandatory. OP insert and request update are
    committed atomically.
    """
    demande = await get_demande_creation_op_by_id(db, demande_id)
    _ensure_pending(demande)
    # Captured before the commit: a rollback expires ``demande`` and reading
    # any of its attributes afterwards would be an implicit IO (500 in async).
    siren = demande.siren

    if await organisme_public_service.get_op_by_siren(db, siren):
        raise OrganismePublicAlreadyExistsError(siren=siren)

    final_nom = (nom or demande.nom or "").strip()
    if not final_nom:
        raise DemandeCreationOpNomRequisError()

    db.add(
        OrganismePublic(
            id=siren,
            nom=final_nom,
            type_op=type_op,
            source=OrganismePublicSourceEnum.demande_utilisateur.value,
        )
    )
    demande.status = DemandeCreationOpStatusEnum.accepted
    demande.processed_by_id = admin_user.id
    demande.processed_at = datetime.now(UTC)
    demande.created_op_id = siren

    try:
        await db.commit()
    except IntegrityError:
        # Race: the OP was created between the existence check and the commit
        await db.rollback()
        raise OrganismePublicAlreadyExistsError(siren=siren) from None

    demande = await get_demande_creation_op_by_id(db, demande_id)
    return _demande_to_response(demande)


async def refuse_demande_creation_op(
    db: AsyncSession,
    demande_id: UUID,
    admin_user: UserResponse,
    refusal_reason: str,
) -> DemandeCreationOpResponse:
    """Refuse a pending request with a mandatory reason."""
    demande = await get_demande_creation_op_by_id(db, demande_id)
    _ensure_pending(demande)

    demande.status = DemandeCreationOpStatusEnum.refused
    demande.refusal_reason = refusal_reason
    demande.processed_by_id = admin_user.id
    demande.processed_at = datetime.now(UTC)
    await db.commit()

    demande = await get_demande_creation_op_by_id(db, demande_id)
    return _demande_to_response(demande)
