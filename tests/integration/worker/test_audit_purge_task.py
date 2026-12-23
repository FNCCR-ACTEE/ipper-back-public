"""Integration tests for the ``purge_audit_logs`` task.

Runs the real task body against a real ``AsyncSession``: the batched deletes
on the two technical audit logs and the rate-limit windows are exercised
end-to-end. Only the settings lookup is mocked.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit.http import AuditHttpLog
from app.models.audit.sql import AuditSqlLog
from app.models.partner import Partner, PartnerRateLimitWindow
from app.services.audit.retention import delete_old_logs
from app.utils.api_key import generate_api_key
from app.worker.tasks.audit_purge import purge_audit_logs


_MODULE = "app.worker.tasks.audit_purge"
RETENTION_DAYS = 90


def _session_factory(session: AsyncSession):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


async def _run_task(session: AsyncSession, *, batch_size: int = 10_000) -> dict:
    with (
        patch(
            f"{_MODULE}.require_session_factory", return_value=_session_factory(session)
        ),
        patch(
            f"{_MODULE}.get_audit_settings",
            return_value=SimpleNamespace(
                log_retention_days=RETENTION_DAYS, purge_batch_size=batch_size
            ),
        ),
    ):
        return await purge_audit_logs(timestamp=0)


def _http_log(age: timedelta) -> AuditHttpLog:
    return AuditHttpLog(
        id=uuid.uuid4(),
        method="GET",
        path="/api/partner/v1/me",
        status_code=200,
        duration_ms=12,
        created_at=datetime.now(UTC) - age,
    )


def _sql_log(age: timedelta) -> AuditSqlLog:
    return AuditSqlLog(
        statement="SELECT 1",
        operation="SELECT",
        table_name="site",
        duration_ms=1,
        created_at=datetime.now(UTC) - age,
    )


async def _partner(session: AsyncSession, *, last_used_at: datetime) -> Partner:
    _, key_prefix, key_hash = generate_api_key("ipper")
    partner = Partner(
        name="Purge witness",
        key_prefix=key_prefix,
        key_hash=key_hash,
        last_used_at=last_used_at,
    )
    session.add(partner)
    await session.commit()
    await session.refresh(partner)
    return partner


async def _count(session: AsyncSession, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))


class TestPurgeAuditLogs:
    async def test_deletes_old_rows_and_keeps_recent_ones(self, integration_db_session):
        """GIVEN HTTP and SQL logs older and younger than the retention, rate-limit
             windows older and younger than a day, and a key last used long ago
        WHEN the purge task runs
        THEN only the old logs and the old windows are deleted, the counts are
             reported per table, and the key's last_used_at is untouched
        """
        db = integration_db_session
        last_used_at = datetime.now(UTC) - timedelta(days=200)
        partner = await _partner(db, last_used_at=last_used_at)
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        db.add_all(
            [
                _http_log(timedelta(days=100)),
                _http_log(timedelta(days=91)),
                _http_log(timedelta(days=10)),
                _sql_log(timedelta(days=100)),
                _sql_log(timedelta(days=10)),
                PartnerRateLimitWindow(
                    partner_id=partner.id,
                    window_started_at=now - timedelta(days=2),
                    count=3,
                ),
                PartnerRateLimitWindow(
                    partner_id=partner.id,
                    window_started_at=now - timedelta(minutes=1),
                    count=1,
                ),
            ]
        )
        await db.commit()
        http_before = await _count(db, AuditHttpLog)
        sql_before = await _count(db, AuditSqlLog)

        result = await _run_task(db)

        assert result == {"http_logs": 2, "sql_logs": 1, "rate_limit_windows": 1}
        assert await _count(db, AuditHttpLog) == http_before - 2
        assert await _count(db, AuditSqlLog) == sql_before - 1
        remaining_windows = (
            await db.scalars(
                select(PartnerRateLimitWindow.window_started_at).where(
                    PartnerRateLimitWindow.partner_id == partner.id
                )
            )
        ).all()
        assert remaining_windows == [now - timedelta(minutes=1)]
        await db.refresh(partner)
        assert partner.last_used_at == last_used_at

    async def test_second_run_deletes_nothing(self, integration_db_session):
        """GIVEN a purge that already ran
        WHEN it runs again at once
        THEN it reports zero deletions everywhere
        """
        db = integration_db_session
        db.add(_http_log(timedelta(days=100)))
        await db.commit()
        await _run_task(db)

        assert await _run_task(db) == {
            "http_logs": 0,
            "sql_logs": 0,
            "rate_limit_windows": 0,
        }


class TestDeleteOldLogs:
    async def test_loops_until_the_last_incomplete_batch(self, integration_db_session):
        """GIVEN five HTTP logs past the cutoff and a batch size of two
        WHEN deleting in batches
        THEN all five are deleted (three batches) and the total is returned
        """
        db = integration_db_session
        db.add_all([_http_log(timedelta(days=100)) for _ in range(5)])
        db.add(_http_log(timedelta(days=1)))
        await db.commit()
        cutoff = datetime.now(UTC) - timedelta(days=RETENTION_DAYS)
        before = await _count(db, AuditHttpLog)

        deleted = await delete_old_logs(db, AuditHttpLog, cutoff, batch_size=2)

        assert deleted == 5
        assert await _count(db, AuditHttpLog) == before - 5
        assert (
            await db.scalar(
                select(func.count())
                .select_from(AuditHttpLog)
                .where(AuditHttpLog.created_at <= cutoff)
            )
            == 0
        )
