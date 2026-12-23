"""Utilities for session metadata extraction and session object creation."""

from datetime import UTC, datetime, timedelta

from fastapi import Request
from user_agents import parse

from app.core.settings import CryptographySettings
from app.models.session import SessionUser
from app.models.user import User
from app.schemas.session import RequestMetadata
from app.utils.client_ip import get_client_ip
from app.utils.jwt import hash_refresh_token


def extract_request_metadata(request: Request) -> RequestMetadata:
    # IP : jamais lue depuis un header (voir app/utils/client_ip.py)
    ip = get_client_ip(request)

    # User-Agent brut
    ua_string = request.headers.get("user-agent", "unknown")
    user_agent = parse(ua_string)

    # Infos analysées
    browser = f"{user_agent.browser.family} {user_agent.browser.version_string}"
    os = f"{user_agent.os.family} {user_agent.os.version_string}"
    device = (
        "Mobile"
        if user_agent.is_mobile
        else "Tablet"
        if user_agent.is_tablet
        else "PC"
        if user_agent.is_pc
        else "Other"
    )

    return RequestMetadata(
        ip=ip,
        user_agent=ua_string,
        browser=browser,
        os=os,
        device=device,
    )


def build_user_session(
    user: User,
    app_token: str,
    refresh_token: str,
    metadata: RequestMetadata,
    session_crypto: CryptographySettings,
    proconnect_id_token: str = None,
    proconnect_refresh_token: str = None,
) -> SessionUser:
    """
    Create a new user session entry with refresh token support.

    Args:
        user: The authenticated user
        app_token: Application JWT token for API authentication
        refresh_token: Refresh token (will be hashed before storage)
        metadata: Request metadata (IP, user agent, device info)
        session_crypto: Cryptography settings for token expiration
        proconnect_id_token: ProConnect ID token (for logout)
        proconnect_refresh_token: ProConnect refresh token (for silent refresh)

    Returns:
        SessionUser: New session instance ready to be saved to database
    """
    issued_at = datetime.now(UTC)
    expires_at = issued_at + timedelta(minutes=session_crypto.token_duration)
    refresh_expires_at = issued_at + timedelta(
        minutes=session_crypto.refresh_token_duration
    )

    return SessionUser(
        user_id=user.id,
        app_token=app_token,
        refresh_token_hash=hash_refresh_token(refresh_token),
        refresh_expires_at=refresh_expires_at,
        proconnect_id_token=proconnect_id_token,
        proconnect_refresh_token=proconnect_refresh_token,
        issued_at=issued_at,
        expires_at=expires_at,
        ip=metadata.ip,
        user_agent=metadata.user_agent,
        device=metadata.device,
        os=metadata.os,
        browser=metadata.browser,
        is_active=True,
    )
