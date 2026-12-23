"""Unit tests of the async ADICT client.

An ``httpx.MockTransport`` serves both the token endpoint and the API: no
socket is opened, the assertions are made on the requests the client builds
(method, path, params, headers, body) and on the typed exceptions it maps the
answers to. The rate limiter never sleeps (fake sleep) and counts the calls.
"""

from collections.abc import Callable
from datetime import date
import json

import httpx
from pydantic import SecretStr
import pytest

from app.exceptions.grdf import (
    GrdfApiError,
    GrdfAuthError,
    GrdfDroitAccesConflictError,
    GrdfDroitAccesNotFoundError,
    GrdfDroitAccesRequiredError,
    GrdfHistoryDepthError,
    GrdfInvalidPeriodError,
    GrdfInvalidRequestError,
    GrdfPceNotFoundError,
    GrdfRateLimitError,
    GrdfRestitutionRetryError,
    GrdfTimeoutError,
)
from app.integrations.grdf.auth import TokenProvider
from app.integrations.grdf.client import GrdfAdictClient
from app.integrations.grdf.model import (
    DemandeDroitAcces,
    ListeAccesIn,
    PeriodeQuery,
    PreuveFichier,
    RoleTiers,
)
from app.integrations.grdf.ratelimit import AsyncRateLimiter


BASE_URL = "https://api.test/adict/bas/v6"
TOKEN_HOST = "token.test"
PCE = "09999999900617"
PERIODE = PeriodeQuery(periode="2024")
NDJSON_HEADERS = {"content-type": "application/x-ndjson"}

Responder = Callable[[httpx.Request], httpx.Response]


class Recorder:
    """Records every request; the token host answers a fresh token each time."""

    def __init__(self, api: Responder):
        self.requests: list[httpx.Request] = []
        self.tokens_issued = 0
        self._api = api

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == TOKEN_HOST:
            self.tokens_issued += 1
            return httpx.Response(
                200,
                json={"access_token": f"tok-{self.tokens_issued}", "expires_in": 3600},
            )
        return self._api(request)

    @property
    def api_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host != TOKEN_HOST]

    @property
    def last(self) -> httpx.Request:
        return self.api_requests[-1]


class CountingLimiter(AsyncRateLimiter):
    def __init__(self) -> None:
        self.calls = 0

        async def no_sleep(_: float) -> None:
            return None

        super().__init__(1e9, sleep=no_sleep)

    async def acquire(self) -> None:
        self.calls += 1
        await super().acquire()


def ndjson(*records: dict) -> httpx.Response:
    return httpx.Response(
        200,
        text="\n".join(json.dumps(r) for r in records) + "\n",
        headers=NDJSON_HEADERS,
    )


def block(
    code: str | None = None, energie: float | None = 1.0, message: str = "msg"
) -> dict:
    """One period block: a data block, or a status block when ``code`` is set."""
    if code is not None:
        return {
            "pce": {"id_pce": PCE},
            "consommation": None,
            "statut_restitution": {"code": code, "message": message},
        }
    return {
        "pce": {"id_pce": PCE},
        "consommation": {"energie": energie},
        "statut_restitution": None,
    }


def _client(
    api: Responder | None = None,
) -> tuple[GrdfAdictClient, Recorder, CountingLimiter]:
    recorder = Recorder(api or (lambda request: ndjson(block())))
    transport = httpx.MockTransport(recorder)
    provider = TokenProvider(
        token_url=f"https://{TOKEN_HOST}/oauth2/token",
        client_id="id",
        client_secret=SecretStr("secret"),
        scope="/adict/bas/v6",
        timeout=5,
        transport=transport,
    )
    limiter = CountingLimiter()
    client = GrdfAdictClient(
        base_url=BASE_URL,
        token_provider=provider,
        timeout=5,
        transport=transport,
        rate_limiter=limiter,
    )
    return client, recorder, limiter


def _demande() -> DemandeDroitAcces:
    return DemandeDroitAcces(
        role_tiers=RoleTiers.AUTORISE_CONTRAT_FOURNITURE,
        nom_titulaire="Test 1",
        code_postal="13400",
        courriel_titulaire="t@example.com",
        date_debut_droit_acces=date(2026, 1, 1),
        date_fin_droit_acces=date(2027, 1, 1),
    )


class TestRequests:
    async def test_bearer_and_ndjson_accept_on_the_rights_listing(self):
        client, recorder, _ = _client(
            lambda request: ndjson(
                {
                    "id_droit_acces": "d1",
                    "id_pce": PCE,
                    "perim_donnees_publiees": "Vrai",
                },
                {
                    "code_statut_traitement": "0000000000",
                    "message_retour_traitement": "OK",
                },
            )
        )

        async with client:
            droits = await client.lister_droits_acces()

        assert [d.id_droit_acces for d in droits] == ["d1"]
        assert droits[0].perim_donnees_publiees is True
        request = recorder.last
        assert request.method == "GET"
        assert request.url.path == "/adict/bas/v6/droits_acces"
        assert request.headers["accept"] == "application/x-ndjson"
        assert request.headers["authorization"] == "Bearer tok-1"
        assert recorder.tokens_issued == 1

    async def test_consulter_posts_the_filter(self):
        client, recorder, _ = _client(lambda request: ndjson())

        async with client:
            assert await client.consulter_droits_acces(ListeAccesIn(id_pce=[PCE])) == []

        assert recorder.last.method == "POST"
        assert json.loads(recorder.last.content) == {"id_pce": [PCE]}

    async def test_period_is_sent_as_query_params(self):
        client, recorder, _ = _client()

        async with client:
            await client.consos_informatives(
                PCE,
                PeriodeQuery(date_debut=date(2024, 1, 1), date_fin=date(2024, 1, 31)),
            )

        assert recorder.last.url.path.endswith(
            f"/pce/{PCE}/donnees_consos_informatives"
        )
        assert dict(recorder.last.url.params) == {
            "date_debut": "2024-01-01",
            "date_fin": "2024-01-31",
        }

    async def test_contractuelles_repeat_the_filtre_param(self):
        client, recorder, _ = _client(
            lambda request: httpx.Response(
                200,
                json={"pce": {"id_pce": PCE}, "donnees_contractuelles": {"car": {}}},
            )
        )

        async with client:
            response = await client.donnees_contractuelles(PCE, ["cja", "car"])

        assert response.pce.id_pce == PCE
        assert recorder.last.url.params.get_list("filtre") == ["cja", "car"]
        assert recorder.last.headers["accept"] == "application/json"

    async def test_invalid_pce_raises_before_any_request(self):
        client, recorder, _ = _client()

        async with client:
            with pytest.raises(ValueError, match="PCE invalide"):
                await client.donnees_techniques("abc")

        assert recorder.requests == []

    async def test_rate_limiter_is_acquired_once_per_api_request(self):
        client, recorder, limiter = _client()

        async with client:
            await client.consos_publiees(PCE, PERIODE)
            await client.injections_publiees(PCE, PERIODE)

        assert limiter.calls == len(recorder.api_requests) == 2


class TestNdjsonStatuts:
    async def test_no_data_blocks_are_dropped(self):
        client, _, _ = _client(
            lambda request: ndjson(
                block("1000008"), block(energie=12), block(energie=13)
            )
        )

        async with client:
            releves = await client.consos_publiees(PCE, PERIODE)

        assert [r.consommation.energie for r in releves] == [12, 13]

    async def test_replay_block_raises_even_with_data(self):
        client, _, _ = _client(
            lambda request: ndjson(block("2000100"), block(energie=12))
        )

        async with client:
            with pytest.raises(GrdfRestitutionRetryError) as exc_info:
                await client.consos_publiees(PCE, PERIODE)

        assert exc_info.value.code == "2000100"
        assert exc_info.value.upstream_status == 200
        assert PCE in exc_info.value.message

    @pytest.mark.parametrize("code", ["1000001", "1000002", "1000005", "1000014"])
    async def test_access_right_refusals_in_a_200(self, code):
        client, _, _ = _client(lambda request: ndjson(block(code, message="refus")))

        async with client:
            with pytest.raises(GrdfDroitAccesRequiredError) as exc_info:
                await client.consos_publiees(PCE, PERIODE)

        assert exc_info.value.code == code
        assert exc_info.value.detail == "refus"

    async def test_unknown_status_code_is_ignored(self):
        client, _, _ = _client(
            lambda request: ndjson(block("1234567"), block(energie=5))
        )

        async with client:
            releves = await client.consos_publiees(PCE, PERIODE)

        assert [r.consommation.energie for r in releves] == [5]

    async def test_json_array_answer_is_accepted_like_the_sandbox_listing(self):
        client, _, _ = _client(
            lambda request: httpx.Response(
                200,
                json=[
                    {"id_droit_acces": "d1", "id_pce": PCE},
                    {
                        "code_statut_traitement": "0000000000",
                        "message_retour_traitement": "OK",
                    },
                ],
            )
        )

        async with client:
            droits = await client.lister_droits_acces()

        assert [d.id_droit_acces for d in droits] == ["d1"]

    async def test_json_array_of_non_objects_is_an_api_error(self):
        client, _, _ = _client(lambda request: httpx.Response(200, json=[1, 2]))

        async with client:
            with pytest.raises(GrdfApiError, match="objets attendus"):
                await client.lister_droits_acces()

    async def test_invalid_ndjson_is_an_api_error(self):
        client, _, _ = _client(
            lambda request: httpx.Response(
                200, text="{broken\n", headers=NDJSON_HEADERS
            )
        )

        async with client:
            with pytest.raises(GrdfApiError, match="NDJSON illisible"):
                await client.consos_publiees(PCE, PERIODE)

    async def test_invalid_record_is_an_api_error(self):
        client, _, _ = _client(lambda request: ndjson({"consommation": {"energie": 1}}))

        async with client:
            with pytest.raises(GrdfApiError, match="réponse GRDF invalide"):
                await client.consos_publiees(PCE, PERIODE)


class TestHttpErrors:
    async def test_403_without_right(self):
        client, _, _ = _client(
            lambda request: httpx.Response(
                403,
                json={
                    "statut_restitution": {"code": "1000002", "message": "Aucun droit"}
                },
            )
        )

        async with client:
            with pytest.raises(GrdfDroitAccesRequiredError) as exc_info:
                await client.consos_publiees(PCE, PERIODE)

        assert (exc_info.value.upstream_status, exc_info.value.code) == (403, "1000002")

    async def test_400_history_depth_and_future_end(self):
        depth, _, _ = _client(
            lambda request: httpx.Response(
                400, json={"statut_restitution": {"code": "1000010"}}
            )
        )
        future, _, _ = _client(
            lambda request: httpx.Response(
                400, json={"statut_restitution": {"code": "1000016"}}
            )
        )

        async with depth, future:
            with pytest.raises(GrdfHistoryDepthError):
                await depth.consos_publiees(PCE, PERIODE)
            with pytest.raises(GrdfInvalidPeriodError):
                await future.consos_publiees(PCE, PERIODE)

    async def test_5xx_and_429_are_transient(self):
        server, _, _ = _client(
            lambda request: httpx.Response(
                500, json={"statut_restitution": {"code": "2000000"}}
            )
        )
        quota, _, _ = _client(
            lambda request: httpx.Response(429, text="Too Many Requests")
        )
        gateway, _, _ = _client(lambda request: httpx.Response(503, text="<html>"))

        async with server, quota, gateway:
            with pytest.raises(GrdfApiError) as exc_info:
                await server.consos_publiees(PCE, PERIODE)
            with pytest.raises(GrdfRateLimitError):
                await quota.consos_publiees(PCE, PERIODE)
            with pytest.raises(GrdfApiError):
                await gateway.consos_publiees(PCE, PERIODE)

        assert (exc_info.value.upstream_status, exc_info.value.code) == (500, "2000000")

    async def test_timeout_and_transport_errors(self):
        def timeout(request):
            raise httpx.ReadTimeout("slow", request=request)

        def refused(request):
            raise httpx.ConnectError("refused", request=request)

        slow, _, _ = _client(timeout)
        down, _, _ = _client(refused)

        async with slow, down:
            with pytest.raises(GrdfTimeoutError):
                await slow.consos_publiees(PCE, PERIODE)
            with pytest.raises(GrdfApiError, match="erreur de transport"):
                await down.consos_publiees(PCE, PERIODE)

    async def test_200_json_with_a_status_is_an_access_right_refusal(self):
        client, _, _ = _client(
            lambda request: httpx.Response(
                200,
                json={
                    "pce": {"id_pce": PCE},
                    "donnees_contractuelles": None,
                    "statut_restitution": {
                        "code": "1000020",
                        "message": "Hors périmètre",
                    },
                },
            )
        )

        async with client:
            with pytest.raises(GrdfDroitAccesRequiredError) as exc_info:
                await client.donnees_contractuelles(PCE)

        assert exc_info.value.code == "1000020"

    async def test_bare_text_refusal_keeps_the_sentence(self):
        client, _, _ = _client(
            lambda request: httpx.Response(
                400, text="The response 09999999900617 does not exist!"
            )
        )

        async with client:
            with pytest.raises(GrdfInvalidRequestError) as exc_info:
                await client.donnees_techniques(PCE)

        assert exc_info.value.detail == "The response 09999999900617 does not exist!"

    async def test_non_object_json_is_an_api_error(self):
        client, _, _ = _client(lambda request: httpx.Response(200, json=[1, 2]))

        async with client:
            with pytest.raises(GrdfApiError, match="objet attendu"):
                await client.donnees_techniques(PCE)


class TestTokenReplay:
    async def test_401_refreshes_the_token_and_replays_once(self):
        answers = iter(
            [httpx.Response(401, json={"code": "401"}), ndjson(block(energie=7))]
        )
        client, recorder, limiter = _client(lambda request: next(answers))

        async with client:
            releves = await client.consos_publiees(PCE, PERIODE)

        assert [r.consommation.energie for r in releves] == [7]
        assert [r.headers["authorization"] for r in recorder.api_requests] == [
            "Bearer tok-1",
            "Bearer tok-2",
        ]
        assert recorder.tokens_issued == 2
        assert limiter.calls == 2

    async def test_persistent_401_is_an_auth_error_after_a_single_replay(self):
        client, recorder, _ = _client(lambda request: httpx.Response(401, text=""))

        async with client:
            with pytest.raises(GrdfAuthError) as exc_info:
                await client.consos_publiees(PCE, PERIODE)

        assert exc_info.value.upstream_status == 401
        assert len(recorder.api_requests) == 2
        assert recorder.tokens_issued == 2


class TestAccessRightWrites:
    async def test_put_droit_acces_returns_the_201_body(self):
        client, recorder, _ = _client(
            lambda request: httpx.Response(
                201,
                json={
                    "code_statut_traitement": "0000000002",
                    "message_retour_traitement": "En attente",
                    "id_droit_acces": "d-1",
                    "etat_droit_acces": "A valider",
                    "perim_donnees_publiees": "Vrai",
                },
            )
        )

        async with client:
            result = await client.demander_droit_acces(PCE, _demande())

        assert (result.id_droit_acces, result.etat_droit_acces) == ("d-1", "A valider")
        assert result.perim_donnees_publiees is True
        request = recorder.last
        assert (request.method, request.url.path) == (
            "PUT",
            f"/adict/bas/v6/pce/{PCE}/droit_acces",
        )
        body = json.loads(request.content)
        assert body["perim_donnees_contractuelles"] == "Vrai"
        assert body["date_debut_droit_acces"] == "2026-01-01"
        assert "raison_sociale" not in body

    async def test_put_200_is_accepted(self):
        client, _, _ = _client(
            lambda request: httpx.Response(
                200, json={"code_statut_traitement": "0000000000"}
            )
        )

        async with client:
            result = await client.demander_droit_acces(PCE, _demande())

        assert result.code_statut_traitement == "0000000000"

    async def test_409_and_404_of_the_request(self):
        conflict, _, _ = _client(
            lambda request: httpx.Response(
                409,
                json={
                    "code_statut_traitement": "1000000005",
                    "message_retour_traitement": "CP",
                },
            )
        )
        unknown, _, _ = _client(
            lambda request: httpx.Response(
                404,
                json={
                    "code_statut_traitement": "1000000006",
                    "message_retour_traitement": "?",
                },
            )
        )

        async with conflict, unknown:
            with pytest.raises(GrdfDroitAccesConflictError) as exc_info:
                await conflict.demander_droit_acces(PCE, _demande())
            with pytest.raises(GrdfPceNotFoundError):
                await unknown.demander_droit_acces(PCE, _demande())

        assert exc_info.value.code == "1000000005"

    async def test_patch_revocation(self):
        ok, recorder, _ = _client(
            lambda request: httpx.Response(
                200, json={"code_statut_traitement": "0000000000"}
            )
        )
        missing, _, _ = _client(
            lambda request: httpx.Response(
                404, json={"code_statut_traitement": "1000000001"}
            )
        )

        async with ok, missing:
            result = await ok.revoquer_droit_acces("d-1")
            with pytest.raises(GrdfDroitAccesNotFoundError) as exc_info:
                await missing.revoquer_droit_acces("d-2")

        assert result.code_statut_traitement == "0000000000"
        assert (recorder.last.method, recorder.last.url.path) == (
            "PATCH",
            "/adict/bas/v6/droit_acces/d-1",
        )
        assert recorder.last.content == b""
        assert "d-2" in exc_info.value.message

    async def test_proofs_are_sent_as_multipart_parts(self):
        client, recorder, _ = _client(
            lambda request: httpx.Response(
                200, json={"code_statut_traitement": "0000000000"}
            )
        )
        fichiers = [
            PreuveFichier("Preuve 1.pdf", b"%PDF-1"),
            PreuveFichier("Preuve 2.pdf", b"%PDF-2"),
            PreuveFichier("Preuve 3.png", b"\x89PNG", "image/png"),
        ]

        async with client:
            await client.transmettre_preuves("d-1", fichiers)

        request = recorder.last
        assert (request.method, request.url.path) == (
            "PUT",
            "/adict/bas/v6/droit_acces/d-1/preuves",
        )
        assert request.headers["content-type"].startswith(
            "multipart/form-data; boundary="
        )
        assert request.content.count(b'name="preuves"') == 3
        assert b'filename="Preuve 3.png"' in request.content
        assert b"Content-Type: image/png" in request.content

    async def test_proof_limits_are_checked_locally(self):
        client, recorder, _ = _client()

        async with client:
            with pytest.raises(ValueError, match="entre 1 et 3"):
                await client.transmettre_preuves(
                    "d-1", [PreuveFichier(f"{i}.pdf", b"x") for i in range(4)]
                )
            with pytest.raises(ValueError, match="4 Mo"):
                await client.transmettre_preuves(
                    "d-1", [PreuveFichier("big.pdf", b"x" * (4 * 1024 * 1024 + 1))]
                )

        assert recorder.requests == []

    async def test_proof_409_is_a_conflict(self):
        client, _, _ = _client(
            lambda request: httpx.Response(
                409,
                json={
                    "code_statut_traitement": "2000000005",
                    "message_retour_traitement": "4Mo",
                },
            )
        )

        async with client:
            with pytest.raises(GrdfDroitAccesConflictError) as exc_info:
                await client.transmettre_preuves("d-1", [PreuveFichier("p.pdf", b"x")])

        assert exc_info.value.code == "2000000005"


def test_base_url_is_required():
    with pytest.raises(ValueError, match="base_url"):
        GrdfAdictClient(base_url="", token_provider=None, timeout=1)  # type: ignore[arg-type]
