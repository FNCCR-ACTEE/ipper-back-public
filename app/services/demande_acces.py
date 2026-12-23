"""Service for managing access requests (demandes d'acces)."""

import asyncio
from datetime import UTC, datetime
import logging
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Select,
    asc,
    desc,
    func,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.status import HTTP_404_NOT_FOUND

from app.constants.email import (
    BREVO_TEMPLATE_DEMANDE_ACCES_CONFIRMATION,
    BREVO_TEMPLATE_DEMANDE_ACCES_NOTIFICATION_CSM,
)
from app.core.constants import FRONT_ADMIN_DEMANDES_AJOUTS_PRIVES_PATH
from app.core.settings import EmailSettings, get_settings
from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.enums.email_queue_result import EmailQueueResultEnum
from app.enums.role import RoleEnum
from app.exceptions.authorization import OrganismeAccessDeniedError
from app.exceptions.cgu import CguNotAcceptedError
from app.exceptions.demande_acces import (
    DemandeAccesAlreadyProcessedError,
    DemandeAccesDuplicateError,
    DemandeAccesNotFoundError,
    DemandeAccesUserAlreadyHasRoleError,
)
from app.models.demande_acces import DemandeAcces
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.schemas.demande_acces import (
    DemandeAccesCountsResponse,
    DemandeAccesItemSchema,
    DemandeAccesListItemResponse,
    DemandeAccesListParams,
    DemandeAccesListResponse,
    DemandeAccesResponse,
    OrganisationType,
)
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleCreate
from app.services.organisme_public import (
    get_op_by_siren_or_raise404,
    is_op_perimeter_confirmed,
    is_user_from_private_org,
)
from app.services.permission import has_global_ipper_access
from app.services.transactional_email import queue_transactional_email
from app.services.user import accept_cgu, get_user_by_id, send_welcome_email
from app.services.user_role import create_user_role, get_user_role_by_user_and_op


logger = logging.getLogger(__name__)


def _demande_to_response(demande: DemandeAcces) -> DemandeAccesResponse:
    """Convert a DemandeAcces model instance to a response schema."""
    return DemandeAccesResponse(
        id=demande.id,
        user_id=demande.user_id,
        op_id=demande.op_id,
        status=demande.status,
        processed_by_id=demande.processed_by_id,
        created_at=demande.created_at,
        updated_at=demande.updated_at,
        contact_prenom=demande.contact_prenom,
        contact_nom=demande.contact_nom,
        contact_email=demande.contact_email,
        justification=demande.justification,
        assigned_role=demande.assigned_role,
        refusal_reason=demande.refusal_reason,
        processed_at=demande.processed_at,
        user_email=demande.user.email if demande.user else None,
        user_nom=demande.user.nom if demande.user else None,
        user_prenom=demande.user.prenom if demande.user else None,
        op_nom=demande.organisme_public.nom if demande.organisme_public else None,
        processed_by_email=(
            demande.processed_by_user.email if demande.processed_by_user else None
        ),
    )


async def create_demandes_acces(
    db: AsyncSession,
    current_user: UserResponse,
    demandes: list[DemandeAccesItemSchema],
    email_settings: EmailSettings,
    cgu_accepted: bool = False,
) -> list[DemandeAccesResponse]:
    """Create access request(s) for the given user and OP(s).

    Validates:
    - CGU acceptance is required (raises CguNotAcceptedError otherwise)
    - Each OP exists
    - No pending request already exists for the same user+OP
    - User doesn't already have a role on the OP

    After creation, queues a notification email to the CSM for each request and,
    when the user belongs to a private organisation, a confirmation email. Both
    leave through the worker and never fail the request.
    """
    # Require CGU acceptance before any demande creation
    if not cgu_accepted:
        raise CguNotAcceptedError()

    user_id = current_user.id
    created = []

    # Load the user once for CGU stamping (and potential status update for
    # private org users later).
    user = await get_user_by_id(user_id=user_id, db=db, error_status=HTTP_404_NOT_FOUND)

    # Stamp CGU acceptance if not already recorded (idempotent)
    if user.cgu_accepted_at is None:
        accept_cgu(user)

    for item in demandes:
        # Validate OP exists
        await get_op_by_siren_or_raise404(db=db, siren=item.op_id)

        # Check no pending request exists
        existing_pending = await _get_pending_demande(db, user_id, item.op_id)
        if existing_pending:
            raise DemandeAccesDuplicateError(user_id=user_id, op_id=item.op_id)

        # Check user doesn't already have a role
        existing_role = await get_user_role_by_user_and_op(
            user_id=user_id, op_id=item.op_id, db=db
        )
        if existing_role:
            raise DemandeAccesUserAlreadyHasRoleError(user_id=user_id, op_id=item.op_id)

        # Create the request
        demande = DemandeAcces(
            user_id=user_id,
            op_id=item.op_id,
            contact_prenom=item.contact_prenom,
            contact_nom=item.contact_nom,
            contact_email=item.contact_email,
            justification=item.justification,
            status=DemandeAccesStatusEnum.pending,
        )
        db.add(demande)

    await db.commit()

    # Reload all created requests with relationships
    for item in demandes:
        demande = await _get_pending_demande(db, user_id, item.op_id)
        if demande:
            created.append(_demande_to_response(demande))

    await asyncio.gather(
        *(_queue_contact_notification_email(email_settings, resp) for resp in created)
    )

    # Send confirmation email if user is from a private organisation
    is_private = await is_user_from_private_org(db, current_user.proconnect_siret)
    if is_private and created:
        # Set user active+pending if they have no existing OP access
        if not current_user.roles:
            user.is_active = True  # type: ignore
            user.is_pending = True  # type: ignore
            await db.commit()

        await _queue_private_user_confirmation_email(current_user, created)

    return created


# Sortable columns of the admin demandes table, keyed by the orderBy query value
# (one entry per table column, IS-1490).
_DEMANDES_ORDER_BY_COLUMNS: dict[str, ColumnElement] = {
    "dateDemande": DemandeAcces.created_at,
    "nom": User.nom,
    "prenom": User.prenom,
    "statut": DemandeAcces.status,
    "roles": DemandeAcces.assigned_role,
    "collectivite": OrganismePublic.nom,
    "siren": DemandeAcces.op_id,
    "email": User.email,
}


def _organisation_type_condition(
    type_organisation: OrganisationType,
) -> ColumnElement[bool]:
    """SQL filter on the requesting user's organisation type.

    Matches ``is_user_from_private_org`` semantics: a user is "private" when
    the first 9 chars of their proconnect_siret do not match any
    organisme_public id (missing/short SIRET => private). The coalesce
    guarantees a non-NULL expression so IN / NOT IN behave correctly for
    users without a SIRET.
    """
    user_siren = func.left(func.coalesce(User.proconnect_siret, ""), 9)
    op_ids = select(OrganismePublic.id)
    if type_organisation == "private":
        return user_siren.not_in(op_ids)
    return user_siren.in_(op_ids)


def _demandes_scope_condition(
    current_user: UserResponse,
) -> ColumnElement[bool] | None:
    """Scope: IPPER global roles see all, OP admins only their OPs."""
    if has_global_ipper_access(current_user):
        return None

    admin_op_ids = [
        key
        for key, role_detail in current_user.roles.items()
        if role_detail.role == RoleEnum.admin and key != "global"
    ]
    return DemandeAcces.op_id.in_(admin_op_ids)


def _demandes_admin_base_stmt() -> Select:
    """Base SELECT for the admin demandes table (joins for search/sort).

    Selects the table columns plus the fiche fields (IS-1491/1494) so the user
    fiche can be served by the same filtered listing.
    """
    return (
        select(
            DemandeAcces.id,
            DemandeAcces.user_id,
            DemandeAcces.created_at,
            DemandeAcces.status,
            DemandeAcces.assigned_role,
            DemandeAcces.op_id,
            DemandeAcces.contact_prenom,
            DemandeAcces.contact_nom,
            DemandeAcces.contact_email,
            DemandeAcces.justification,
            DemandeAcces.refusal_reason,
            DemandeAcces.processed_at,
            User.nom.label("user_nom"),
            User.prenom.label("user_prenom"),
            User.email.label("user_email"),
            OrganismePublic.nom.label("op_nom"),
        )
        .join(User, DemandeAcces.user_id == User.id)
        .join(OrganismePublic, DemandeAcces.op_id == OrganismePublic.id)
    )


def _apply_demandes_list_filters(
    stmt: Select, params: DemandeAccesListParams, *, include_status: bool = True
) -> Select:
    """Apply the admin table filters (status, opId, userId, org type, search).

    ``include_status=False`` builds the filter set shared with the per-status
    counts aggregation: the badge counts must stay comparable across statuses
    even when the table is filtered by status.
    """
    if include_status and params.status is not None:
        stmt = stmt.where(DemandeAcces.status == params.status)
    if params.op_id is not None:
        stmt = stmt.where(DemandeAcces.op_id == params.op_id)
    if params.user_id is not None:
        stmt = stmt.where(DemandeAcces.user_id == params.user_id)
    if params.type_organisation is not None:
        stmt = stmt.where(_organisation_type_condition(params.type_organisation))
    if params.search is not None:
        term = params.search.strip()
        if term:
            # SIREN search ignores spaces/dashes typed by the user
            siren_term = term.replace(" ", "").replace("-", "")
            stmt = stmt.where(
                or_(
                    DemandeAcces.op_id.ilike(f"%{siren_term}%"),
                    OrganismePublic.nom.ilike(f"%{term}%"),
                )
            )
    return stmt


def _demande_row_to_list_item(row) -> DemandeAccesListItemResponse:
    """Convert a row of the admin table query to its list item schema."""
    return DemandeAccesListItemResponse(
        id=row.id,
        user_id=row.user_id,
        date_demande=row.created_at,
        nom=row.user_nom,
        prenom=row.user_prenom,
        statut=row.status,
        role=row.assigned_role,
        collectivite=row.op_nom,
        siren=row.op_id,
        email=row.user_email,
        responsable_prenom=row.contact_prenom,
        responsable_nom=row.contact_nom,
        responsable_email=row.contact_email,
        contexte_mission=row.justification,
        motif_refus=row.refusal_reason,
        date_traitement=row.processed_at,
    )


def _demandes_counts_stmt(stmt: Select) -> Select:
    """Per-status conditional aggregation over a (filtered + scoped) statement.

    Runs on the statement's subquery so the counts cover the whole result set
    regardless of the page/limit applied afterwards.
    """
    sub = stmt.subquery()
    return select(
        func.count()
        .filter(sub.c.status == DemandeAccesStatusEnum.pending)
        .label("pending_count"),
        func.count()
        .filter(sub.c.status == DemandeAccesStatusEnum.accepted)
        .label("accepted_count"),
        func.count()
        .filter(sub.c.status == DemandeAccesStatusEnum.refused)
        .label("refused_count"),
    ).select_from(sub)


async def _get_demandes_status_counts(
    db: AsyncSession, stmt: Select
) -> DemandeAccesCountsResponse:
    """Counts of demandes per status over the given (filtered + scoped) set."""
    row = (await db.execute(_demandes_counts_stmt(stmt))).one()
    return DemandeAccesCountsResponse(
        pending=row.pending_count,
        accepted=row.accepted_count,
        refused=row.refused_count,
    )


async def get_paginated_demandes_acces(
    db: AsyncSession,
    current_user: UserResponse,
    params: DemandeAccesListParams,
) -> DemandeAccesListResponse:
    """Paginated access requests listing for the admin table (IS-1490).

    Super admin sees all requests, OP admin only requests targeting their OPs
    (scope enforced by ``_demandes_scope_condition``, on top of the route-level
    permission check). Supports status filter, search by SIREN / collectivité
    name, filter by requester organisation type (private / public), filter by
    requester (userId) and per-column sorting. One row per demande (a single
    user may have several distinct demandes).

    The response also carries global per-status counts (badges): computed over
    the whole filtered + scoped set (all pages) and ignoring the status filter.
    """
    # Filters shared with the counts aggregation, excluding the status criterion
    stmt = _demandes_admin_base_stmt()
    stmt = _apply_demandes_list_filters(stmt, params, include_status=False)

    scope_condition = _demandes_scope_condition(current_user)
    if scope_condition is not None:
        stmt = stmt.where(scope_condition)

    counts = await _get_demandes_status_counts(db, stmt)

    # Page query: the status filter only affects the rows / pagination total
    if params.status is not None:
        stmt = stmt.where(DemandeAcces.status == params.status)

    # Count query (same filters, no ordering)
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = (await db.execute(count_stmt)).scalar_one()

    # Sorting: whitelisted column + stable tiebreakers
    dir_fn = asc if params.order_direction == "asc" else desc
    sort_column = _DEMANDES_ORDER_BY_COLUMNS[params.order_by]
    rows_stmt = (
        stmt.order_by(dir_fn(sort_column).nullslast())
        .order_by(DemandeAcces.created_at.desc(), DemandeAcces.id)
        .offset((params.page - 1) * params.page_size)
        .limit(params.page_size)
    )
    result = await db.execute(rows_stmt)
    rows = result.all()

    return DemandeAccesListResponse(
        items=[_demande_row_to_list_item(row) for row in rows],
        total=total,
        page=params.page,
        page_size=params.page_size,
        total_pages=(total + params.page_size - 1) // params.page_size,
        counts=counts,
    )


async def get_demande_acces_and_op_id(
    db: AsyncSession, demande_id: UUID
) -> tuple[DemandeAcces, str] | None:
    """Fetch a demande and return (demande, op_id) for authorization checks."""
    stmt = select(DemandeAcces).where(DemandeAcces.id == demande_id)
    result = await db.execute(stmt)
    demande = result.scalar_one_or_none()
    if not demande:
        return None
    return demande, demande.op_id


async def get_demande_acces_by_id(db: AsyncSession, demande_id: UUID) -> DemandeAcces:
    """Fetch a single access request with relationships loaded."""
    stmt = (
        select(DemandeAcces)
        .options(
            selectinload(DemandeAcces.user),
            selectinload(DemandeAcces.organisme_public),
            selectinload(DemandeAcces.processed_by_user),
        )
        .where(DemandeAcces.id == demande_id)
    )
    result = await db.execute(stmt)
    demande = result.scalar_one_or_none()

    if not demande:
        raise DemandeAccesNotFoundError(demande_id=demande_id)

    return demande


async def accept_demande_acces(
    db: AsyncSession,
    demande_id: UUID,
    admin_user: UserResponse,
    role: RoleEnum,
) -> DemandeAccesResponse:
    """Accept an access request: assign role, activate user.

    The decision itself is not emailed immediately: it is picked up by the
    periodic recap task, which batches all processed requests of a user into a
    single digest email. The first accepted request of a private-organisation
    user queues the welcome email as well: it was held back at account
    creation (IS-1761). "First" means the account was still pending or held
    no role yet, which covers an account activated by hand beforehand
    (``activate_pending_user`` sends no email).
    """
    demande = await get_demande_acces_by_id(db, demande_id)

    # Validate status is pending
    if demande.status != DemandeAccesStatusEnum.pending:
        raise DemandeAccesAlreadyProcessedError(
            demande_id=demande_id, status=demande.status
        )

    # Validate authorization: super admin or op_admin for the target OP
    _validate_admin_access(admin_user, demande.op_id)

    # Update demande status: the role chosen by the admin at accept time is
    # persisted on the request (fiche history view + admin table "Rôle(s)").
    demande.status = DemandeAccesStatusEnum.accepted
    demande.assigned_role = role.value
    demande.processed_by_id = admin_user.id
    demande.processed_at = datetime.now(UTC)

    # Read before the role is created: a user without any role is getting
    # their first access.
    user = await get_user_by_id(
        user_id=demande.user_id, db=db, error_status=HTTP_404_NOT_FOUND
    )
    had_no_role = not user.roles

    # Create the user role. It reaches the member collectivities only once
    # the perimeter of the OP is confirmed; otherwise the declaration opens them.
    role_data = UserRoleCreate(op_id=demande.op_id, role=role)
    await create_user_role(
        user_id=demande.user_id,
        role_data=role_data,
        db=db,
        cascade_to_descendants=await is_op_perimeter_confirmed(db, demande.op_id),
    )

    # Activate the user if pending
    was_pending = bool(user.is_pending)
    if was_pending:
        user.is_pending = False  # type: ignore
        user.is_active = True  # type: ignore

    await db.commit()

    # Welcome email on the first access of a private account only: a public
    # agent received it at account creation, and a user who already held a
    # role received it on a previous acceptance. An account activated by hand
    # is no longer pending but has no role yet.
    if (was_pending or had_no_role) and await is_user_from_private_org(
        db, user.proconnect_siret
    ):
        await send_welcome_email(user)

    # Reload the demande with fresh relationships
    demande = await get_demande_acces_by_id(db, demande_id)

    return _demande_to_response(demande)


async def refuse_demande_acces(
    db: AsyncSession,
    demande_id: UUID,
    admin_user: UserResponse,
    refusal_reason: str,
) -> DemandeAccesResponse:
    """Refuse an access request: update status.

    No immediate email is sent: the refusal (with its reason) is included in
    the next recap email built by the periodic recap task.

    Args:
        refusal_reason: Mandatory reason communicated to the user and kept
            for the fiche history view ("motif du refus").
    """
    demande = await get_demande_acces_by_id(db, demande_id)

    # Validate status is pending
    if demande.status != DemandeAccesStatusEnum.pending:
        raise DemandeAccesAlreadyProcessedError(
            demande_id=demande_id, status=demande.status
        )

    # Validate authorization
    _validate_admin_access(admin_user, demande.op_id)

    # Update demande (the schema guarantees a stripped, non-blank reason)
    demande.status = DemandeAccesStatusEnum.refused
    demande.refusal_reason = refusal_reason
    demande.processed_by_id = admin_user.id
    demande.processed_at = datetime.now(UTC)

    await db.commit()

    # Reload with fresh relationships
    demande = await get_demande_acces_by_id(db, demande_id)

    return _demande_to_response(demande)


async def get_user_demandes_acces(
    db: AsyncSession, user_id: UUID
) -> list[DemandeAccesResponse]:
    """Get all access requests for a specific user."""
    stmt = (
        select(DemandeAcces)
        .options(
            selectinload(DemandeAcces.user),
            selectinload(DemandeAcces.organisme_public),
            selectinload(DemandeAcces.processed_by_user),
        )
        .where(DemandeAcces.user_id == user_id)
        .order_by(DemandeAcces.created_at.desc())
    )
    result = await db.execute(stmt)
    demandes = result.scalars().all()
    return [_demande_to_response(d) for d in demandes]


# --- Private helpers ---


async def _get_pending_demande(
    db: AsyncSession, user_id: UUID, op_id: str
) -> DemandeAcces | None:
    """Get a pending access request for a user+OP pair."""
    stmt = (
        select(DemandeAcces)
        .options(
            selectinload(DemandeAcces.user),
            selectinload(DemandeAcces.organisme_public),
            selectinload(DemandeAcces.processed_by_user),
        )
        .where(
            DemandeAcces.user_id == user_id,
            DemandeAcces.op_id == op_id,
            DemandeAcces.status == DemandeAccesStatusEnum.pending,
        )
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


def _validate_admin_access(admin_user: UserResponse, op_id: str) -> None:
    """Validate that the admin has permission to manage requests for this OP."""
    if has_global_ipper_access(admin_user):
        return

    admin_op_ids = [
        key
        for key, role_detail in admin_user.roles.items()
        if role_detail.role == RoleEnum.admin and key != "global"
    ]
    if op_id not in admin_op_ids:
        raise OrganismeAccessDeniedError(op_id=op_id)


async def _queue_contact_notification_email(
    email_settings: EmailSettings, demande: DemandeAccesResponse
) -> EmailQueueResultEnum:
    """Queue the CSM notification of one new access request (no lock: every
    request deserves its own notification).

    ``lien`` opens the drawer of the requester in the superadmin screen.
    """
    front_url = get_settings().front_url.rstrip("/")
    return await queue_transactional_email(
        to_email=email_settings.csm_email_address,
        template_id=BREVO_TEMPLATE_DEMANDE_ACCES_NOTIFICATION_CSM,
        params={
            "contact_prenom": demande.contact_prenom or "",
            "contact_nom": demande.contact_nom or "",
            "contact_email": demande.contact_email or "",
            "prenom": demande.user_prenom or "",
            "nom": demande.user_nom or "",
            "email": demande.user_email or "",
            "op_nom": demande.op_nom or "",
            "justification": demande.justification or "",
            "lien": (
                f"{front_url}{FRONT_ADMIN_DEMANDES_AJOUTS_PRIVES_PATH}/{demande.user_id}"
            ),
        },
    )


async def _queue_private_user_confirmation_email(
    user: UserResponse, demandes: list[DemandeAccesResponse]
) -> EmailQueueResultEnum:
    """Queue the acknowledgement sent to a private-organisation user.

    Confirms that the requests were registered (status ``pending``); the
    accept/refuse decision is emailed later by its own route.

    The per-user ``queueing_lock`` drops a second acknowledgement while the
    first one is still queued. The front does not let a private account submit
    twice in a row, so this only ever absorbs a double submit of the same batch.
    """
    return await queue_transactional_email(
        to_email=user.email,
        template_id=BREVO_TEMPLATE_DEMANDE_ACCES_CONFIRMATION,
        params={
            "prenom": user.prenom or "",
            "ops_list": [
                {"op_nom": d.op_nom or d.op_id, "op_id": d.op_id} for d in demandes
            ],
        },
        queueing_lock=f"demande-acces-confirmation-{user.id}",
    )
