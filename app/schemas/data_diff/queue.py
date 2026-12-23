"""Response schemas for the data-diff admin endpoints."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, Field, field_validator

from app.enums.data_diff import DataDiffStatusEnum, DataDiffTypeEnum
from app.schemas.base import APIModel, CountInt


#: Maximum length of the ``last_error`` string exposed by the admin endpoints.
#: The consumer stores the full error in the database; only the API response is
#: bounded so a huge exception payload cannot bloat responses and UIs.
DATA_DIFF_MAX_ERROR_LENGTH = 2_000

#: Maximum length of the payload preview exposed by the admin endpoints
#: (``diff_payload`` itself stays untouched in the database).
DATA_DIFF_MAX_PAYLOAD_PREVIEW_LENGTH = 1_000

_ERROR_TRUNCATION_SUFFIX = "… [truncated]"


def _truncate(value: str | None, *, limit: int) -> str | None:
    """Bound an API string to ``limit`` characters, with a truncation marker."""
    if value is None or len(value) <= limit:
        return value
    return value[:limit] + _ERROR_TRUNCATION_SUFFIX


def _truncate_error(value: str | None) -> str | None:
    return _truncate(value, limit=DATA_DIFF_MAX_ERROR_LENGTH)


def _truncate_payload_preview(value: str | None) -> str | None:
    return _truncate(value, limit=DATA_DIFF_MAX_PAYLOAD_PREVIEW_LENGTH)


TruncatedError = Annotated[str | None, AfterValidator(_truncate_error)]
"""Optional ``last_error`` truncated for the API (see ``_truncate_error``)."""

TruncatedPayloadPreview = Annotated[
    str | None, AfterValidator(_truncate_payload_preview)
]
"""Optional payload preview truncated for the API."""


class DataDiffResponse(APIModel):
    """One queue row, as exposed to administrators.

    ``payload_preview`` is a truncated ``json.dumps`` of ``diff_payload``,
    enough to diagnose a ``skipped`` row without shipping megabytes of WKB hex
    to the UI. ``last_error`` is truncated likewise; the database keeps the
    full values.
    """

    id: int
    diff_id: UUID
    batch_id: datetime
    table_name: str
    diff_type: DataDiffTypeEnum
    changed_columns: list[str] | None = None
    status: DataDiffStatusEnum
    skip_reason: str | None = None
    last_error: TruncatedError = None
    source_updated_at: datetime | None = None
    processed_at: datetime | None = None
    created_at: datetime
    payload_preview: TruncatedPayloadPreview = None


class DataDiffListResponse(APIModel):
    """Listing of recent queue rows (optionally filtered)."""

    items: list[DataDiffResponse]


class DataDiffListParams(APIModel):
    """Filters of the admin queue listing.

    ``limit`` bounds the answer: the table is an inbox, an operator looks at
    the oldest or the most recent backlog, never at the whole queue.
    """

    status: DataDiffStatusEnum | None = None
    table_name: str | None = None
    limit: int = Field(default=50, ge=1, le=200)

    @field_validator("table_name", mode="before")
    @classmethod
    def _blank_is_no_filter(cls, value: str | None) -> str | None:
        """``?tableName=`` (an empty filter input) means "every table"."""
        return value or None


class DataDiffStatsResponse(APIModel):
    """Queue health, for the admin dashboard and backlog alerting.

    ``pending_by_table`` shows where a backlog accumulates (e.g. the 27M-row
    external ``adresse`` refresh); ``oldest_pending_at`` is the backlog age
    that matters operationally.
    """

    pending: CountInt
    processing: CountInt
    processed: CountInt
    skipped: CountInt
    oldest_pending_at: datetime | None = None
    last_processed_at: datetime | None = None
    pending_by_table: dict[str, int] = Field(default_factory=dict)
