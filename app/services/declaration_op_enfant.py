"""Service for managing child-OP perimeter change declarations."""

import asyncio
from datetime import UTC, datetime
import logging
from uuid import UUID

from sqlalchemy import Select, asc, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.email import (
    BREVO_TEMPLATE_NOTIFICATION_ADMINS_DECLARATION,
    BREVO_TEMPLATE_VERIFICATION_PERIMETRE_CSM,
)
from app.constants.user_export import DATETIME_FORMAT, EXPORT_TIMEZONE
from app.core.constants import (
    FRONT_ADMIN_VERIFICATION_PERIMETRE_PATH,
    FRONT_CONFIGURATION_PERIMETRE_PATH,
)
from app.core.settings import get_email_settings, get_settings
from app.enums.declaration_op_enfant_source import DeclarationOpEnfantSourceEnum
from app.enums.declaration_op_enfant_status import DeclarationOpEnfantStatusEnum
from app.enums.declaration_op_enfant_verification_status import (
    DeclarationOpEnfantVerificationStatusEnum,
)
from app.enums.email_queue_result import EmailQueueResultEnum
from app.exceptions.declaration_op_enfant import (
    DeclarationOpEnfantCycleError,
    DeclarationOpEnfantDejaVerifieeError,
    DeclarationOpEnfantListeVideError,
    DeclarationOpEnfantVerificationNotFoundError,
    NotificationAdminsAucunAdministrateurError,
    NotificationAdminsRienADeclarerError,
)
from app.models.declaration_op_enfant import DeclarationOpEnfant
from app.models.organisme_public import OrganismePublic, OrganismePublicParent
from app.models.user import User
from app.schemas.declaration_op_enfant import (
    DeclarationOpEnfantControleFichierResponse,
    DeclarationOpEnfantCreate,
    DeclarationOpEnfantImportHorsPlateformeRequest,
    DeclarationOpEnfantImportHorsPlateformeResponse,
    DeclarationOpEnfantNotificationAdminsResponse,
    DeclarationOpEnfantPersonneResponse,
    DeclarationOpEnfantResponse,
    DeclarationOpEnfantStatusResponse,
    DeclarationOpEnfantVerificationCountsResponse,
    DeclarationOpEnfantVerificationDetailResponse,
    DeclarationOpEnfantVerificationEnfantResponse,
    DeclarationOpEnfantVerificationListParams,
    DeclarationOpEnfantVerificationListResponse,
    DeclarationOpEnfantVerificationResponse,
)
from app.schemas.organisme_public import OrganismePublicSimple
from app.schemas.user import UserResponse
from app.services.declaration_op_enfant_fichier import validate_siren_file
from app.services.organisme_public import (
    get_ancestor_ids,
    get_latest_declaration_status,
    get_op_by_siren_or_raise404,
    get_op_by_siren_with_children,
    get_op_noms_by_ids,
    replace_op_children,
)
from app.services.permission import is_op_admin
from app.services.transactional_email import queue_transactional_email
from app.services.user_role import (
    ResyncResult,
    get_active_admins_by_op_id,
    resync_inherited_roles_after_children_change,
)


logger = logging.getLogger(__name__)


def _to_response(
    declaration: DeclarationOpEnfant,
) -> DeclarationOpEnfantResponse:
    """Convert a DeclarationOpEnfant model instance to a response schema."""
    return DeclarationOpEnfantResponse.model_validate(declaration, from_attributes=True)


async def _filter_known_sirens(
    db: AsyncSession, op_id: str, sirens: list[str]
) -> list[str]:
    """Keep the SIRENs of ``sirens`` that exist in ``organisme_public``.

    Order is preserved. Raises 422 when nothing is left: a declared list can
    never empty the perimeter of an OP.
    """
    noms = await get_op_noms_by_ids(db, sirens)
    retenus = [siren for siren in sirens if siren in noms]
    if not retenus:
        raise DeclarationOpEnfantListeVideError(op_id=op_id)
    return retenus


async def _get_current_children(db: AsyncSession, op_id: str) -> list[str]:
    """Return the sorted ids of the direct children of an existing OP (404 otherwise)."""
    await get_op_by_siren_or_raise404(db=db, siren=op_id)
    op = await get_op_by_siren_with_children(db, op_id)
    return sorted(child.id for child in op.children) if op else []


async def _apply_perimeter(
    db: AsyncSession, op_id: str, enfants_cibles: list[str], enfants_actuels: list[str]
) -> ResyncResult:
    """Replace the perimeter of ``op_id`` and resync the inherited roles.

    Shared by the user declaration (Banatic confirmation or import, IS-1923 /
    IS-1625) and the back-office import (IS-2005). A declared perimeter is
    opened to every direct role of the OP, even when the list is confirmed
    unchanged: roles granted before the confirmation hold no inherited row yet.
    Nothing is committed here: the caller records the declaration in the same
    transaction so the three writes succeed or fail together.

    Raises:
        DeclarationOpEnfantCycleError: a target is an ancestor of ``op_id``
            (422, IS-2159). Checked before any write.
    """
    # op_id -> X closes a cycle exactly when X is already above op_id.
    cycle = sorted(set(enfants_cibles) & await get_ancestor_ids(db, op_id))
    if cycle:
        raise DeclarationOpEnfantCycleError(op_id=op_id, sirens=cycle)

    await replace_op_children(db, op_id, enfants_cibles)
    return await resync_inherited_roles_after_children_change(
        db, op_id, enfants_actuels, cascade_direct_roles=True
    )


def _log_perimeter_change(
    op_id: str,
    declaration: DeclarationOpEnfant,
    actor_id: UUID,
    resync: ResyncResult,
    *,
    kind: str,
) -> None:
    """One-line summary of an applied declaration."""
    logger.info(
        "Perimeter of OP %s replaced by %s: %d -> %d children "
        "(declaration %s accepted by user %s; roles resynced for %d users: "
        "+%d/~%d/-%d, %d favorites removed)",
        op_id,
        kind,
        len(declaration.enfants_actuels),
        len(declaration.enfants_cibles),
        declaration.id,
        actor_id,
        resync.users_touched,
        resync.inserted,
        resync.updated,
        resync.deleted,
        resync.favorites_deleted,
    )


def _format_declared_at(value: datetime) -> str:
    """Local (Paris) timestamp for the notification email."""
    return value.astimezone(EXPORT_TIMEZONE).strftime(DATETIME_FORMAT)


async def _queue_verification_notification_email(
    op: OrganismePublic | None,
    declaration: DeclarationOpEnfant,
    current_user: UserResponse,
) -> EmailQueueResultEnum:
    """Queue the CSM notification of one new verification request.

    Sent for every declaration made by a user in their flow (Banatic
    confirmation or import): the perimeter is already applied, the CSM checks
    it afterwards. No ``queueing_lock``: every declaration deserves its own
    notification. Never raises (see ``queue_transactional_email``); the request
    is already committed when this runs, so an email failure cannot undo it.
    """
    front_url = get_settings().front_url.rstrip("/")
    return await queue_transactional_email(
        to_email=get_email_settings().csm_email_address,
        template_id=BREVO_TEMPLATE_VERIFICATION_PERIMETRE_CSM,
        params={
            "op_nom": (op.nom if op else None) or "",
            "op_siren": declaration.op_id,
            "prenom": current_user.prenom or "",
            "nom": current_user.nom or "",
            "email": current_user.email or "",
            "declared_at": _format_declared_at(declaration.declared_at),
            "nb_enfants": len(declaration.enfants_cibles),
            "lien": (
                f"{front_url}{FRONT_ADMIN_VERIFICATION_PERIMETRE_PATH}/{declaration.id}"
            ),
        },
    )


async def create_declaration(
    db: AsyncSession,
    current_user: UserResponse,
    payload: DeclarationOpEnfantCreate,
) -> DeclarationOpEnfantResponse:
    """Create a child-OP perimeter change declaration and apply it (IS-1625).

    Whatever the source (``banatic`` confirmation or ``import_utilisateur``,
    IS-1923), the target list, restricted to the SIRENs known in the database,
    replaces the whole perimeter of the OP in ``organisme_public_parents``
    right away, without team review: the declaration is recorded as
    ``accepted`` and processed by the declarant. The current children list is
    captured server-side from the database at declaration time. Declarations
    are repeatable: a new one simply replaces the perimeter again.

    The inherited roles of the users on the former and new children are
    recomputed and the favorites that became inaccessible are removed. The
    replacement, the resync and the declaration are committed together: if
    any of them fails, nothing is recorded. The former children leave the
    perimeter but their own data is untouched.

    Every declaration is also recorded as a verification request
    (``verification_status = a_verifier``, IS-2016) in the same transaction,
    even when the SIREN set did not change, and the CSM is notified by email
    once committed. Access to the new children is never suspended: the check
    happens afterwards.

    Args:
        db: Database session
        current_user: The authenticated declarant
        payload: op_id + target children list + source of the list

    Returns:
        The created declaration

    Raises:
        OrganismePublicNotFoundError: If the OP does not exist (404)
        DeclarationOpEnfantListeVideError: If the declared list holds no known
            collectivité (422)
        DeclarationOpEnfantCycleError: If a declared child is an ancestor of
            the OP (422)
    """
    # Validate the OP exists and load its current direct children.
    await get_op_by_siren_or_raise404(db=db, siren=payload.op_id)
    op = await get_op_by_siren_with_children(db, payload.op_id)
    enfants_actuels = sorted(child.id for child in op.children) if op else []

    enfants_cibles = await _filter_known_sirens(
        db, payload.op_id, payload.enfants_cibles
    )
    # Same transaction as the declaration below: committed together or not at all.
    resync = await _apply_perimeter(db, payload.op_id, enfants_cibles, enfants_actuels)

    # Applied immediately: the declarant is its processor.
    now = datetime.now(UTC)
    declaration = DeclarationOpEnfant(
        op_id=payload.op_id,
        enfants_actuels=enfants_actuels,
        enfants_cibles=enfants_cibles,
        status=DeclarationOpEnfantStatusEnum.accepted,
        source=payload.source,
        declared_by_id=current_user.id,
        processed_by_id=current_user.id,
        processed_at=now,
        verification_status=DeclarationOpEnfantVerificationStatusEnum.a_verifier,
    )
    db.add(declaration)
    await db.commit()
    await db.refresh(declaration)

    _log_perimeter_change(
        payload.op_id,
        declaration,
        current_user.id,
        resync,
        kind=(
            "user import"
            if payload.source == DeclarationOpEnfantSourceEnum.import_utilisateur
            else "user Banatic confirmation"
        ),
    )

    result = await _queue_verification_notification_email(op, declaration, current_user)
    logger.info(
        "Verification request %s created for OP %s (CSM notification: %s)",
        declaration.id,
        payload.op_id,
        result.value,
    )

    return _to_response(declaration)


def _controle_to_json(controle: DeclarationOpEnfantControleFichierResponse) -> dict:
    """JSON-ready trace of the file check, without the retained lines.

    The retained SIRENs are ``enfants_cibles``; the counts, the ignored lines
    with their motif and the duplicates are what the IPPER team needs to
    answer the sender later.
    """
    return controle.model_dump(mode="json", exclude={"lignes_retenues"})


async def import_declaration_hors_plateforme(
    db: AsyncSession,
    admin_user: UserResponse,
    payload: DeclarationOpEnfantImportHorsPlateformeRequest,
    filename: str | None,
    content: bytes,
) -> DeclarationOpEnfantImportHorsPlateformeResponse:
    """Import a SIREN file received outside the platform, on behalf of an OP (IS-2005).

    The IPPER team receives perimeter files by email (support / CSM mailbox)
    and imports them for the OP. The file goes through the exact IS-1922 check
    (:func:`validate_siren_file`: formats, column A, ``format_incorrect`` /
    ``introuvable`` / ``op_parent`` motifs, duplicates; the ancestors of the OP
    are ignored there, so the import cannot close a cycle); the retained SIRENs
    then replace the whole perimeter of the OP and the inherited roles are
    resynced, exactly like a user import (IS-1923). A file that keeps no known
    collectivité is refused (422): an import can never empty a perimeter.

    The declaration is recorded ``accepted`` with source
    ``import_ipper_hors_plateforme``, declared and processed by the acting
    admin, plus the sender, the comment, the file name and the check result.
    Like a user import it is repeatable (no 409) and leaves the former
    children's data untouched. It enters the back-office verification queue
    directly ``verifie`` by the acting admin (``verified_by_id`` /
    ``verified_at``): the IPPER team is the one performing the import, so
    nothing is left to check and no CSM email is sent, but the import stays
    visible next to the user declarations. Replacement, resync and declaration
    are committed together or not at all.

    Args:
        db: Database session
        admin_user: The authenticated IPPER global admin
        payload: op_id + sender + comment
        filename: Uploaded file name (extension already validated by the route)
        content: Raw file bytes (size already validated by the route)

    Returns:
        The recorded declaration and the file check result

    Raises:
        OrganismePublicNotFoundError: If the OP does not exist (404)
        DeclarationOpEnfantFichier*Error: unsupported or unreadable file (415 / 422)
        DeclarationOpEnfantListeVideError: If the file holds no known
            collectivité (422)
    """
    enfants_actuels = await _get_current_children(db, payload.op_id)

    controle = await validate_siren_file(
        db=db, op_id=payload.op_id, filename=filename, content=content
    )
    enfants_cibles = [ligne.siren for ligne in controle.lignes_retenues]
    if not enfants_cibles:
        raise DeclarationOpEnfantListeVideError(op_id=payload.op_id)

    # Same transaction as the declaration below: committed together or not at all.
    resync = await _apply_perimeter(db, payload.op_id, enfants_cibles, enfants_actuels)

    now = datetime.now(UTC)
    declaration = DeclarationOpEnfant(
        op_id=payload.op_id,
        enfants_actuels=enfants_actuels,
        enfants_cibles=enfants_cibles,
        status=DeclarationOpEnfantStatusEnum.accepted,
        source=DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme,
        declared_by_id=admin_user.id,
        processed_by_id=admin_user.id,
        processed_at=now,
        verification_status=DeclarationOpEnfantVerificationStatusEnum.verifie,
        verified_by_id=admin_user.id,
        verified_at=now,
        expediteur=payload.expediteur,
        commentaire=payload.commentaire,
        fichier_nom=filename,
        controle_fichier=_controle_to_json(controle),
    )
    db.add(declaration)
    await db.commit()
    await db.refresh(declaration)

    _log_perimeter_change(
        payload.op_id,
        declaration,
        admin_user.id,
        resync,
        kind=f"IPPER off-platform import (sender: {payload.expediteur})",
    )

    return DeclarationOpEnfantImportHorsPlateformeResponse(
        declaration=_to_response(declaration), controle=controle
    )


async def _get_latest_user_declaration(
    db: AsyncSession, op_id: str
) -> DeclarationOpEnfant | None:
    """Return the latest accepted declaration made by a user of the OP.

    Back-office imports (``import_ipper_hors_plateforme``) are ignored: they do
    not make the organisme "declared".
    """
    stmt = (
        select(DeclarationOpEnfant)
        .where(
            DeclarationOpEnfant.op_id == op_id,
            DeclarationOpEnfant.status == DeclarationOpEnfantStatusEnum.accepted,
            DeclarationOpEnfant.source
            != DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme,
        )
        .options(selectinload(DeclarationOpEnfant.declared_by))
        .order_by(
            DeclarationOpEnfant.declared_at.desc(),
            DeclarationOpEnfant.created_at.desc(),
        )
        .limit(1)
    )
    return await db.scalar(stmt)


async def _get_children(db: AsyncSession, op_id: str) -> list[OrganismePublic]:
    """Return the member collectivities of an OP, sorted by name."""
    stmt = (
        select(OrganismePublic)
        .join(
            OrganismePublicParent,
            OrganismePublicParent.child_id == OrganismePublic.id,
        )
        .where(OrganismePublicParent.parent_id == op_id)
        .order_by(func.lower(OrganismePublic.nom), OrganismePublic.id)
    )
    return list((await db.scalars(stmt)).all())


def _to_personne(user: User | None) -> DeclarationOpEnfantPersonneResponse | None:
    """Keep only the name of a user, None when the account no longer exists."""
    if user is None:
        return None
    return DeclarationOpEnfantPersonneResponse(nom=user.nom, prenom=user.prenom)


async def get_declaration_status(
    db: AsyncSession, op_id: str, current_user: UserResponse
) -> DeclarationOpEnfantStatusResponse:
    """Return the declaration status of an OP and its administrators.

    ``declaration_validee`` is True only when the most recent declaration is
    ``accepted``. ``declaree`` is None when the OP has no member collectivities,
    else True once a user declared them; the list, date and author are only
    returned in that case. The list is the current children, the date and
    author come from the latest user declaration. Administrators are returned
    for every OP: the direct ones only, those inherited from a parent OP are
    left out, while ``is_admin`` follows the rights of the user (inherited
    included).

    Args:
        db: Database session
        op_id: SIREN of the OP
        current_user: Authenticated user, used to tell whether they are admin

    Returns:
        Per-OP declaration status
    """
    latest_status = await get_latest_declaration_status(db, op_id)

    children = await _get_children(db, op_id)
    declaration = await _get_latest_user_declaration(db, op_id) if children else None
    declaree = declaration is not None

    admins = await get_active_admins_by_op_id(db, op_id, direct_only=True)

    return DeclarationOpEnfantStatusResponse(
        op_id=op_id,
        declaration_validee=(latest_status == DeclarationOpEnfantStatusEnum.accepted),
        status=latest_status,
        declaree=declaree if children else None,
        collectivites=(
            [OrganismePublicSimple.model_validate(c) for c in children]
            if declaree
            else None
        ),
        maj_le=declaration.declared_at if declaration else None,
        maj_par=_to_personne(declaration.declared_by) if declaration else None,
        is_admin=is_op_admin(current_user, op_id),
        administrateurs=[
            DeclarationOpEnfantPersonneResponse(nom=a.nom, prenom=a.prenom)
            for a in admins
        ],
    )


async def notify_admins_declaration_missing(
    db: AsyncSession, op: OrganismePublic, current_user: UserResponse
) -> DeclarationOpEnfantNotificationAdminsResponse:
    """Email every administrator of an OP whose member collectivities are not declared.

    One email per direct administrator, queued on the worker; those inherited
    from a parent OP are not notified. No lock and no trace: a member can
    notify as often as they want.

    Args:
        db: Database session
        op: OP whose administrators are notified
        current_user: Member asking for the declaration, named in the email

    Returns:
        How many administrators there are and how many emails were queued

    Raises:
        NotificationAdminsRienADeclarerError: collectivities already declared,
            or OP without any member collectivity
        NotificationAdminsAucunAdministrateurError: OP without direct
            administrator
    """
    children = await _get_children(db, op.id)
    if not children or await _get_latest_user_declaration(db, op.id) is not None:
        raise NotificationAdminsRienADeclarerError(op.id)

    admins = await get_active_admins_by_op_id(db, op.id, direct_only=True)
    if not admins:
        raise NotificationAdminsAucunAdministrateurError(op.id)

    lien = (
        f"{get_settings().front_url.rstrip('/')}"
        f"{FRONT_CONFIGURATION_PERIMETRE_PATH.format(op_id=op.id)}"
    )
    results = await asyncio.gather(
        *(
            queue_transactional_email(
                to_email=admin.email,
                template_id=BREVO_TEMPLATE_NOTIFICATION_ADMINS_DECLARATION,
                params={
                    "admin_prenom": admin.prenom or "",
                    "demandeur_prenom": current_user.prenom or "",
                    "demandeur_nom": current_user.nom or "",
                    "op_nom": op.nom,
                    "lien": lien,
                },
            )
            for admin in admins
        )
    )
    queued = sum(1 for result in results if result.is_queued)
    logger.info(
        "Declaration reminder for OP %s: %s/%s admins queued by user %s",
        op.id,
        queued,
        len(admins),
        current_user.id,
    )
    return DeclarationOpEnfantNotificationAdminsResponse(
        total=len(admins), queued=queued
    )


# --- CSM verification requests (IS-2016) ---------------------------------------
# A request is any declaration made by an OP member in their flow (Banatic
# confirmation or import): the perimeter is already applied, the CSM only
# checks it afterwards. The back-office import is recorded directly ``verifie``
# by the importing admin so it stays visible in the same queue.


def _verification_base_stmt() -> Select:
    """Declarations that carry a verification request, with their actors loaded."""
    return (
        select(DeclarationOpEnfant)
        .where(DeclarationOpEnfant.verification_status.is_not(None))
        .options(
            selectinload(DeclarationOpEnfant.organisme_public),
            selectinload(DeclarationOpEnfant.declared_by),
            selectinload(DeclarationOpEnfant.verified_by),
        )
    )


def _to_verification_response(
    declaration: DeclarationOpEnfant,
) -> DeclarationOpEnfantVerificationResponse:
    """Build the back-office list item of a verification request."""
    op = declaration.organisme_public
    declarant = declaration.declared_by
    verifier = declaration.verified_by
    return DeclarationOpEnfantVerificationResponse(
        id=declaration.id,
        op_id=declaration.op_id,
        op_nom=op.nom if op else None,
        source=declaration.source,
        declared_by_id=declaration.declared_by_id,
        declared_by_email=declarant.email if declarant else None,
        declared_by_prenom=declarant.prenom if declarant else None,
        declared_by_nom=declarant.nom if declarant else None,
        declared_at=declaration.declared_at,
        nb_enfants=len(declaration.enfants_cibles),
        verification_status=declaration.verification_status,
        verified_by_id=declaration.verified_by_id,
        verified_by_email=verifier.email if verifier else None,
        verified_at=declaration.verified_at,
    )


async def _to_verification_detail(
    db: AsyncSession, declaration: DeclarationOpEnfant
) -> DeclarationOpEnfantVerificationDetailResponse:
    """List item plus the children lists resolved to (siren, nom).

    ``nom`` is None for a SIREN that no longer exists in ``organisme_public``.
    The back-office import fields (sender, comment, file name) are None for
    the other sources.
    """
    cibles: list[str] = list(declaration.enfants_cibles)
    actuels: list[str] = list(declaration.enfants_actuels)
    sirens = list(dict.fromkeys([*cibles, *actuels]))
    noms = await get_op_noms_by_ids(db, sirens) if sirens else {}

    def _enfants(ids: list[str]) -> list[DeclarationOpEnfantVerificationEnfantResponse]:
        return [
            DeclarationOpEnfantVerificationEnfantResponse(siren=s, nom=noms.get(s))
            for s in ids
        ]

    base = _to_verification_response(declaration)
    return DeclarationOpEnfantVerificationDetailResponse(
        **base.model_dump(),
        enfants=_enfants(cibles),
        enfants_actuels=_enfants(actuels),
        expediteur=declaration.expediteur,
        commentaire=declaration.commentaire,
        fichier_nom=declaration.fichier_nom,
    )


async def _get_verification_counts(
    db: AsyncSession, stmt: Select
) -> DeclarationOpEnfantVerificationCountsResponse:
    """Per-status conditional aggregation over the whole verification queue.

    ``verifie`` includes the back-office imports: they are recorded ``verifie``
    by the importing admin, on purpose, so the counter matches the ``verifie``
    filter of the listing.
    """
    sub = stmt.subquery()
    counts_stmt = select(
        func.count()
        .filter(
            sub.c.verification_status
            == DeclarationOpEnfantVerificationStatusEnum.a_verifier.value
        )
        .label("a_verifier_count"),
        func.count()
        .filter(
            sub.c.verification_status
            == DeclarationOpEnfantVerificationStatusEnum.verifie.value
        )
        .label("verifie_count"),
    ).select_from(sub)
    row = (await db.execute(counts_stmt)).one()
    return DeclarationOpEnfantVerificationCountsResponse(
        a_verifier=row.a_verifier_count,
        verifie=row.verifie_count,
    )


async def get_paginated_verifications(
    db: AsyncSession, params: DeclarationOpEnfantVerificationListParams
) -> DeclarationOpEnfantVerificationListResponse:
    """Paginated back-office queue of perimeter verification requests.

    Only IPPER global admins reach this listing (route-level permission), so
    there is no OP scoping. ``counts`` covers the whole queue and ignores the
    ``verification_status`` filter, for the badge counters.
    """
    stmt = select(DeclarationOpEnfant).where(
        DeclarationOpEnfant.verification_status.is_not(None)
    )
    counts = await _get_verification_counts(db, stmt)

    if params.verification_status is not None:
        stmt = stmt.where(
            DeclarationOpEnfant.verification_status == params.verification_status.value
        )

    total = (
        await db.execute(select(func.count()).select_from(stmt.subquery()))
    ).scalar_one()

    dir_fn = asc if params.order_direction == "asc" else desc
    rows_stmt = (
        stmt.options(
            selectinload(DeclarationOpEnfant.organisme_public),
            selectinload(DeclarationOpEnfant.declared_by),
            selectinload(DeclarationOpEnfant.verified_by),
        )
        .order_by(dir_fn(DeclarationOpEnfant.declared_at), DeclarationOpEnfant.id)
        .offset((params.page - 1) * params.page_size)
        .limit(params.page_size)
    )
    declarations = (await db.execute(rows_stmt)).scalars().all()

    return DeclarationOpEnfantVerificationListResponse(
        items=[_to_verification_response(d) for d in declarations],
        total=total,
        page=params.page,
        page_size=params.page_size,
        total_pages=(total + params.page_size - 1) // params.page_size,
        counts=counts,
    )


async def _get_verification_or_raise404(
    db: AsyncSession, declaration_id: UUID, *, reload: bool = False
) -> DeclarationOpEnfant:
    """Load one verification request; 404 if unknown or nothing to verify.

    ``reload`` re-populates an instance already held by the session (and its
    loaded relationships) from the database, e.g. ``verified_by`` right after
    ``verified_by_id`` was set and committed.
    """
    stmt = _verification_base_stmt().where(DeclarationOpEnfant.id == declaration_id)
    if reload:
        stmt = stmt.execution_options(populate_existing=True)
    declaration = (await db.execute(stmt)).scalar_one_or_none()
    if declaration is None:
        raise DeclarationOpEnfantVerificationNotFoundError(
            declaration_id=declaration_id
        )
    return declaration


async def get_verification_detail(
    db: AsyncSession, declaration_id: UUID
) -> DeclarationOpEnfantVerificationDetailResponse:
    """Detail of one verification request with its children resolved to names."""
    declaration = await _get_verification_or_raise404(db, declaration_id)
    return await _to_verification_detail(db, declaration)


async def verifier_declaration(
    db: AsyncSession, declaration_id: UUID, admin_user: UserResponse
) -> DeclarationOpEnfantVerificationDetailResponse:
    """Mark a verification request as verified by the acting global admin.

    The perimeter was applied at declaration time and is not touched here:
    only the acting CSM and the date are recorded.

    Raises:
        DeclarationOpEnfantVerificationNotFoundError: unknown id or nothing to
            verify (404)
        DeclarationOpEnfantDejaVerifieeError: already verified (400)
    """
    declaration = await _get_verification_or_raise404(db, declaration_id)
    if (
        declaration.verification_status
        == DeclarationOpEnfantVerificationStatusEnum.verifie
    ):
        raise DeclarationOpEnfantDejaVerifieeError(declaration_id=declaration_id)

    declaration.verification_status = (
        DeclarationOpEnfantVerificationStatusEnum.verifie.value
    )
    declaration.verified_by_id = admin_user.id
    declaration.verified_at = datetime.now(UTC)
    await db.commit()

    logger.info(
        "Verification request %s (OP %s) marked verified by user %s",
        declaration_id,
        declaration.op_id,
        admin_user.id,
    )
    # Reload with the actors so the response carries the verifier's email.
    declaration = await _get_verification_or_raise404(db, declaration_id, reload=True)
    return await _to_verification_detail(db, declaration)
