"""S3 object storage error classes (bucket of the files users drop)."""

from starlette.status import (
    HTTP_404_NOT_FOUND,
    HTTP_502_BAD_GATEWAY,
    HTTP_503_SERVICE_UNAVAILABLE,
    HTTP_504_GATEWAY_TIMEOUT,
)

from app.exceptions.base import BaseError


class ObjectStorageError(BaseError):
    """Base class of the S3 object storage errors."""


class ObjectStorageNotConfiguredError(ObjectStorageError):
    """Raised when a client is requested while the connection settings
    (``S3_ENDPOINT_URL``, ``S3_BUCKET``, ``S3_ACCESS_KEY``, ``S3_SECRET_KEY``) are
    missing. Not transient: an operator must fill them."""

    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__(
            name="ObjectStorageNotConfiguredError",
            message=(
                "Le stockage de fichiers n'est pas configuré pour cet environnement "
                f"(variables manquantes : {', '.join(missing)})."
            ),
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
        )


class ObjectNotFoundError(ObjectStorageError):
    """Raised when the requested object does not exist in the bucket."""

    def __init__(self, key: str):
        self.key = key
        super().__init__(
            name="ObjectNotFoundError",
            message=f"Le fichier {key} est introuvable dans le stockage.",
            status_code=HTTP_404_NOT_FOUND,
        )


class ObjectStorageTimeoutError(ObjectStorageError):
    """Raised when the S3 endpoint does not answer in time."""

    def __init__(self):
        super().__init__(
            name="ObjectStorageTimeoutError",
            message="Le stockage de fichiers n'a pas répondu dans les temps.",
            status_code=HTTP_504_GATEWAY_TIMEOUT,
        )


class ObjectStorageApiError(ObjectStorageError):
    """Raised when an S3 call fails: endpoint unreachable, access denied, 5xx...
    ``code`` is the S3 error code (``AccessDenied``, ``NoSuchBucket``...) when
    the endpoint answered one."""

    def __init__(self, detail: str, *, code: str | None = None):
        self.detail = detail
        self.code = code
        super().__init__(
            name="ObjectStorageApiError",
            message=f"Erreur du stockage de fichiers : {detail}",
            status_code=HTTP_502_BAD_GATEWAY,
        )
