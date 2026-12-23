"""Unit tests for the data-diff response schemas (queue.py)."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from app.enums.data_diff import DataDiffStatusEnum, DataDiffTypeEnum
from app.schemas.data_diff.queue import (
    DATA_DIFF_MAX_ERROR_LENGTH,
    DATA_DIFF_MAX_PAYLOAD_PREVIEW_LENGTH,
    DataDiffListResponse,
    DataDiffResponse,
    DataDiffStatsResponse,
)


def _row(**overrides) -> SimpleNamespace:
    values = {
        "id": 1,
        "diff_id": uuid4(),
        "batch_id": datetime.now(UTC),
        "table_name": "site",
        "diff_type": DataDiffTypeEnum.insert,
        "changed_columns": None,
        "status": DataDiffStatusEnum.pending,
        "skip_reason": None,
        "last_error": None,
        "source_updated_at": None,
        "processed_at": None,
        "created_at": datetime.now(UTC),
        "payload_preview": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class TestDataDiffResponse:
    def test_serializes_the_api_camel_case(self):
        response = DataDiffResponse.model_validate(_row())
        dumped = response.model_dump(by_alias=True, mode="json")

        assert dumped["diffId"]
        assert dumped["tableName"] == "site"
        assert dumped["diffType"] == "insert"
        assert dumped["status"] == "pending"
        assert "payloadPreview" in dumped

    def test_no_retry_or_processing_field_is_exposed(self):
        """The simplifications are part of the API contract too: no attempt
        counter, no claim timestamp."""
        assert "attempts" not in DataDiffResponse.model_fields
        assert "processing_at" not in DataDiffResponse.model_fields

        dumped = DataDiffResponse.model_validate(_row()).model_dump(by_alias=True)

        assert "attempts" not in dumped
        assert "processingAt" not in dumped

    def test_long_errors_are_truncated_in_responses(self):
        long_error = "x" * (DATA_DIFF_MAX_ERROR_LENGTH + 50)

        response = DataDiffResponse.model_validate(_row(last_error=long_error))

        assert response.last_error.endswith("… [truncated]")
        assert len(response.last_error) == DATA_DIFF_MAX_ERROR_LENGTH + len(
            "… [truncated]"
        )

    def test_short_errors_pass_through(self):
        response = DataDiffResponse.model_validate(_row(last_error="boom"))
        assert response.last_error == "boom"

    def test_long_payload_previews_are_truncated(self):
        preview = "y" * (DATA_DIFF_MAX_PAYLOAD_PREVIEW_LENGTH + 10)

        response = DataDiffResponse.model_validate(_row(payload_preview=preview))

        assert response.payload_preview.endswith("… [truncated]")

    def test_list_wraps_rows(self):
        response = DataDiffListResponse(items=[DataDiffResponse.model_validate(_row())])
        assert len(response.items) == 1


class TestDataDiffStatsResponse:
    def test_null_aggregates_become_zero(self):
        """SQL aggregates return NULL on an empty table (CountInt contract)."""
        stats = DataDiffStatsResponse.model_validate(
            {
                "pending": None,
                "processing": None,
                "processed": None,
                "skipped": None,
            }
        )

        assert stats.pending == 0
        assert stats.skipped == 0
        assert stats.pending_by_table == {}
        assert stats.oldest_pending_at is None

    def test_no_retry_status_is_counted(self):
        assert "failed" not in DataDiffStatsResponse.model_fields
        assert "dead" not in DataDiffStatsResponse.model_fields

    def test_backlog_fields(self):
        oldest = datetime.now(UTC)
        stats = DataDiffStatsResponse.model_validate(
            {
                "pending": 26_997_505,
                "processing": 1,
                "processed": 10,
                "skipped": 2,
                "oldest_pending_at": oldest,
                "last_processed_at": oldest,
                "pending_by_table": {"adresse": 26_997_505},
            }
        )

        assert stats.pending == 26_997_505
        assert stats.pending_by_table == {"adresse": 26_997_505}
        assert stats.oldest_pending_at == oldest
