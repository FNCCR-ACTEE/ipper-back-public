from pydantic import ConfigDict, Field

from app.schemas.base import APIModel


class ConfigurationResponse(APIModel):
    """Public runtime configuration consumed by the frontend at startup.

    Only exposes values that are public by nature (they end up in the
    browser's authorize URL anyway). The client secret of the identity
    provider must never appear here.
    """

    auth_provider_name: str = Field(
        ...,
        description=(
            "Name of the identity provider of the environment (OIDC_PROVIDER_NAME): "
            "the front shows the ProConnect button for ProConnect, a generic "
            "« Se connecter avec {nom} » button otherwise"
        ),
    )
    authorization_url: str = Field(
        ..., description="Ready-to-use authorization endpoint of the identity provider"
    )
    client_id: str = Field(..., description="OAuth2 client id at the identity provider")
    scope: str = Field(
        ...,
        description="Space-separated scopes to ask in the authorization request",
    )
    mcp_url: str | None = Field(
        default=None,
        description=(
            "URL du serveur MCP à déclarer dans un assistant (connexion OAuth via "
            "le fournisseur d'identité); null quand la connexion OAuth n'est pas activée."
        ),
    )
    mcp_connector_name: str | None = Field(
        default=None,
        description=(
            "Nom proposé pour le connecteur dans l'assistant (ipper-<environnement>-"
            "oauth, ipper-oauth en production); null quand la connexion OAuth n'est "
            "pas activée."
        ),
    )
    feature_flags: list[str] = Field(
        default_factory=list,
        description=(
            "Names of the front feature flags currently enabled (managed from the "
            "admin UI). Public by nature: they only reveal which UI features are on."
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "authProviderName": "ProConnect",
                    "authorizationUrl": "https://fca.integ01.dev-agentconnect.fr/api/v2/authorize",
                    "clientId": "0123456789abcdef0123456789abcdef",  # pragma: allowlist secret
                    "scope": "openid given_name usual_name email uid siret",
                    "mcpUrl": "https://dev.ipper.fr/api/mcp",
                    "mcpConnectorName": "ipper-develop-oauth",
                    "featureFlags": ["siteTableInlineEdit"],
                }
            ]
        }
    )
