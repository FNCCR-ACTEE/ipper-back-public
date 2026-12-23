"""Authentication schemas for login, token refresh and logout."""

from pydantic import EmailStr, Field

from app.schemas.base import APIModel
from app.schemas.user import UserResponse


class LoginRequest(APIModel):
    """Request payload of the identity provider OAuth login."""

    code: str = Field(min_length=1, description="Authorization code of the provider")
    nonce: str = Field(
        min_length=1, description="Nonce sent in the authorization request"
    )


class MagicLinkRequest(APIModel):
    """Request payload for a magic login link (review apps POC)."""

    email: EmailStr = Field(description="Email of an existing account")


class MagicLinkConsumeRequest(APIModel):
    """Request payload to exchange a magic link token for a session."""

    token: str = Field(description="Magic link token received by email")


class AuthResponse(APIModel):
    """Authentication response containing access and refresh tokens."""

    access_token: str = Field(description="JWT access token for API authentication")
    expires_in: int = Field(description="Access token expiration time in seconds")
    user: UserResponse = Field(description="Authenticated user information")
    id_token_proconnect: str = Field(
        description="ID token of the identity provider, for the logout"
    )

    # Refresh token fields (for 12h session support)
    refresh_token: str = Field(
        description="Refresh token for obtaining new access tokens"
    )
    refresh_expires_in: int = Field(
        description="Refresh token expiration time in seconds (12h = 43200)"
    )


class RefreshTokenRequest(APIModel):
    """Request payload for token refresh endpoint."""

    refresh_token: str = Field(
        ...,
        description="Refresh token to exchange for new access and refresh tokens",
        min_length=32,
    )
