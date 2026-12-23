"""Partner API key lifecycle service.

Function-based, mirrors the style of ``app/services/authentication.py``.
Handles creation (with one-time secret), listing, retrieval, update, and
revocation of partner keys, plus the hashed lookup used by the authentication
dependency.

A partner's rights are stored as :class:`~app.models.partner.PartnerScope` rows
(``{op_id | NULL: scope}``). The authentication side reads them as a
``{opId | "global": [scopes]}`` mapping (:func:`build_scope_map`); the
management side exposes them flat — ``portee`` + ``scopes`` + ``ops`` — through
:func:`to_response`.
"""

from datetime import UTC, datetime
import logging
from uuid import UUID

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.constants import PARTNER_KEY_MAX_ACTIVE_PER_OP
from app.core.settings import get_partner_key_settings
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.organisme_public import OrganismePublicNotFoundError
from app.exceptions.partner import (
    PartnerKeyAlreadyRevokedError,
    PartnerKeyLimitReachedError,
    PartnerKeyNotFoundError,
)
from app.models.organisme_public import OrganismePublic
from app.models.partner import Partner, PartnerScope
from app.schemas.partner import (
    GLOBAL_SCOPE_KEY,
    PartnerKeyCreate,
    PartnerKeyCreateResponse,
    PartnerKeyListResponse,
    PartnerKeyOpSimple,
    PartnerKeyPortee,
    PartnerKeyResponse,
    PartnerKeyStatus,
    PartnerKeyUpdate,
    PartnerKeyUsage,
    PartnerMeDonneeResponse,
    PartnerMeResponse,
)
from app.utils.api_key import generate_api_key


logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Derived views of a key
# --------------------------------------------------------------------------- #


def compute_status(partner: Partner) -> PartnerKeyStatus:
    """Derive a key's lifecycle status from its timestamps.

    Revocation takes precedence over expiry.
    """
    if partner.revoked_at is not None:
        return PartnerKeyStatus.revoked
    if partner.expires_at is not None and partner.expires_at <= datetime.now(UTC):
        return PartnerKeyStatus.expired
    return PartnerKeyStatus.active


def build_scope_map(partner: Partner) -> dict[str, list[str]]:
    """Flatten ``partner.op_scopes`` rows into a ``{opId | "global": [scopes]}`` map.

    A :class:`PartnerScope` with ``op_id`` NULL contributes to the ``"global"``
    entry — the analogue of ``user_op_role.op_id`` NULL = global role.
    """
    scope_map: dict[str, list[str]] = {}
    for op_scope in partner.op_scopes:
        key = op_scope.op_id if op_scope.op_id is not None else GLOBAL_SCOPE_KEY
        scope_map.setdefault(key, []).append(op_scope.scope)
    return scope_map


def compute_usage(partner: Partner) -> PartnerKeyUsage:
    """Internal key (no owner OP) or collectivité key (owned by an OP)."""
    if partner.owner_op_id is None:
        return PartnerKeyUsage.interne
    return PartnerKeyUsage.collectivite


def compute_portee(partner: Partner) -> PartnerKeyPortee:
    """« Tous les OP » iff the key carries at least one global scope row."""
    if any(op_scope.op_id is None for op_scope in partner.op_scopes):
        return PartnerKeyPortee.tous_les_op
    return PartnerKeyPortee.op_choisis


def compute_scopes(partner: Partner) -> list[str]:
    """Distinct scopes granted by the key, in row order."""
    return list(dict.fromkeys(op_scope.scope for op_scope in partner.op_scopes))


def _op_simple(op: OrganismePublic) -> PartnerKeyOpSimple:
    return PartnerKeyOpSimple(siren=op.id, nom=op.nom)


def compute_ops(partner: Partner) -> list[PartnerKeyOpSimple]:
    """Distinct covered OPs (empty for « Tous les OP »).

    Requires ``op_scopes[].organisme_public`` to be loaded — see
    :func:`_management_query`.
    """
    seen: dict[str, PartnerKeyOpSimple] = {}
    for op_scope in partner.op_scopes:
        if op_scope.op_id is not None and op_scope.op_id not in seen:
            seen[op_scope.op_id] = _op_simple(op_scope.organisme_public)
    return list(seen.values())


def _created_by_name(partner: Partner) -> str | None:
    user = partner.created_by_user
    if user is None:
        return None
    parts = [part for part in (user.prenom, user.nom) if part]
    return " ".join(parts) or None


def _response_fields(partner: Partner) -> dict:
    return {
        "id": partner.id,
        "name": partner.name,
        "commentaire": partner.commentaire,
        "key_prefix": partner.key_prefix,
        "usage": compute_usage(partner),
        "portee": compute_portee(partner),
        "scopes": compute_scopes(partner),
        "ops": compute_ops(partner),
        "owner_op": _op_simple(partner.owner_op) if partner.owner_op else None,
        "status": compute_status(partner),
        "created_by_user_id": partner.created_by_user_id,
        "created_by_name": _created_by_name(partner),
        "revoked_by_user_id": partner.revoked_by_user_id,
        "expires_at": partner.expires_at,
        "revoked_at": partner.revoked_at,
        "last_used_at": partner.last_used_at,
        "rate_limit_per_min": partner.rate_limit_per_min,
        "created_at": partner.created_at,
        "updated_at": partner.updated_at,
    }


def to_response(partner: Partner) -> PartnerKeyResponse:
    """Build a metadata response (no secret) from a fully loaded ORM partner."""
    return PartnerKeyResponse(**_response_fields(partner))


def to_me_response(partner: Partner) -> PartnerMeResponse:
    """Build the self-description a key gets on ``GET /me`` (no secret)."""
    donnees = []
    for scope in compute_scopes(partner):
        module, permission = scope.split(":", 1)
        donnees.append(
            PartnerMeDonneeResponse(
                donnee=ModuleEnum(module), mode=PermissionEnum(permission)
            )
        )
    return PartnerMeResponse(
        nom=partner.name,
        prefixe=partner.key_prefix,
        usage=compute_usage(partner),
        portee=compute_portee(partner),
        donnees=donnees,
        ops=compute_ops(partner),
        expires_at=partner.expires_at,
    )


# --------------------------------------------------------------------------- #
# Queries
# --------------------------------------------------------------------------- #


def _management_query() -> Select:
    """Base query loading everything :func:`to_response` reads."""
    return select(Partner).options(
        selectinload(Partner.op_scopes).selectinload(PartnerScope.organisme_public),
        selectinload(Partner.created_by_user),
        selectinload(Partner.owner_op),
    )


def _active_clause():
    now = datetime.now(UTC)
    return (Partner.revoked_at.is_(None)) & (
        or_(Partner.expires_at.is_(None), Partner.expires_at > now)
    )


def _usage_clause(usage: PartnerKeyUsage | None, owner_op_ids: list[str] | None):
    """Usage / ownership restriction shared by the listing and its counter."""
    clauses = []
    if usage is PartnerKeyUsage.interne:
        clauses.append(Partner.owner_op_id.is_(None))
    elif usage is PartnerKeyUsage.collectivite:
        clauses.append(Partner.owner_op_id.is_not(None))
    if owner_op_ids is not None:
        clauses.append(Partner.owner_op_id.in_(owner_op_ids))
    return clauses


def _op_ids_from_scope_map(scope_map: dict[str, list[str]]) -> list[str]:
    """Return the distinct non-global OP ids referenced by a scope mapping."""
    return [key for key in scope_map if key != GLOBAL_SCOPE_KEY]


async def _validate_op_ids(db: AsyncSession, op_ids: list[str]) -> None:
    """Raise 404 on the first unknown OP id in ``op_ids`` (empty list = no-op)."""
    if not op_ids:
        return
    known = (
        (
            await db.execute(
                select(OrganismePublic.id).where(OrganismePublic.id.in_(op_ids))
            )
        )
        .scalars()
        .all()
    )
    missing = set(op_ids) - set(known)
    if missing:
        raise OrganismePublicNotFoundError(sorted(missing)[0])


def _scope_rows(
    partner_id: UUID, scope_map: dict[str, list[str]]
) -> list[PartnerScope]:
    """Materialise a ``{opId | "global": [scopes]}`` mapping into PartnerScope rows."""
    rows: list[PartnerScope] = []
    for key, scopes in scope_map.items():
        op_id = None if key == GLOBAL_SCOPE_KEY else key
        for scope in scopes:
            rows.append(PartnerScope(partner_id=partner_id, op_id=op_id, scope=scope))
    return rows


async def _reload(db: AsyncSession, partner_id: UUID) -> Partner:
    """Re-read a key with every relation the response needs.

    ``populate_existing`` refreshes the instance already held by the identity
    map (the session does not expire on commit) without expiring anything
    else the caller may still be using.
    """
    result = await db.execute(
        _management_query()
        .where(Partner.id == partner_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one()


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #


async def _assert_under_active_cap(db: AsyncSession, owner_op_id: str) -> None:
    """Enforce the per-OP cap on *active* collectivité keys.

    The owner OP row is locked for the rest of the transaction so two
    concurrent creations cannot both pass the count and overshoot the cap.
    """
    await db.execute(
        select(OrganismePublic.id)
        .where(OrganismePublic.id == owner_op_id)
        .with_for_update()
    )
    actives = (
        await db.execute(
            select(func.count())
            .select_from(Partner)
            .where(Partner.owner_op_id == owner_op_id, _active_clause())
        )
    ).scalar_one()
    if actives >= PARTNER_KEY_MAX_ACTIVE_PER_OP:
        raise PartnerKeyLimitReachedError(PARTNER_KEY_MAX_ACTIVE_PER_OP)


async def create_partner_key(
    db: AsyncSession,
    data: PartnerKeyCreate,
    created_by_user_id: UUID,
) -> PartnerKeyCreateResponse:
    """Create a new API key and return it once with its plaintext secret.

    An internal key (``data.owner_op_id`` null) reaches what its ``portee``
    says; a collectivité key reaches its owner OP only and counts toward that
    OP's cap of active keys. Authorization is the caller's job
    (``partner_permission.assert_can_create_key``).
    """
    settings = get_partner_key_settings()
    full_key, key_prefix, key_hash = generate_api_key(settings.prefix)

    scope_map = data.to_scope_map()
    await _validate_op_ids(db, _op_ids_from_scope_map(scope_map))
    if data.owner_op_id is not None:
        await _assert_under_active_cap(db, data.owner_op_id)

    partner = Partner(
        name=data.name,
        commentaire=data.commentaire,
        owner_op_id=data.owner_op_id,
        key_prefix=key_prefix,
        key_hash=key_hash,
        created_by_user_id=created_by_user_id,
        expires_at=data.expires_at,
        rate_limit_per_min=data.rate_limit_per_min,
    )
    db.add(partner)
    await db.flush()
    db.add_all(_scope_rows(partner.id, scope_map))
    await db.commit()

    logger.info(
        f"Created partner key {partner.id} (prefix={key_prefix}, "
        f"reach={sorted(scope_map)}, owner_op={data.owner_op_id}) "
        f"by user {created_by_user_id}"
    )

    partner = await _reload(db, partner.id)
    return PartnerKeyCreateResponse(**_response_fields(partner), key=full_key)


async def list_partner_keys(
    db: AsyncSession,
    *,
    usage: PartnerKeyUsage | None = None,
    owner_op_ids: list[str] | None = None,
    q: str | None = None,
    actives_only: bool = False,
) -> PartnerKeyListResponse:
    """List keys (metadata only), newest first, with the screen counters.

    Args:
        usage: restrict to internal or collectivité keys; ``None`` = both.
        owner_op_ids: restrict collectivité keys to these owner OPs (an OP
            admin's listing); ``None`` = no ownership restriction (super admin).
        q: case-insensitive fragment matched on the name, the prefix, or the
            owner OP's name.
        actives_only: drop expired and revoked keys.

    ``nombre_actives`` counts the active keys of the same usage/ownership
    regardless of ``q`` and ``actives_only`` (tab counter and 10-key cap).
    """
    base_clauses = _usage_clause(usage, owner_op_ids)

    query = (
        _management_query()
        .outerjoin(OrganismePublic, Partner.owner_op_id == OrganismePublic.id)
        .where(*base_clauses)
    )
    if q:
        # autoescape: a typed "%" or "_" (every key prefix has one) is literal.
        term = q.strip()
        query = query.where(
            or_(
                Partner.name.icontains(term, autoescape=True),
                Partner.key_prefix.icontains(term, autoescape=True),
                OrganismePublic.nom.icontains(term, autoescape=True),
            )
        )
    if actives_only:
        query = query.where(_active_clause())
    query = query.order_by(Partner.created_at.desc())

    partners = (await db.execute(query)).scalars().unique().all()

    nombre_actives = (
        await db.execute(
            select(func.count())
            .select_from(Partner)
            .where(*base_clauses, _active_clause())
        )
    ).scalar_one()

    items = [to_response(partner) for partner in partners]
    return PartnerKeyListResponse(
        items=items, total=len(items), nombre_actives=nombre_actives
    )


async def get_partner_key_or_404(db: AsyncSession, partner_key_id: UUID) -> Partner:
    """Fetch a key with everything the response needs, or raise 404."""
    result = await db.execute(_management_query().where(Partner.id == partner_key_id))
    partner = result.scalar_one_or_none()
    if partner is None:
        raise PartnerKeyNotFoundError(partner_key_id)
    return partner


async def update_partner_key(
    db: AsyncSession, partner: Partner, data: PartnerKeyUpdate
) -> PartnerKeyResponse:
    """Partially update a key's label, comment, rate limit, reach and scopes.

    When ``portee``/``scopes`` are provided, the key's scope rows are fully
    replaced by the new mapping (declarative — the mapping is the complete
    desired state). The expiry and the secret are never touched here. A
    revoked key is frozen: editing it raises 409, like revoking it again.
    """
    if partner.revoked_at is not None:
        raise PartnerKeyAlreadyRevokedError()

    updates = data.model_dump(
        exclude_unset=True, include={"name", "commentaire", "rate_limit_per_min"}
    )
    for field, value in updates.items():
        setattr(partner, field, value)

    scope_map = data.to_scope_map()
    if scope_map is not None:
        await _validate_op_ids(db, _op_ids_from_scope_map(scope_map))
        # Delete the current rows before inserting the new ones: the unit of
        # work flushes INSERTs before orphan DELETEs, so any (op_id, scope)
        # pair kept by the new reach would hit the unique constraint.
        partner.op_scopes.clear()
        await db.flush()
        partner.op_scopes = _scope_rows(partner.id, scope_map)

    await db.commit()

    logger.info(f"Updated partner key {partner.id}: {sorted(data.model_fields_set)}")

    return to_response(await _reload(db, partner.id))


async def revoke_partner_key(
    db: AsyncSession, partner: Partner, revoked_by_user_id: UUID
) -> PartnerKeyResponse:
    """Revoke a key (idempotency guarded: re-revoking raises 409)."""
    if partner.revoked_at is not None:
        raise PartnerKeyAlreadyRevokedError()

    partner.revoked_at = datetime.now(UTC)
    partner.revoked_by_user_id = revoked_by_user_id

    await db.commit()

    logger.info(f"Revoked partner key {partner.id} by user {revoked_by_user_id}")

    return to_response(await _reload(db, partner.id))


async def get_partner_me(db: AsyncSession, partner_id: UUID) -> PartnerMeResponse:
    """Self-description of an authenticated key, OPs and scopes loaded."""
    return to_me_response(await _reload(db, partner_id))


async def get_partner_by_hash(db: AsyncSession, key_hash: str) -> Partner | None:
    """Fetch a partner by its key hash for authentication (status not enforced)."""
    result = await db.execute(select(Partner).where(Partner.key_hash == key_hash))
    return result.scalar_one_or_none()
