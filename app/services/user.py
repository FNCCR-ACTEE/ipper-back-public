from datetime import UTC, datetime
import logging
from uuid import UUID

from sqlalchemy import Select, Subquery, asc, desc, func, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import joinedload, selectinload
from starlette.status import HTTP_403_FORBIDDEN, HTTP_404_NOT_FOUND

from app.constants.email import BREVO_TEMPLATE_BIENVENUE
from app.constants.user import USER_PREFERENCES_MAX_KEYS
from app.db.database_util import async_insert_and_commit
from app.enums.api_entreprise_statut import ApiEntrepriseStatutEnum
from app.enums.email_queue_result import EmailQueueResultEnum
from app.enums.role import GLOBAL_ROLES, RoleEnum
from app.exceptions.user import (
    UserNotFoundError,
    UserNotPendingError,
    UserPreferencesLimitError,
)
from app.models.session import SessionUser
from app.models.user import User
from app.models.user_role import UserRole
from app.ressources.string import (
    ACCES_UTILISATEUR_PAS_DANS_LA_BASE,
    UTILISATEUR_NON_TROUVE_ID,
    UTILISATEUR_SUPPRIMER,
)
from app.schemas.organisme_public import OrganismePublicDetailResponse
from app.schemas.pagination import PaginatedResponse
from app.schemas.user import UserOrganisationResponse, UserResponse
from app.schemas.user_role import UserRoleDetailResponse
from app.services.identity_provider.base import Identite
from app.services.organisme_public import get_op_by_siren, resolve_siren_entity_type
from app.services.transactional_email import queue_transactional_email


logger = logging.getLogger(__name__)


def _roles_with_organisme_public():
    """Eager-load options for a user's roles, their OP detail included.

    ``selectinload`` loads the ``User.roles`` collection in one extra query, but
    the many-to-one ``UserRole.organisme_public`` is loaded with ``joinedload``:
    chaining a second ``selectinload`` makes SQLAlchemy resolve the OPs with its
    own ``SELECT ... FROM organisme_public WHERE id IN (...)`` query, split in
    chunks of 500 ids (``SelectInLoader._chunksize``). A user holding roles on
    hundreds of OPs (a role cascaded to every descendant OP) therefore triggers
    a *series* of identical queries — the N+1 Sentry reports on ``GET /users``.

    The join emits the OP detail in the very same statement as the roles, so the
    number of queries stays constant whatever the number of roles/OPs. Use
    ``joinedload(UserRole.organisme_public)`` for the same reason when the query
    selects ``UserRole`` rows directly.
    """
    return selectinload(User.roles).joinedload(UserRole.organisme_public)


async def get_user_by_email(email: str, db: AsyncSession) -> User | None:
    stmt = (
        select(User).options(_roles_with_organisme_public()).where(User.email == email)
    )
    query_result = await db.execute(stmt)
    user = query_result.scalars().first()
    return user


async def get_user_by_id(
    user_id: UUID,
    db: AsyncSession,
    error_status: int = HTTP_403_FORBIDDEN,
    error_message: str = ACCES_UTILISATEUR_PAS_DANS_LA_BASE,
) -> User:
    stmt = (
        select(User).options(_roles_with_organisme_public()).where(User.id == user_id)
    )
    user_result = await db.execute(stmt)
    user = user_result.scalar_one_or_none()

    if not user:
        raise UserNotFoundError(message=error_message, status_code=error_status)
    return user


async def activate_pending_user(user_id: UUID, db: AsyncSession) -> User:
    """Activate a user whose account is awaiting validation.

    Sets is_active=True and is_pending=False on a pending user. The preselected
    roles are left untouched and no notification email is sent. Raises
    UserNotPendingError (400) when the user is not pending, before any write.
    """
    user = await get_user_by_id(
        user_id=user_id,
        db=db,
        error_status=HTTP_404_NOT_FOUND,
        error_message=UTILISATEUR_NON_TROUVE_ID.format(user_id=user_id),
    )
    if not user.is_pending:
        raise UserNotPendingError()

    user.is_pending = False  # type: ignore
    user.is_active = True  # type: ignore
    await db.commit()
    await db.refresh(user)
    return user


async def send_welcome_email(user: User) -> EmailQueueResultEnum:
    """Queue the welcome email of an account on the worker.

    Sent when the account is created for a public agent, and when the first
    access request is accepted for a private-organisation user (IS-1761),
    even if the account was activated by hand in between.
    Idempotent through a per-user ``queueing_lock``: two concurrent triggers
    cannot queue the email twice — the loser gets ``already_queued``, which is
    a success. Never raises.
    """
    return await queue_transactional_email(
        to_email=user.email,
        template_id=BREVO_TEMPLATE_BIENVENUE,
        params={"prenom": user.prenom or ""},
        queueing_lock=f"welcome-email-{user.id}",
    )


def accept_cgu(user: User) -> None:
    """Stamp CGU acceptance timestamp on the user (in-memory; caller commits)."""
    user.cgu_accepted_at = datetime.now(UTC)


async def update_user_preferences(
    user_id: UUID, preferences: dict[str, bool], db: AsyncSession
) -> dict[str, bool]:
    """Merge ``preferences`` into the user's bag and return the whole bag.

    Shallow merge: the given keys are written, every other key is kept, so two
    screens can each save their own toggle without knowing the other. The row
    is locked (``FOR UPDATE``) for the merge so two concurrent patches of the
    same account (two tabs) serialize instead of the last one overwriting the
    key the other just set. Raises ``UserPreferencesLimitError`` (422) when
    the merged bag would exceed ``USER_PREFERENCES_MAX_KEYS``; nothing is
    written in that case.
    """
    stmt = select(User).where(User.id == user_id).with_for_update()
    user = (await db.execute(stmt)).scalar_one_or_none()
    if user is None:
        raise UserNotFoundError(message=ACCES_UTILISATEUR_PAS_DANS_LA_BASE)
    merged = {**user.preferences, **preferences}
    if len(merged) > USER_PREFERENCES_MAX_KEYS:
        raise UserPreferencesLimitError()
    user.preferences = merged
    await db.commit()
    return merged


async def resolve_api_entreprise_snapshot(
    db: AsyncSession, siret: str | None
) -> tuple[str | None, str | None]:
    """Best-effort (nom, statut) snapshot of the user's SIREN resolution.

    Wraps :func:`resolve_siren_entity_type` so a login can never fail on it:
    any error (external API down, timeout, 429) yields ``(None, None)``,
    leaving the columns NULL — which re-triggers the one-shot backfill at
    the next login.

    The nom is only kept when it actually comes from the external API: for
    a ``known_op``, ``organisme_public.nom`` is authoritative and the
    snapshot nom stays None.
    """
    siren = siret[:9] if siret and len(siret) >= 9 else None
    if not siren:
        return None, None
    try:
        resolution = await resolve_siren_entity_type(db, siren)
    except Exception:
        logger.warning(
            "SIREN resolution failed for %s; snapshot left empty", siren, exc_info=True
        )
        return None, None
    nom = (resolution.op_name or None) if resolution.source == "external_api" else None
    return nom, resolution.status.value


async def create_user(identite: Identite, db: AsyncSession) -> User:
    """Create the pending account of a first login through the identity provider."""
    api_entreprise_nom, api_entreprise_statut = await resolve_api_entreprise_snapshot(
        db, identite.siret
    )
    new_user: User = User(
        email=identite.email,
        is_active=False,
        created_at=datetime.now(UTC),
        proconnect_siret=identite.siret,
        prenom=identite.prenom,
        nom=identite.nom,
        is_pending=True,
        api_entreprise_nom=api_entreprise_nom,
        api_entreprise_statut=api_entreprise_statut,
    )
    return await async_insert_and_commit(db, new_user)


def _roles_dict_key(role: UserRole) -> str | None:
    """Key of a role in the ``{opId | "global": role}`` mapping (None = skip).

    ``"global"`` is reserved for real global rows (op_id IS NULL): the
    permission engine matches that key on every OP, so keying a global role
    stored on an OP row as ``"global"`` would grant it everywhere (privilege
    escalation — see the ``ck_user_op_role_global_no_op`` DB constraint).
    Incoherent legacy rows are therefore neutralised:
    - global role on an OP row → stays scoped to its OP (never "global");
    - OP-scoped role without op_id → skipped: it cannot be scoped to any OP,
      and a NULL key would match the global permission context.
    """
    if role.role in GLOBAL_ROLES:
        if role.op_id is None:
            return "global"
        logger.warning(
            "Global role '%s' stored on OP %s for user %s: kept scoped to "
            "that OP (invalid row, see ck_user_op_role_global_no_op)",
            role.role,
            role.op_id,
            role.user_id,
        )
        return role.op_id

    if role.op_id is None:
        logger.warning(
            "OP-scoped role '%s' stored without op_id for user %s: ignored "
            "(invalid row, see ck_user_op_role_global_no_op)",
            role.role,
            role.user_id,
        )
        return None

    return role.op_id


def build_roles_dict(user_roles: list[UserRole]) -> dict[str, UserRoleDetailResponse]:
    """Build a dict-based roles response from ORM UserRole objects.

    Key is opId (SIREN) for OP-scoped roles, or "global" for global roles.
    Incoherent (role, op_id) pairs are neutralised (see :func:`_roles_dict_key`).
    """
    roles: dict[str, UserRoleDetailResponse] = {}
    for role in user_roles:
        key = _roles_dict_key(role)
        if key is None:
            continue
        op_detail = None
        if role.organisme_public:
            op_detail = OrganismePublicDetailResponse.model_validate(
                role.organisme_public
            )
        roles[key] = UserRoleDetailResponse(
            role=role.role,
            is_inherited=getattr(role, "is_inherited", False),
            op_detail=op_detail,
        )
    return roles


async def load_principal(
    user_id: UUID, db: AsyncSession, error_status: int = HTTP_403_FORBIDDEN
) -> UserResponse:
    """The principal of an authenticated request: the account and all its roles.

    Shared by every way in (application JWT, MCP key, MCP OAuth token): the
    roles are resolved with their organismes, descendants included, which is
    what ``authorize()`` consumes.
    """
    user = await get_user_by_id(user_id=user_id, db=db, error_status=error_status)
    roles = await load_roles_with_organisme_details(
        user=user, db=db, parents_only=False
    )
    return build_user_response(user, roles)


def build_user_response(
    user: User, roles: dict[str, UserRoleDetailResponse]
) -> UserResponse:
    """Build the API principal from a ``User`` row and its resolved roles.

    Reads the non-relationship fields only, so no ORM relationship is lazily
    loaded outside of its session.
    """
    user_data = {
        field: getattr(user, field, None)
        for field in UserResponse.model_fields
        if field not in ("roles",)
    }
    return UserResponse(**user_data, roles=roles)


async def load_roles_with_organisme_details(
    user: User, db: AsyncSession, parents_only: bool = True
) -> dict[str, UserRoleDetailResponse]:
    """Charge les informations des organismes publics associées aux rôles de l'utilisateur.

    Args:
        user: The user whose roles are loaded.
        db: AsyncSession.
        parents_only: When True (default), only direct roles are returned
            (inherited roles excluded).
    """
    stmt = select(UserRole).where(UserRole.user_id == user.id)
    if parents_only:
        stmt = stmt.where(UserRole.is_inherited.is_(False))
    # joinedload rather than selectinload: see _roles_with_organisme_public().
    stmt = stmt.options(joinedload(UserRole.organisme_public))
    # Deterministic order: build_roles_dict collapses roles sharing a key
    # (e.g. two global roles) with last-write-wins — the most recent one.
    stmt = stmt.order_by(UserRole.created_at.asc())
    result = await db.execute(stmt)
    user_roles: list[UserRole] = result.scalars().all()

    if not user_roles:
        return {}

    return build_roles_dict(user_roles)


async def get_user_organisation(
    db: AsyncSession, user_id: UUID
) -> UserOrganisationResponse:
    """Organisation info of a user, for the user fiche (IS-1491).

    Resolution order:
    1. public-org user: the organisme_public matching the SIREN (first 9
       chars of proconnect_siret) provides nom and type (type_op);
    2. otherwise the SIREN-resolution snapshot taken at account creation
       (api_entreprise_nom / api_entreprise_statut), the type being derived
       from the statut (public_op_external -> public, private_entity ->
       private);
    3. otherwise the available fields are returned as-is (nulls included).
    """
    user = await get_user_by_id(user_id=user_id, db=db, error_status=HTTP_404_NOT_FOUND)

    siret = user.proconnect_siret
    siren = siret[:9] if siret and len(siret) >= 9 else None

    if siren:
        op = await get_op_by_siren(db, siren)
        if op:
            return UserOrganisationResponse(
                nom=op.nom,
                siret=siret,
                siren=op.id,
                type=op.type_op,
            )

    # Not an IPPER OP: fall back to the SIREN-resolution snapshot taken at
    # account creation (API Recherche Entreprises).
    statut_to_type = {
        ApiEntrepriseStatutEnum.public_op_external: "public",
        ApiEntrepriseStatutEnum.private_entity: "private",
    }
    return UserOrganisationResponse(
        nom=user.api_entreprise_nom,
        siret=siret,
        siren=siren,
        type=statut_to_type.get(user.api_entreprise_statut),
    )


def build_users_with_last_login_stmt() -> tuple[Select, Subquery]:
    """Base (User, last_login_at) select shared by the users listing and the
    Excel export: latest-session subquery, outerjoin, roles + OP eager-load.

    Returns the statement and the latest-session subquery so callers can
    filter or sort on ``subq.c.last_login_at``.
    """
    latest_session_subq = (
        select(
            SessionUser.user_id,
            func.max(SessionUser.issued_at).label("last_login_at"),
        )
        .group_by(SessionUser.user_id)
        .subquery()
    )
    stmt = (
        select(User, latest_session_subq.c.last_login_at)
        .outerjoin(latest_session_subq, User.id == latest_session_subq.c.user_id)
        .options(_roles_with_organisme_public())
    )
    return stmt, latest_session_subq


async def increment_user_login_count(user_id: UUID, db: AsyncSession) -> None:
    """Increment the persistent login counter of a user.

    The increment is computed in SQL rather than read-modify-write in Python
    so concurrent logins cannot overwrite each other's value.
    """
    stmt = (
        update(User)
        .where(User.id == user_id)
        .values(nombre_connexions=User.nombre_connexions + 1)
    )
    await db.execute(stmt)
    await db.commit()


async def get_paginated_users_query(
    db: AsyncSession,
    activated: bool | None,
    page: int,
    page_size: int,
    order_by: str = "name",
    order_direction: str = "asc",
    op_id: str | None = None,
    role: RoleEnum | None = None,
    is_pending: bool | None = None,
    parents_only: bool = True,
    search: str | None = None,
    api_entreprise_statut: ApiEntrepriseStatutEnum | None = None,
) -> PaginatedResponse[UserResponse]:
    """Get paginated users with configurable sorting and filtering.

    Args:
        order_by: Sort field — "name" (nom/prenom) or "lastLogin" (last session)
        order_direction: "asc" or "desc"
        role: Optional filter by role (users who have this role on any OP)
        is_pending: Optional filter by pending status
        parents_only: When True (default), only direct roles are loaded per user
            (inherited roles excluded).
        search: Optional case-insensitive fragment of nom, prenom or email
        api_entreprise_statut: Optional filter on the SIREN resolution snapshot
    """
    # Column filters shared by the count and the main queries.
    filters = []
    if activated is not None:
        filters.append(User.is_active == activated)
    if is_pending is not None:
        filters.append(User.is_pending == is_pending)
    # Every term must match one of the fields, so « Jean Dupont » (or
    # « Dupont Jean ») finds the account whatever the order of the words.
    for term in (search or "").split():
        pattern = f"%{term}%"
        filters.append(
            or_(
                User.nom.ilike(pattern),
                User.prenom.ilike(pattern),
                User.email.ilike(pattern),
            )
        )
    if api_entreprise_statut is not None:
        filters.append(User.api_entreprise_statut == api_entreprise_statut)
    dir_fn = asc if order_direction == "asc" else desc

    # Build the role-based user filter (shared by count and main queries).
    # When scoping by op_id, only DIRECT roles count: a user listed for an OP
    # is a member of that OP's team, not someone who merely inherited a role
    # from a parent OP.
    role_subquery = None
    if op_id is not None:
        conditions = [UserRole.op_id == op_id, UserRole.is_inherited.is_(False)]
        if role is not None:
            conditions.append(UserRole.role == role)
        role_subquery = select(UserRole.user_id).where(*conditions)
    elif role is not None:
        role_subquery = select(UserRole.user_id).where(UserRole.role == role)

    # Count query
    count_stmt = select(func.count(User.id)).where(*filters)
    if role_subquery is not None:
        count_stmt = count_stmt.where(User.id.in_(role_subquery))

    total_result = await db.execute(count_stmt)
    total = total_result.scalar_one()

    # Main query with last login information
    base_stmt, latest_session_subq = build_users_with_last_login_stmt()

    base_stmt = base_stmt.where(*filters)
    if role_subquery is not None:
        base_stmt = base_stmt.where(User.id.in_(role_subquery))

    # Sorting
    if order_by == "lastLogin":
        base_stmt = base_stmt.order_by(
            dir_fn(latest_session_subq.c.last_login_at).nullslast()
        ).order_by(dir_fn(User.created_at))
    else:
        # Default: alphabetical by nom, prenom
        base_stmt = base_stmt.order_by(dir_fn(User.nom).nullslast()).order_by(
            dir_fn(User.prenom).nullslast()
        )

    base_stmt = base_stmt.offset((page - 1) * page_size).limit(page_size)

    users_result = await db.execute(base_stmt)
    users_with_login = users_result.all()

    # Build response with last_login_at
    user_list = []
    for user, last_login_at in users_with_login:
        roles = user.roles
        if parents_only:
            roles = [r for r in roles if not r.is_inherited]
        roles_dict = build_roles_dict(roles)

        user_dict = user.__dict__.copy()
        user_dict["roles"] = roles_dict
        user_dict["last_login_at"] = last_login_at
        user_list.append(UserResponse.model_validate(user_dict, from_attributes=True))

    return PaginatedResponse[UserResponse](
        items=user_list,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


async def delete_user_by_user_id(user_id: UUID, db: AsyncSession) -> None:
    user: User | None = await get_user_by_id(user_id=user_id, db=db)
    await db.delete(user)
    await db.commit()
    logger.info(UTILISATEUR_SUPPRIMER.format(email=user.email))


async def update_user_info_if_needed(
    user: User, identite: Identite, db: AsyncSession
) -> User:
    """
    Met à jour les champs prenom, nom et proconnect_siret de l'utilisateur si
    nécessaire, et complète une seule fois le snapshot de résolution SIREN
    (api_entreprise_nom / api_entreprise_statut) s'il n'a jamais été posé —
    backfill des comptes créés avant l'existence de ces colonnes. Un statut
    déjà renseigné n'est jamais re-résolu.

    Args:
        user: Instance existante de l'utilisateur.
        identite: Identité vérifiée par le fournisseur d'identité. Un SIRET
            absent (fournisseur qui n'en transmet pas) ne remplace jamais
            celui déjà connu.
        db: AsyncSession SQLAlchemy.

    Returns:
        L'utilisateur mis à jour ou inchangé.
    """

    updated = False

    if user.prenom != identite.prenom:  # type: ignore
        user.prenom = identite.prenom  # type: ignore
        updated = True

    if user.nom != identite.nom:  # type: ignore
        user.nom = identite.nom  # type: ignore
        updated = True

    if identite.siret is not None and user.proconnect_siret != identite.siret:  # type: ignore
        user.proconnect_siret = identite.siret  # type: ignore
        updated = True

    # One-shot backfill: NULL statut means the snapshot was never taken
    # (pre-existing account, or a previous resolution failure).
    if user.api_entreprise_statut is None:
        nom, statut = await resolve_api_entreprise_snapshot(db, user.proconnect_siret)
        if statut is not None:
            user.api_entreprise_nom = nom
            user.api_entreprise_statut = statut
            updated = True

    if updated:
        await db.commit()
        await db.refresh(user)

    return user
