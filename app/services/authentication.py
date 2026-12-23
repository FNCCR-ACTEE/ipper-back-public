"""Service for authentication operations: login, logout, and token refresh."""

from datetime import datetime, timedelta
import logging
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import CryptographySettings
from app.enums.login_methode import LoginMethodeEnum
from app.exceptions.auth import (
    IdentityProviderUnavailableError,
    OrganismeExcluError,
    RefreshTokenExpiredError,
    RefreshTokenInvalidError,
)
from app.models.user import User
from app.schemas.authentication import AuthResponse, LoginRequest
from app.schemas.session import RequestMetadata
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleDetailResponse
from app.services.audit.helper import log_login_audit
from app.services.identity_provider import IdentityProvider
from app.services.organisme_exclu import (
    get_organisme_exclu,
    resolve_nom_organisme_exclu,
)
from app.services.organisme_public import is_user_from_private_org
from app.services.session import (
    cleanup_expired_user_sessions,
    get_active_user_session,
    get_session_by_refresh_hash,
    invalidate_user_session,
    save_user_session,
    update_session_tokens,
)
from app.services.user import (
    build_user_response,
    create_user,
    get_user_by_email,
    get_user_by_id,
    increment_user_login_count,
    load_principal,
    load_roles_with_organisme_details,
    send_welcome_email,
    update_user_info_if_needed,
)
from app.utils.jwt import (
    create_access_token,
    create_refresh_token,
    decode_jwt,
    hash_refresh_token,
    verify_refresh_token,
)
from app.utils.redirect import (
    get_idp_login_redirect_uri,
    get_idp_logout_redirect_uri,
)
from app.utils.session import build_user_session
from app.utils.user import organisme_principal
from app.worker.tasks.user_lifecycle import send_welcome_reminder


logger = logging.getLogger(__name__)


async def _defer_welcome_reminder(user_id: UUID) -> None:
    """Defer the J+1 login-reminder email 24h after signup.

    Deferring must never raise into the login flow: if the Procrastinate
    connector is unavailable, the reminder is dropped and logged rather than
    failing the login. A per-user ``queueing_lock`` makes the defer idempotent
    so two rapid signups cannot schedule the reminder twice.
    """
    try:
        await send_welcome_reminder.configure(
            schedule_in={"hours": 24},
            queueing_lock=f"welcome-reminder-defer-{user_id}",
        ).defer_async(user_id=str(user_id))
    except Exception:
        logger.exception("Failed to defer welcome reminder for user %s", user_id)


async def _provider_logout_url(
    provider: IdentityProvider,
    id_token: str,
    post_logout_redirect_uri: str,
    client: httpx.AsyncClient,
) -> str | None:
    """Logout URL of the provider, None when the provider cannot be reached.

    The IPPER side is already settled when it is asked (session revoked,
    login refused): a provider outage must not turn it into an error, the
    front then falls back to its own login page.
    """
    try:
        return await provider.logout_url(id_token, post_logout_redirect_uri, client)
    except IdentityProviderUnavailableError:
        logger.warning("Identity provider unreachable: logout URL left empty")
        return None


async def handle_login(
    request: Request,
    payload: LoginRequest,
    provider: IdentityProvider,
    client: httpx.AsyncClient,
    db: AsyncSession,
    session_crypto: CryptographySettings,
    metadata: RequestMetadata,
) -> AuthResponse:
    """Handle the OAuth login flow of the identity provider of the environment."""
    # Dynamic redirect URI based on the request origin
    redirect_uri = get_idp_login_redirect_uri(request)

    connexion = await provider.authenticate(
        payload.code, payload.nonce, redirect_uri, client
    )
    identite = connexion.identite
    logger.info("Login: identity provider subject %s", identite.sub)
    existing_user: User | None = await get_user_by_email(identite.email, db)

    # State services and operators have no access to IPPER (IS-2154): stop
    # before any account-creation step. Nothing is created, an existing
    # account gets no session and loses the ones it has. Without a SIRET from
    # the provider, the one of the account applies, as on a token refresh or
    # a magic link login.
    siret = identite.siret or (
        existing_user.proconnect_siret if existing_user else None
    )
    organisme_exclu = await get_organisme_exclu(db, siret)
    if organisme_exclu is not None:
        siren = organisme_exclu.siren
        logger.info("Login refused: SIREN %s is on the exclusion list", siren)
        nom = await resolve_nom_organisme_exclu(organisme_exclu)
        if existing_user:
            await invalidate_user_session(existing_user.id, db)
        raise OrganismeExcluError(
            siren=siren,
            nom=nom,
            email=identite.email,
            logout_url=await _provider_logout_url(
                provider,
                connexion.id_token,
                get_idp_logout_redirect_uri(request),
                client,
            ),
        )

    if not existing_user:
        existing_user = await create_user(identite, db)
        # Queued on the worker: a failure to queue is logged, never blocks login.
        # A private-organisation account still awaits FNCCR validation: its
        # welcome email is sent when its access request is accepted (IS-1761).
        if not await is_user_from_private_org(db, existing_user.proconnect_siret):
            await send_welcome_email(existing_user)
        # J+1 login reminder — deferred 24h; eligibility re-checked at execution
        await _defer_welcome_reminder(existing_user.id)
    else:
        existing_user = await update_user_info_if_needed(existing_user, identite, db)

    return await create_session_for_user(
        user=existing_user,
        db=db,
        session_crypto=session_crypto,
        metadata=metadata,
        methode=provider.methode,
        fournisseur=provider.provider_name,
        proconnect_id_token=connexion.id_token,
        proconnect_refresh_token=connexion.refresh_token,
    )


def _organisme_principal(
    user: User, roles: dict[str, UserRoleDetailResponse]
) -> tuple[str | None, str | None]:
    """Main OP of a user for its LOGIN event, from the roles dict already
    loaded for the response (rule in ``organisme_principal``, shared with the
    activity statistics)."""
    directs = {
        op_id: detail
        for op_id, detail in roles.items()
        if detail.op_detail is not None and not detail.is_inherited
    }
    op_id = organisme_principal(
        user.proconnect_siret,
        ((op_id, d.role, d.op_detail.nom) for op_id, d in directs.items()),  # type: ignore[union-attr]
    )
    if op_id is None:
        return None, None
    return op_id, directs[op_id].op_detail.nom  # type: ignore[union-attr]


async def create_session_for_user(
    user: User,
    db: AsyncSession,
    session_crypto: CryptographySettings,
    metadata: RequestMetadata,
    *,
    methode: LoginMethodeEnum,
    fournisseur: str | None = None,
    proconnect_id_token: str | None = None,
    proconnect_refresh_token: str | None = None,
) -> AuthResponse:
    """Create an application session for a user and build the auth response.

    Shared by the identity provider login flow and the magic link flow: the
    session row, the token pair and the response contract are identical — only
    the provider tokens are absent on a magic-link session. ``methode`` names
    the flow in the LOGIN audit event written for the connection, and
    ``fournisseur`` the identity provider (``OIDC_PROVIDER_NAME``) when there
    is one.
    """
    # Read before the counter moves: the first login of an account is the
    # onboarding signal the activity reporting needs.
    premiere_connexion = not user.nombre_connexions
    app_token = create_access_token(user, session_crypto)
    refresh_token = create_refresh_token()

    session_entry = build_user_session(
        user=user,
        app_token=app_token,
        refresh_token=refresh_token,
        proconnect_id_token=proconnect_id_token,
        proconnect_refresh_token=proconnect_refresh_token,
        metadata=metadata,
        session_crypto=session_crypto,
    )

    await save_user_session(session_entry, db)

    # The login is now irreversibly successful: count it. Placed after the
    # session commit so a provider exchange failing earlier never inflates
    # the counter. Deliberately absent from handle_token_refresh: rotating a
    # token is not a new login.
    await increment_user_login_count(user.id, db)
    # The SQL-side increment expires the touched ORM attributes (the counter,
    # updated_at); reload the row so the response below reads them without
    # lazy IO in a sync context.
    await db.refresh(user)

    # Calculate token expiration times in seconds
    expires_in: int = int(
        (session_entry.expires_at - session_entry.issued_at).total_seconds()
    )
    if session_entry.refresh_expires_at is not None:
        refresh_expires_in: int = int(
            (session_entry.refresh_expires_at - session_entry.issued_at).total_seconds()
        )
    else:
        refresh_expires_in = 0

    roles = await load_roles_with_organisme_details(
        user=user, db=db, parents_only=False
    )
    user_schema = build_user_response(user, roles)

    # One LOGIN event per connection, never on a token refresh. Written after
    # the session commit and the roles load, so a failed login leaves no trace
    # and the event can carry the user's main OP.
    op_id, op_name = _organisme_principal(user, roles)
    await log_login_audit(
        user,
        methode,
        metadata,
        premiere_connexion,
        fournisseur=fournisseur,
        op_id=op_id,
        op_name=op_name,
    )

    auth_response = AuthResponse(
        access_token=app_token,
        expires_in=expires_in,
        user=user_schema,
        id_token_proconnect=proconnect_id_token or "",
        refresh_token=refresh_token,
        refresh_expires_in=refresh_expires_in,
    )

    # Cleanup of expired sessions for this user
    try:
        deleted = await cleanup_expired_user_sessions(user.id, db)
        if deleted:
            logger.info(f"Cleaned up {deleted} expired sessions for user {user.id}")
    except Exception:
        logger.warning("Failed to cleanup expired sessions", exc_info=True)

    return auth_response


async def handle_logout(
    token: str,
    crypto: CryptographySettings,
    db: AsyncSession,
    provider: IdentityProvider,
    client: httpx.AsyncClient,
    request: Request,
) -> Response:
    """Handle logout and the termination of the identity provider session."""
    payload = decode_jwt(token, crypto)
    user_id_str = payload.get("sub")

    proconnect_id_token = None
    if user_id_str:
        user_id = UUID(user_id_str)
        # Get session before invalidating to retrieve proconnect_id_token
        session = await get_active_user_session(user_id, db)
        if session:
            proconnect_id_token = session.proconnect_id_token

        # Invalidate the session
        await invalidate_user_session(user_id, db)

    if not proconnect_id_token:
        # Session opened without the identity provider (e.g. magic link): no
        # upstream session to terminate, and redirecting to the provider with
        # an empty id_token_hint strands the user there. The front falls
        # back to its own login page when logout_url is null.
        return JSONResponse(content={"logout_url": None})

    logout_url = await _provider_logout_url(
        provider, proconnect_id_token, get_idp_logout_redirect_uri(request), client
    )

    # Complete logout URL for a GET redirect (null: the front goes to its
    # own login page)
    return JSONResponse(content={"logout_url": logout_url})


async def get_current_user_from_token(
    token: str, crypto: CryptographySettings, db: AsyncSession
) -> UserResponse:
    """Extract and return user information from JWT token."""
    payload = decode_jwt(token, crypto)
    return await load_principal(payload["sub"], db)


async def handle_token_refresh(
    refresh_token: str,
    db: AsyncSession,
    crypto: CryptographySettings,
) -> JSONResponse:
    """Handle token refresh with rotation.

    Flow:
    1. Find session by refresh token hash (filters inactive sessions)
    2. Validate refresh token not expired
    3. Load user data
    4. Generate new access token
    5. Generate new refresh token (rotation)
    6. Update session in database
    7. Return new AuthResponse

    Args:
        refresh_token: The refresh token to validate and exchange.
        db: Database session.
        crypto: Cryptography settings for token generation.

    Returns:
        JSONResponse containing new AuthResponse with rotated tokens.

    Raises:
        RefreshTokenInvalidError: If token is invalid or not found.
        RefreshTokenExpiredError: If refresh token is expired.
    """
    # Find session by refresh token hash
    # Note: get_session_by_refresh_hash already filters by is_active=True
    refresh_hash = hash_refresh_token(refresh_token)
    session = await get_session_by_refresh_hash(refresh_hash, db)

    if session is None:
        logger.warning("Refresh token not found or session inactive")
        raise RefreshTokenInvalidError()

    # Verify the refresh token matches (timing-safe comparison)
    if not verify_refresh_token(refresh_token, session.refresh_token_hash):
        logger.warning("Refresh token verification failed")
        raise RefreshTokenInvalidError()

    # Check if refresh token is expired
    tz_info = ZoneInfo("Europe/Paris")
    now = datetime.now(tz_info)
    if session.refresh_expires_at and session.refresh_expires_at < now:
        logger.warning(f"Refresh token expired for session {session.id}")
        raise RefreshTokenExpiredError()

    # Load user data
    user: User = await get_user_by_id(user_id=session.user_id, db=db)

    # An organisation added to the exclusion list ends its open sessions at
    # the next refresh (IS-2154).
    if await get_organisme_exclu(db, user.proconnect_siret) is not None:
        logger.info("Token refresh refused: user %s is on the exclusion list", user.id)
        await invalidate_user_session(user.id, db)
        raise RefreshTokenInvalidError()

    # Generate new tokens (rotation)
    new_access_token = create_access_token(user, crypto)
    new_refresh_token = create_refresh_token()
    new_refresh_hash = hash_refresh_token(new_refresh_token)

    # Calculate new expiration times
    new_expires_at = now + timedelta(minutes=crypto.token_duration)
    new_refresh_expires_at = now + timedelta(minutes=crypto.refresh_token_duration)

    # Update session with rotated tokens
    await update_session_tokens(
        session=session,
        new_app_token=new_access_token,
        new_refresh_hash=new_refresh_hash,
        new_expires_at=new_expires_at,
        new_refresh_expires_at=new_refresh_expires_at,
        db=db,
    )

    logger.info(f"Token refresh successful for user {user.id}, tokens rotated")

    # Calculate expiration times in seconds
    expires_in = int(crypto.token_duration * 60)
    refresh_expires_in = int(crypto.refresh_token_duration * 60)

    # Load user roles
    roles = await load_roles_with_organisme_details(
        user=user, db=db, parents_only=False
    )

    # Build user response
    user_schema = build_user_response(user, roles)

    # Build response
    auth_response = AuthResponse(
        access_token=new_access_token,
        expires_in=expires_in,
        user=user_schema,
        id_token_proconnect=session.proconnect_id_token or "",
        refresh_token=new_refresh_token,
        refresh_expires_in=refresh_expires_in,
    )

    return JSONResponse(content=jsonable_encoder(auth_response))
