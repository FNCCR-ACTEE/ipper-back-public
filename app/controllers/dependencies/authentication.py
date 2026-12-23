"""FastAPI dependencies for authentication: current user extraction and HTTP client."""

import httpx


async def get_http_client():
    """Yield an httpx async client for external API calls.

    The transport retries connect-phase failures (DNS resolution, TCP/TLS
    handshake) with backoff; requests that already reached the server are
    never retried.
    """
    transport = httpx.AsyncHTTPTransport(retries=3)
    async with httpx.AsyncClient(transport=transport, timeout=10) as client:
        yield client
