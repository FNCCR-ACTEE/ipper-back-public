"""Unit tests for admin task run Pydantic schemas.

Tests the API-side truncation of the ``error`` field of
``AdminTaskRunResponse``: the database keeps the full error, the API
response bounds it (see ``ADMIN_TASK_RUN_MAX_ERROR_LENGTH``).
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.schemas.admin_task import (
    _ERROR_TRUNCATION_SUFFIX,
    ADMIN_TASK_RUN_MAX_ERROR_LENGTH,
    AdminTaskRunResponse,
)


def _build_run(**overrides) -> SimpleNamespace:
    """Build a minimal admin-task-run-like object for ``model_validate``."""
    defaults = {
        "id": uuid4(),
        "procrastinate_job_id": 42,
        "task_name": "recompute_all_sites",
        "status": WorkerJobStatusEnum.failed,
        "triggered_by_id": None,
        "triggered_by_name": None,
        "result": None,
        "error": None,
        "started_at": None,
        "finished_at": None,
        "created_at": datetime(2026, 9, 1, tzinfo=UTC),
        "updated_at": datetime(2026, 9, 1, tzinfo=UTC),
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class TestAdminTaskRunResponseErrorTruncation:
    """Tests for the API-side truncation of ``AdminTaskRunResponse.error``."""

    def test_error_within_limit_is_unchanged(self):
        """GIVEN a run whose error is shorter than the limit
        WHEN it is validated into the response schema
        THEN the error passes through untouched."""
        error = "Traceback line\n" * 10

        response = AdminTaskRunResponse.model_validate(_build_run(error=error))

        assert response.error == error

    def test_error_exactly_at_limit_is_unchanged(self):
        """GIVEN a run whose error length equals the limit
        WHEN it is validated into the response schema
        THEN the error passes through untouched (boundary case)."""
        error = "x" * ADMIN_TASK_RUN_MAX_ERROR_LENGTH

        response = AdminTaskRunResponse.model_validate(_build_run(error=error))

        assert response.error == error

    def test_error_above_limit_is_truncated_with_suffix(self):
        """GIVEN a run whose error exceeds the limit
        WHEN it is validated into the response schema
        THEN the response keeps the first characters plus a truncation marker."""
        full_error = "boom after long internals" + "x" * (
            ADMIN_TASK_RUN_MAX_ERROR_LENGTH + 500
        )

        response = AdminTaskRunResponse.model_validate(_build_run(error=full_error))

        expected = (
            full_error[:ADMIN_TASK_RUN_MAX_ERROR_LENGTH] + _ERROR_TRUNCATION_SUFFIX
        )
        assert response.error == expected
        assert response.error.startswith(full_error[:ADMIN_TASK_RUN_MAX_ERROR_LENGTH])
        assert response.error.endswith(_ERROR_TRUNCATION_SUFFIX)

    def test_truncation_is_idempotent(self):
        """GIVEN an already truncated error (limit + marker length)
        WHEN it is validated again into the response schema
        THEN the value is left as-is (no marker stacking)."""
        truncated_once = (
            "y" * ADMIN_TASK_RUN_MAX_ERROR_LENGTH + _ERROR_TRUNCATION_SUFFIX
        )

        response = AdminTaskRunResponse.model_validate(_build_run(error=truncated_once))

        assert response.error == truncated_once

    def test_oversized_error_is_bounded(self):
        """GIVEN a run with a 1 MB error
        WHEN it is validated into the response schema
        THEN the response error is bounded to the limit plus the marker."""
        full_error = "z" * 1_000_000

        response = AdminTaskRunResponse.model_validate(_build_run(error=full_error))

        assert len(response.error) == (
            ADMIN_TASK_RUN_MAX_ERROR_LENGTH + len(_ERROR_TRUNCATION_SUFFIX)
        )

    def test_error_none_is_unchanged(self):
        """GIVEN a run without error
        WHEN it is validated into the response schema
        THEN the error stays None."""
        response = AdminTaskRunResponse.model_validate(_build_run(error=None))

        assert response.error is None

    def test_other_fields_are_not_truncated(self):
        """GIVEN a run with a very long task_name and result
        WHEN it is validated into the response schema
        THEN only the error field is bounded."""
        run = _build_run(
            task_name="a" * 5_000,
            result={"details": "b" * 10_000},
        )

        response = AdminTaskRunResponse.model_validate(run)

        assert response.task_name == run.task_name
        assert response.result == run.result
