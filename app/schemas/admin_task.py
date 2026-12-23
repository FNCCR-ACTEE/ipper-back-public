"""Schemas for admin task runs."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.schemas.base import APIModel


#: Maximum length of the ``error`` string exposed by the task-run endpoints.
#: The worker stores the full error in the database; only the API response is
#: bounded so that a huge exception payload cannot bloat payloads and UIs.
ADMIN_TASK_RUN_MAX_ERROR_LENGTH = 2_000

_ERROR_TRUNCATION_SUFFIX = "… [truncated]"


def _truncate_error(value: str | None) -> str | None:
    """Bound the ``error`` of API responses to ``ADMIN_TASK_RUN_MAX_ERROR_LENGTH``.

    ``None`` and errors within the limit pass through untouched; longer ones
    keep their first ``ADMIN_TASK_RUN_MAX_ERROR_LENGTH`` characters followed
    by a truncation marker. The database row always keeps the full error.
    """
    if value is None or len(value) <= ADMIN_TASK_RUN_MAX_ERROR_LENGTH:
        return value
    return value[:ADMIN_TASK_RUN_MAX_ERROR_LENGTH] + _ERROR_TRUNCATION_SUFFIX


TruncatedError = Annotated[str | None, AfterValidator(_truncate_error)]
"""Optional string truncated for the API response (see ``_truncate_error``)."""


class AdminTaskRunCreateResponse(APIModel):
    """Response for a newly created admin task run."""

    run_id: UUID
    job_id: int | None
    status: WorkerJobStatusEnum


class AdminTaskRunResponse(APIModel):
    """Full representation of an admin task run.

    ``status`` is derived live from Procrastinate when the stored row is not
    terminal yet (shared vocabulary of ``WorkerJobStatusEnum``). ``error`` is
    truncated in the API response (see ``ADMIN_TASK_RUN_MAX_ERROR_LENGTH``);
    the full value stays in the database.
    """

    id: UUID
    procrastinate_job_id: int | None
    task_name: str
    status: WorkerJobStatusEnum
    triggered_by_id: UUID | None
    triggered_by_name: str | None
    result: dict | None
    error: TruncatedError
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AdminTaskRunListResponse(APIModel):
    """Wrapper for a list of admin task runs."""

    items: list[AdminTaskRunResponse]
