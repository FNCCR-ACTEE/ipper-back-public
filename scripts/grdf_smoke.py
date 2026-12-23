"""Smoke test of the GRDF ADICT client against the sandbox (BAS) or the mock.

Plays named cases (``XX-R1`` admissible, ``XX-NR1`` inadmissible) on every
ADICT endpoint with the real ``GrdfAdictClient``, built from the
``GRDF_ADICT_*`` settings: against the BAS when ``MOCK_ENABLED`` is false,
against the fixtures otherwise (which validates them). Every HTTP exchange
is captured at the transport level (:class:`TracingTransport`), secrets
masked, and appended to a trace file, ``traces/grdf_smoke_<time>.log`` by
default. The script lives in ``scripts/``: it is a development tool, absent
from the deployed image.

The BAS is a canned sandbox: it only answers the (PCE, parameters) pairs of
its dataset (« API GRDF ADICT_JDD_BAS_v1.4.xlsx »), so each case carries the
JDD PCE and parameters it was written for. ``--pce`` and the period options
override them for every case.

Usage (host, reads the local ``.env``):

    uv run python scripts/grdf_smoke.py                      # every case
    uv run python scripts/grdf_smoke.py CP-R1 DC-R1 --pce 09999999900617
    uv run python scripts/grdf_smoke.py DDA-R1 --pce 09999999900617 \\
        --nom-titulaire "Test 1" --code-postal 13400 --courriel t@example.com

Performs the same actions as the Makefile target ``grdf-smoke``.
"""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
import json
from pathlib import Path
import re
import sys
import time
import traceback
from typing import Any
from urllib.parse import parse_qsl

import click
import httpx
from pydantic import BaseModel, SecretStr


# Make the ``app`` package importable when the script is run by its path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.constants.grdf import (  # noqa: E402
    GRDF_ADICT_HISTORY_YEARS_INFORMATIVES,
    GRDF_ADICT_HISTORY_YEARS_PUBLIEES,
    GRDF_ADICT_MAX_PREUVE_BYTES,
)
from app.core.settings import GrdfAdictSettings, get_grdf_adict_settings  # noqa: E402
from app.exceptions.grdf import GrdfAuthError, GrdfError  # noqa: E402
from app.integrations.grdf.auth import TokenProvider  # noqa: E402
from app.integrations.grdf.client import GrdfAdictClient  # noqa: E402
from app.integrations.grdf.factory import (  # noqa: E402
    MOCK_API_BASE_URL,
    MOCK_TOKEN_URL,
    require_connection_settings,
)
from app.integrations.grdf.mock.mock_grdf_service import (  # noqa: E402
    build_mock_transport,
)
from app.integrations.grdf import request as rq  # noqa: E402
from app.integrations.grdf.model import (  # noqa: E402
    DemandeDroitAcces,
    PeriodeQuery,
    PreuveFichier,
    RoleTiers,
)
from app.integrations.grdf.ratelimit import get_rate_limiter  # noqa: E402
from app.services.grdf_preuve import rendre_preuve_pdf  # noqa: E402


#: JDD BAS v1.4 identifiers: « 1M » PCE (droits, publiées, contractuelles),
#: « MM » PCE (periode calls, informatives), « 1M » informatives, injection,
#: and the « 6M » PCE of the technical data.
PCE_1M = "09999999900617"
PCE_MM = "GI999947"
PCE_1M_INFORMATIVES = "09999999928289"
PCE_INJECTION = "GI999150"
PCE_6M = "09999999975102"
#: Access-right request of the JDD (GDA case 1, PCE 1M): the BAS only answers
#: 201 to this exact body; case 12 (PCE 09999999900612, postal code 13000)
#: is its « postal code mismatch » 409.
PCE_CP_MISMATCH = "09999999900612"
JDD_DEMANDE: dict[str, Any] = {
    "role_tiers": RoleTiers.AUTORISE_CONTRAT_FOURNITURE,
    # The BAS matches the body literally: the empty ``raison_sociale`` of the
    # JDD must be sent, and the dates must be the JDD ones.
    "raison_sociale": "",
    "nom_titulaire": "Test 1",
    "code_postal": "13400",
    "courriel_titulaire": "bas_grdf_adict@yopmail.com",
    "numero_telephone_mobile_titulaire": "0699999999",
    "date_debut_droit_acces": date(2022, 1, 1),
    "date_fin_droit_acces": date(2024, 12, 1),
    "perim_donnees_conso_debut": date(2021, 1, 1),
    "perim_donnees_conso_fin": date(2023, 6, 30),
    "perim_donnees_contractuelles": True,
    "perim_donnees_techniques": True,
    "perim_donnees_informatives": True,
    "perim_donnees_publiees": True,
}
#: Access rights of the proof cases (JDD cases 33 to 36): one proof accepted,
#: three proofs accepted, a proof over 4 MiB, a proof in a refused format.
DROIT_PREUVE_OK = "34ed04b3-1371-4418-93fe-0467760c7919"
DROIT_PREUVES_OK = "90494e79-bfee-474e-888a-ea653f48cac6"
DROIT_PREUVE_TROP_GROSSE = "34ed04b3-1371-4418-93fe-0467760c7920"
DROIT_PREUVE_FORMAT = "34ed04b3-1371-4418-93fe-0467760c7921"
#: Frozen proof of a fictitious consent, to send the document IPPER really
#: produces (``app.services.grdf_preuve``) instead of an arbitrary PDF.
PREUVE_EXEMPLE: dict[str, Any] = {
    "texte_consentement_version": "grdf-v1",
    "champs": {
        "data_collection_accepted": True,
        "privacy_notice_acknowledged": True,
    },
    "titulaire": {
        "raison_sociale": "Commune d'Exempleville",
        "courriel": "bas_grdf_adict@yopmail.com",
        "telephone": "0699999999",
    },
    "date_debut": "2022-01-01",
    "date_fin": "2024-12-01",
    "perimetre": {
        "perim_donnees_conso_debut": "2021-01-01",
        "perim_donnees_conso_fin": "2023-06-30",
        "perim_donnees_contractuelles": True,
        "perim_donnees_techniques": True,
        "perim_donnees_informatives": True,
        "perim_donnees_publiees": True,
    },
    "pce": [{"pce": PCE_1M, "code_postal": "13400"}],
    "signataire": {
        "nom": "Dupont",
        "prenom": "Camille",
        "email": "bas_grdf_adict@yopmail.com",
    },
    "accepte_le": "2022-01-01T09:00:00+00:00",
    "ip": "203.0.113.7",
    "user_agent": "grdf_smoke",
}
DEFAULT_TRACE_DIR = Path("traces")
#: GRDF statuses accepted by the « inadmissible » cases (409 for an existing right).
EXPECTED_REFUSALS = (400, 403, 404, 409, 422)


MASK = "***"
_MASKED_HEADERS = frozenset({"authorization"})
_MASKED_FORM_FIELDS = frozenset({"client_secret"})
#: Tokens of an OAuth2 answer, masked in the traced body.
_TOKEN_FIELDS_RE = re.compile(
    r'("(?:access_token|refresh_token|id_token)"\s*:\s*")[^"]*(")'
)


class ExpectedFailureError(Exception):
    """Raised by an inadmissible case when the API did not refuse."""


# -- HTTP trace ---------------------------------------------------------------


@dataclass
class HttpTrace:
    """Raw request and answer of one call, secrets masked."""

    method: str
    url: str
    request_headers: dict[str, str] = field(default_factory=dict)
    request_body: Any = None
    status_code: int | None = None
    response_headers: dict[str, str] = field(default_factory=dict)
    response_body: str = ""
    elapsed_ms: float | None = None
    error: str | None = None


def mask_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        k: (MASK if k.lower() in _MASKED_HEADERS else v) for k, v in headers.items()
    }


def mask_response_body(text: str) -> str:
    """Hide the tokens of an OAuth2 answer."""
    return _TOKEN_FIELDS_RE.sub(rf"\g<1>{MASK}\g<2>", text)


async def _request_body(request: httpx.Request) -> Any:
    """Readable body of the request: masked form, multipart size or raw text."""
    content = await request.aread()
    if not content:
        return None
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/"):
        return f"<multipart, {len(content)} octets>"
    text = content.decode("utf-8", errors="replace")
    if content_type.startswith("application/x-www-form-urlencoded"):
        return {
            k: (MASK if k in _MASKED_FORM_FIELDS else v) for k, v in parse_qsl(text)
        }
    return text


class TracingTransport(httpx.AsyncBaseTransport):
    """Records every exchange of the wrapped transport as an :class:`HttpTrace`.

    The trace is taken on the wire, outside the client and the token provider,
    which therefore need no hook. ``make_inner`` builds the wrapped transport
    on demand: the token provider closes its transport after each fetch, the
    next request simply gets a new one.
    """

    def __init__(
        self,
        make_inner: Callable[[], httpx.AsyncBaseTransport],
        sink: Callable[[HttpTrace], None],
    ) -> None:
        self._make_inner = make_inner
        self._sink = sink
        self._inner: httpx.AsyncBaseTransport | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._inner is None:
            self._inner = self._make_inner()
        trace = HttpTrace(
            method=request.method,
            url=str(request.url),
            request_headers=mask_headers(dict(request.headers)),
            request_body=await _request_body(request),
        )
        started = time.monotonic()
        try:
            response = await self._inner.handle_async_request(request)
            # Load the body here: the client reads the same, already loaded, answer.
            await response.aread()
        except httpx.TimeoutException as exc:
            trace.error = f"timeout: {exc}"
            self._sink(trace)
            raise
        except httpx.HTTPError as exc:
            trace.error = repr(exc)
            self._sink(trace)
            raise
        trace.elapsed_ms = (time.monotonic() - started) * 1000
        trace.status_code = response.status_code
        trace.response_headers = dict(response.headers)
        trace.response_body = mask_response_body(response.text)
        self._sink(trace)
        return response

    async def aclose(self) -> None:
        if self._inner is not None:
            await self._inner.aclose()
            self._inner = None


def _fmt_headers(headers: dict[str, str]) -> str:
    if not headers:
        return "  (aucun)"
    return "\n".join(f"  {k}: {v}" for k, v in headers.items())


def format_trace(trace: HttpTrace | None, max_body: int = 20_000) -> str:
    """Human-readable trace, answer body truncated to ``max_body`` characters."""
    if trace is None:
        return "(aucun échange HTTP capturé)\n"
    lines = [
        "--- REQUETE HTTP ---",
        f"{trace.method} {trace.url}",
        "Headers:",
        _fmt_headers(trace.request_headers),
        "Body:",
        f"  {trace.request_body!r}" if trace.request_body is not None else "  (vide)",
        "",
        "--- REPONSE HTTP ---",
    ]
    if trace.error:
        lines.append(f"Erreur transport : {trace.error}")
    lines.append(f"Statut : {trace.status_code}")
    if trace.elapsed_ms is not None:
        lines.append(f"Durée  : {trace.elapsed_ms:.0f} ms")
    lines.append("Headers:")
    lines.append(_fmt_headers(trace.response_headers))
    lines.append("Body:")
    body = trace.response_body or "(vide)"
    if len(body) > max_body:
        body = body[:max_body] + f"\n... [tronqué, {len(trace.response_body)} car.]"
    lines.append(body)
    return "\n".join(lines) + "\n"


def traced_transport(
    settings: GrdfAdictSettings, traces: list[HttpTrace]
) -> TracingTransport:
    """The fixtures (mock mode) or the network, every exchange appended to ``traces``."""
    make_inner = (
        build_mock_transport if settings.mock_enabled else httpx.AsyncHTTPTransport
    )
    return TracingTransport(make_inner, traces.append)


def build_token_provider(
    settings: GrdfAdictSettings,
    traces: list[HttpTrace],
    secret: SecretStr | None = None,
) -> TokenProvider:
    return TokenProvider(
        token_url=settings.token_url or MOCK_TOKEN_URL,
        client_id=settings.client_id or "mock",
        client_secret=secret or settings.client_secret,
        scope=settings.scope or "/adict/bas/v6",
        timeout=settings.timeout_seconds,
        transport=traced_transport(settings, traces),
    )


def build_client(
    settings: GrdfAdictSettings, traces: list[HttpTrace]
) -> GrdfAdictClient:
    """The real client, as the factory builds it, on traced transports."""
    if not settings.mock_enabled:
        require_connection_settings(settings)
    return GrdfAdictClient(
        base_url=settings.api_base_url or MOCK_API_BASE_URL,
        token_provider=build_token_provider(settings, traces),
        timeout=settings.timeout_seconds,
        transport=traced_transport(settings, traces),
        rate_limiter=get_rate_limiter(),
    )


@dataclass
class SmokeContext:
    client: GrdfAdictClient
    settings: GrdfAdictSettings
    options: dict[str, Any]
    traces: list[HttpTrace] = field(default_factory=list)

    def pce(self, default: str) -> str:
        return self.options.get("pce") or default


Runner = Callable[[SmokeContext], Awaitable[str]]


@dataclass(frozen=True)
class SmokeCase:
    id: str
    nom: str
    type: str
    attendu: str
    run: Runner
    #: GRDF codes answered by the BAS that count as a pass (canned dataset gaps).
    tolerated_codes: frozenset[str] = frozenset()


# -- helpers ----------------------------------------------------------------


def summarize(body: Any, limit: int = 3) -> str:
    """Readable summary of a decoded answer."""
    if isinstance(body, list):
        head = [
            b.model_dump(mode="json", exclude_none=True)
            if isinstance(b, BaseModel)
            else b
            for b in body[:limit]
        ]
        text = json.dumps(head, ensure_ascii=False, indent=2, default=str)
        more = f"\n  ... ({len(body) - limit} de plus)" if len(body) > limit else ""
        return f"{len(body)} enregistrement(s)\n{text}{more}"
    if isinstance(body, BaseModel):
        body = body.model_dump(mode="json", exclude_none=True)
    return json.dumps(body, ensure_ascii=False, indent=2, default=str)[:4000]


async def expect_api_error(
    call: Callable[[], Awaitable[Any]], expected: tuple[int, ...] = EXPECTED_REFUSALS
) -> str:
    """Run ``call`` expecting a GRDF refusal; PASS when its status is expected."""
    try:
        body = await call()
    except GrdfError as exc:
        if exc.upstream_status in expected:
            return (
                f"Refus attendu reçu : HTTP {exc.upstream_status} "
                f"({type(exc).__name__}, code {exc.code})"
            )
        raise
    raise ExpectedFailureError(
        "L'API a accepté alors qu'un refus était attendu : "
        + summarize(body)[:300].replace("\n", " ")
    )


def expect_local_error(call: Callable[[], Any]) -> str:
    """Run ``call`` expecting a local ``ValueError`` (pydantic validation)."""
    try:
        call()
    except ValueError as exc:
        return f"Refus local attendu : {str(exc).splitlines()[0][:200]}"
    raise ExpectedFailureError("Aucune erreur de validation locale levée.")


def _periode(ctx: SmokeContext, jdd: dict[str, Any]) -> PeriodeQuery:
    opts = ctx.options
    if opts.get("periode") or opts.get("date_debut") or opts.get("date_fin"):
        return PeriodeQuery(
            periode=opts.get("periode"),
            date_debut=date.fromisoformat(opts["date_debut"])
            if opts.get("date_debut")
            else None,
            date_fin=date.fromisoformat(opts["date_fin"])
            if opts.get("date_fin")
            else None,
        )
    return PeriodeQuery(**jdd)


def _demande(ctx: SmokeContext, **overrides: Any) -> DemandeDroitAcces:
    """The JDD request, its holder replaced by the command-line options if any."""
    opts = ctx.options
    values = dict(JDD_DEMANDE)
    if opts.get("nom_titulaire") or opts.get("raison_sociale"):
        values["nom_titulaire"] = opts.get("nom_titulaire")
        values["raison_sociale"] = opts.get("raison_sociale")
    if opts.get("code_postal"):
        values["code_postal"] = opts["code_postal"]
    if opts.get("courriel"):
        values["courriel_titulaire"] = opts["courriel"]
    if opts.get("role"):
        values["role_tiers"] = RoleTiers(opts["role"])
    values.update(overrides)
    return DemandeDroitAcces(**values)


# -- cases ------------------------------------------------------------------


async def _tok_r1(ctx: SmokeContext) -> str:
    provider = build_token_provider(ctx.settings, ctx.traces)
    await provider.get_token(force_refresh=True)
    token = provider.cached_token
    return f"Token obtenu (expires_in={token.expires_in if token else '?'} s)"


async def _tok_nr1(ctx: SmokeContext) -> str:
    if ctx.settings.mock_enabled:
        return "Ignoré en mode mock (le mock accepte tout secret)"
    provider = build_token_provider(
        ctx.settings, ctx.traces, SecretStr("secret-invalide")
    )
    try:
        await provider.get_token(force_refresh=True)
    except GrdfAuthError as exc:
        return f"Refus attendu : HTTP {exc.upstream_status} ({exc.code})"
    raise ExpectedFailureError("Un token a été délivré avec un secret invalide.")


async def _da_r1(ctx: SmokeContext) -> str:
    droits = await ctx.client.lister_droits_acces()
    click.echo(summarize(droits))
    par_etat = Counter(droit.etat_droit_acces or "sans état" for droit in droits)
    detail = ", ".join(f"{etat} : {nombre}" for etat, nombre in par_etat.items())
    return f"{len(droits)} droit(s) d'accès listé(s) ({detail})"


async def _dda_r1(ctx: SmokeContext) -> str:
    pce = ctx.pce(PCE_1M)
    result = await ctx.client.demander_droit_acces(pce, _demande(ctx))
    click.echo(summarize(result))
    return (
        f"HTTP 201, droit {result.id_droit_acces} ({result.etat_droit_acces}) "
        f"pour le PCE {pce}"
    )


async def _dda_nr1(ctx: SmokeContext) -> str:
    pce = ctx.pce(PCE_CP_MISMATCH)
    # JDD case 12: same holder, postal code 13000, no ``raison_sociale`` key.
    demande = _demande(
        ctx,
        code_postal="13000" if pce == PCE_CP_MISMATCH else "00000",
        raison_sociale=None,
    )
    return await expect_api_error(lambda: ctx.client.demander_droit_acces(pce, demande))


async def _dda_nr2(ctx: SmokeContext) -> str:
    return expect_local_error(
        lambda: _demande(ctx, nom_titulaire="Dupont", raison_sociale="ACME SAS")
    )


def _periode_runner(
    method: str,
    pce: str,
    jdd: dict[str, Any],
    *,
    local_error: bool = False,
    api_error: bool = False,
) -> Runner:
    async def _run(ctx: SmokeContext) -> str:
        if local_error:
            return expect_local_error(lambda: PeriodeQuery(**jdd))
        query = _periode(ctx, jdd)
        call = getattr(ctx.client, method)
        target = ctx.pce(pce)
        if api_error:
            return await expect_api_error(lambda: call(target, query))
        releves = await call(target, query)
        click.echo(summarize(releves))
        return f"{len(releves)} bloc(s) de données pour le PCE {target} ({query})"

    return _run


def _periode_cases(
    prefix: str,
    method: str,
    libelle: str,
    history_years: int,
    *,
    r1: tuple[str, dict[str, Any]],
    r2: tuple[str, dict[str, Any]],
    r3: tuple[str, dict[str, Any]],
    nr2: tuple[str, dict[str, Any]],
    tolerated: frozenset[str] = frozenset(),
) -> list[SmokeCase]:
    """The five period cases of one stream endpoint, on their JDD parameters."""
    return [
        SmokeCase(
            f"{prefix}-R1",
            f"{libelle} sur plage de dates (jeu BAS)",
            "Recevable",
            "HTTP 200, NDJSON décodé, >= 1 bloc",
            _periode_runner(method, r1[0], r1[1]),
        ),
        SmokeCase(
            f"{prefix}-R2",
            f"{libelle} sur période (periode=YYYY ou YYYY-MM)",
            "Recevable",
            "HTTP 200, NDJSON décodé",
            _periode_runner(method, r2[0], r2[1]),
            tolerated_codes=tolerated,
        ),
        SmokeCase(
            f"{prefix}-R3",
            f"{libelle} sur période hebdomadaire (periode=YYYY-Www)",
            "Recevable",
            "HTTP 200, NDJSON décodé",
            _periode_runner(method, r3[0], r3[1]),
            tolerated_codes=tolerated,
        ),
        SmokeCase(
            f"{prefix}-NR1",
            "periode ET date_debut/date_fin fournis simultanément",
            "Non recevable (validation locale)",
            "ValueError avant tout appel réseau",
            _periode_runner(
                method,
                r1[0],
                {
                    "periode": "2023",
                    "date_debut": date(2023, 1, 1),
                    "date_fin": date(2023, 2, 1),
                },
                local_error=True,
            ),
        ),
        SmokeCase(
            f"{prefix}-NR2",
            f"date_debut au-delà de l'historique ({history_years} ans)",
            "Non recevable",
            "Refus GRDF 400 (GrdfHistoryDepthError)",
            _periode_runner(method, nr2[0], nr2[1], api_error=True),
        ),
    ]


async def _dc_r1(ctx: SmokeContext) -> str:
    pce = ctx.pce(PCE_1M)
    result = await ctx.client.donnees_contractuelles(pce)
    click.echo(summarize(result))
    return f"Données contractuelles reçues pour le PCE {pce}"


async def _dc_r2(ctx: SmokeContext) -> str:
    pce = ctx.pce(PCE_1M)
    filtres = list(ctx.options.get("filtre") or ("cja", "car"))
    result = await ctx.client.donnees_contractuelles(pce, filtres)
    click.echo(summarize(result))
    return f"Données contractuelles filtrées ({', '.join(filtres)}) pour le PCE {pce}"


async def _dt_r1(ctx: SmokeContext) -> str:
    pce = ctx.pce(PCE_6M)
    result = await ctx.client.donnees_techniques(pce)
    click.echo(summarize(result))
    return f"Données techniques reçues pour le PCE {pce}"


def _preuve_pdf(filename: str = "preuve.pdf") -> PreuveFichier:
    return PreuveFichier(
        filename=filename,
        content=rendre_preuve_pdf(PREUVE_EXEMPLE, [], datetime.now().astimezone()),
    )


async def _pr_r1(ctx: SmokeContext) -> str:
    preuve = _preuve_pdf()
    statut = await ctx.client.transmettre_preuves(DROIT_PREUVE_OK, [preuve])
    click.echo(summarize(statut))
    return (
        f"Preuve de {len(preuve.content)} octets acceptée "
        f"({statut.code_statut_traitement})"
    )


async def _pr_r2(ctx: SmokeContext) -> str:
    preuves = [_preuve_pdf(f"preuve-{n}.pdf") for n in (1, 2, 3)]
    statut = await ctx.client.transmettre_preuves(DROIT_PREUVES_OK, preuves)
    click.echo(summarize(statut))
    return f"3 preuves acceptées ({statut.code_statut_traitement})"


async def _pr_nr1(ctx: SmokeContext) -> str:
    # The client refuses a file over 4 MiB before any call: GRDF's 409
    # (2000000005) of JDD case 35 cannot be reached through it.
    trop_grosse = PreuveFichier(
        filename="preuve.mp4",
        content=b"\0" * (GRDF_ADICT_MAX_PREUVE_BYTES + 1),
        content_type="video/mp4",
    )
    return expect_local_error(
        lambda: rq.transmettre_preuves(DROIT_PREUVE_TROP_GROSSE, [trop_grosse])
    )


async def _pr_nr2(ctx: SmokeContext) -> str:
    preuve = PreuveFichier(
        filename="preuve.json",
        content=json.dumps(PREUVE_EXEMPLE).encode(),
        content_type="application/json",
    )
    return await expect_api_error(
        lambda: ctx.client.transmettre_preuves(DROIT_PREUVE_FORMAT, [preuve])
    )


def _dates(debut: str, fin: str) -> dict[str, Any]:
    return {
        "date_debut": date.fromisoformat(debut),
        "date_fin": date.fromisoformat(fin),
    }


SMOKE_CASES: dict[str, SmokeCase] = {
    case.id: case
    for case in [
        SmokeCase(
            "TOK-R1",
            "Obtention du token OAuth2",
            "Recevable",
            "HTTP 200, access_token",
            _tok_r1,
        ),
        SmokeCase(
            "TOK-NR1",
            "Token avec un secret invalide",
            "Non recevable",
            "GrdfAuthError (400/401)",
            _tok_nr1,
        ),
        SmokeCase(
            "DA-R1",
            "Liste des droits d'accès du tiers",
            "Recevable",
            "HTTP 200, flux décodé",
            _da_r1,
        ),
        SmokeCase(
            "DDA-R1",
            "Demande nominale de droit d'accès (titulaire du jeu BAS)",
            "Recevable",
            "HTTP 201, droit créé ou en attente de validation du titulaire",
            _dda_r1,
        ),
        SmokeCase(
            "DDA-NR1",
            "Code postal différent de celui du PCE (cas 12 du jeu BAS)",
            "Non recevable",
            "Refus GRDF 409 1000000005 (ou 4xx)",
            _dda_nr1,
        ),
        SmokeCase(
            "DDA-NR2",
            "nom_titulaire et raison_sociale renseignés ensemble",
            "Non recevable (validation locale)",
            "ValueError avant tout appel réseau",
            _dda_nr2,
        ),
        *_periode_cases(
            "CP",
            "consos_publiees",
            "Consommations publiées",
            GRDF_ADICT_HISTORY_YEARS_PUBLIEES,
            r1=(PCE_1M, _dates("2021-01-01", "2021-10-15")),
            r2=(PCE_MM, {"periode": "2023-01"}),
            r3=(PCE_MM, {"periode": "2023-W03"}),
            nr2=(PCE_1M, _dates("2018-01-01", "2021-10-15")),
        ),
        *_periode_cases(
            "CI",
            "consos_informatives",
            "Consommations informatives",
            GRDF_ADICT_HISTORY_YEARS_INFORMATIVES,
            r1=(PCE_MM, _dates("2023-02-26", "2023-02-28")),
            r2=(PCE_1M_INFORMATIVES, {"periode": "2023-09"}),
            r3=(PCE_1M_INFORMATIVES, {"periode": "2023-W36"}),
            nr2=(PCE_MM, _dates("2020-02-26", "2023-02-28")),
        ),
        *_periode_cases(
            "IP",
            "injections_publiees",
            "Injections publiées",
            GRDF_ADICT_HISTORY_YEARS_PUBLIEES,
            r1=(PCE_INJECTION, _dates("2023-07-01", "2023-07-17")),
            r2=(PCE_INJECTION, {"periode": "2023"}),
            r3=(PCE_INJECTION, {"periode": "2023-W27"}),
            nr2=(PCE_INJECTION, _dates("2018-07-01", "2023-07-17")),
            # The BAS dataset has no ``periode`` call for the injections: it
            # answers a canned 400 « L'opération KO » (code 0000000000).
            tolerated=frozenset({"0000000000"}),
        ),
        SmokeCase(
            "DC-R1",
            "Données contractuelles complètes",
            "Recevable",
            "HTTP 200, JSON décodé",
            _dc_r1,
        ),
        SmokeCase(
            "DC-R2",
            "Données contractuelles filtrées (cja, car)",
            "Recevable",
            "HTTP 200, JSON décodé",
            _dc_r2,
        ),
        SmokeCase(
            "DT-R1",
            "Données techniques (PCE 6M du jeu BAS)",
            "Recevable",
            "HTTP 200, JSON décodé",
            _dt_r1,
        ),
        SmokeCase(
            "PR-R1",
            "Transmission d'une preuve PDF générée par IPPER (cas 33 du jeu BAS)",
            "Recevable",
            "HTTP 200, 0000000000",
            _pr_r1,
        ),
        SmokeCase(
            "PR-R2",
            "Transmission de trois preuves PDF (cas 34 du jeu BAS)",
            "Recevable",
            "HTTP 200, 0000000000",
            _pr_r2,
        ),
        SmokeCase(
            "PR-NR1",
            "Preuve de plus de 4 Mo (cas 35 du jeu BAS)",
            "Non recevable (validation locale)",
            "ValueError avant tout appel réseau",
            _pr_nr1,
        ),
        SmokeCase(
            "PR-NR2",
            "Preuve au format JSON (cas 36 du jeu BAS)",
            "Non recevable",
            "Refus GRDF 409 2000000002",
            _pr_nr2,
        ),
    ]
}


# -- run loop ---------------------------------------------------------------


def _describe_error(exc: BaseException) -> str:
    if isinstance(exc, GrdfError):
        return (
            f"{type(exc).__name__} (GRDF HTTP {exc.upstream_status}, code {exc.code}) : "
            f"{exc.message}"
        )
    return f"{type(exc).__name__}: {exc}"


def _write_trace(
    handle,
    case: SmokeCase,
    ctx: SmokeContext,
    success: bool,
    message: str,
    detail: str | None,
) -> None:
    handle.write("=" * 72 + "\n")
    handle.write(f"  TEST: {case.id} - {case.nom}\n")
    handle.write(f"  Type: {case.type}\n")
    handle.write(f"  Timestamp: {datetime.now().isoformat(timespec='seconds')}\n")
    handle.write(f"  Resultat: [{'PASS' if success else 'FAIL'}] {message}\n")
    handle.write(f"  Attendu: {case.attendu}\n")
    handle.write("=" * 72 + "\n\n")
    if detail:
        handle.write("--- DETAIL ERREUR ---\n")
        for line in detail.splitlines():
            handle.write(f"    {line}\n")
        handle.write("\n")
    if not ctx.traces:
        handle.write(format_trace(None))
    for trace in ctx.traces:
        handle.write(format_trace(trace))
    handle.write("~" * 72 + "\n\n")


async def _play(case: SmokeCase, ctx: SmokeContext) -> tuple[bool, str, str | None]:
    try:
        return True, await case.run(ctx), None
    except ExpectedFailureError as exc:
        return False, str(exc), None
    except GrdfError as exc:
        if exc.code in case.tolerated_codes:
            return True, f"Réponse canned du BAS tolérée : {_describe_error(exc)}", None
        return False, _describe_error(exc), traceback.format_exc()
    except Exception as exc:  # noqa: BLE001 - every failure is traced
        return False, _describe_error(exc), traceback.format_exc()


async def run_smoke(ids: list[str], options: dict[str, Any], output_file: Path) -> int:
    """Play the cases, print the report, write the trace; 0 iff every case passes."""
    settings = get_grdf_adict_settings()
    traces: list[HttpTrace] = []
    client = build_client(settings, traces)
    ctx = SmokeContext(client=client, settings=settings, options=options, traces=traces)
    mode = (
        "MOCK (fixtures)" if settings.mock_enabled else f"RÉEL {settings.api_base_url}"
    )
    click.echo(
        f"\n{'=' * 72}\n  Smoke test GRDF ADICT\n  Mode : {mode}\n"
        f"  PCE  : {options.get('pce') or 'ceux du jeu BAS, par cas'}\n{'=' * 72}"
    )

    results: dict[str, tuple[bool, str]] = {}
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, "a", encoding="utf-8") as handle:
        async with client:
            for case_id in ids:
                case = SMOKE_CASES[case_id]
                traces.clear()
                click.echo(f"\n--- [{case.id}] {case.nom} ({case.type})")
                click.echo(f"    Attendu : {case.attendu}")
                success, message, detail = await _play(case, ctx)
                click.echo(
                    click.style(
                        f"    [{'PASS' if success else 'FAIL'}] {message}",
                        fg="green" if success else "red",
                    )
                )
                results[case.id] = (success, message)
                _write_trace(handle, case, ctx, success, message, detail)

    passed = sum(1 for ok, _ in results.values() if ok)
    click.echo(f"\n{'=' * 72}\n  BILAN : {passed}/{len(results)} PASS\n{'=' * 72}")
    for case_id, (ok, msg) in results.items():
        click.echo(f"  [{'PASS' if ok else 'FAIL'}] {case_id:8s} {msg[:100]}")
    click.echo(f"\nTrace écrite dans {output_file}")
    return 0 if passed == len(results) else 1


@click.command()
@click.argument("ids", nargs=-1)
@click.option(
    "--pce",
    help="Identifiant PCE imposé à tous les cas (défaut : les PCE du jeu BAS, par cas).",
)
@click.option(
    "--output-file",
    type=click.Path(path_type=Path),
    help="Fichier de trace (défaut : traces/grdf_smoke_<date>.log).",
)
@click.option(
    "--periode",
    help="Période ADICT : 2019, 2019-01 ou 2019-W03 (surcharge les cas R1..R3).",
)
@click.option("--date-debut", help="Date de début YYYY-MM-DD.")
@click.option("--date-fin", help="Date de fin YYYY-MM-DD.")
@click.option(
    "--filtre",
    multiple=True,
    help="Filtre données contractuelles (répétable) : cja, car.",
)
@click.option("--nom-titulaire", help="Nom du titulaire (personne physique), cas DDA.")
@click.option(
    "--raison-sociale", help="Raison sociale du titulaire (personne morale), cas DDA."
)
@click.option("--code-postal", help="Code postal du PCE, cas DDA.")
@click.option("--courriel", help="Courriel du titulaire, cas DDA.")
@click.option(
    "--role",
    type=click.Choice([r.value for r in RoleTiers]),
    help="Rôle du tiers, cas DDA.",
)
def grdf_smoke(ids: tuple[str, ...], output_file: Path | None, **options: Any) -> None:
    """Play the GRDF ADICT smoke cases (all by default) and write their HTTP trace."""
    wanted = [i.upper().replace("_", "-") for i in ids] or list(SMOKE_CASES)
    unknown = [i for i in wanted if i not in SMOKE_CASES]
    if unknown:
        raise click.BadParameter(
            f"Cas inconnu(s) : {', '.join(unknown)}. Disponibles : {', '.join(SMOKE_CASES)}"
        )
    if output_file is None:
        output_file = (
            DEFAULT_TRACE_DIR / f"grdf_smoke_{datetime.now():%Y%m%d_%H%M%S}.log"
        )
    sys.exit(asyncio.run(run_smoke(wanted, options, output_file)))


if __name__ == "__main__":
    grdf_smoke()
