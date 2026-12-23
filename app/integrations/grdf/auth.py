"""OAuth2 ``client_credentials`` token of the GRDF ADICT API.

The token lives about 4 hours and is shared by every client of the process
(the worker builds one client per job): one :class:`TokenProvider` per
process, cached in memory, refreshed when less than
:data:`REFRESH_MARGIN_SECONDS` of validity remain or when ADICT answers 401.
"""

import asyncio
from collections.abc import Callable
import logging
import time

import httpx
from pydantic import SecretStr

from app.exceptions.grdf import GrdfAuthError, GrdfTimeoutError
from app.integrations.grdf.model import Token
from app.integrations.grdf.parsing import ParseError, extract_code_message, parse_json
from app.integrations.grdf.request import TokenRequest, token_request


logger = logging.getLogger(__name__)

#: A token is renewed when fewer seconds than this remain before its expiry.
REFRESH_MARGIN_SECONDS = 60


def parse_token_response(status_code: int, text: str, url: str) -> Token:
    """Turn the OAuth2 server answer into a :class:`Token` (pure)."""
    try:
        body = parse_json(text)
    except ParseError as exc:
        raise GrdfAuthError(
            f"réponse du serveur OAuth2 illisible ({url})", upstream_status=status_code
        ) from exc
    code, message = extract_code_message(body)
    if status_code >= 400:
        raise GrdfAuthError(
            message or code or f"HTTP {status_code} sur {url}",
            upstream_status=status_code,
            code=code,
        )
    if not isinstance(body, dict) or not body.get("access_token"):
        raise GrdfAuthError(
            f"access_token absent de la réponse du serveur OAuth2 ({url})",
            upstream_status=status_code,
        )
    return Token.model_validate(body)


class TokenProvider:
    """Provides a valid access token, fetching and caching it as needed.

    The token endpoint is on another host than the API, so the provider opens
    its own short-lived ``httpx.AsyncClient`` per fetch (one every ~4 hours).
    ``transport`` is injected by the tests and by the mock mode.
    """

    def __init__(
        self,
        *,
        token_url: str,
        client_id: str,
        client_secret: SecretStr,
        scope: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._token_url = token_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._scope = scope
        self._timeout = timeout
        self._transport = transport
        self._clock = clock
        self._token: Token | None = None
        self._expires_at: float = 0.0
        self._lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def cached_token(self) -> Token | None:
        return self._token

    def is_valid(self) -> bool:
        return (
            self._token is not None
            and self._clock() < self._expires_at - REFRESH_MARGIN_SECONDS
        )

    def invalidate(self) -> None:
        """Drop the cached token (after a 401 from ADICT)."""
        self._token = None
        self._expires_at = 0.0

    def _gate(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._loop is not loop:
            self._lock, self._loop = asyncio.Lock(), loop
        return self._lock

    async def get_token(self, force_refresh: bool = False) -> str:
        """Return a valid access token, fetching one when the cache is stale.

        Concurrent callers wait on the lock and reuse the single fetch.
        """
        if not force_refresh and self.is_valid():
            return self._token.access_token  # type: ignore[union-attr]
        async with self._gate():
            if not force_refresh and self.is_valid():
                return self._token.access_token  # type: ignore[union-attr]
            token = await self._fetch()
            return token.access_token

    def build_request(self) -> TokenRequest:
        return token_request(
            token_url=self._token_url,
            client_id=self._client_id,
            client_secret=self._client_secret.get_secret_value(),
            scope=self._scope,
        )

    async def _fetch(self) -> Token:
        req = self.build_request()
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as http:
                response = await http.post(req.url, data=req.data)
        except httpx.TimeoutException as exc:
            logger.warning("GRDF ADICT token request timed out")
            raise GrdfTimeoutError() from exc
        except httpx.HTTPError as exc:
            raise GrdfAuthError(f"serveur OAuth2 injoignable : {exc}") from exc

        token = parse_token_response(response.status_code, response.text, req.url)
        self._token = token
        self._expires_at = self._clock() + token.expires_in
        logger.debug("GRDF ADICT token fetched, valid %s s", token.expires_in)
        return token
