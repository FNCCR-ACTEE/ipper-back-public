"""HTTP client of the ADEME antivirus API (av-scanner v3).

A file is submitted with ``POST /scan/async`` (201, status ``QUEUED``) and its
report is polled with ``GET /scan/:id``. The file travels as a raw
``application/octet-stream`` body: no base64 overhead, and it can be streamed
straight from the bucket. Every call carries the ``Application`` header,
av-scanner answers 401 without it.

Behaviour measured on v3.1 (2026-12-17): the report of a well-formed but
unknown id (never submitted, or purged after ``JSON_PURGE_DELAY``, 300 s by
default) is a 404; a malformed or nil id gets a 200 whose body has no
``status`` field. :meth:`AvScannerClient.get_report` returns ``None`` for
both, the caller has to submit the file again.
"""

from collections.abc import AsyncIterable
from dataclasses import dataclass
import logging
from typing import Any, Self

import httpx
from starlette.status import (
    HTTP_200_OK,
    HTTP_201_CREATED,
    HTTP_404_NOT_FOUND,
    HTTP_413_CONTENT_TOO_LARGE,
)

from app.enums.av_scan_statut import AvScanStatutEnum
from app.exceptions.av_scanner import (
    AvScannerApiError,
    AvScannerFileTooLargeError,
    AvScannerTimeoutError,
)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AvScanReport:
    """Report of one scan: ``message`` is the scanner's verdict text
    (``"FOUND Eicar-Test-Signature ..."``), empty while the scan runs."""

    scan_id: str
    statut: AvScanStatutEnum
    message: str


@dataclass(frozen=True)
class AvScannerStatus:
    """``GET /status``: global status and the version of the API."""

    statut: str
    version: str

    @property
    def est_operationnel(self) -> bool:
        return self.statut == "OK"


class AvScannerClient:
    """av-scanner calls over one pooled ``httpx.AsyncClient``; use it as an
    async context manager (``async with get_av_scanner_client() as client``)."""

    def __init__(
        self,
        *,
        base_url: str,
        application: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            transport=transport,
            headers={"Application": application},
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get_status(self) -> AvScannerStatus:
        """Global status of av-scanner (storage and scanners probes)."""
        response = await self._request("GET", "/status")
        body = self._json(response, expected=HTTP_200_OK)
        return AvScannerStatus(
            statut=str(body.get("status", "")), version=str(body.get("version", ""))
        )

    async def submit_scan(self, content: bytes | AsyncIterable[bytes]) -> str:
        """Submit a file for an asynchronous scan and return the scan id.

        ``content`` is the whole file or an async iterator of chunks (sent with
        chunked transfer encoding, e.g. the body of an S3 object).

        :raises AvScannerFileTooLargeError: the file exceeds the size limit.
        """
        response = await self._request(
            "POST",
            "/scan/async",
            content=content,
            headers={"Content-Type": "application/octet-stream"},
        )
        if response.status_code == HTTP_413_CONTENT_TOO_LARGE:
            raise AvScannerFileTooLargeError()
        body = self._json(response, expected=HTTP_201_CREATED)
        scan_id = body.get("id")
        if not isinstance(scan_id, str) or not scan_id:
            raise AvScannerApiError(
                "réponse sans identifiant de scan", upstream_status=response.status_code
            )
        return scan_id

    async def get_report(self, scan_id: str) -> AvScanReport | None:
        """Report of a submitted scan, ``None`` when av-scanner no longer knows
        the id (purged after ``JSON_PURGE_DELAY``, or never submitted)."""
        response = await self._request("GET", f"/scan/{scan_id}")
        if response.status_code == HTTP_404_NOT_FOUND:
            return None
        body = self._json(response, expected=HTTP_200_OK)
        raw_status = body.get("status")
        if raw_status is None:
            return None
        statut = AvScanStatutEnum.from_api(str(raw_status))
        if statut is None:
            raise AvScannerApiError(
                f"statut de scan inconnu : {raw_status!r}",
                upstream_status=response.status_code,
            )
        data = body.get("data")
        message = data.get("message", "") if isinstance(data, dict) else ""
        return AvScanReport(scan_id=scan_id, statut=statut, message=str(message))

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._http.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            logger.warning("av-scanner %s %s: timeout (%s)", method, path, exc)
            raise AvScannerTimeoutError() from exc
        except httpx.HTTPError as exc:
            raise AvScannerApiError(f"{method} {path} : {exc}") from exc

    @staticmethod
    def _json(response: httpx.Response, *, expected: int) -> dict[str, Any]:
        """Body of an answer with the expected status, as a JSON object."""
        if response.status_code != expected:
            raise AvScannerApiError(
                f"HTTP {response.status_code} sur {response.request.method} "
                f"{response.request.url.path}",
                upstream_status=response.status_code,
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise AvScannerApiError(
                "réponse illisible", upstream_status=response.status_code
            ) from exc
        if not isinstance(body, dict):
            raise AvScannerApiError(
                "réponse inattendue", upstream_status=response.status_code
            )
        return body
