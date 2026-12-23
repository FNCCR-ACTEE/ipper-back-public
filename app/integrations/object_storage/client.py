"""S3 client of the bucket holding the files users drop.

A dropped file first lands under :data:`QUARANTAINE_PREFIX` (expired after
7 days by a bucket rule), then moves under :data:`FICHIERS_PREFIX` once the
antivirus found it clean. Nothing is public: every read goes through IPPER.

Checksums are only computed when S3 requires them: recent botocore versions
send CRC32 checksums by default, which some S3-compatible stores reject.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
import logging
from typing import Any, Self

import aioboto3
from aiobotocore.config import AioConfig
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    ReadTimeoutError,
)

from app.exceptions.object_storage import (
    ObjectNotFoundError,
    ObjectStorageApiError,
    ObjectStorageTimeoutError,
)


logger = logging.getLogger(__name__)

#: Where a dropped file waits for its antivirus verdict.
QUARANTAINE_PREFIX = "quarantaine/"
#: Where a file the antivirus found clean is kept.
FICHIERS_PREFIX = "fichiers/"

_NOT_FOUND_CODES = frozenset({"404", "NoSuchKey", "NotFound"})
_DEFAULT_CHUNK_SIZE = 64 * 1024


@dataclass(frozen=True)
class StoredObjectInfo:
    """Metadata of a stored object."""

    key: str
    size: int
    content_type: str


class ObjectStorageClient:
    """Calls on one bucket; use it as an async context manager
    (``async with get_object_storage_client() as storage``), the S3 connection
    lives inside that block."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        region: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        timeout: float,
        session: aioboto3.Session | None = None,
    ) -> None:
        self.bucket = bucket
        self._session = session or aioboto3.Session()
        self._client_kwargs: dict[str, Any] = {
            "endpoint_url": endpoint_url,
            "region_name": region,
            "aws_access_key_id": access_key,
            "aws_secret_access_key": secret_key,
            "config": AioConfig(
                connect_timeout=timeout,
                read_timeout=timeout,
                retries={"max_attempts": 2, "mode": "standard"},
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        }
        self._stack = AsyncExitStack()
        self._s3: Any = None

    async def __aenter__(self) -> Self:
        self._s3 = await self._stack.enter_async_context(
            self._session.client("s3", **self._client_kwargs)
        )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._stack.aclose()
        self._s3 = None

    async def put_object(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        """Store ``data`` under ``key`` (overwrites an existing object)."""
        await self._call(
            "put_object",
            key,
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )

    async def head_object(self, key: str) -> StoredObjectInfo:
        """Metadata of ``key``.

        :raises ObjectNotFoundError: the object does not exist.
        """
        response = await self._call("head_object", key, Bucket=self.bucket, Key=key)
        return StoredObjectInfo(
            key=key,
            size=int(response.get("ContentLength", 0)),
            content_type=str(response.get("ContentType", "")),
        )

    async def iter_object(
        self, key: str, *, chunk_size: int = _DEFAULT_CHUNK_SIZE
    ) -> AsyncIterator[bytes]:
        """Content of ``key`` as chunks, without loading it whole in memory
        (e.g. to stream it to the antivirus).

        :raises ObjectNotFoundError: the object does not exist.
        """
        response = await self._call("get_object", key, Bucket=self.bucket, Key=key)
        body = response["Body"]
        try:
            while chunk := await body.read(chunk_size):
                yield chunk
        finally:
            body.close()

    async def read_object(self, key: str) -> bytes:
        """Whole content of ``key`` (small files only).

        :raises ObjectNotFoundError: the object does not exist.
        """
        return b"".join([chunk async for chunk in self.iter_object(key)])

    async def delete_object(self, key: str) -> None:
        """Delete ``key``; deleting a missing object is not an error (S3)."""
        await self._call("delete_object", key, Bucket=self.bucket, Key=key)

    async def move_object(self, source_key: str, target_key: str) -> None:
        """Move ``source_key`` to ``target_key`` inside the bucket (copy, then
        delete the source: S3 has no rename).

        :raises ObjectNotFoundError: the source does not exist.
        """
        await self._call(
            "copy_object",
            source_key,
            Bucket=self.bucket,
            Key=target_key,
            CopySource={"Bucket": self.bucket, "Key": source_key},
        )
        await self.delete_object(source_key)

    async def _call(self, operation: str, key: str, **kwargs: Any) -> Any:
        if self._s3 is None:
            raise RuntimeError("ObjectStorageClient must be used inside `async with`")
        try:
            return await getattr(self._s3, operation)(**kwargs)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in _NOT_FOUND_CODES:
                raise ObjectNotFoundError(key) from exc
            raise ObjectStorageApiError(
                f"{operation} {key} : {code}", code=code
            ) from exc
        except (ConnectTimeoutError, ReadTimeoutError) as exc:
            logger.warning("S3 %s %s: timeout (%s)", operation, key, exc)
            raise ObjectStorageTimeoutError() from exc
        except BotoCoreError as exc:
            raise ObjectStorageApiError(f"{operation} {key} : {exc}") from exc
