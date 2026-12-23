"""
Middleware d'audit HTTP pour IPPER.

Capture automatiquement chaque requête HTTP et la stocke dans audit_http_log.
Implémente les règles de capture conditionnelle du response_body.
"""

from collections.abc import Callable
import json
import logging
import time
import uuid

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from app.core.context import request_id_ctx
from app.core.settings import get_audit_settings
from app.db.database import db
from app.models.audit.http import AuditHttpLog
from app.utils.client_ip import get_client_ip
from app.utils.sanitization import sanitize_body, sanitize_query_params


logger = logging.getLogger(__name__)


# Taille maximale du body HTTP (request/response) en caractères
# Au-delà, le body est tronqué avec "[TRUNCATED]"
AUDIT_MAX_BODY_SIZE = 10_000

# Liste des chemins exclus de l'audit HTTP
# Matching partiel : si le path contient un de ces patterns, il est exclu
AUDIT_EXCLUDED_PATHS = [
    # Endpoints techniques (health, docs, monitoring)
    "/metrics",
    "/docs",
    "/redoc",
    # Endpoints d'audit (éviter récursion infinie)
    "/audits/",
    # Endpoints d'authentification (données sensibles, logs ProConnect)
    "/auth/",
    # Endpoints utilisateurs (données personnelles sensibles : profils, invitations).
    # Un simple "/user" exclurait aussi /user-roles, /user-favorites et
    # /user-view-filters, qui ne portent pas de donnée personnelle et doivent rester
    # journalisés (corrélation request_id avec audit_activity).
    "/users",
    # Serveur MCP (/api/mcp et ses routes OAuth) : chaque appel d'outil est déjà
    # journalisé dans audit_mcp_call, avec l'utilisateur ; les messages JSON-RPC
    # n'apportent rien ici (et rechercher_utilisateur y passerait, contrairement
    # à /users). Les routes /api/v1/mcp-keys et /api/v1/mcp-oauth restent journalisées.
    "/api/mcp",
    # OAuth metadata of the MCP server (RFC 8414/9728), unauthenticated discovery
    "/.well-known/",
]


# Payloads that are not a single JSON document: an upload is streamed, so its
# body must never be buffered by the audit layer (see dispatch()).
_UPLOAD_CONTENT_TYPES = ("multipart/", "application/octet-stream")


def _is_upload(request: Request) -> bool:
    """True when the request carries an upload (multipart or raw binary)."""
    content_type = request.headers.get("content-type", "").lower()
    return content_type.startswith(_UPLOAD_CONTENT_TYPES)


class AuditHttpMiddleware(BaseHTTPMiddleware):
    """
    Middleware d'audit HTTP.

    Capture automatique des requêtes HTTP :
    - Méthode, path, query_params, request_body
    - Status code, response_body, duration
    - user_id (via request.state set par auth middleware)
    - ip_address, user_agent

    Notes:
    - response_body capturé uniquement pour Response/JSONResponse (pas StreamingResponse)
    - response_body tronqué si > AUDIT_MAX_BODY_SIZE (10KB)
    """

    def __init__(self, app: ASGIApp):
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        """Intercept and log HTTP requests."""
        # Skip si audit désactivé
        audit_settings = get_audit_settings()
        if not audit_settings.sql_http_logs:
            return await call_next(request)

        path = request.url.path

        # Skip chemins exclus (docs, metrics, audit, auth, user)
        # Matching partiel : si le path contient un des patterns AUDIT_EXCLUDED_PATHS
        if any(excluded in path for excluded in AUDIT_EXCLUDED_PATHS):
            return await call_next(request)

        # Skip OPTIONS/HEAD (never carry auditable intent)
        if request.method in ("OPTIONS", "HEAD"):
            return await call_next(request)

        # Skip GET reads, EXCEPT on the partner sub-API (mounted at /api/partner):
        # partner read traffic is exactly what we want to trace (which API key
        # consulted which data).
        is_partner = "/partner/" in path
        if request.method == "GET" and not is_partner:
            return await call_next(request)

        # Générer request_id et le stocker dans ContextVar
        request_id = uuid.uuid4()
        request_id_ctx.set(request_id)

        # Capturer le début de la requête
        start_time = time.time()

        # Lire le request body si présent SANS le consommer
        request_body = None
        if request.method in ("POST", "PUT", "PATCH"):
            if _is_upload(request):
                # Never buffer an upload in memory just to fail json.loads(): it
                # runs before authentication and would hold a second full copy
                # of the body (site import CSV, SIREN files...). Keep the cheap
                # metadata instead — the "what" of an upload is not auditable
                # anyway (a single JSON body cannot hold a file).
                request_body = {
                    "_content_type": request.headers.get("content-type"),
                    "_content_length": request.headers.get("content-length"),
                }
            else:
                try:
                    # Lire le body
                    body_bytes = await request.body()

                    # Créer une fonction receive qui rejoue le body
                    async def receive():
                        return {"type": "http.request", "body": body_bytes}

                    # Créer un nouveau Request avec le body en cache
                    request = Request(request.scope, receive=receive)

                    # Parser le JSON si possible
                    if body_bytes:
                        request_body = json.loads(body_bytes)
                        # Sanitize pour GDPR
                        request_body = sanitize_body(request_body)
                except json.JSONDecodeError, UnicodeDecodeError:
                    request_body = {"error": "Invalid JSON or encoding"}
                except Exception:
                    # Ignorer les erreurs de lecture du body (ne jamais crasher
                    # l'app à cause de l'audit) mais tracer pour diagnostic.
                    logger.debug("Failed to read request body for audit", exc_info=True)

        # Extraire user_id et user_name depuis request.state (set par auth middleware)
        user_id = getattr(request.state, "user_id", None)
        user_name = getattr(request.state, "user_name", None)

        # Extraire IP et User-Agent
        ip_address = get_client_ip(request)
        user_agent = request.headers.get("user-agent")

        # Exécuter la requête
        response = await call_next(request)

        # Extraire le partner_key_id (set par current_partner_dependency,
        # exécuté pendant call_next pour les routes partenaires)
        partner_key_id = getattr(request.state, "partner_key_id", None)

        # Calculer la durée
        duration_ms = int((time.time() - start_time) * 1000)

        # Sanitize query params pour GDPR
        query_params_sanitized = None
        if request.url.query:
            query_params_sanitized = sanitize_query_params(str(request.url.query))

        # Capturer response body si disponible
        response_body = self._capture_response_body(response)

        # Créer l'entrée d'audit HTTP (async)
        try:
            async with db.session_factory() as session:
                http_log = AuditHttpLog(
                    id=request_id,
                    user_id=user_id,
                    user_name=user_name,
                    partner_key_id=partner_key_id,
                    method=request.method,
                    path=request.url.path,
                    query_params=query_params_sanitized,
                    request_body=request_body,
                    status_code=response.status_code,
                    response_body=response_body,
                    duration_ms=duration_ms,
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                session.add(http_log)
                await session.commit()
        except Exception as e:
            # Ne jamais crasher l'app à cause de l'audit
            # Log l'erreur (visible dans Sentry via l'intégration logging)
            logger.warning(f"[AUDIT ERROR] Failed to log HTTP request: {e}")

        return response

    def _capture_response_body(self, response: Response) -> dict | None:
        """
        Capture le response body si disponible.

        Gère uniquement les Response avec body accessible (Response, JSONResponse).
        Les StreamingResponse ne sont pas capturés.

        Args:
            response: FastAPI/Starlette Response object

        Returns:
            Response body as dict (JSON parsed and sanitized) or None
        """
        try:
            # Vérifier si le response a un body accessible
            if not hasattr(response, "body"):
                return None

            body_bytes = response.body
            if not body_bytes:
                return None

            # Tronquer si trop gros (éviter surcharge DB)
            if len(body_bytes) > AUDIT_MAX_BODY_SIZE:
                body_text = body_bytes[:AUDIT_MAX_BODY_SIZE].decode(
                    "utf-8", errors="ignore"
                )
                return {
                    "_truncated": True,
                    "_size": len(body_bytes),
                    "_preview": body_text,
                }

            # Parser JSON si possible
            try:
                body_json = json.loads(body_bytes)
                # Sanitize pour GDPR (comme request_body)
                return sanitize_body(body_json)
            except json.JSONDecodeError, UnicodeDecodeError:
                # Pas JSON ou encoding problématique
                return None

        except Exception:  # nosec B110
            # Ignorer toute erreur - ne jamais crasher pour l'audit
            return None
