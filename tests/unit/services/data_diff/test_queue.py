"""Unit tests for the shared ``data_diff`` queue helpers.

The SQL is exercised by the integration tests (real database); what is pinned
here is the argument handling and the API view building that need no database.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.services.data_diff.queue import _to_response, get_diffs


def _row(**overrides) -> SimpleNamespace:
    values = {
        "id": 1,
        "diff_id": uuid4(),
        "batch_id": datetime.now(UTC),
        "table_name": "adresse",
        "diff_type": "update",
        "changed_columns": None,
        "status": "pending",
        "skip_reason": None,
        "last_error": None,
        "source_updated_at": None,
        "processed_at": None,
        "created_at": datetime.now(UTC),
        "diff_payload": {"key": {"cle_interop_ban": "a"}},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class TestGetDiffs:
    async def test_a_limit_below_one_is_refused_before_any_query(self):
        session = AsyncMock()

        with pytest.raises(ValueError, match="limit must be >= 1"):
            await get_diffs(session, limit=0)

        session.execute.assert_not_awaited()


class TestResponseView:
    def test_the_payload_preview_keeps_accents_readable(self):
        """The preview is read by operators: no \\u00e9 escapes."""
        view = _to_response(_row(diff_payload={"nom_commune": "Saint-Étienne"}))

        assert view.payload_preview is not None
        assert "Saint-Étienne" in view.payload_preview

    def test_a_null_payload_has_no_preview(self):
        """The pipeline may write a bare event: ``diff_payload`` is NULL then."""
        view = _to_response(_row(diff_payload=None))

        assert view.payload_preview is None
        assert view.status.value == "pending"
