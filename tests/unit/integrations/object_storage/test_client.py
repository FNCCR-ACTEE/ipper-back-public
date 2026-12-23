"""Unit tests of the S3 object storage client.

A fake aioboto3 session hands out an S3 stub: the assertions are made on the
S3 calls the client makes and on the typed exceptions it maps botocore's to.
The real store is exercised by ``make antivirus-smoke``.
"""

from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock

from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError
import pytest

from app.exceptions.object_storage import (
    ObjectNotFoundError,
    ObjectStorageApiError,
    ObjectStorageTimeoutError,
)
from app.integrations.object_storage.client import (
    FICHIERS_PREFIX,
    QUARANTAINE_PREFIX,
    ObjectStorageClient,
)


BUCKET = "ipper-local"


class FakeBody:
    """Streaming body of a get_object answer, read by chunks."""

    def __init__(self, data: bytes):
        self._data = data
        self.closed = False

    async def read(self, size: int) -> bytes:
        chunk, self._data = self._data[:size], self._data[size:]
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeSession:
    """Stands for ``aioboto3.Session``: records the client arguments."""

    def __init__(self) -> None:
        self.s3 = AsyncMock()
        self.client_args: tuple[str, dict[str, Any]] | None = None

    @asynccontextmanager
    async def _client(self):
        yield self.s3

    def client(self, service: str, **kwargs: Any):
        self.client_args = (service, kwargs)
        return self._client()


def client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Operation")


def _storage() -> tuple[ObjectStorageClient, FakeSession]:
    session = FakeSession()
    storage = ObjectStorageClient(
        endpoint_url="http://s3:9000",
        region="fr-par",
        bucket=BUCKET,
        access_key="key",
        secret_key="secret",
        timeout=5,
        session=session,  # type: ignore[arg-type]
    )
    return storage, session


class TestConnection:
    async def test_client_targets_the_configured_endpoint(self):
        """GIVEN a storage client
        WHEN it is opened
        THEN the S3 client uses the endpoint, region, keys, path-style addressing
        and computes checksums only when required."""
        storage, session = _storage()

        async with storage:
            pass

        service, kwargs = session.client_args
        config = kwargs["config"]
        assert service == "s3"
        assert kwargs["endpoint_url"] == "http://s3:9000"
        assert kwargs["region_name"] == "fr-par"
        assert (kwargs["aws_access_key_id"], kwargs["aws_secret_access_key"]) == (
            "key",
            "secret",
        )
        assert config.s3 == {"addressing_style": "path"}
        assert config.request_checksum_calculation == "when_required"

    async def test_use_outside_async_with(self):
        """GIVEN a storage client that was not opened
        WHEN a call is made
        THEN it fails loudly instead of silently doing nothing."""
        storage, _ = _storage()

        with pytest.raises(RuntimeError):
            await storage.delete_object("quarantaine/a.txt")


class TestOperations:
    async def test_put_object(self):
        """GIVEN an opened client
        WHEN a file is put in quarantine
        THEN put_object targets the bucket with the key, body and content type."""
        storage, session = _storage()

        async with storage:
            await storage.put_object(
                f"{QUARANTAINE_PREFIX}a.pdf", b"%PDF", content_type="application/pdf"
            )

        session.s3.put_object.assert_awaited_once_with(
            Bucket=BUCKET,
            Key="quarantaine/a.pdf",
            Body=b"%PDF",
            ContentType="application/pdf",
        )

    async def test_head_object(self):
        """GIVEN a stored object
        WHEN its metadata is read
        THEN size and content type are returned."""
        storage, session = _storage()
        session.s3.head_object.return_value = {
            "ContentLength": 42,
            "ContentType": "text/plain",
        }

        async with storage:
            info = await storage.head_object("fichiers/a.txt")

        assert (info.key, info.size, info.content_type) == (
            "fichiers/a.txt",
            42,
            "text/plain",
        )

    async def test_iter_and_read_object_stream_by_chunks(self):
        """GIVEN a stored object larger than one chunk
        WHEN it is iterated with a small chunk size
        THEN the chunks rebuild the content and the body is closed."""
        storage, session = _storage()
        body = FakeBody(b"0123456789")
        session.s3.get_object.return_value = {"Body": body}

        async with storage:
            chunks = [
                chunk async for chunk in storage.iter_object("a.txt", chunk_size=4)
            ]

        assert chunks == [b"0123", b"4567", b"89"]
        assert body.closed

    async def test_move_object_copies_then_deletes(self):
        """GIVEN a clean file in quarantine
        WHEN it is moved to fichiers/
        THEN it is copied inside the bucket, then the source is deleted."""
        storage, session = _storage()

        async with storage:
            await storage.move_object(
                f"{QUARANTAINE_PREFIX}a.txt", f"{FICHIERS_PREFIX}a.txt"
            )

        session.s3.copy_object.assert_awaited_once_with(
            Bucket=BUCKET,
            Key="fichiers/a.txt",
            CopySource={"Bucket": BUCKET, "Key": "quarantaine/a.txt"},
        )
        session.s3.delete_object.assert_awaited_once_with(
            Bucket=BUCKET, Key="quarantaine/a.txt"
        )


class TestErrors:
    @pytest.mark.parametrize("code", ["NoSuchKey", "404", "NotFound"])
    async def test_missing_object(self, code: str):
        """GIVEN S3 reports the object missing (get or head)
        WHEN it is read
        THEN ObjectNotFoundError names the key."""
        storage, session = _storage()
        session.s3.head_object.side_effect = client_error(code)

        async with storage:
            with pytest.raises(ObjectNotFoundError) as exc_info:
                await storage.head_object("quarantaine/absent.txt")

        assert exc_info.value.key == "quarantaine/absent.txt"
        assert exc_info.value.status_code == 404

    async def test_move_of_a_missing_source_deletes_nothing(self):
        """GIVEN a missing source
        WHEN it is moved
        THEN ObjectNotFoundError is raised and nothing is deleted."""
        storage, session = _storage()
        session.s3.copy_object.side_effect = client_error("NoSuchKey")

        async with storage:
            with pytest.raises(ObjectNotFoundError):
                await storage.move_object(
                    "quarantaine/absent.txt", "fichiers/absent.txt"
                )

        session.s3.delete_object.assert_not_awaited()

    async def test_access_denied(self):
        """GIVEN S3 refuses the keys (AccessDenied, as the ADEME horsprod key did)
        WHEN an object is put
        THEN ObjectStorageApiError carries the S3 code."""
        storage, session = _storage()
        session.s3.put_object.side_effect = client_error("AccessDenied")

        async with storage:
            with pytest.raises(ObjectStorageApiError) as exc_info:
                await storage.put_object("quarantaine/a.txt", b"x")

        assert exc_info.value.code == "AccessDenied"
        assert exc_info.value.status_code == 502

    async def test_timeout(self):
        """GIVEN the endpoint does not answer in time
        WHEN a call is made
        THEN ObjectStorageTimeoutError is raised."""
        storage, session = _storage()
        session.s3.head_object.side_effect = ReadTimeoutError(
            endpoint_url="http://s3:9000"
        )

        async with storage:
            with pytest.raises(ObjectStorageTimeoutError):
                await storage.head_object("a.txt")

    async def test_unreachable(self):
        """GIVEN the endpoint is unreachable
        WHEN a call is made
        THEN ObjectStorageApiError is raised."""
        storage, session = _storage()
        session.s3.delete_object.side_effect = EndpointConnectionError(
            endpoint_url="http://s3:9000"
        )

        async with storage:
            with pytest.raises(ObjectStorageApiError):
                await storage.delete_object("a.txt")
