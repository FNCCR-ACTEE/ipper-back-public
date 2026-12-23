"""Async client of the GRDF ADICT REST API.

Each public method maps one endpoint: it builds the request with
:mod:`app.integrations.grdf.request`, sends it through one pooled
``httpx.AsyncClient`` (``transport`` injectable for the tests and the mock),
decodes the body with :mod:`app.integrations.grdf.parsing` and raises the
typed exceptions of :mod:`app.integrations.grdf.error_mapping`.

Every call waits for the shared rate limiter (1 request per second), carries
the bearer token of the shared :class:`TokenProvider` and, on a 401, drops
that token and replays exactly once.

Answers are checked beyond the HTTP status: a 200 may carry a
``statut_restitution`` (per period block on the NDJSON streams, at the top
level of the JSON answers) that means « replay » (``2000100``), « no data on
this period » (``1000008``, block dropped) or a definitive refusal.
"""

from collections.abc import Sequence
import logging
from typing import Any, NoReturn, Self, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.exceptions.grdf import (
    GrdfApiError,
    GrdfRestitutionRetryError,
    GrdfTimeoutError,
)
from app.integrations.grdf import request as rq
from app.integrations.grdf.auth import TokenProvider
from app.integrations.grdf.error_mapping import (
    NO_DATA_CODES,
    RETRY_RESTITUTION_CODES,
    SUCCESS_TRAITEMENT_CODES,
    is_definitive_restitution_code,
    raise_for_statut_restitution,
)
from app.integrations.grdf.model import (
    DemandeDroitAcces,
    DemandeDroitAccesResult,
    DonneesContractuellesResponse,
    DonneesTechniquesResponse,
    DroitAcces,
    ListeAccesIn,
    PeriodeQuery,
    PreuveFichier,
    ReleveConso,
    StatutRestitution,
    StatutTraitement,
)
from app.integrations.grdf.parsing import (
    ParseError,
    extract_code_message,
    parse_json,
    parse_ndjson_stream,
    split_statuts,
)
from app.integrations.grdf.ratelimit import AsyncRateLimiter


logger = logging.getLogger(__name__)

ModelT = TypeVar("ModelT", bound=BaseModel)


class GrdfAdictClient:
    """Entry point of the ADICT calls (one instance = one connection pool)."""

    def __init__(
        self,
        *,
        base_url: str,
        token_provider: TokenProvider,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_limiter: AsyncRateLimiter | None = None,
    ) -> None:
        if not base_url:
            raise ValueError("base_url de l'API GRDF ADICT requis.")
        self._base_url = base_url.rstrip("/")
        # No default Content-Type: httpx sets it per request (JSON body or
        # multipart boundary of the proofs).
        self._client = httpx.AsyncClient(
            base_url=self._base_url, timeout=timeout, transport=transport
        )
        self._tokens = token_provider
        self._limiter = rate_limiter

    # -- lifecycle ----------------------------------------------------------

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection pool (the shared token provider stays)."""
        await self._client.aclose()

    # -- access rights ------------------------------------------------------

    async def lister_droits_acces(self) -> list[DroitAcces]:
        """``GET /droits_acces``: every access right of the third party."""
        spec = rq.lister_droits_acces()
        return [self._validate(DroitAcces, r, spec) for r in await self._ndjson(spec)]

    async def consulter_droits_acces(self, filtre: ListeAccesIn) -> list[DroitAcces]:
        """``POST /droits_acces``: the access rights matching ``filtre``."""
        spec = rq.consulter_droits_acces(filtre)
        return [self._validate(DroitAcces, r, spec) for r in await self._ndjson(spec)]

    async def demander_droit_acces(
        self, pce: str, demande: DemandeDroitAcces
    ) -> DemandeDroitAccesResult:
        """``PUT /pce/{pce}/droit_acces``: request an access right (201)."""
        spec = rq.demander_droit_acces(pce, demande)
        response = await self._request(spec)
        if response.status_code != 201:
            logger.warning(
                "GRDF ADICT answered %s instead of 201 on %s",
                response.status_code,
                spec.path,
            )
        return self._validate(
            DemandeDroitAccesResult, self._json_body(spec, response), spec
        )

    async def revoquer_droit_acces(self, id_droit_acces: str) -> StatutTraitement:
        """``PATCH /droit_acces/{id}``: revoke an access right."""
        spec = rq.revoquer_droit_acces(id_droit_acces)
        response = await self._request(spec)
        return self._validate(StatutTraitement, self._json_body(spec, response), spec)

    async def transmettre_preuves(
        self, id_droit_acces: str, fichiers: Sequence[PreuveFichier]
    ) -> StatutTraitement:
        """``PUT /droit_acces/{id}/preuves``: upload 1 to 3 proof files."""
        spec = rq.transmettre_preuves(id_droit_acces, fichiers)
        response = await self._request(spec)
        return self._validate(StatutTraitement, self._json_body(spec, response), spec)

    # -- consumption / injection --------------------------------------------

    async def consos_publiees(
        self, pce: str, periode: PeriodeQuery
    ) -> list[ReleveConso]:
        """``GET /pce/{pce}/donnees_consos_publiees``: data blocks only."""
        return await self._releves(rq.consos_publiees(pce, periode))

    async def consos_informatives(
        self, pce: str, periode: PeriodeQuery
    ) -> list[ReleveConso]:
        """``GET /pce/{pce}/donnees_consos_informatives``: data blocks only."""
        return await self._releves(rq.consos_informatives(pce, periode))

    async def injections_publiees(
        self, pce: str, periode: PeriodeQuery
    ) -> list[ReleveConso]:
        """``GET /pce/{pce}/donnees_injections_publiees``: data blocks only."""
        return await self._releves(rq.injections_publiees(pce, periode))

    async def _releves(self, spec: rq.RequestSpec) -> list[ReleveConso]:
        return [self._validate(ReleveConso, r, spec) for r in await self._ndjson(spec)]

    # -- contractual / technical data ---------------------------------------

    async def donnees_contractuelles(
        self, pce: str, filtres: Sequence[str] | None = None
    ) -> DonneesContractuellesResponse:
        """``GET /pce/{pce}/donnees_contractuelles``."""
        spec = rq.donnees_contractuelles(pce, filtres)
        return self._validate(
            DonneesContractuellesResponse, await self._json(spec), spec
        )

    async def donnees_techniques(self, pce: str) -> DonneesTechniquesResponse:
        """``GET /pce/{pce}/donnees_techniques``."""
        spec = rq.donnees_techniques(pce)
        return self._validate(DonneesTechniquesResponse, await self._json(spec), spec)

    # -- transport ----------------------------------------------------------

    async def _request(
        self, spec: rq.RequestSpec, *, replay: bool = True
    ) -> httpx.Response:
        """Send an authenticated request; answers ``>= 400`` raise."""
        token = await self._tokens.get_token()
        if self._limiter is not None:
            await self._limiter.acquire()
        headers = {"Accept": spec.accept, "Authorization": f"Bearer {token}"}
        try:
            response = await self._client.request(
                spec.method,
                spec.path,
                params=spec.params_list() or None,
                json=spec.json_body,
                files=list(spec.files) if spec.files else None,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            logger.warning("GRDF ADICT timeout on %s %s", spec.method, spec.path)
            raise GrdfTimeoutError() from exc
        except httpx.HTTPError as exc:
            raise GrdfApiError(
                f"erreur de transport sur {spec.method} {spec.path} : {exc}"
            ) from exc

        if response.status_code == 401 and replay:
            logger.info(
                "GRDF ADICT 401 on %s: refreshing the token and replaying once",
                spec.path,
            )
            self._tokens.invalidate()
            return await self._request(spec, replay=False)
        if response.status_code >= 400:
            self._raise_for_response(spec, response)
        return response

    def _raise_for_response(
        self, spec: rq.RequestSpec, response: httpx.Response
    ) -> NoReturn:
        body = self._safe_json(response.text)
        code, message = extract_code_message(body)
        if message is None and not isinstance(body, dict) and response.text.strip():
            # The sandbox answers some refusals with a bare sentence.
            message = response.text.strip()[:200]
        raise_for_statut_restitution(
            spec.endpoint,
            response.status_code,
            code,
            message,
            identifiant=spec.identifiant,
        )

    # -- bodies -------------------------------------------------------------

    async def _ndjson(self, spec: rq.RequestSpec) -> list[dict[str, Any]]:
        """Data blocks of an NDJSON answer, after the status blocks are handled."""
        response = await self._request(spec)
        try:
            records = self._stream_records(response.text)
        except ParseError as exc:
            raise GrdfApiError(
                f"réponse NDJSON illisible sur {spec.path} : {exc}",
                upstream_status=response.status_code,
            ) from exc
        data, statuts = split_statuts(records)
        self._check_statuts(spec, statuts)
        return data

    @staticmethod
    def _stream_records(text: str) -> list[dict[str, Any]]:
        """Records of a stream answer: NDJSON lines, or the JSON array the
        sandbox returns on ``/droits_acces`` whatever the ``Accept`` header."""
        if text.lstrip().startswith("["):
            body = parse_json(text)
            if not all(isinstance(record, dict) for record in body):
                raise ParseError("tableau JSON : objets attendus")
            return body
        return list(parse_ndjson_stream(text.splitlines()))

    def _check_statuts(
        self, spec: rq.RequestSpec, statuts: list[StatutRestitution]
    ) -> None:
        # A replay request wins over everything: partial data must never pass
        # for a complete answer.
        for statut in statuts:
            if statut.code in RETRY_RESTITUTION_CODES:
                raise GrdfRestitutionRetryError(
                    pce=spec.identifiant, message=statut.message
                )
        for statut in statuts:
            if statut.code in NO_DATA_CODES or statut.code in SUCCESS_TRAITEMENT_CODES:
                logger.debug(
                    "GRDF ADICT %s on %s: %s", statut.code, spec.path, statut.message
                )
                continue
            if is_definitive_restitution_code(statut.code):
                raise_for_statut_restitution(
                    spec.endpoint,
                    200,
                    statut.code,
                    statut.message,
                    identifiant=spec.identifiant,
                )
            logger.warning(
                "GRDF ADICT: statut_restitution inconnu %s sur %s (%s), bloc ignoré",
                statut.code,
                spec.path,
                statut.message,
            )

    async def _json(self, spec: rq.RequestSpec) -> dict[str, Any]:
        """JSON answer of a data endpoint, its ``statut_restitution`` checked."""
        response = await self._request(spec)
        body = self._json_body(spec, response)
        statut = body.get("statut_restitution")
        if isinstance(statut, dict) and statut.get("code") not in (None, ""):
            code, message = extract_code_message(body)
            if code in RETRY_RESTITUTION_CODES:
                raise GrdfRestitutionRetryError(pce=spec.identifiant, message=message)
            raise_for_statut_restitution(
                spec.endpoint,
                response.status_code,
                code,
                message,
                identifiant=spec.identifiant,
            )
        return body

    def _json_body(
        self, spec: rq.RequestSpec, response: httpx.Response
    ) -> dict[str, Any]:
        try:
            body = parse_json(response.text)
        except ParseError as exc:
            raise GrdfApiError(
                f"réponse JSON illisible sur {spec.path} : {exc}",
                upstream_status=response.status_code,
            ) from exc
        if not isinstance(body, dict):
            raise GrdfApiError(
                f"réponse JSON inattendue sur {spec.path} : objet attendu",
                upstream_status=response.status_code,
            )
        return body

    @staticmethod
    def _safe_json(text: str) -> Any:
        try:
            return parse_json(text)
        except ParseError:
            return None

    @staticmethod
    def _validate(model: type[ModelT], data: Any, spec: rq.RequestSpec) -> ModelT:
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            raise GrdfApiError(
                f"réponse GRDF invalide sur {spec.path} : {exc.error_count()} erreur(s) "
                f"de validation ({model.__name__})",
                upstream_status=200,
            ) from exc
