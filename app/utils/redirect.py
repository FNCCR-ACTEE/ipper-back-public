"""Frontend domain extraction and identity provider redirect URI builders."""

from urllib.parse import urlparse

from fastapi import Request


def _get_frontend_domain_from_request(request: Request) -> str:
    """
    Extract the frontend domain from request headers.

    Tries to determine the frontend URL from (in order):
    1. Origin header
    2. Referer header
    3. Host header
    4. Fallback to localhost:4200
    """
    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    host = request.headers.get("host")

    if origin:
        return origin

    if referer:
        try:
            parsed = urlparse(referer)
            return f"{parsed.scheme}://{parsed.netloc}"
        except Exception:  # nosec B110
            pass

    if host:
        return f"https://{host}" if "localhost" not in host else f"http://{host}"

    return "http://localhost:4200"


def get_idp_login_redirect_uri(request: Request) -> str:
    """Build the redirect URI of the identity provider login callback."""
    frontend_domain = _get_frontend_domain_from_request(request)
    return f"{frontend_domain}/authorize"


def get_idp_logout_redirect_uri(request: Request) -> str:
    """Build the redirect URI of the identity provider logout callback."""
    frontend_domain = _get_frontend_domain_from_request(request)
    return f"{frontend_domain}/logout"
