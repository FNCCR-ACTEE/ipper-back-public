"""Client IP extraction, shared by session tracking, audit and logging.

Single source of truth so the three of them always record the same address.

The address is read from ``request.client.host`` and never from a header.
Uvicorn's ``ProxyHeadersMiddleware`` is what turns ``X-Forwarded-For`` into
``scope["client"]``, and only when the TCP peer belongs to the trusted proxies
listed in the ``FORWARDED_ALLOW_IPS`` environment variable (default
``127.0.0.1,::1``). Reading the header here instead would reintroduce the
spoofing this module exists to prevent: a client can send any
``X-Forwarded-For`` it likes.

Values are validated as real IP addresses, so nothing arbitrary can reach the
``inet`` columns (``sessions.ip``, ``audit_http_log.ip_address``).
"""

import ipaddress

from fastapi import Request


def get_client_ip(request: Request) -> str | None:
    """Return the client IP address of a request, or None when unavailable.

    Args:
        request: The incoming request.

    Returns:
        The client IP as a string (IPv4 or IPv6), or None when the request has
        no client (an ASGI scope without ``client``, e.g. a test transport) or
        when the address is not a valid IP.
    """
    client = request.client
    if client is None or not client.host:
        return None

    try:
        return str(ipaddress.ip_address(client.host))
    except ValueError:
        return None
