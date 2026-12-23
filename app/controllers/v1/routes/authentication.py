from fastapi import APIRouter, Depends, Request, Response, status
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authentication import (
    get_http_client,
)
from app.core.settings import (
    CryptographySettings,
    Settings,
    get_cryptography_settings,
    get_settings,
)
from app.db.database import get_db
from app.schemas.authentication import (
    AuthResponse,
    LoginRequest,
    MagicLinkConsumeRequest,
    MagicLinkRequest,
    RefreshTokenRequest,
)
from app.schemas.session import RequestMetadata
from app.schemas.user import (
    UserPreferencesResponse,
    UserPreferencesUpdate,
    UserResponse,
)
from app.services.authentication import (
    get_current_user_from_token,
    handle_login,
    handle_logout,
    handle_token_refresh,
)
from app.services.authorization import authorize_authenticated
from app.services.identity_provider import IdentityProvider, get_identity_provider
from app.services.magic_link import (
    handle_magic_link_consume,
    handle_magic_link_request,
)
from app.services.user import update_user_preferences
from app.utils.jwt import get_access_token
from app.utils.session import extract_request_metadata


router = APIRouter(prefix="/auth")


@router.get("/me", response_model=UserResponse)
async def get_current_user(
    access_token: str = Depends(get_access_token),
    db: AsyncSession = Depends(get_db),
    crypto: CryptographySettings = Depends(get_cryptography_settings),
) -> UserResponse:
    return await get_current_user_from_token(token=access_token, crypto=crypto, db=db)


@router.patch(
    "/me/preferences",
    response_model=UserPreferencesResponse,
    summary="Merge display preferences into the current user's account",
    description="Writes the given keys into the preferences of the authenticated "
    "user and keeps every other key. The preferences are owned by the front "
    "(tutorials seen, panels hidden...) and come back in `GET /auth/me`.",
    responses={
        422: {
            "description": "Invalid key or value, or the merged bag would exceed "
            "the maximum number of keys"
        },
    },
)
async def update_current_user_preferences(
    payload: UserPreferencesUpdate,
    current_user: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> UserPreferencesResponse:
    """Shallow-merge the display preferences of the authenticated user."""
    merged = await update_user_preferences(
        user_id=current_user.id, preferences=payload.preferences, db=db
    )
    return UserPreferencesResponse(preferences=merged)


@router.post(
    "/login",
    response_model=AuthResponse,
    name="Authentication:init-the-token-and-get-user-info",
    responses={
        403: {
            "description": "Organisation on the exclusion list (state services "
            "and operators): no account and no session are created",
            "content": {
                "application/json": {
                    "example": {
                        "message": "Votre organisme n'a pas accès à IPPER.",
                        "name": "OrganismeExcluError",
                        "status_code": 403,
                        "details": {
                            "siren": "385290309",
                            "nom": "AGENCE DE L'ENVIRONNEMENT ET DE LA MAITRISE DE L'ENERGIE",
                            "email": "prenom.nom@ademe.fr",
                            "logoutUrl": "https://proconnect.example/api/v2/session/end?id_token_hint=...",
                        },
                    }
                }
            },
        }
    },
)
async def login(
    request: Request,
    payload: LoginRequest,
    metadata: RequestMetadata = Depends(extract_request_metadata),
    provider: IdentityProvider = Depends(get_identity_provider),
    client: httpx.AsyncClient = Depends(get_http_client),
    session_crypto: CryptographySettings = Depends(get_cryptography_settings),
    db: AsyncSession = Depends(get_db),
):
    return await handle_login(
        request,
        payload,
        provider,
        client,
        db,
        session_crypto,
        metadata,
    )


@router.post(
    "/magic-link",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request a magic login link by email (review apps POC)",
    responses={
        202: {"description": "Accepted — same response whether the account exists"},
        403: {"description": "Not available on this environment"},
    },
)
async def send_magic_link(
    payload: MagicLinkRequest,
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Send a magic login link to an existing account (silently ignores unknown emails)."""
    await handle_magic_link_request(
        email=payload.email,
        db=db,
        settings=settings,
    )


@router.post(
    "/magic-link/consume",
    response_model=AuthResponse,
    status_code=status.HTTP_200_OK,
    summary="Exchange a magic link token for a session (review apps POC)",
    responses={
        401: {"description": "Invalid or expired magic link"},
        403: {"description": "Not available on this environment"},
    },
)
async def create_magic_link_session(
    payload: MagicLinkConsumeRequest,
    metadata: RequestMetadata = Depends(extract_request_metadata),
    settings: Settings = Depends(get_settings),
    session_crypto: CryptographySettings = Depends(get_cryptography_settings),
    db: AsyncSession = Depends(get_db),
):
    """Consume a magic link token and open a regular application session."""
    return await handle_magic_link_consume(
        token=payload.token,
        db=db,
        settings=settings,
        session_crypto=session_crypto,
        metadata=metadata,
    )


@router.post("/logout", status_code=status.HTTP_200_OK)
async def logout(
    request: Request,
    access_token: str = Depends(get_access_token),
    db: AsyncSession = Depends(get_db),
    crypto: CryptographySettings = Depends(get_cryptography_settings),
    provider: IdentityProvider = Depends(get_identity_provider),
    client: httpx.AsyncClient = Depends(get_http_client),
) -> Response:
    return await handle_logout(
        token=access_token,
        crypto=crypto,
        db=db,
        provider=provider,
        client=client,
        request=request,
    )


@router.post(
    "/refresh",
    response_model=AuthResponse,
    status_code=status.HTTP_200_OK,
    summary="Refresh access token",
    responses={
        401: {"description": "Invalid, expired, or revoked refresh token"},
    },
)
async def refresh_tokens(
    payload: RefreshTokenRequest,
    db: AsyncSession = Depends(get_db),
    crypto: CryptographySettings = Depends(get_cryptography_settings),
):
    """Refresh access token using refresh token.

    This endpoint exchanges a valid refresh token for new access and refresh tokens.
    The old refresh token is invalidated (rotation) to prevent token reuse attacks.

    - **refresh_token**: The refresh token received during login or previous refresh

    Returns:
        AuthResponse with new access_token, refresh_token, and user information

    Raises:
        401: If refresh token is invalid, expired, or session has been revoked
    """
    return await handle_token_refresh(
        refresh_token=payload.refresh_token,
        db=db,
        crypto=crypto,
    )
