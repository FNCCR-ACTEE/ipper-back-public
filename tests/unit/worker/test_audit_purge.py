"""Unit tests for the daily audit purge Procrastinate task."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.services.partner_rate_limit import WINDOW_RETENTION
from app.worker.tasks.audit_purge import purge_audit_logs


_MODULE = "app.worker.tasks.audit_purge"


def _session_factory(session):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


async def test_purge_audit_logs_deletes_each_table_past_its_retention():
    """GIVEN a retention of 30 days and a batch size of 500
    WHEN the periodic task runs
    THEN HTTP and SQL logs older than 30 days are deleted by batches of 500,
         rate-limit windows older than one day are deleted, and the counts are
         returned per table"""
    session = AsyncMock()
    settings = SimpleNamespace(log_retention_days=30, purge_batch_size=500)

    with (
        patch(
            f"{_MODULE}.require_session_factory",
            return_value=_session_factory(session),
        ),
        patch(f"{_MODULE}.get_audit_settings", return_value=settings),
        patch(
            f"{_MODULE}.audit_http.delete_old_http_logs", AsyncMock(return_value=12)
        ) as http_mock,
        patch(
            f"{_MODULE}.audit_sql.delete_old_sql_logs", AsyncMock(return_value=3)
        ) as sql_mock,
        patch(
            f"{_MODULE}.partner_rate_limit.delete_windows_before",
            AsyncMock(return_value=7),
        ) as windows_mock,
    ):
        before = datetime.now(UTC)
        result = await purge_audit_logs(timestamp=1234567890)
        after = datetime.now(UTC)

    assert result == {"http_logs": 12, "sql_logs": 3, "rate_limit_windows": 7}
    for mock in (http_mock, sql_mock):
        db, cutoff, batch_size = mock.await_args.args
        assert db is session
        assert batch_size == 500
        assert before - timedelta(days=30) <= cutoff <= after - timedelta(days=30)
    db, cutoff = windows_mock.await_args.args
    assert db is session
    assert before - WINDOW_RETENTION <= cutoff <= after - WINDOW_RETENTION
