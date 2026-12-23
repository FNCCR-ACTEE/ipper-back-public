"""FastAPI dependencies for the partner sub-API (API-key authentication).

Structural mirror of the JWT dependencies (``dependencies/authorization.py``),
all router-/route-level (no global middleware, so the existing JWT routes are
untouched):

- ``current_partner_dependency``: resolve the ``Authorization: Bearer <key>``
  header to a :class:`~app.schemas.partner.PartnerResponse` — analogue of
  ``current_user_dependency`` (401 on missing/unknown/revoked/expired).
- ``authorize_api(permission, module, *, op_from)``: the API-key analogue of
  ``authorize()`` — same signature, but scope-based (``is_allowed_api``) rather
  than role-based (``is_allowed``). Territory confinement is implicit: the key
  only reaches OPs it carries a scope on (or "global").
"""

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import audit_source_ctx
from app.core.settings import get_partner_key_settings
from app.db.database import (
    db as database,
    get_db,
)
from app.enums.audit_source import AuditSourceEnum
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.partner import (
    PartnerKeyExpiredError,
    PartnerKeyInvalidError,
    PartnerKeyRateLimitedError,
    PartnerKeyRevokedError,
    PartnerKeyScopeDeniedError,
)
from app.models.partner import Partner
from app.schemas.partner import PartnerResponse
from app.services import partner_rate_limit
from app.services.authorization import resolve_request_op_ids
from app.services.partner import build_scope_map, get_partner_by_hash
from app.services.permission import is_allowed_api
from app.utils.api_key import hash_api_key


logger = logging.getLogger(__name__)

# Only refresh last_used_at when the previous value is older than this, to avoid
# a DB write on every single request.
_LAST_USED_THROTTLE_SECONDS = 60

# Dedicated bearer scheme for the partner API. auto_error=False so we raise our
# own 401 (PartnerKeyInvalidError) instead of the default 403. The explicit
# ``scheme_name`` is what FastAPI advertises in the partner sub-app OpenAPI
# (and drives its Swagger "Authorize" button) — see app/partner_api.py.
PARTNER_KEY_SCHEME_NAME = "PartnerApiKey"
partner_key_bearer = HTTPBearer(
    scheme_name=PARTNER_KEY_SCHEME_NAME,
    auto_error=False,
    description="Clé d'API partenaire créée par un admin IPPER.",
)


async def _touch_last_used(partner_id: UUID, previous: datetime | None) -> None:
    """Best-effort, throttled update of ``last_used_at`` in a fresh session."""
    now = datetime.now(UTC)
    if (
        previous is not None
        and (now - previous).total_seconds() < _LAST_USED_THROTTLE_SECONDS
    ):
        return
    try:
        async with database.session_factory() as session:
            await session.execute(
                update(Partner).where(Partner.id == partner_id).values(last_used_at=now)
            )
            await session.commit()
    except Exception:  # nosec B110 — never fail a request over a usage timestamp
        logger.debug("Failed to update last_used_at for partner %s", partner_id)


async def current_partner_dependency(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(partner_key_bearer),
    db: AsyncSession = Depends(get_db),
) -> PartnerResponse:
    """Authenticate a partner request from its bearer API key.

    The API-key analogue of ``current_user_dependency``. Also enforces the
    key's rate limit (its own ``rate_limit_per_min`` or the configured default,
    ``0`` = unlimited): past the limit the request is refused with 429 and a
    ``Retry-After`` header, before any route logic runs.
    """
    if credentials is None or not credentials.credentials:
        raise PartnerKeyInvalidError()

    key_hash = hash_api_key(credentials.credentials.strip())
    partner = await get_partner_by_hash(db, key_hash)

    if partner is None:
        raise PartnerKeyInvalidError()
    if partner.revoked_at is not None:
        raise PartnerKeyRevokedError()
    if partner.expires_at is not None and partner.expires_at <= datetime.now(UTC):
        raise PartnerKeyExpiredError()

    # Expose to the audit middleware for traceability, and tag the business
    # audit rows written during this request as partner actions.
    request.state.partner_key_id = partner.id
    audit_source_ctx.set(AuditSourceEnum.partner)

    limit = partner_rate_limit.effective_limit(
        partner.rate_limit_per_min, get_partner_key_settings()
    )
    if limit > 0:
        now = datetime.now(UTC)
        if await partner_rate_limit.consume(db, partner.id, now) > limit:
            raise PartnerKeyRateLimitedError(
                partner_rate_limit.retry_after_seconds(now)
            )

    await _touch_last_used(partner.id, partner.last_used_at)

    return PartnerResponse(id=partner.id, scopes=build_scope_map(partner))


# ``op_from`` value for routes without OP context that any key holding the
# scope somewhere may call (referentiels): "global" would demand a global scope.
ANY_OP = "any"


@dataclass(frozen=True)
class RequiredScope:
    """The scope a partner route demands, carried by its ``authorize_api``
    dependency so the OpenAPI description can state it (see
    ``partner_routes/partner.py``).

    ``reach`` is ``"global"`` (global scope required: internal keys only),
    ``"any"`` (the scope on at least one OP) or ``"op"`` (the scope on every OP
    the request references).
    """

    scope: str  # "<module>:<permission>"
    reach: str


def authorize_api(
    permission: PermissionEnum,
    module: ModuleEnum,
    *,
    op_from: str,
):
    """Dependency factory: check the partner's scope on the request's OP(s).

    The API-key analogue of ``authorize()`` — same ``(permission, module, *,
    op_from)`` signature. The decision is scope-based (``is_allowed_api``): the
    key must carry ``module:permission`` on each resolved OP (or "global").
    Territory confinement is therefore implicit — no separate op-set check.

    Args:
        permission: Required permission (read, write, delete).
        module: Target module (energies_pdl, sites_batiments, ...).
        op_from: OP-resolution spec, same grammar as ``authorize()``, plus
            ``"any"``: no OP context, the key only has to carry the scope on
            at least one OP (or globally) — for referentiels.
    """

    async def _check(
        request: Request,
        partner: PartnerResponse = Depends(current_partner_dependency),
        db: AsyncSession = Depends(get_db),
    ) -> PartnerResponse:
        # Referentiel: any key holding the scope somewhere may read it.
        if op_from == ANY_OP:
            if not any(
                is_allowed_api(partner, op_key, permission, module)
                for op_key in partner.scopes
            ):
                raise PartnerKeyScopeDeniedError()
            return partner

        # Resolve the referenced OP(s) — this also enforces resource existence
        # (404), consistently with the JWT routes. A "global" op_from yields [].
        op_ids = await resolve_request_op_ids(request, db, op_from)

        # No OP context (global route) → require a "global" scope entry.
        if not op_ids:
            if not is_allowed_api(partner, None, permission, module):
                raise PartnerKeyScopeDeniedError()
            return partner

        # Otherwise the key must carry the scope on every referenced OP (its
        # own scope on that OP, or a "global" scope).
        for op_id in op_ids:
            if not is_allowed_api(partner, op_id, permission, module):
                raise PartnerKeyScopeDeniedError()

        return partner

    _check.required_scope = RequiredScope(
        scope=f"{module.value}:{permission.value}",
        reach=op_from if op_from in ("global", ANY_OP) else "op",
    )
    return Depends(_check)
