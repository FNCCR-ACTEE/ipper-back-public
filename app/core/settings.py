from datetime import date
from functools import lru_cache
import os
from typing import Literal
from urllib.parse import quote

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.enums.mcp_write_mode import McpWriteModeEnum


# Canonical environment names: every layer of the chain (SOPS file basenames,
# GitHub Environments, image tags, Sentry tags) uses these exact values.
# "local" and "ci" are the only ones without a SOPS file. "review" is shared by
# every review app (one per branch); the per-app value (FRONT_URL) is
# injected by the review compose, not by the SOPS file.
EnvironmentName = Literal[
    "local",
    "ci",
    "develop",
    "staging",
    "e2e",
    "review",
    "ademe-integration",
    "ademe-recette",
    "ademe-preproduction",
    "ademe-production",
]


PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../"))

# Un seul fichier .env (contient toutes les variables)
env_file = os.path.join(PROJECT_ROOT, ".env")

# Vérification optionnelle (permettre absence en CI/CD avec variables d'environnement)
if not os.path.exists(env_file):
    import warnings

    warnings.warn(
        f"⚠️  .env file not found at {env_file}. "
        "Using environment variables only (expected in CI/CD).",
        UserWarning,
    )


class Settings(BaseSettings):
    debug: bool = Field(False, description="Mode debug")
    api_prefix: str = Field("/api", description="Préfixe de l'API")
    version: str = "0.0.1"
    default_api_version: str = Field("v1", description="Default API version")
    environment: EnvironmentName = Field(..., description="Environment (REQUIRED)")
    front_url: str = Field(
        default="http://localhost:4200",
        description="Frontend url pour les liens dans les emails (ex: https://dev.ipper.fr, http://localhost:4200)",
    )
    health_token: str = Field(
        default="",
        description="Static Bearer token for the /health endpoint (SHA2 256 bits)",
    )
    magic_link_enabled: bool = Field(
        default=False,
        description=(
            "Enable magic link login (review apps POC); "
            "hard-blocked on ademe environments regardless of this flag"
        ),
    )

    model_config = SettingsConfigDict(
        env_file=env_file, env_file_encoding="utf-8", extra="ignore"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


class AuditSettings(BaseSettings):
    """
    Configuration de l'audit de conformité.

    - sql_http_logs: Audit HTTP (AuditHttpMiddleware) + SQL listeners (INSERT/UPDATE/DELETE)
    - activity_logs: Logs d'activité métier (actions utilisateur, événements métier)
    """

    sql_http_logs: bool = Field(
        True,
        description="Active l'audit HTTP (audit_http_log) et SQL (audit_sql_log via listeners SQLAlchemy)",
    )
    activity_logs: bool = Field(
        True,
        description="Active les logs d'activité métier (audit des actions utilisateur)",
    )
    purge_cron: str = Field(
        "0 1 * * *",
        description=(
            "Cron (UTC) de la purge quotidienne des journaux techniques "
            "(audit_http_log, audit_sql_log) et des compteurs de débit de l'API partenaire"
        ),
    )
    log_retention_days: int = Field(
        90,
        ge=1,
        description=(
            "Conservation des journaux techniques en jours ; "
            "audit_activity (piste d'audit métier) n'est jamais purgé"
        ),
    )
    purge_batch_size: int = Field(
        10_000,
        ge=100,
        description="Lignes supprimées par lot pendant la purge (un commit par lot)",
    )

    model_config = SettingsConfigDict(
        env_prefix="AUDIT_",  # Variables: AUDIT_SQL_HTTP_LOGS, AUDIT_PURGE_CRON...
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_audit_settings() -> AuditSettings:
    return AuditSettings()


class PostgresSettings(BaseSettings):
    """Postgres connection settings, including the per-process pool sizing.

    The pool sizing is **per process**: every gunicorn worker (and the worker
    container) owns its own pool, so the number of connections held open scales
    with the process count. The defaults below keep the historical behaviour
    (SQLAlchemy's ``pool_size=5``/``max_overflow=10``, never recycled); the
    per-environment sizing is set through the environment files
    (``deployment/env/<environment>.env.enc.yaml``), like every other
    deployment variable.
    """

    database_user: str = Field(..., description="Database username (REQUIRED)")
    database_password: str = Field(..., description="Database password (REQUIRED)")
    database_host: str = Field(..., description="Database host (REQUIRED)")
    database_port: int = Field(..., description="Database port (REQUIRED)")
    database_name: str = Field(..., description="Database name (REQUIRED)")

    database_pool_size: int = Field(
        default=5,
        ge=1,
        description=(
            "Connections kept open per process (DATABASE_POOL_SIZE); the shared "
            "environments set 2. Must stay >= 1: SQLAlchemy reads 0 as "
            "'no size limit'"
        ),
    )
    database_max_overflow: int = Field(
        default=10,
        ge=0,
        description=(
            "Additional connections opened under load and closed once "
            "returned (DATABASE_MAX_OVERFLOW)"
        ),
    )
    database_pool_recycle: int = Field(
        default=-1,
        ge=-1,
        description=(
            "Seconds after which a connection is replaced on checkout, -1 to "
            "never recycle (DATABASE_POOL_RECYCLE)"
        ),
    )
    database_pool_timeout: float = Field(
        default=30.0,
        gt=0,
        description=(
            "Seconds a request waits for a free connection before failing "
            "(DATABASE_POOL_TIMEOUT)"
        ),
    )
    database_pool_pre_ping: bool = Field(
        default=True,
        description=(
            "Check a connection is alive before using it (DATABASE_POOL_PRE_PING)"
        ),
    )
    database_pool_use_lifo: bool = Field(
        default=False,
        description=(
            "Reuse the most recently used connection first, letting idle ones "
            "expire instead of rotating through the whole pool "
            "(DATABASE_POOL_USE_LIFO)"
        ),
    )

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg://{quote(self.database_user)}:{quote(self.database_password)}"
            f"@{self.database_host}:{self.database_port}/{self.database_name}"
        )

    model_config = SettingsConfigDict(
        env_file=env_file, env_file_encoding="utf-8", extra="ignore"
    )


@lru_cache
def get_postgres_settings() -> PostgresSettings:
    return PostgresSettings()


class CryptographySettings(BaseSettings):
    secret_key: str = Field(..., description="JWT secret key (REQUIRED)")
    algorithm: str = Field(default="HS256", description="JWT algorithm")
    token_duration: int = Field(
        default=60,
        alias="ACCESS_TOKEN_DURATION",
        description="Access token duration in minutes (default: 60, aligned with ProConnect)",
    )
    refresh_token_duration: int = Field(
        default=720,
        alias="REFRESH_TOKEN_DURATION",
        description="Refresh token duration in minutes (default: 720 = 12h, aligned with ProConnect session)",
    )

    model_config = SettingsConfigDict(
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )


@lru_cache
def get_cryptography_settings() -> CryptographySettings:
    return CryptographySettings()


class PartnerKeySettings(BaseSettings):
    """Configuration for partner API keys (machine-to-machine access).

    - prefix: human-readable prefix prepended to every generated key so the
      issuer/environment can be told apart at a glance (e.g. ``ipper`` →
      ``ipper_a1b2c3d4_<secret>``). Tune per environment (``ipper_dev``, …).
    - expiry_reminder_cron / expiry_reminder_fallback_email: schedule and
      fallback recipient of the J-30 expiry reminder sent by the worker.
    - default_rate_limit_per_min: requests per minute allowed to a key that
      has no ``rate_limit_per_min`` of its own; ``0`` disables the limit.
    """

    prefix: str = Field(
        default="ipper",
        description="Prefix prepended to generated API keys (per environment).",
    )
    expiry_reminder_cron: str = Field(
        default="0 6 * * *",
        description=(
            "Expression cron (UTC) du rappel d'expiration des clés API, envoyé "
            "une fois par clé 30 jours avant l'échéance (par défaut : 06:00 "
            "chaque jour)."
        ),
    )
    expiry_reminder_fallback_email: str = Field(
        default="dev@ipper.fr",
        description=(
            "Destinataire de repli du rappel d'expiration : clé interne dont le "
            "créateur n'a plus de compte actif, ou clé d'OP sans administrateur "
            "actif."
        ),
    )

    default_rate_limit_per_min: int = Field(
        default=60,
        ge=0,
        description=(
            "Nombre de requêtes par minute autorisé à une clé API sans limite "
            "propre (`rateLimitPerMin`) ; 0 désactive la limite."
        ),
    )

    model_config = SettingsConfigDict(
        env_prefix="PARTNER_KEY_",  # PARTNER_KEY_PREFIX
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_partner_key_settings() -> PartnerKeySettings:
    return PartnerKeySettings()


class McpSettings(BaseSettings):
    """Configuration of the internal MCP server (``/api/mcp``), reserved to the IPPER team.

    - enabled: mount the MCP endpoint at startup. Off by default: every
      environment opts in through its SOPS file.
    - write_mode: exposure of the write tools (site creation...). ``disabled``
      by default so production never exposes them unless explicitly asked.
    - oauth_enabled: let interactive MCP clients (Claude, Le Chat, ChatGPT)
      authenticate end users through the identity provider (OIDC_* settings;
      OAuth 2.1 authorization server on the MCP path) instead of a personal
      key. Off by default: its construction fetches the discovery document of
      the provider at startup.
    - oauth_public_url: public origin of the API as the MCP clients reach it.
      Defaults to ``FRONT_URL``, which is that origin wherever the front and
      ``/api`` share a host (every deployed environment); only the local stack,
      with the API on its own port, sets it (``http://localhost:8000``). The
      OAuth routes live under ``<origin>/api/mcp`` and the provider callback
      is ``<origin>/api/mcp/auth/callback``: it must be declared as a redirect
      URI of the IPPER client at the provider of the environment.
    """

    enabled: bool = Field(
        default=False,
        description="Mount the internal MCP server at /api/mcp",
    )
    write_mode: McpWriteModeEnum = Field(
        default=McpWriteModeEnum.disabled,
        description="Write tools exposure: disabled, confirm (user elicitation) or enabled",
    )
    oauth_enabled: bool = Field(
        default=False,
        description="Authenticate MCP clients through the identity provider (OAuth 2.1)",
    )
    oauth_public_url: str | None = Field(
        default=None,
        description="Public origin of the API for the MCP OAuth routes (default: FRONT_URL)",
    )

    model_config = SettingsConfigDict(
        env_prefix="MCP_",  # MCP_ENABLED, MCP_WRITE_MODE, MCP_OAUTH_ENABLED, MCP_OAUTH_PUBLIC_URL
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_mcp_settings() -> McpSettings:
    return McpSettings()


class GeoplateformeSettings(BaseSettings):
    """IGN Géoplateforme geocoding API (public, no key): address/POI search and
    parcel lookup at a point, used by the MCP site creation flow."""

    geocodage_url: str = Field(
        default="https://data.geopf.fr/geocodage",
        description="Base URL of the Géoplateforme geocoding API",
    )
    timeout: int = Field(default=10, description="Request timeout in seconds")

    model_config = SettingsConfigDict(
        env_prefix="GEOPLATEFORME_",  # GEOPLATEFORME_GEOCODAGE_URL, GEOPLATEFORME_TIMEOUT
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_geoplateforme_settings() -> GeoplateformeSettings:
    return GeoplateformeSettings()


class OidcSettings(BaseSettings):
    """OpenID Connect provider of the login and the MCP OAuth (ProConnect on the
    deployed environments, the Keycloak of the compose stack in local).

    - provider_name: free label of the provider (« ProConnect », « Keycloak »).
      It changes no behaviour: the front shows the ProConnect button when it
      reads ProConnect, a generic button otherwise, and the LOGIN audit event
      records it as ``fournisseur``.
    - discovery_url: ``.well-known/openid-configuration`` as the backend reaches
      it. The authorization and end-session endpoints it lists are the ones
      served to the browser: in the compose stack, Keycloak lists them on
      ``localhost:<IDP_PORT>`` and the backchannel ones on ``keycloak:8080``.
    - scopes: space-separated, asked by the front and the MCP login.
    - claim_prenom / claim_nom / claim_siret: claims read from the userinfo
      answer. An empty ``claim_siret`` means the provider carries no SIRET: no
      exclusion check, attachment through an access request.
    - token_auth_method: how the client authenticates at the token endpoint.
    """

    provider_name: str = Field(..., description="Provider label (REQUIRED)")
    discovery_url: str = Field(..., description="OIDC discovery URL (REQUIRED)")
    client_id: str = Field(..., description="OIDC client id (REQUIRED)")
    client_secret: str = Field(..., description="OIDC client secret (REQUIRED)")
    scopes: str = Field(default="openid email profile", description="OIDC scopes")
    claim_prenom: str = Field(default="given_name", description="First name claim")
    claim_nom: str = Field(default="family_name", description="Family name claim")
    claim_siret: str = Field(default="", description="SIRET claim (empty: none)")
    token_auth_method: Literal["client_secret_post", "client_secret_basic"] = Field(
        default="client_secret_post",
        description="Client authentication at the token endpoint",
    )

    model_config = SettingsConfigDict(
        env_prefix="OIDC_",  # OIDC_DISCOVERY_URL, OIDC_CLIENT_ID, OIDC_CLAIM_SIRET...
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_oidc_settings() -> OidcSettings:
    return OidcSettings()


class OTELSettings(BaseSettings):
    otel_enable: bool = Field(default=False, description="Enable OTEL")
    otel_service_name: str = Field(
        default="ipper-backend", description="OTEL service name"
    )
    otel_collector_url: str = Field(
        default="http://otel-lgtm:4318", description="OTEL Collector URL"
    )

    model_config = SettingsConfigDict(
        env_file=env_file, env_file_encoding="utf-8", extra="ignore"
    )


class EmailSettings(BaseSettings):
    """Configuration des emails transactionnels via l'API Brevo."""

    override_email_to: str = Field(
        default="dev@ipper.fr",
        description="Protection emails: Si défini, écrase TOUS les destinataires avec cette adresse (dev/staging). Laisser vide en prod pour envoyer aux vrais destinataires.",
    )
    csm_email_address: str = Field(
        default="contact@ipper.fr",
        description="Email address of the CSM (Customer Success Manager) who receives access request notifications.",
    )
    brevo_api_key: str = Field(
        default="",
        description="Brevo API key for transactional email API (empty = feature disabled).",
    )
    demande_acces_recap_hours: str = Field(
        default="13,19",
        description=(
            "Comma-separated Europe/Paris local hours at which the recap email "
            "of processed access requests is sent (the worker cron fires hourly "
            "and only acts on these slots, so DST is handled automatically)."
        ),
    )

    model_config = SettingsConfigDict(
        env_file=env_file, env_file_encoding="utf-8", extra="ignore"
    )


class SentrySettings(BaseSettings):
    sentry_dsn: str | None = Field(default=None, description="Sentry DSN")
    sentry_enable_logs: bool = Field(
        default=True,
        description=(
            "Capture application logs (stdlib logging) as Sentry logs: drives "
            "the `level` option of LoggingIntegration (INFO when true, None "
            "when false). The SDK `enable_logs` option no longer exists."
        ),
    )
    sentry_debug: bool = Field(
        default=False,
        description=(
            "Enable Sentry SDK debug logging (very verbose: integrations, "
            "transport, event sending). Logs are printed to stdout, so they "
            "show up in `docker logs`. Intended for local troubleshooting."
        ),
    )
    sentry_traces_sample_rate: float = Field(
        default=1.0, description="Sample rate for traces to be sent to Sentry"
    )
    sentry_profiles_sample_rate: float = Field(
        default=1.0, description="Sample rate for profiles to be sent to Sentry"
    )

    model_config = SettingsConfigDict(
        env_file=env_file, env_file_encoding="utf-8", extra="ignore"
    )


@lru_cache
def get_email_settings() -> EmailSettings:
    return EmailSettings()


class AdoptionEmailSettings(BaseSettings):
    """Configuration of the daily adoption emails sweep (IS-2226).

    The three delays exist to be shortened on a test environment only:
    production keeps 5, 14 and 60 days.
    """

    adoption_email_start_date: date | None = Field(
        default=None,
        description=(
            "Go-live day of the feature on the environment (Europe/Paris). The "
            "first-action and inventory emails (templates 36 and 37) only "
            "concern the accounts created from this day on, the inactivity "
            "email (template 40) the accounts that reach their 60 days without "
            "login from this day on. Without it no email is sent."
        ),
    )

    adoption_email_send_hour: int = Field(
        default=9,
        ge=0,
        le=23,
        description=(
            "Europe/Paris local hour of the daily sweep, Monday to Friday (the "
            "worker cron fires hourly and only acts on this slot, so DST is "
            "handled automatically and nothing leaves on a Friday afternoon or "
            "during the weekend)."
        ),
    )
    adoption_email_premiere_action_days: int = Field(
        default=5,
        ge=0,
        description="Account age, in days, of the first-action email (template 36).",
    )
    adoption_email_inventaire_days: int = Field(
        default=14,
        ge=0,
        description="Account age, in days, of the inventory email (template 37).",
    )
    adoption_email_inactivite_days: int = Field(
        default=60,
        ge=0,
        description=(
            "Days without a front login before the inactivity email (template 40)."
        ),
    )
    model_config = SettingsConfigDict(
        env_file=env_file, env_file_encoding="utf-8", extra="ignore"
    )


@lru_cache
def get_adoption_email_settings() -> AdoptionEmailSettings:
    return AdoptionEmailSettings()


class RnbReferentielSettings(BaseSettings):
    """Configuration des données référentielles (RNB, BAN, cadastre).

    Les données vivent dans les tables ``referentiel_*`` de la base principale,
    lues et écrites en SQL. Ce réglage porte les budgets, les crons et les
    tolérances de ces deux chemins.

    Il n'a pas d'``env_prefix`` (contrairement à ``EnedisSgeSettings``) :
    chaque champ porte son préfixe (``ADRESSE_SYNC_``,
    ``DATA_DIFF_EXTERNAL_``) dans son nom.
    """

    referentiel_query_timeout_ms: int = Field(
        default=10_000,
        ge=0,
        description=(
            "Budget d'une requête référentielle en SQL, en millisecondes "
            "(statement_timeout posé pour la seule durée de la requête) : sans "
            "lui, un plan pathologique garderait une connexion du pool jusqu'à "
            "l'abandon du client. 0 : aucune limite (une valeur négative est "
            "refusée : elle désactiverait le budget sans le dire)."
        ),
    )
    adresse_sync_cron: str = Field(
        default="0 2 * * 0",
        description=(
            "Expression cron de la synchronisation périodique des adresses "
            "référencées avec les données référentielles (par défaut : 02:00 "
            "chaque dimanche)."
        ),
    )
    adresse_sync_cleanup_grace_days: int = Field(
        default=1,
        description=(
            "Délai de grâce (en jours) avant suppression d'une adresse qui "
            "n'est plus référencée par aucun site ou bâtiment (par défaut : 1)."
        ),
    )
    adresse_sync_cleanup_batch_size: int = Field(
        default=10000,
        description=(
            "Taille maximale d'un lot de suppression lors du nettoyage des "
            "adresses non référencées (par défaut : 10000)."
        ),
    )
    data_diff_external_enabled: bool = Field(
        default=False,
        description=(
            "Interrupteur général du drain des data_diff externes (adresse, "
            "rnb, parcelle) vers les tables referentiel_* de la base "
            "principale. Désactivé : aucune écriture, aucun statut modifié."
        ),
    )
    data_diff_external_cron: str = Field(
        default="0 * * * *",
        description=(
            "Expression cron du drain périodique des data_diff externes "
            "(par défaut : au début de chaque heure). Chaque passage sort "
            "immédiatement si la file est vide."
        ),
    )
    data_diff_external_budget_seconds: int = Field(
        default=3000,
        description=(
            "Budget d'un passage du drain externe, en secondes. Doit rester "
            "inférieur à la période du cron pour ne pas empiler les "
            "exécutions (par défaut : 3000 s = 50 min, pour un cron horaire)."
        ),
    )
    data_diff_external_max_batches_per_run: int = Field(
        default=30_000,
        description=(
            "Nombre maximal de lots traités par table et par passage du drain "
            "externe (garde-fou, par défaut : 30000). Il doit rester assez "
            "haut pour que le budget (data_diff_external_budget_seconds) soit "
            "la limite effective : un garde-fou trop bas ferait rater du "
            "travail jusqu'au passage suivant."
        ),
    )
    data_diff_external_batch_size: int = Field(
        default=500,
        description=(
            "Nombre de diffs externes réservés (claim) par lot (par défaut : 500)."
        ),
    )
    data_diff_external_max_request_bytes: int = Field(
        default=2_000_000,
        description=(
            "Taille maximale des valeurs d'une écriture référentielle, en "
            "octets : les lots sont découpés au-delà (tableaux d'emprises "
            "volumineux, par défaut : 2 Mo)."
        ),
    )
    data_diff_external_delete_chunk_size: int = Field(
        default=100,
        description=(
            "Nombre de clés par DELETE du drain (par défaut : 100). Les "
            "INSERT, eux, sont découpés par data_diff_external_max_request_bytes "
            "et par la limite de paramètres liés d'une instruction."
        ),
    )
    data_diff_external_stale_processing_seconds: int = Field(
        default=900,
        description=(
            "Âge à partir duquel un diff resté en 'processing' est considéré "
            "comme abandonné par un worker mort et remis en 'pending' avant "
            "toute nouvelle réservation (par défaut : 900 s)."
        ),
    )
    data_diff_external_geometry_tolerance_m: float = Field(
        default=1.0,
        description=(
            "Tolérance en mètres en dessous de laquelle la géométrie du "
            "référentiel est considérée comme déjà à jour (aucune écriture). "
            "0 : réécrire toutes les géométries (par défaut : 1,0)."
        ),
    )
    data_diff_external_skip_noop_writes: bool = Field(
        default=True,
        description=(
            "Ne pas réécrire une ligne dont l'état cible est déjà atteint "
            "(textes identiques, géométrie à moins de la tolérance près) : "
            "évite environ un tiers des écritures (par défaut : true)."
        ),
    )
    ban_sync_enabled: bool = Field(
        default=False,
        description=(
            "Interrupteur de la synchronisation de ``referentiel_adresse`` "
            "depuis le fichier BAN fusionné avec la BDNB. Désactivé : le "
            "passage périodique sort immédiatement, sans rien écrire."
        ),
    )
    ban_sync_url: str = Field(
        default=(
            "https://adresse.data.gouv.fr/data/ban/adresses/latest/csv/"
            "adresses-france.csv.gz"
        ),
        description=(
            "URL du fichier BAN national (``adresses-france.csv.gz``) que la "
            "synchronisation télécharge et fusionne avec la BDNB."
        ),
    )
    ban_sync_cron: str = Field(
        default="0 3 * * *",
        description=(
            "Expression cron de la synchronisation périodique de "
            "``referentiel_adresse`` depuis la BAN fusionnée avec la BDNB "
            "(par défaut : 03:00 UTC chaque jour, après le rechargement BDNB "
            "de 02:00)."
        ),
    )
    ban_sync_min_rows: int = Field(
        default=20_000_000,
        ge=1,
        description=(
            "Nombre minimal de lignes BAN valides en dessous duquel la "
            "synchronisation est refusée (disjoncteur : un fichier tronqué ou "
            "un mauvais fichier ne doit pas être fusionné)."
        ),
    )
    ban_sync_min_existing_rows: int = Field(
        default=1_000_000,
        ge=0,
        description=(
            "Nombre minimal de lignes déjà présentes dans ``referentiel_adresse`` "
            "pour qu'une synchronisation incrémentale s'exécute : en dessous, la "
            "base est un échantillon et le passage est refusé avant de "
            "télécharger le fichier national. Le chargement initial d'un "
            "environnement vide passe par ``bootstrap``."
        ),
    )
    ban_sync_max_delete_ratio: float = Field(
        default=0.05,
        ge=0.0,
        le=1.0,
        description=(
            "Part maximale des lignes actuelles qu'une synchronisation peut "
            "supprimer avant que le disjoncteur ne s'ouvre (0,05 = 5 %). "
            "Au-delà, aucune écriture n'est faite sans ``allow_mass_delete``."
        ),
    )
    ban_sync_geometry_tolerance_m: float = Field(
        default=1.0,
        ge=0.0,
        description=(
            "Tolérance en mètres en dessous de laquelle la position d'une "
            "adresse est considérée comme déjà à jour (aucune écriture). "
            "0 : comparer les coordonnées à l'identique."
        ),
    )
    ban_sync_batch_size: int = Field(
        default=1_000,
        ge=1,
        description=(
            "Nombre de lignes par lot écrit dans ``referentiel_adresse`` : "
            "chaque lot est validé dans sa propre transaction, courte, pour ne "
            "jamais retenir un verrou derrière une requête de l'API."
        ),
    )
    bdnb_sync_enabled: bool = Field(
        default=False,
        description=(
            "Interrupteur de la synchronisation de ``referentiel_adresse_bdnb`` "
            "depuis l'archive BDNB. Activé, la synchronisation de la BAN charge "
            "aussi la table source quand elle est vide."
        ),
    )
    bdnb_sync_dataset_api_url: str = Field(
        default=(
            "https://www.data.gouv.fr/api/1/datasets/"
            "base-de-donnees-nationale-des-batiments/"
        ),
        description=(
            "URL de l'API data.gouv.fr du jeu de données BDNB, où le "
            "chargement découvre l'archive CSV France du dernier millésime."
        ),
    )
    bdnb_sync_url: str = Field(
        default="",
        description=(
            "URL explicite de l'archive BDNB (``.tar.gz``, ``.csv.gz`` ou "
            "``.csv``) : vide, l'archive est découverte sur data.gouv.fr."
        ),
    )
    bdnb_sync_cron: str = Field(
        default="0 2 * * *",
        description=(
            "Expression cron du rechargement périodique de "
            "``referentiel_adresse_bdnb`` depuis l'archive BDNB (par défaut : "
            "02:00 UTC chaque jour). Le passage ne télécharge rien quand "
            "l'ETag de l'archive est celui du dernier chargement réussi : un "
            "simple HEAD. Quotidien, un tick manqué — redémarrage du worker "
            "entre 02:00 et 02:10, verrou de file tenu par un autre passage — "
            "est rattrapé au passage suivant, et un millésime publié en "
            "milieu de mois est chargé au plus tard le lendemain. Sans ETag, "
            "ou si le serveur refuse le HEAD, l'archive est relue à chaque "
            "passage."
        ),
    )
    bdnb_sync_min_rows: int = Field(
        default=15_000_000,
        ge=1,
        description=(
            "Nombre minimal de lignes BDNB dédupliquées en dessous duquel le "
            "chargement est refusé (disjoncteur : une archive tronquée ou un "
            "mauvais fichier ne doit pas remplacer la table)."
        ),
    )

    model_config = SettingsConfigDict(
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_rnb_referentiel_settings() -> RnbReferentielSettings:
    return RnbReferentielSettings()


class EnedisSgeSettings(BaseSettings):
    """Configuration pour l'appel au SGE Enedis en mTLS direct.

    L'app embarque son propre certificat client (clé + certificat) et valide le
    serveur SGE via une autorité de certification (CA). Le matériel cryptographique
    est fourni en PEM inline via les variables d'environnement ; il n'y a plus de
    proxy en amont.
    """

    base_url: str = Field(
        "",
        description=(
            "Base URL directe du SGE Enedis (ex: https://sge-homologation.enedis.fr). "
            "Requis uniquement pour les appels SGE réels (hors mode mock)."
        ),
    )
    cert_pem: str = Field(
        "",
        description="Certificat client SGE en PEM (inline).",
    )
    key_pem: str = Field(
        "",
        description="Clé privée client SGE en PEM (inline, non chiffrée).",
    )
    ca_pem: str = Field(
        "",
        description="Autorité de certification (CA) du serveur SGE en PEM (inline).",
    )
    login_demandeur: str = Field(
        "",
        description=(
            "Email loginDemandeur SGE (entête SOAP). Requis uniquement pour "
            "les appels SGE réels (hors mode mock)."
        ),
    )
    login_utilisateur: str = Field(
        "",
        description=(
            "Email loginUtilisateur SGE (corps SOAP). Requis uniquement pour "
            "les appels SGE réels (hors mode mock)."
        ),
    )
    contract_id: str = Field(
        "",
        description="Identifiant de contrat SGE Enedis (réservé, non utilisé actuellement).",
    )
    timeout_seconds: float = Field(
        30.0, description="Timeout des appels SGE en secondes."
    )
    mock_enabled: bool = Field(
        False,
        description=(
            "Active le mode mock SGE. Quand True, aucun appel SOAP n'est "
            "effectué ; les réponses sont lues depuis le fichier fixtures."
        ),
    )
    sync_enabled: bool = Field(
        True,
        description=(
            "Interrupteur global de la collecte Enedis. Quand False, aucun job "
            "de synchronisation n'est enfilé, les jobs déjà en file deviennent "
            "des no-ops et la récupération à la demande répond 503. Permet de "
            "suspendre la collecte sans toucher aux autres files du worker."
        ),
    )
    mock_fixtures_path: str = Field(
        default=os.path.join(
            PROJECT_ROOT,
            "app",
            "integrations",
            "enedis",
            "mock",
            "fixtures.json",
        ),
        description="Chemin du fichier JSON de fixtures mock SGE.",
    )
    sync_start_date: date = Field(
        default=date(2020, 1, 1),
        description=(
            "Date plancher du backfill des mesures lors de la création d'un "
            "consentement de collecte. Ramenée dans tous les cas à la "
            "profondeur d'historique servie par SGE (36 mois glissants)."
        ),
    )
    sync_window_months: int = Field(
        default=6,
        description=(
            "Taille (en mois) de la fenêtre glissante re-synchronisée chaque "
            "mois pour capter les corrections Enedis (estimé → réel)."
        ),
    )
    sync_cron: str = Field(
        default="0 3 1 * *",
        description=(
            "Expression cron de la synchronisation périodique des mesures "
            "(par défaut : 03:00 le 1er de chaque mois)."
        ),
    )
    backfill_cron: str = Field(
        default="0 4 * * 1",
        description=(
            "Expression cron du backfill historique complet des OP avec un "
            "consentement Enedis actif (par défaut : 04:00 chaque lundi)."
        ),
    )
    verify_cron: str = Field(
        default="0 5 * * *",
        description=(
            "Expression cron du sweep de vérification Enedis des PDL jamais "
            "vérifiés (distributeur_verifie_at NULL) (par défaut : 05:00 "
            "chaque jour)."
        ),
    )
    sync_chunk_months: int = Field(
        default=12,
        description=(
            "Taille maximale (en mois) d'un chunk par appel SGE lors d'un "
            "backfill. 12 correspond à la fenêtre maximale d'un appel "
            "ConsultationMesuresDetaillees."
        ),
    )
    sync_defer_spacing_seconds: int = Field(
        default=2,
        description=(
            "Étalement (en secondes) entre deux jobs de synchronisation PDL "
            "déférés par un même orchestrateur, pour lisser la charge SGE."
        ),
    )
    retry_max_attempts: int = Field(
        default=3,
        description=(
            "Nombre maximal d'exécutions d'un job SGE (vérification DTC, "
            "synchronisation des mesures) en cas d'erreur transitoire "
            "(timeout, erreur transport). Les erreurs fonctionnelles SGE ne "
            "sont jamais rejouées."
        ),
    )
    retry_exponential_wait: int = Field(
        default=8,
        description=(
            "Base du backoff exponentiel Procrastinate entre deux tentatives : "
            "attente = base ** (tentatives_effectuées + 1) secondes, soit "
            "64 s puis 512 s avec la valeur par défaut."
        ),
    )
    index_fallback_enabled: bool = Field(
        default=False,
        description=(
            "Bascule sur les index quotidiens (mesuresTypeCode INDEX) quand "
            "ENERGIE ne renvoie aucune mesure pour un point : compteurs C1-C4 "
            "télérelevés. Désactivé, l'échec ENERGIE est enregistré tel quel."
        ),
    )
    index_fallback_on_empty: bool = Field(
        default=True,
        description=(
            "Sonde aussi INDEX quand ENERGIE répond 200 sans aucun point sur "
            "le chunk le plus récent (SGE ne lève pas toujours de code SGT)."
        ),
    )

    @property
    def consulter_dtc_endpoint(self) -> str:
        return f"{self.base_url}/ConsultationDonneesTechniquesContractuelles/v1.0"

    @property
    def consulter_mesures_endpoint(self) -> str:
        return f"{self.base_url}/ConsultationMesuresDetaillees/v3.0"

    model_config = SettingsConfigDict(
        env_prefix="ENEDIS_SGE_",
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_enedis_sge_settings() -> EnedisSgeSettings:
    return EnedisSgeSettings()


class GrdfAdictSettings(BaseSettings):
    """Configuration de l'API REST GRDF ADICT (données gaz par PCE).

    Authentification OAuth2 ``client_credentials`` (identifiants fournis par
    GRDF). Les URLs sont vides par défaut : un environnement sans accès GRDF
    démarre, et seul le mode mock fonctionne sans elles. Le bac à sable (BAS)
    et la production diffèrent par l'hôte, le scope et les identifiants.
    """

    client_id: str = Field(
        "", description="OAuth2 client_id GRDF. Requis pour les appels réels."
    )
    client_secret: SecretStr = Field(
        SecretStr(""),
        description="OAuth2 client_secret GRDF. Requis pour les appels réels.",
    )
    token_url: str = Field(
        "",
        description=(
            "URL du token endpoint OAuth2 GRDF "
            "(ex: https://adict-connexion.grdf.fr/oauth2/aus5y2ta2uEHjCWIR417/v1/token)."
        ),
    )
    api_base_url: str = Field(
        "",
        description=(
            "Base URL de l'API ADICT, version incluse "
            "(BAS : https://api.grdf.fr/adict/bas/v6)."
        ),
    )
    scope: str = Field(
        "", description="Scope OAuth2 demandé au token endpoint (BAS : /adict/bas/v6)."
    )
    timeout_seconds: float = Field(
        30.0, description="Timeout des appels ADICT en secondes."
    )
    mock_enabled: bool = Field(
        False,
        description=(
            "Active le mode mock ADICT. Quand True, aucun appel HTTP n'est "
            "effectué ; les réponses sont servies depuis le fichier fixtures."
        ),
    )
    sync_enabled: bool = Field(
        True,
        description=(
            "Interrupteur global de la collecte GRDF. Quand False, aucun job de "
            "synchronisation n'est enfilé, les jobs déjà en file deviennent des "
            "no-ops et la récupération à la demande répond 503."
        ),
    )
    mock_fixtures_path: str = Field(
        default=os.path.join(
            PROJECT_ROOT,
            "app",
            "integrations",
            "grdf",
            "mock",
            "fixtures.json",
        ),
        description="Chemin du fichier fixtures du mode mock ADICT.",
    )
    sync_start_date: date = Field(
        date(2020, 1, 1),
        description="Début de l'historique collecté (borné par les 5 ans GRDF).",
    )
    sync_window_months: int = Field(
        6, description="Fenêtre glissante (mois) resynchronisée à chaque passage."
    )
    sync_chunk_months: int = Field(
        12, description="Taille (mois) d'un appel ADICT lors d'un rattrapage."
    )
    sync_defer_spacing_seconds: int = Field(
        2, description="Espacement (s) entre deux jobs PCE enfilés d'un coup."
    )
    retry_max_attempts: int = Field(
        3, description="Nombre d'exécutions max d'un job GRDF (erreurs transitoires)."
    )
    retry_exponential_wait: int = Field(
        8, description="Base (s) du backoff exponentiel entre deux exécutions."
    )
    droits_sync_cron: str = Field(
        "0 2 * * *", description="Cron de la synchronisation des droits d'accès."
    )
    informatives_cron: str = Field(
        "0 3 * * *",
        description=(
            "Cron quotidien des consommations des PCE 1M/MM (publiées et "
            "informatives ensemble) et JJ."
        ),
    )
    publiees_cron: str = Field(
        "0 4 1 * *",
        description="Cron mensuel des consommations publiées des PCE 6M.",
    )
    ct_cron: str = Field(
        "0 5 1 * *",
        description="Cron mensuel des données contractuelles et techniques.",
    )

    model_config = SettingsConfigDict(
        env_prefix="GRDF_ADICT_",
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_grdf_adict_settings() -> GrdfAdictSettings:
    return GrdfAdictSettings()


class ProcrastinateSettings(BaseSettings):
    """Configuration for the Procrastinate task queue worker.

    The database connection is reused from :class:`PostgresSettings`; only the
    worker runtime knobs and the connector pool sizing are configured here.

    The connector pool is opened both by the worker process and by every API
    worker process (which only defers jobs), so ``pool_min_size`` connections
    are held open for the lifetime of each process. The per-environment sizing
    is set through the environment files (``deployment/env/*.env.enc.yaml``).
    """

    concurrency: int = Field(
        default=8,
        description="Number of jobs a single worker process runs concurrently.",
    )

    pool_min_size: int = Field(
        default=1,
        ge=0,
        description=(
            "Connections the Procrastinate connector pool keeps open per "
            "process; 0 holds no connection between jobs and opens connections "
            "on demand (PROCRASTINATE_POOL_MIN_SIZE)"
        ),
    )
    pool_max_size: int = Field(
        default=1,
        ge=1,
        description=(
            "Maximum connections the Procrastinate connector pool may open "
            "(PROCRASTINATE_POOL_MAX_SIZE)"
        ),
    )

    @model_validator(mode="after")
    def _validate_pool_sizes(self) -> ProcrastinateSettings:
        """Fail fast on a pool sizing psycopg_pool would reject."""
        if self.pool_max_size < self.pool_min_size or self.pool_max_size < 1:
            raise ValueError(
                "PROCRASTINATE_POOL_MAX_SIZE must be greater than or equal to "
                "PROCRASTINATE_POOL_MIN_SIZE (and at least 1)"
            )
        return self

    model_config = SettingsConfigDict(
        env_prefix="PROCRASTINATE_",
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_procrastinate_settings() -> ProcrastinateSettings:
    return ProcrastinateSettings()


class ObjectStorageSettings(BaseSettings):
    """S3 object storage of the files users drop (Scaleway buckets of ADEME, RustFS
    locally). Empty by default: an environment without a bucket still starts, the
    client factory refuses to build a client until the connection is set."""

    endpoint_url: str = Field(
        "",
        description=(
            "URL de l'API S3 (http://s3:9000 en local, https://s3.fr-par.scw.cloud chez ADEME)"
        ),
    )
    region: str = Field("fr-par", description="Région S3")
    bucket: str = Field("", description="Nom du bucket")
    access_key: str = Field("", description="Clé d'accès S3")
    secret_key: SecretStr = Field(SecretStr(""), description="Clé secrète S3")
    timeout_seconds: float = Field(
        30.0, gt=0, description="Délai max d'un appel S3 (s)"
    )

    model_config = SettingsConfigDict(
        env_prefix="S3_",  # S3_ENDPOINT_URL, S3_BUCKET, S3_ACCESS_KEY, S3_SECRET_KEY...
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_object_storage_settings() -> ObjectStorageSettings:
    return ObjectStorageSettings()


class AvScannerSettings(BaseSettings):
    """ADEME antivirus API (av-scanner v3): files are submitted asynchronously and
    the report is polled. No authentication, but every call must carry the
    Application header (401 without it)."""

    url: str = Field(
        "",
        description=(
            "URL de l'API av-scanner (http://av-api-httpd en local, URL interne du "
            "cluster chez ADEME)"
        ),
    )
    application: str = Field(
        "IPPER", description="Valeur de l'en-tête Application exigé par av-scanner"
    )
    timeout_seconds: float = Field(
        60.0,
        gt=0,
        description="Délai max d'un appel av-scanner (s), envoi du fichier compris",
    )

    model_config = SettingsConfigDict(
        env_prefix="AV_SCANNER_",  # AV_SCANNER_URL, AV_SCANNER_APPLICATION...
        env_file=env_file,
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_av_scanner_settings() -> AvScannerSettings:
    return AvScannerSettings()
