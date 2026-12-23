"""SQL helpers of the ``data_diff`` inbox, shared by the appliers.

Two appliers consume the same queue, each on its own family of tables: the
**external** applier (``app.services.data_diff.external``) writes the data
team's tables to the merged ``referentiel_*`` tables, the **internal** applier
writes the app tables (``TABLE_SPECS``). They must never touch each other's
rows, which is why every helper takes the table list explicitly.

The ``status`` column **is** the lease:

- ``pending`` → ``processing`` is claimed by ``claim_pending``
  (``FOR UPDATE SKIP LOCKED``, in ``id`` order), committed by the caller before
  the first write, so another worker sees the lease and does not claim the same
  rows;
- ``processing`` → ``processed``/``skipped`` when the batch is done, or back to
  ``pending`` when the run gives up (transient failure, dry run);
- a worker killed mid-run leaves ``processing`` rows behind:
  ``reclaim_stale_processing`` gives them back before the next claim, so a
  newer event is never applied before an older one.

The session and its transactions belong to the caller: these helpers execute
statements and never commit.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
import json
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.data_diff import DataDiffSkipReasonEnum, DataDiffStatusEnum
from app.models.data_diff import DataDiff
from app.schemas.data_diff.queue import DataDiffResponse, DataDiffStatsResponse


#: ``last_error`` written when a stale lease is recovered: the row was not
#: applied (or its outcome is unknown), so the recovery has to be visible.
RECLAIMED_ERROR = "reclaimed: stale processing lease"


@dataclass(frozen=True)
class ClaimedDiff:
    """One diff reserved by an applier.

    ``payload`` is the raw ``diff_payload`` (``None`` when the pipeline wrote a
    bare event): validation is the applier's job, through
    ``load_diff_payload`` / ``load_external_diff_payload``.
    """

    id: int
    diff_id: UUID
    table_name: str
    diff_type: str
    payload: dict[str, Any] | None
    changed_columns: list[str] | None = None
    """Advisory metadata from the writer; the payload's ``new`` keys rule."""


async def reclaim_stale_processing(
    session: AsyncSession, tables: Sequence[str], stale_seconds: int
) -> int:
    """Give the stale ``processing`` rows of ``tables`` back to ``pending``.

    A row is stale when its lease expired: a worker claimed it (``updated_at``)
    more than ``stale_seconds`` ago and never finished — it died, or the
    process was killed. Must run **before** the first claim of a table: the
    rows are recovered in ``id`` order, so replaying them in claim order is
    what keeps an older event from being applied after a newer one.

    Returns the number of rows reclaimed (0 in the nominal case).
    """
    stmt = (
        update(DataDiff)
        .where(
            DataDiff.table_name.in_(tables),
            DataDiff.status == DataDiffStatusEnum.processing.value,
            DataDiff.updated_at < func.now() - timedelta(seconds=stale_seconds),
        )
        .values(
            status=DataDiffStatusEnum.pending.value,
            last_error=RECLAIMED_ERROR,
            updated_at=func.now(),
        )
        .returning(DataDiff.id)
    )
    result = await session.execute(stmt)
    return len(result.scalars().all())


async def claim_pending(
    session: AsyncSession, table: str, limit: int
) -> list[ClaimedDiff]:
    """Reserve up to ``limit`` pending diffs of ``table``, oldest ``id`` first.

    ``FOR UPDATE SKIP LOCKED`` lets several workers drain the same table
    without stealing each other's rows. The caller **must commit** right after
    this call: the lease has to be visible to the other workers (and to
    ``reclaim_stale_processing``) before the first write is sent.
    """
    if limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit}")

    claimed = (
        select(DataDiff.id)
        .where(
            DataDiff.table_name == table,
            DataDiff.status == DataDiffStatusEnum.pending.value,
        )
        .order_by(DataDiff.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .cte("claimed")
    )
    stmt = (
        update(DataDiff)
        .where(DataDiff.id == claimed.c.id)
        .values(
            status=DataDiffStatusEnum.processing.value,
            updated_at=func.now(),
        )
        .returning(
            DataDiff.id,
            DataDiff.diff_id,
            DataDiff.table_name,
            DataDiff.diff_type,
            DataDiff.diff_payload,
            DataDiff.changed_columns,
        )
    )
    rows = (await session.execute(stmt)).all()
    return [
        ClaimedDiff(
            id=row.id,
            diff_id=row.diff_id,
            table_name=row.table_name,
            diff_type=row.diff_type,
            payload=row.diff_payload,
            changed_columns=row.changed_columns,
        )
        for row in rows
    ]


async def mark_processed(session: AsyncSession, ids: Sequence[int]) -> None:
    """Mark diffs as applied (or deliberately skipped by the classification).

    The payload is kept: a terminal row still says what it was applied from,
    which is what makes an admin post-mortem (and a re-import diff) possible.
    """
    if not ids:
        return
    await session.execute(
        update(DataDiff)
        .where(DataDiff.id.in_(ids))
        .values(
            status=DataDiffStatusEnum.processed.value,
            processed_at=func.now(),
            last_error=None,
            skip_reason=None,
            updated_at=func.now(),
        )
    )


async def mark_skipped(
    session: AsyncSession,
    ids: Sequence[int],
    *,
    reason: DataDiffSkipReasonEnum,
    error: str | None = None,
) -> None:
    """Mark diffs as intentionally not applied, keeping their payload.

    ``error`` stays short: it is a diagnostic for the admin screens, not a
    stack trace (``last_error`` is truncated at write time when huge).
    """
    if not ids:
        return
    await session.execute(
        update(DataDiff)
        .where(DataDiff.id.in_(ids))
        .values(
            status=DataDiffStatusEnum.skipped.value,
            skip_reason=reason.value,
            last_error=error,
            updated_at=func.now(),
        )
    )


async def release_processing(
    session: AsyncSession,
    ids: Sequence[int],
    *,
    error: str | None = None,
    keep_error: bool = False,
) -> int:
    """Give back the rows of ``ids`` that are **still leased** (``processing``).

    The safety net of an applier that failed for an unexpected reason: a row
    already marked terminal (``processed``/``skipped``) is left alone, so
    releasing a whole batch can never undo a decision. Returns the number of
    rows actually released.

    ``error`` is written to ``last_error`` (``None`` clears the previous
    diagnostic). ``keep_error=True`` leaves ``last_error`` untouched instead —
    the dry run of an applier returns the rows exactly as they were, a
    diagnostic from a previous failure included (``error`` is then ignored).
    """
    if not ids:
        return 0
    values: dict[str, Any] = {
        "status": DataDiffStatusEnum.pending.value,
        "updated_at": func.now(),
    }
    if not keep_error:
        values["last_error"] = error
    stmt = (
        update(DataDiff)
        .where(
            DataDiff.id.in_(ids),
            DataDiff.status == DataDiffStatusEnum.processing.value,
        )
        .values(**values)
        .returning(DataDiff.id)
    )
    result = await session.execute(stmt)
    return len(result.scalars().all())


#: Fields of ``DataDiffResponse`` that come straight from the row. A computed
#: field would need an explicit case here (it has no ORM attribute).
_RESPONSE_COLUMNS = tuple(
    name for name in DataDiffResponse.model_fields if name != "payload_preview"
)


def _to_response(row: DataDiff) -> DataDiffResponse:
    """Build the API view of one queue row.

    ``payload_preview`` is not a column: it is the truncated ``json.dumps`` of
    ``diff_payload`` (the schema validator bounds it), so an operator can
    diagnose a row without shipping megabytes of WKB hex to the UI.
    """
    data = {column: getattr(row, column) for column in _RESPONSE_COLUMNS}
    if row.diff_payload is not None:
        # ``ensure_ascii=False``: the preview is read by operators, accented
        # names must not come back as é escapes.
        data["payload_preview"] = json.dumps(row.diff_payload, ensure_ascii=False)
    return DataDiffResponse.model_validate(data)


async def get_diffs(
    session: AsyncSession,
    *,
    status: DataDiffStatusEnum | None = None,
    table_name: str | None = None,
    limit: int = 50,
) -> list[DataDiffResponse]:
    """Return the most recent queue rows, newest first, optionally filtered.

    The diagnostics view of the admin endpoints: ``status`` isolates the rows
    an operator is chasing (``skipped``, ``processing``), ``table_name`` one
    family, and the payload preview says what the writer sent.
    """
    if limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit}")

    stmt = select(DataDiff).order_by(DataDiff.id.desc()).limit(limit)
    if status is not None:
        stmt = stmt.where(DataDiff.status == status.value)
    if table_name is not None:
        stmt = stmt.where(DataDiff.table_name == table_name)

    rows = (await session.execute(stmt)).scalars().all()
    return [_to_response(row) for row in rows]


async def collect_stats(session: AsyncSession) -> DataDiffStatsResponse:
    """Queue health for the admin endpoints (counts, backlog age, last run).

    The backlog age is the age of the oldest ``pending`` row: it is the signal
    that the pipeline falls behind (and the one to alert on).
    """
    by_status = {
        status: count
        for status, count in (
            await session.execute(
                select(DataDiff.status, func.count()).group_by(DataDiff.status)
            )
        ).all()
    }
    pending_by_table = {
        table: count
        for table, count in (
            await session.execute(
                select(DataDiff.table_name, func.count())
                .where(DataDiff.status == DataDiffStatusEnum.pending.value)
                .group_by(DataDiff.table_name)
            )
        ).all()
    }
    oldest_pending_at = await session.scalar(
        select(func.min(DataDiff.created_at)).where(
            DataDiff.status == DataDiffStatusEnum.pending.value
        )
    )
    last_processed_at = await session.scalar(
        select(func.max(DataDiff.processed_at)).where(
            DataDiff.status == DataDiffStatusEnum.processed.value
        )
    )

    return DataDiffStatsResponse(
        pending=by_status.get(DataDiffStatusEnum.pending.value, 0),
        processing=by_status.get(DataDiffStatusEnum.processing.value, 0),
        processed=by_status.get(DataDiffStatusEnum.processed.value, 0),
        skipped=by_status.get(DataDiffStatusEnum.skipped.value, 0),
        oldest_pending_at=oldest_pending_at,
        last_processed_at=last_processed_at,
        pending_by_table=pending_by_table,
    )
