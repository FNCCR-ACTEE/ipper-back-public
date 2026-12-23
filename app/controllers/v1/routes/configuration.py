"""Public runtime configuration endpoint.

The frontend fetches the name, authorization URL, client id and scopes of the
identity provider here at login time instead of baking them into its build
(one image per environment otherwise). The route is intentionally unauthenticated: both
values are public by nature — they appear in the browser's authorize URL
during any login. The MCP connector URL, shown to the administrators, is
public too (its discovery document is).
"""

from typing import Annotated

from fastapi import APIRouter, Depends
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authentication import get_http_client
from app.core.settings import (
    McpSettings,
    Settings,
    get_mcp_settings,
    get_settings,
)
from app.db.database import get_db
from app.mcp.oauth import mcp_connector_name, mcp_public_url
from app.schemas.configuration import ConfigurationResponse
from app.services.feature_flag import get_enabled_feature_flag_names
from app.services.identity_provider import IdentityProvider, get_identity_provider


router = APIRouter(prefix="/config")


@router.get(
    "",
    summary="Get the public runtime configuration",
    description=(
        "Return the public configuration the frontend needs at runtime: "
        "the name, authorization URL, client id and scopes of the identity "
        "provider, "
        "and the names of the "
        "enabled front feature flags. No authentication required — these "
        "values are public by nature."
    ),
    response_model=ConfigurationResponse,
)
async def get_configuration(
    db: Annotated[AsyncSession, Depends(get_db)],
    provider: IdentityProvider = Depends(get_identity_provider),
    client: httpx.AsyncClient = Depends(get_http_client),
    mcp: McpSettings = Depends(get_mcp_settings),
    settings: Settings = Depends(get_settings),
) -> ConfigurationResponse:
    mcp_oauth_available = mcp.enabled and mcp.oauth_enabled
    return ConfigurationResponse(
        auth_provider_name=provider.provider_name,
        authorization_url=await provider.authorization_url(client),
        client_id=provider.client_id,
        scope=" ".join(provider.scopes),
        mcp_url=mcp_public_url() if mcp_oauth_available else None,
        mcp_connector_name=(
            mcp_connector_name(settings.environment) if mcp_oauth_available else None
        ),
        feature_flags=await get_enabled_feature_flag_names(db),
    )
