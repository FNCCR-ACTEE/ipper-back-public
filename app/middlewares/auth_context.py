"""
Middleware d'extraction du contexte d'authentification.

Extrait user_id et user_name du JWT et les stocke dans :
- request.state.user_id (pour middlewares suivants)
- ContextVar user_id_ctx (pour services et SQL tracking)
- ContextVar user_name_ctx (pour les logs d'audit dénormalisés)

Note: op_id n'est pas dans le JWT car un utilisateur peut avoir
plusieurs rôles dans différents organismes. L'op_id est passé
dans les query params ou request body de chaque requête.

Ce middleware doit s'exécuter AVANT AuditHttpMiddleware pour que
user_id soit disponible lors de la création des logs HTTP.
"""

from collections.abc import Callable
from uuid import UUID

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from app.core.context import audit_source_ctx, user_id_ctx, user_name_ctx
from app.core.settings import get_cryptography_settings
from app.enums.audit_source import AuditSourceEnum
from app.utils.jwt import decode_jwt


class AuthContextMiddleware(BaseHTTPMiddleware):
    """
    Middleware d'extraction du contexte d'authentification.

    Extrait user_id depuis le JWT Bearer token et le rend disponible pour :
    - Les autres middlewares via request.state
    - Les services et SQL tracking via ContextVars

    Gestion des erreurs :
    - Si le token est absent ou invalide → user_id = None
    - Pas de HTTPException levée (transparent pour les endpoints publics)
    """

    def __init__(self, app: ASGIApp):
        super().__init__(app)
        self.crypto = get_cryptography_settings()

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        """Extract auth context from JWT and store in request.state + ContextVars."""
        # Initialiser à None par défaut
        user_id = None
        user_name = None

        try:
            # Extraire le token Bearer de l'Authorization header
            access_token = self._extract_bearer_token(request)

            if access_token:
                # Décoder le JWT et récupérer l'utilisateur
                # Note: get_current_user_from_token nécessite une db session
                # Pour le middleware, on va décoder le JWT directement pour éviter
                # une requête DB à chaque requête
                user_data = await self._decode_jwt(access_token)

                if user_data:
                    user_id = user_data.get("user_id")
                    user_name = user_data.get("user_name")

        except Exception:  # nosec B110
            # En cas d'erreur, on laisse user_id à None
            # Pas de HTTPException pour ne pas bloquer les endpoints publics
            pass

        # Stocker dans request.state (pour middlewares et routes)
        request.state.user_id = user_id
        request.state.user_name = user_name

        # Stocker dans ContextVars (pour services et SQL tracking). Un JWT
        # valide signifie une action humaine passée par le front.
        user_id_ctx.set(user_id)
        user_name_ctx.set(user_name)
        audit_source_ctx.set(AuditSourceEnum.ui if user_id is not None else None)

        # Continuer avec la requête
        response = await call_next(request)

        # Reset ContextVars après la requête
        user_id_ctx.set(None)
        user_name_ctx.set(None)
        audit_source_ctx.set(None)

        return response

    def _extract_bearer_token(self, request: Request) -> str | None:
        """
        Extrait le Bearer token depuis l'Authorization header.

        Returns:
            Token string si présent, None sinon
        """
        auth_header = request.headers.get("authorization")
        if not auth_header:
            return None

        # Format attendu : "Bearer <token>"
        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None

        return parts[1].strip()

    async def _decode_jwt(self, token: str) -> dict | None:
        """
        Décode le JWT et extrait user_id.

        Utilise app.utils.authentication.decode_jwt() mais avec gestion d'erreur
        permissive pour le middleware (retourne None au lieu de lever des exceptions).

        Returns:
            dict avec user_id si token valide, None sinon
        """
        try:
            # Réutiliser la fonction utilitaire pour le décodage
            payload = decode_jwt(token, self.crypto)

            # Extraire et convertir user_id depuis le subject
            user_id_str = payload.get("sub")
            if not user_id_str:
                return None

            user_id = UUID(user_id_str)

            # Composer le nom lisible depuis les claims (déjà présents dans le JWT)
            # pour le dénormaliser dans les logs d'audit sans requête DB.
            prenom = payload.get("prenom")
            nom = payload.get("nom")
            full_name = f"{prenom} {nom}".strip() if prenom and nom else None
            user_name = full_name or payload.get("email")

            return {"user_id": user_id, "user_name": user_name}

        except Exception:
            # Middleware doit être permissif : retourner None plutôt que bloquer
            return None
