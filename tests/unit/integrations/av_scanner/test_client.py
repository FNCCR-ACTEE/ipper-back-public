"""Unit tests of the av-scanner client.

An ``httpx.MockTransport`` replays the answers measured on av-scanner v3.1
(local stack, 2026-12-16/17): no socket is opened, the assertions are made on
the requests the client builds and on what it maps the answers to.
"""

from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from app.enums.av_scan_statut import AvScanStatutEnum
from app.exceptions.av_scanner import (
    AvScannerApiError,
    AvScannerFileTooLargeError,
    AvScannerTimeoutError,
)
from app.integrations.av_scanner.client import AvScannerClient


BASE_URL = "http://av-scanner.test"
SCAN_ID = "dfaf2a30-fd2f-47ad-b393-9291bc42f483"

Responder = Callable[[httpx.Request], httpx.Response]


class Recorder:
    """Records every request and answers with ``responder``."""

    def __init__(self, responder: Responder):
        self.requests: list[httpx.Request] = []
        self._responder = responder

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._responder(request)

    @property
    def last(self) -> httpx.Request:
        return self.requests[-1]


def _client(responder: Responder) -> tuple[AvScannerClient, Recorder]:
    recorder = Recorder(responder)
    client = AvScannerClient(
        base_url=BASE_URL,
        application="IPPER",
        timeout=5,
        transport=httpx.MockTransport(recorder),
    )
    return client, recorder


def report(status: str, message: str = "") -> httpx.Response:
    return httpx.Response(
        200, json={"id": SCAN_ID, "status": status, "data": {"message": message}}
    )


class TestStatus:
    async def test_status_ok(self):
        """GIVEN av-scanner answers its /status with OK
        WHEN the status is read
        THEN it is reported operational with its version."""
        client, recorder = _client(
            lambda _: httpx.Response(200, json={"version": "3.1", "status": "OK"})
        )

        async with client:
            status = await client.get_status()

        assert status.est_operationnel
        assert status.version == "3.1"
        assert recorder.last.url.path == "/status"


class TestSubmitScan:
    async def test_submit_sends_raw_bytes_with_the_application_header(self):
        """GIVEN av-scanner accepts the scan (201 QUEUED)
        WHEN a file is submitted
        THEN it is posted raw to /scan/async with the Application header and
        the scan id is returned."""
        client, recorder = _client(
            lambda _: httpx.Response(201, json={"id": SCAN_ID, "status": "QUEUED"})
        )

        async with client:
            scan_id = await client.submit_scan(b"contenu du fichier")

        request = recorder.last
        assert scan_id == SCAN_ID
        assert (request.method, request.url.path) == ("POST", "/scan/async")
        assert request.headers["Application"] == "IPPER"
        assert request.headers["Content-Type"] == "application/octet-stream"
        assert request.content == b"contenu du fichier"

    async def test_submit_streams_an_async_iterator(self):
        """GIVEN the file comes as chunks (e.g. the body of an S3 object)
        WHEN it is submitted
        THEN every chunk reaches av-scanner, in order."""
        client, recorder = _client(
            lambda _: httpx.Response(201, json={"id": SCAN_ID, "status": "QUEUED"})
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield b"premier "
            yield b"second"

        async with client:
            await client.submit_scan(chunks())

        assert recorder.last.read() == b"premier second"

    async def test_file_too_large(self):
        """GIVEN av-scanner refuses the file for its size (413)
        WHEN it is submitted
        THEN AvScannerFileTooLargeError is raised."""
        client, _ = _client(lambda _: httpx.Response(413, json={}))

        async with client:
            with pytest.raises(AvScannerFileTooLargeError):
                await client.submit_scan(b"x")

    async def test_missing_application_header_is_an_api_error(self):
        """GIVEN av-scanner answers 401 (Application header missing or refused)
        WHEN a file is submitted
        THEN AvScannerApiError carries the upstream 401."""
        client, _ = _client(lambda _: httpx.Response(401))

        async with client:
            with pytest.raises(AvScannerApiError) as exc_info:
                await client.submit_scan(b"x")

        assert exc_info.value.upstream_status == 401

    async def test_answer_without_scan_id(self):
        """GIVEN av-scanner answers 201 without an id
        WHEN a file is submitted
        THEN AvScannerApiError is raised."""
        client, _ = _client(lambda _: httpx.Response(201, json={"status": "QUEUED"}))

        async with client:
            with pytest.raises(AvScannerApiError):
                await client.submit_scan(b"x")


class TestGetReport:
    async def test_clean_file(self):
        """GIVEN the scan found nothing
        WHEN its report is read
        THEN the status is OK, final and clean."""
        client, recorder = _client(lambda _: report("OK", "nothing bad found"))

        async with client:
            result = await client.get_report(SCAN_ID)

        assert result is not None
        assert result.statut is AvScanStatutEnum.ok
        assert result.statut.est_termine and result.statut.est_sain
        assert result.message == "nothing bad found"
        assert recorder.last.url.path == f"/scan/{SCAN_ID}"

    async def test_eicar_is_bad(self):
        """GIVEN ClamAV found the EICAR test signature
        WHEN the report is read
        THEN the status is BAD: final, not clean, with ClamAV's message."""
        client, _ = _client(
            lambda _: report("BAD", "FOUND Eicar-Test-Signature (Stream-chunked)")
        )

        async with client:
            result = await client.get_report(SCAN_ID)

        assert result is not None
        assert result.statut is AvScanStatutEnum.bad
        assert result.statut.est_termine and not result.statut.est_sain
        assert "Eicar" in result.message

    async def test_scan_still_running(self):
        """GIVEN the scan is still pending
        WHEN the report is read
        THEN the status is not final."""
        client, _ = _client(
            lambda _: httpx.Response(200, json={"id": SCAN_ID, "status": "PENDING"})
        )

        async with client:
            result = await client.get_report(SCAN_ID)

        assert result is not None
        assert not result.statut.est_termine
        assert result.message == ""

    @pytest.mark.parametrize(
        "answer",
        [
            # Well-formed but unknown id: never submitted, or purged after
            # JSON_PURGE_DELAY.
            httpx.Response(404, json={"duration": {"request": "13.43"}}),
            # Nil or malformed id: 200 whose body has no status.
            httpx.Response(200, json={"duration": {"request": "6.13"}}),
        ],
        ids=["404", "200-without-status"],
    )
    async def test_unknown_or_expired_report(self, answer: httpx.Response):
        """GIVEN av-scanner no longer knows the scan id
        WHEN the report is read
        THEN None is returned: the file has to be submitted again."""
        client, _ = _client(lambda _: answer)

        async with client:
            assert await client.get_report(SCAN_ID) is None

    async def test_unknown_status_value(self):
        """GIVEN av-scanner answers a status this client does not know
        WHEN the report is read
        THEN AvScannerApiError is raised rather than a guessed verdict."""
        client, _ = _client(lambda _: report("MAYBE"))

        async with client:
            with pytest.raises(AvScannerApiError):
                await client.get_report(SCAN_ID)


class TestTransportErrors:
    async def test_timeout(self):
        """GIVEN av-scanner does not answer in time
        WHEN any call is made
        THEN AvScannerTimeoutError is raised."""

        def timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        client, _ = _client(timeout)

        async with client:
            with pytest.raises(AvScannerTimeoutError):
                await client.get_status()

    async def test_unreachable(self):
        """GIVEN av-scanner is unreachable
        WHEN any call is made
        THEN AvScannerApiError is raised without an upstream status."""

        def refused(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        client, _ = _client(refused)

        async with client:
            with pytest.raises(AvScannerApiError) as exc_info:
                await client.get_status()

        assert exc_info.value.upstream_status is None

    async def test_unreadable_answer(self):
        """GIVEN av-scanner answers a body that is not JSON
        WHEN the status is read
        THEN AvScannerApiError is raised."""
        client, _ = _client(lambda _: httpx.Response(200, text="<html>"))

        async with client:
            with pytest.raises(AvScannerApiError):
                await client.get_status()
