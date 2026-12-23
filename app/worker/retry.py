"""Shared Procrastinate retry policies for tasks calling Enedis SGE and GRDF ADICT."""

from procrastinate import RetryStrategy

from app.core.settings import get_enedis_sge_settings, get_grdf_adict_settings
from app.exceptions.enedis import ENEDIS_TRANSIENT_ERRORS
from app.exceptions.grdf import GRDF_TRANSIENT_ERRORS


def enedis_retry_strategy() -> RetryStrategy:
    """Retry only transient SGE failures, with exponential backoff.

    ``ENEDIS_TRANSIENT_ERRORS`` (timeouts, transport/protocol errors — the
    SOAP equivalent of HTTP 5xx) are retried up to ``retry_max_attempts``
    executions; Procrastinate waits ``retry_exponential_wait ** (attempts +
    1)`` seconds between two runs, ``attempts`` counting the executions
    already made. Every other exception — functional SGE codes (consent
    refused, unknown point, history depth, invalid request), database or
    programming errors — fails the job at once.
    """
    settings = get_enedis_sge_settings()
    return RetryStrategy(
        max_attempts=settings.retry_max_attempts,
        exponential_wait=settings.retry_exponential_wait,
        retry_exceptions=list(ENEDIS_TRANSIENT_ERRORS),
    )


def grdf_retry_strategy() -> RetryStrategy:
    """Retry only transient ADICT failures, with exponential backoff.

    Same policy as :func:`enedis_retry_strategy`: ``GRDF_TRANSIENT_ERRORS``
    (timeouts, transport errors and 5xx, the 429 quota, the ``2000100``
    replay) are retried up to ``retry_max_attempts`` executions; every other
    error (credentials, access right refused, malformed request) fails the
    job at once.
    """
    settings = get_grdf_adict_settings()
    return RetryStrategy(
        max_attempts=settings.retry_max_attempts,
        exponential_wait=settings.retry_exponential_wait,
        retry_exceptions=list(GRDF_TRANSIENT_ERRORS),
    )
