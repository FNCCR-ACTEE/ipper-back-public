"""Error classes of the ADEME antivirus API (av-scanner)."""

from starlette.status import (
    HTTP_413_CONTENT_TOO_LARGE,
    HTTP_502_BAD_GATEWAY,
    HTTP_503_SERVICE_UNAVAILABLE,
    HTTP_504_GATEWAY_TIMEOUT,
)

from app.exceptions.base import BaseError


class AvScannerError(BaseError):
    """Base class of the av-scanner errors. ``upstream_status`` is the HTTP
    status av-scanner answered (``None`` for a transport failure)."""

    def __init__(
        self,
        *,
        name: str,
        message: str,
        status_code: int,
        upstream_status: int | None = None,
    ) -> None:
        self.upstream_status = upstream_status
        super().__init__(name=name, message=message, status_code=status_code)


class AvScannerNotConfiguredError(AvScannerError):
    """Raised when a client is requested while ``AV_SCANNER_URL`` or
    ``AV_SCANNER_APPLICATION`` is empty. Not transient: an operator must fill
    them."""

    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__(
            name="AvScannerNotConfiguredError",
            message=(
                "L'antivirus n'est pas configuré pour cet environnement "
                f"(variables manquantes : {', '.join(missing)})."
            ),
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
        )


class AvScannerFileTooLargeError(AvScannerError):
    """Raised when av-scanner refuses the file for its size (413). Not
    transient: the same file will always be refused."""

    def __init__(self):
        super().__init__(
            name="AvScannerFileTooLargeError",
            message="Le fichier dépasse la taille maximale acceptée par l'antivirus.",
            status_code=HTTP_413_CONTENT_TOO_LARGE,
            upstream_status=HTTP_413_CONTENT_TOO_LARGE,
        )


class AvScannerTimeoutError(AvScannerError):
    """Raised when av-scanner does not answer in time."""

    def __init__(self):
        super().__init__(
            name="AvScannerTimeoutError",
            message="L'antivirus n'a pas répondu dans les temps.",
            status_code=HTTP_504_GATEWAY_TIMEOUT,
        )


class AvScannerApiError(AvScannerError):
    """Raised when an av-scanner call fails: transport failure, unexpected
    status (401 without the Application header, 429 busy, 5xx...) or
    unreadable answer."""

    def __init__(self, detail: str, *, upstream_status: int | None = None):
        self.detail = detail
        super().__init__(
            name="AvScannerApiError",
            message=f"Erreur de l'antivirus : {detail}",
            status_code=HTTP_502_BAD_GATEWAY,
            upstream_status=upstream_status,
        )


#: Failures worth retrying later (a future scan job's retry strategy).
AV_SCANNER_TRANSIENT_ERRORS: tuple[type[AvScannerError], ...] = (
    AvScannerTimeoutError,
    AvScannerApiError,
)
