"""Unit tests of the HTTP trace of the GRDF ADICT smoke script (no network)."""

import httpx
from pydantic import SecretStr
import pytest

from app.core.settings import GrdfAdictSettings
from app.exceptions.grdf import GrdfNotConfiguredError, GrdfTimeoutError
from app.integrations.grdf.auth import TokenProvider
from scripts.grdf_smoke import (
    HttpTrace,
    TracingTransport,
    build_client,
    format_trace,
    mask_response_body,
)


TOKEN_URL = "https://adict-connexion.test/oauth2/v1/token"
ACCESS_TOKEN = "eyJ-sensitive-access-token"
CLIENT_SECRET = "very-secret"


def _token_answer(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200, json={"access_token": ACCESS_TOKEN, "expires_in": 3600}
    )


def _provider(handler, traces: list[HttpTrace]) -> TokenProvider:
    return TokenProvider(
        token_url=TOKEN_URL,
        client_id="client-id",
        client_secret=SecretStr(CLIENT_SECRET),
        scope="/adict/bas/v6",
        timeout=5,
        transport=TracingTransport(lambda: httpx.MockTransport(handler), traces.append),
    )


def _rendered(traces: list[HttpTrace]) -> str:
    return "".join(format_trace(trace) for trace in traces)


class TestTokenExchange:
    async def test_access_token_is_masked_in_the_traced_answer(self):
        traces: list[HttpTrace] = []
        provider = _provider(_token_answer, traces)

        # The provider still reads the real token from the traced answer.
        assert await provider.get_token() == ACCESS_TOKEN

        assert len(traces) == 1
        trace = traces[0]
        assert trace.method == "POST" and trace.url == TOKEN_URL
        assert trace.status_code == 200 and trace.elapsed_ms is not None
        assert '"access_token":"***"' in trace.response_body.replace(" ", "")
        assert "expires_in" in trace.response_body
        assert ACCESS_TOKEN not in _rendered(traces)

    async def test_client_secret_is_masked_in_the_traced_form(self):
        traces: list[HttpTrace] = []
        provider = _provider(_token_answer, traces)

        await provider.get_token()

        assert traces[0].request_body["client_secret"] == "***"
        assert traces[0].request_body["client_id"] == "client-id"
        assert CLIENT_SECRET not in _rendered(traces)

    async def test_every_fetch_is_traced_after_the_provider_closed_its_transport(
        self,
    ):
        traces: list[HttpTrace] = []
        provider = _provider(_token_answer, traces)

        await provider.get_token()
        await provider.get_token(force_refresh=True)

        assert [trace.status_code for trace in traces] == [200, 200]

    async def test_transport_errors_are_traced_and_propagated(self):
        traces: list[HttpTrace] = []

        def timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        provider = _provider(timeout, traces)

        with pytest.raises(GrdfTimeoutError):
            await provider.get_token()

        assert traces[0].error.startswith("timeout")
        assert traces[0].status_code is None


class TestClientExchange:
    async def test_bearer_is_masked_and_the_answer_stays_readable(self):
        traces: list[HttpTrace] = []
        settings = GrdfAdictSettings(_env_file=None, mock_enabled=True)

        async with build_client(settings, traces) as client:
            droits = await client.lister_droits_acces()

        assert droits
        token_trace, api_trace = traces
        assert token_trace.method == "POST"
        assert '"access_token":"***"' in token_trace.response_body.replace(" ", "")
        assert api_trace.method == "GET" and api_trace.url.endswith("/droits_acces")
        assert api_trace.request_headers["authorization"] == "***"
        assert api_trace.status_code == 200 and api_trace.response_body

    def test_real_mode_requires_the_connection_settings(self):
        settings = GrdfAdictSettings(_env_file=None, mock_enabled=False)

        with pytest.raises(GrdfNotConfiguredError):
            build_client(settings, [])


def test_mask_response_body_hides_every_token_field():
    body = '{"access_token": "a.b.c", "refresh_token":"r", "token_type": "Bearer"}'

    assert mask_response_body(body) == (
        '{"access_token": "***", "refresh_token":"***", "token_type": "Bearer"}'
    )
    assert mask_response_body('{"energie": 12}') == '{"energie": 12}'


class TestFormatTrace:
    def test_renders_request_answer_and_truncates_long_bodies(self):
        trace = HttpTrace(
            method="GET",
            url="https://api.test/adict/v6/droits_acces",
            request_headers={"authorization": "***", "accept": "application/x-ndjson"},
            status_code=200,
            response_headers={"content-type": "application/x-ndjson"},
            response_body="x" * 50,
            elapsed_ms=12.3,
        )

        text = format_trace(trace, max_body=10)

        assert "GET https://api.test/adict/v6/droits_acces" in text
        assert "authorization: ***" in text
        assert "Statut : 200" in text and "Durée  : 12 ms" in text
        assert "tronqué, 50 car." in text

    def test_renders_transport_errors_and_missing_traces(self):
        trace = HttpTrace(method="POST", url=TOKEN_URL, error="timeout: slow")

        assert "Erreur transport : timeout: slow" in format_trace(trace)
        assert "(vide)" in format_trace(trace)
        assert "aucun échange" in format_trace(None)
