"""
Utilitaires de sanitization pour conformité GDPR.

Ce module fournit des fonctions pour dissimuler les données sensibles
dans les logs d'audit (HTTP request/response bodies, query parameters).

Les champs sensibles sont remplacés par "[REDACTED]" pour éviter
de logger des informations sensibles (passwords, tokens, etc.).
"""

from typing import Any


# Champs sensibles à dissimuler dans request_body/response_body/parameters
# Ces champs sont remplacés par "[REDACTED]"
REDACTED_FIELDS = [
    "password",
    "token",  # Generic token field
    "access_token",
    "app_token",
    "refresh_token",
    "secret",
    "api_key",
    "key",  # One-time plaintext secret (PartnerKeyCreateResponse.key)
    "authorization",
    "cookie",
    "session",
]


def sanitize_body(body: dict[str, Any] | None) -> dict[str, Any] | None:
    """
    Sanitize request/response body pour conformité GDPR.

    Remplace les champs sensibles (password, token, etc.) par "[REDACTED]".
    Applique la récursion pour les objets imbriqués et listes.

    Args:
        body: Dictionnaire à sanitizer (peut être None)

    Returns:
        Dictionnaire sanitizé (ou None si input est None)

    Example:
        >>> sanitize_body({"username": "test", "password": "secret123"})  # pragma: allowlist secret
        {"username": "test", "password": "[REDACTED]"}
    """
    if body is None:
        return None

    if not isinstance(body, dict):
        return body

    sanitized = {}
    for key, value in body.items():
        # Redact champs sensibles
        if key.lower() in REDACTED_FIELDS:
            sanitized[key] = "[REDACTED]"
        # Récursion pour objets imbriqués
        elif isinstance(value, dict):
            sanitized[key] = sanitize_body(value)
        # Récursion pour listes d'objets
        elif isinstance(value, list):
            sanitized[key] = [
                sanitize_body(item) if isinstance(item, dict) else item
                for item in value
            ]
        # Valeur normale
        else:
            sanitized[key] = value

    return sanitized


def sanitize_query_params(query_string: str | None) -> str | None:
    """
    Sanitize query parameters pour conformité GDPR.

    Remplace les paramètres sensibles (token, password, etc.) par "[REDACTED]".
    Parse la query string, redacte les champs sensibles, et reconstruit.

    Args:
        query_string: Query string à sanitizer (format: key1=value1&key2=value2)

    Returns:
        Query string sanitizée (ou None si input est None)

    Example:
        >>> sanitize_query_params("page=1&token=abc123")
        "page=1&token=[REDACTED]"
    """
    if not query_string:
        return query_string

    # Parse query params
    params = []
    for param in query_string.split("&"):
        if "=" in param:
            key, value = param.split("=", 1)
            # Redact champs sensibles
            if key.lower() in REDACTED_FIELDS:
                params.append(f"{key}=[REDACTED]")
            else:
                params.append(param)
        else:
            # Param sans valeur (key seule)
            params.append(param)

    return "&".join(params)
