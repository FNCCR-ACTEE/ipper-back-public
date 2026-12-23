"""Email error classes.

:class:`EmailSendError` is an internal worker error (Procrastinate tasks), not
an HTTP error: it is never returned to an API client, so it inherits from
:class:`RuntimeError` rather than :class:`app.exceptions.base.BaseError`. Raising
one signals a failed send so Procrastinate schedules a retry.

:class:`EmailNotQueuedError` is the HTTP-facing counterpart: queueing failed
inside the request, so nothing will ever be sent and the client must be told.
"""

from starlette.status import HTTP_503_SERVICE_UNAVAILABLE

from app.exceptions.base import BaseError


class EmailSendError(RuntimeError):
    """Raised when Brevo reports a failed send, so Procrastinate schedules a retry."""


class EmailNotQueuedError(BaseError):
    """Raised when the worker connector refused the job: nothing was queued.

    Distinct from a Brevo failure, which the worker retries on its own: here
    the email never reached the queue, so answering a 202 would tell the client
    an invitation is on its way when it is not.
    """

    def __init__(self, message: str) -> None:
        super().__init__(
            name="EmailNotQueuedError",
            message=message,
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
        )
