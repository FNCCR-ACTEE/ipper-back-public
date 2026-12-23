"""Unit tests of the OAuth2 token provider (``httpx.MockTransport``, fake clock)."""

import asyncio
from collections.abc import Callable
from urllib.parse import parse_qs

import httpx
from pydantic import SecretStr
import pytest

from app.exceptions.grdf import GrdfAuthError, GrdfTimeoutError
from app.integrations.grdf.auth import (
    REFRESH_MARGIN_SECONDS,
    TokenProvider,
    parse_token_response,
)


TOKEN_URL = "https://adict-connexion.test/oauth2/v1/token"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Recorder:
    def __init__(self, responder: Callable[[httpx.Request], httpx.Response]):
        self.requests: list[httpx.Request] = []
        self._responder = responder

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._responder(request)


def _token_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})


def _provider(responder=_token_response):
    recorder = Recorder(responder)
    clock = FakeClock()
    provider = TokenProvider(
        token_url=TOKEN_URL,
        client_id="client-id",
        client_secret=SecretStr("very-secret"),
        scope="/adict/bas/v6",
        timeout=5,
        transport=httpx.MockTransport(recorder),
        clock=clock,
    )
    return provider, recorder, clock


async def test_first_call_posts_the_client_credentials_form():
    provider, recorder, _ = _provider()

    token = await provider.get_token()

    assert token == "tok"
    request = recorder.requests[0]
    assert request.method == "POST" and str(request.url) == TOKEN_URL
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(request.content.decode()) == {
        "grant_type": ["client_credentials"],
        "client_id": ["client-id"],
        "client_secret": ["very-secret"],
        "scope": ["/adict/bas/v6"],
    }


async def test_token_is_cached():
    provider, recorder, _ = _provider()

    await provider.get_token()
    await provider.get_token()

    assert len(recorder.requests) == 1
    assert provider.cached_token is not None and provider.is_valid()


async def test_token_is_renewed_sixty_seconds_before_expiry():
    provider, recorder, clock = _provider()
    await provider.get_token()

    clock.now += 3600 - REFRESH_MARGIN_SECONDS - 1
    await provider.get_token()
    assert len(recorder.requests) == 1

    clock.now += 2
    await provider.get_token()
    assert len(recorder.requests) == 2


async def test_invalidate_and_force_refresh_refetch():
    provider, recorder, _ = _provider()
    await provider.get_token()

    provider.invalidate()
    assert provider.cached_token is None and not provider.is_valid()
    await provider.get_token()
    await provider.get_token(force_refresh=True)

    assert len(recorder.requests) == 3


async def test_concurrent_callers_share_one_fetch():
    provider, recorder, _ = _provider()

    tokens = await asyncio.gather(*(provider.get_token() for _ in range(10)))

    assert tokens == ["tok"] * 10
    assert len(recorder.requests) == 1


async def test_oauth_error_is_an_auth_error_with_the_grdf_code():
    provider, _, _ = _provider(
        lambda request: httpx.Response(
            400, json={"error": "invalid_client", "error_description": "Bad secret"}
        )
    )

    with pytest.raises(GrdfAuthError) as exc_info:
        await provider.get_token()

    assert exc_info.value.upstream_status == 400
    assert exc_info.value.code == "invalid_client"
    assert "Bad secret" in exc_info.value.message
    assert provider.cached_token is None


async def test_timeout_and_transport_errors():
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(GrdfTimeoutError):
        await _provider(timeout)[0].get_token()
    with pytest.raises(GrdfAuthError, match="injoignable"):
        await _provider(refused)[0].get_token()


def test_parse_token_response_rejects_unusable_bodies():
    with pytest.raises(GrdfAuthError, match="illisible"):
        parse_token_response(200, "{broken", TOKEN_URL)
    with pytest.raises(GrdfAuthError, match="access_token absent"):
        parse_token_response(200, '{"token_type": "Bearer"}', TOKEN_URL)
    assert (
        parse_token_response(200, '{"access_token": "t"}', TOKEN_URL).expires_in
        == 14400
    )


async def test_token_and_secret_never_reach_the_logs(caplog):
    def responder(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"access_token": "eyJ-sensitive-token", "expires_in": 3600}
        )

    provider, _, _ = _provider(responder)

    with caplog.at_level("DEBUG"):
        assert await provider.get_token() == "eyJ-sensitive-token"

    assert "GRDF ADICT token fetched" in caplog.text
    assert "eyJ-sensitive-token" not in caplog.text
    assert "very-secret" not in caplog.text


def test_lock_survives_a_new_event_loop():
    provider, recorder, clock = _provider()

    asyncio.run(provider.get_token())
    clock.now += 10_000
    asyncio.run(provider.get_token())

    assert len(recorder.requests) == 2
