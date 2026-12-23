"""Batched deletion of the technical audit logs past their retention date.

One ``DELETE`` over a large ``audit_http_log`` holds its locks and inflates
the WAL for minutes; deleting by primary-key batches, each committed on its
own, keeps the table usable meanwhile and lets an interrupted run resume
where it stopped. The candidates come from the ``created_at`` index of each
table, so a purge with nothing to delete costs one index probe.
"""

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit.http import AuditHttpLog
from app.models.audit.sql import AuditSqlLog


DEFAULT_PURGE_BATCH_SIZE = 10_000


async def delete_old_logs(
    db: AsyncSession,
    model: type[AuditHttpLog] | type[AuditSqlLog],
    cutoff: datetime,
    batch_size: int = DEFAULT_PURGE_BATCH_SIZE,
) -> int:
    """Delete the rows of ``model`` created before or at ``cutoff``, by batches.

    Each batch is committed before the next one; the loop stops at the first
    incomplete batch. Returns the total number of deleted rows.
    """
    deleted = 0
    while True:
        candidates = (
            select(model.id).where(model.created_at <= cutoff).limit(batch_size)
        )
        result = await db.execute(delete(model).where(model.id.in_(candidates)))
        await db.commit()
        deleted += result.rowcount
        if result.rowcount < batch_size:
            return deleted
