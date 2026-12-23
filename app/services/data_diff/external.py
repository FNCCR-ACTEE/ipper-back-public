"""External data-diff applier.

Consumes the **external** rows of the ``data_diff`` inbox (``adresse``,
``rnb``, ``parcelle``) and applies them to the data team's tables — never to an
app table.

The **write target is the merged ``referentiel_*`` tables** of the main
database, through :class:`~app.services.referentiel_write_repository.
ReferentielWriteRepository`: SQL on the same session, so a batch's rows and its
``data_diff`` marks are committed **together**, and nothing is ever half
applied.

The writer exposes three operations (read the current state, upsert, delete)
and raises three exceptions; everything below is built on them: the run loop,
the planning, the classification, the counters and the recovery.

The run loop (one pass of the periodic task or of the manual admin trigger):

1. for each external table, give the stale leases back to ``pending``
   (``reclaim_stale_processing``), **before** claiming: an event older than a
   recovered one must not be applied after it;
2. claim a batch (``status='processing'``, committed before the first write),
   validate, plan, write and mark it terminal, until the budget or the batch
   cap is reached or the queue is empty;
3. on a transient or configuration failure: the batch goes back to ``pending``,
   the table is stopped (WARNING) and the error is re-raised, so Procrastinate
   retries the whole run — the next tick resumes where this one stopped.

Decisions enforced here:

- **never resolve a conflict**: ``new`` wins as soon as the row exists, and
  ``old`` is diagnostics only — it feeds the ``drift_old_mismatch`` counter;
- **an ``update`` whose key is absent is ``skipped/target_not_found``**: it is
  never turned into a create;
- **an ``insert`` on an existing row is an upsert, and a ``delete`` of an
  absent row is already done**;
- **a row whose target state is already reached is not written** (texts exact,
  geometries within ``data_diff_external_geometry_tolerance_m``);
- **the NOT NULL columns missing from ``new`` are filled from the current row
  before the upsert** (PostgreSQL validates NOT NULL before the conflict —
  ``23502``).

A run returns ``claimed``, ``written``, ``already_satisfied``, ``skipped`` (by
reason), ``drift_old_mismatch``, ``per_table`` and ``pending_left``, plus four
self-describing extras:

- ``enabled``: false when the drain did not run (kill switch);
  in that case ``pending_left`` is *not measured* and stays false;
- ``dry_run``: the counters then describe what a live run *would* do, and the
  claimed rows are given back to ``pending`` (nothing is consumed);
- ``reclaimed``: stale leases recovered during the run;
- ``superseded``: the subset of ``already_satisfied`` made of events of the
  same key inside one batch (only the newest of them is applied).

``written + already_satisfied + sum(skipped.values()) == claimed`` holds in
every branch, live or dry run: ``already_satisfied`` gathers every row whose
target state holds without a write (the no-op, the already-absent row, the
superseded event), and ``drift_old_mismatch`` counts the updates *and* deletes
whose ``old`` no longer matches the current row — the signal that the batch is
getting stale. A dry run **consumes nothing**: it claims one batch per table,
classifies it, then gives every row back to ``pending`` exactly as it was —
payload and ``last_error`` included — so a later live run applies the very same
rows. Its ``pending_left`` is trivially true (the queue is intact).
"""

from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from functools import partial
import json
import logging
from time import monotonic
from typing import Any

from shapely import wkb
from shapely.errors import ShapelyError
from shapely.geometry import shape as shapely_shape
from shapely.geometry.base import BaseGeometry
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import RnbReferentielSettings, get_rnb_referentiel_settings
from app.enums.data_diff import (
    DataDiffSkipReasonEnum,
    DataDiffStatusEnum,
    DataDiffTypeEnum,
)
from app.exceptions.referentiel import (
    ReferentielWriteError,
    ReferentielWriteForbiddenError,
    ReferentielWriteTransientError,
)
from app.models.data_diff import DataDiff
from app.schemas.data_diff.external_payload import (
    EXTERNAL_TABLE_SPECS,
    ExternalTableSpec,
    load_external_diff_payload,
)
from app.schemas.data_diff.payload import (
    EXTERNAL_DIFF_TABLES,
    DiffPayloadError,
    ValidatedDiff,
)
from app.schemas.data_diff.queue import DATA_DIFF_MAX_ERROR_LENGTH
from app.services.data_diff.queue import (
    ClaimedDiff,
    claim_pending,
    mark_processed,
    mark_skipped,
    reclaim_stale_processing,
    release_processing,
)
from app.services.referentiel_write_repository import ReferentielWriteRepository


logger = logging.getLogger(__name__)

#: Tables drained by this applier, in a deterministic order (the three families
#: are independent; only the order of the rows *within* a table matters).
EXTERNAL_TABLES: tuple[str, ...] = tuple(sorted(EXTERNAL_DIFF_TABLES))

#: ``code`` values (SQLSTATE) of a *row-level* refusal: isolating the rows of
#: the failed statement is the way to find which one is at fault. The other
#: permanent codes are our own bugs (duplicate keys in one statement, a column
#: set the statement cannot hold): they must be raised, not turned into row
#: skips, which would silently lose the data team's event. The whole ``22``
#: class (*data exception*: ``22003`` out of range, ``22007`` bad datetime, …)
#: is row-level too — see :func:`_is_row_level`.
_ROW_LEVEL_ERROR_CODES = frozenset({"23502", "22001", "22023", "22P02", "XX000"})

#: SQLSTATE class of a *data exception*: PostgreSQL's own wording for "this
#: value cannot be stored in this column". A code of that class is row level by
#: nature, even one the enumeration above does not list (``22003``, ``22007``,
#: ``22P05``…): stopping the whole table on it would park every later event of
#: the queue behind one bad value, forever.
_ROW_LEVEL_SQLSTATE_CLASS = "22"


#: Every failure a writer can raise: the write phase treats them together
#: (release the batch, stop the table) before the task decides whether to
#: retry — the three classes are siblings, so the tuple is explicit.
_WRITE_FAILURES = (
    ReferentielWriteTransientError,
    ReferentielWriteForbiddenError,
    ReferentielWriteError,
)


def _shorten(error: object) -> str:
    """Bound an error message before it is stored in ``last_error``.

    Same limit as the admin API response, so what an operator reads in the
    database and what the screens show cannot drift apart.
    """
    message = str(error)
    if len(message) <= DATA_DIFF_MAX_ERROR_LENGTH:
        return message
    return message[:DATA_DIFF_MAX_ERROR_LENGTH] + "… [truncated]"


@dataclass
class _RunCounters:
    """Counters of one drain run.

    ``written + already_satisfied + sum(skipped.values()) == claimed`` is an
    invariant: every claimed row ends in exactly one bucket. Rows superseded by
    a newer event of the same batch count as ``already_satisfied`` —
    nothing to write, the newest event carries the target state — and are also
    reported in the informational ``superseded`` counter.
    """

    dry_run: bool = False
    claimed: int = 0
    written: int = 0
    already_satisfied: int = 0
    superseded: int = 0
    drift_old_mismatch: int = 0
    reclaimed: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    per_table: dict[str, dict[str, int]] = field(default_factory=dict)

    def _table(self, table: str) -> dict[str, int]:
        return self.per_table.setdefault(
            table,
            {"claimed": 0, "written": 0, "already_satisfied": 0, "skipped": 0},
        )

    def count_claimed(self, table: str, count: int) -> None:
        self.claimed += count
        self._table(table)["claimed"] += count

    def count_written(self, table: str, count: int) -> None:
        if not count:
            return
        self.written += count
        self._table(table)["written"] += count

    def count_already_satisfied(self, table: str, count: int) -> None:
        if not count:
            return
        self.already_satisfied += count
        self._table(table)["already_satisfied"] += count

    def count_superseded(self, table: str, count: int) -> None:
        """Nothing to write: a newer event of the same key is in the batch."""
        if not count:
            return
        self.superseded += count
        self.count_already_satisfied(table, count)

    def count_skip(
        self, table: str, reason: DataDiffSkipReasonEnum, count: int = 1
    ) -> None:
        if not count:
            return
        self.skipped[reason.value] = self.skipped.get(reason.value, 0) + count
        self._table(table)["skipped"] += count

    def result(self, *, enabled: bool, pending_left: bool) -> dict[str, Any]:
        return {
            "enabled": enabled,
            "dry_run": self.dry_run,
            "claimed": self.claimed,
            "written": self.written,
            "already_satisfied": self.already_satisfied,
            "superseded": self.superseded,
            "skipped": dict(self.skipped),
            "drift_old_mismatch": self.drift_old_mismatch,
            "reclaimed": self.reclaimed,
            "per_table": {
                table: dict(counts) for table, counts in self.per_table.items()
            },
            "pending_left": pending_left,
        }


@dataclass(frozen=True)
class _UpsertRequest:
    """One ``INSERT … ON CONFLICT`` of a batch: rows with the same column set."""

    items: tuple[tuple[int, dict[str, Any]], ...]
    """``(queue row id, write row)`` pairs."""

    @property
    def ids(self) -> list[int]:
        return [queue_id for queue_id, _ in self.items]

    async def send(self, writer: ReferentielWriteRepository, table: str) -> None:
        """Send the whole request (one statement)."""
        await writer.upsert_rows(table, [row for _, row in self.items])

    async def send_item(
        self, writer: ReferentielWriteRepository, table: str, item: dict[str, Any]
    ) -> None:
        """Send a single row (the row-by-row isolation fallback)."""
        await writer.upsert_rows(table, [item])


@dataclass(frozen=True)
class _DeleteRequest:
    """One ``DELETE`` of a batch: the keys to remove, with their queue rows."""

    items: tuple[tuple[int, str], ...]
    """``(queue row id, key value)`` pairs."""

    @property
    def ids(self) -> list[int]:
        return [queue_id for queue_id, _ in self.items]

    async def send(
        self, writer: ReferentielWriteRepository, table: str, key_column: str
    ) -> None:
        """Send the whole request (one statement)."""
        await writer.delete_rows(table, key_column, [key for _, key in self.items])

    async def send_item(
        self,
        writer: ReferentielWriteRepository,
        table: str,
        key_column: str,
        item: str,
    ) -> None:
        """Send a single key (the row-by-row isolation fallback)."""
        await writer.delete_rows(table, key_column, [item])


def _to_geometry(value: Any) -> BaseGeometry | None:
    """Decode a geometry value: hex EWKB (payload) or a GeoJSON mapping."""
    if value is None:
        return None
    if isinstance(value, str):
        return wkb.loads(bytes.fromhex(value))
    return shapely_shape(value)


def _geometries_match(new_value: Any, current_value: Any, tolerance_m: float) -> bool:
    """Tell whether the target geometry is already in place.

    ``tolerance_m <= 0`` disables the detection: every geometry is rewritten
    (``data_diff_external_geometry_tolerance_m=0``). An undecodable
    current value counts as a difference — the write then converges the row
    instead of aborting the run.
    """
    if tolerance_m <= 0:
        return False
    try:
        new_geometry = _to_geometry(new_value)
        current_geometry = _to_geometry(current_value)
    except ValueError, TypeError, ShapelyError:
        return False
    if new_geometry is None or current_geometry is None:
        return new_geometry is None and current_geometry is None
    return new_geometry.distance(current_geometry) <= tolerance_m


def _geometries_equal(new_value: Any, current_value: Any) -> bool:
    """Exact comparison (no tolerance) used for the ``old`` drift counter."""
    try:
        new_geometry = _to_geometry(new_value)
        current_geometry = _to_geometry(current_value)
    except ValueError, TypeError, ShapelyError:
        return False
    if new_geometry is None or current_geometry is None:
        return new_geometry is None and current_geometry is None
    return new_geometry.equals_exact(current_geometry, tolerance=0)


def _holds(
    values: dict[str, Any],
    current: dict[str, Any],
    spec: ExternalTableSpec,
    tolerance_m: float,
) -> bool:
    """Tell whether ``current`` already holds every value of ``values``."""
    for column, new_value in values.items():
        current_value = current.get(column)
        if column in spec.geometry_columns:
            if not _geometries_match(new_value, current_value, tolerance_m):
                return False
        elif new_value != current_value:
            return False
    return True


def _matches(
    values: dict[str, Any], current: dict[str, Any], spec: ExternalTableSpec
) -> bool:
    """Tell whether ``old`` matches the current row (drift diagnostics)."""
    for column, previous_value in values.items():
        current_value = current.get(column)
        if column in spec.geometry_columns:
            if not _geometries_equal(previous_value, current_value):
                return False
        elif previous_value != current_value:
            return False
    return True


def _build_write_row(
    spec: ExternalTableSpec,
    parsed: ValidatedDiff,
    current: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build the row sent to the writer.

    The key comes from ``key`` (an ``update`` never repeats it), the values
    from ``new``, and the NOT NULL columns left untouched are copied from the
    current row: PostgreSQL validates NOT NULL on the proposed tuple *before*
    the conflict resolution, so a partial upsert would fail even on an
    existing row. An ``insert`` on an absent row carries them all already (the
    payload contract enforces it).
    """
    row = {column: parsed.key[column] for column in spec.key_columns}
    row.update(parsed.values)

    missing = spec.required_columns - row.keys()
    if missing and current is not None:
        # ``.get``: a column the select did not return (never happens in
        # practice) degrades into a NOT NULL refusal, which the row-by-row
        # isolation turns into an ``invalid_payload`` skip.
        row.update({column: current.get(column) for column in missing})
    return row


def _upsert_requests(
    items: list[tuple[int, dict[str, Any]]], max_bytes: int
) -> Iterator[_UpsertRequest]:
    """Group write rows by identical column set, capped by statement size.

    One ``INSERT … ON CONFLICT`` cannot mix column sets, and a geometry-heavy
    batch must not build a statement larger than
    ``data_diff_external_max_request_bytes``: rows are split accordingly.
    """
    by_columns: dict[tuple[str, ...], list[tuple[int, dict[str, Any]]]] = {}
    for queue_id, row in items:
        by_columns.setdefault(tuple(sorted(row)), []).append((queue_id, row))

    for group in by_columns.values():
        chunk: list[tuple[int, dict[str, Any]]] = []
        size = 2  # the enclosing "[]"
        for item in group:
            # The cap is measured on the JSON encoding of each row, in UTF-8
            # bytes (an accented street name is 2 bytes per character).
            row_size = (
                len(
                    json.dumps(
                        item[1],
                        ensure_ascii=False,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode("utf-8")
                )
                + 1
            )
            if chunk and size + row_size > max_bytes:
                yield _UpsertRequest(items=tuple(chunk))
                chunk, size = [], 2
            chunk.append(item)
            size += row_size
        if chunk:
            yield _UpsertRequest(items=tuple(chunk))


def _chunks[T](values: Sequence[T], size: int) -> Iterator[list[T]]:
    for start in range(0, len(values), size):
        yield list(values[start : start + size])


def _is_row_level(error: ReferentielWriteError) -> bool:
    """Tell whether isolating the rows can identify the offender.

    A row-level SQLSTATE means the value is at fault, not the statement: replay
    the rows one at a time and the offender names itself.
    """
    code = error.code
    if code is None:
        return False
    if code in _ROW_LEVEL_ERROR_CODES:
        return True
    # A SQLSTATE of the data-exception class, listed or not: the value is at
    # fault, not the request.
    return len(code) == 5 and code.startswith(_ROW_LEVEL_SQLSTATE_CLASS)


async def drain_external_diffs(
    session: AsyncSession,
    *,
    dry_run: bool = False,
    writer: ReferentielWriteRepository | None = None,
) -> dict[str, Any]:
    """Apply the pending external diffs to the merged referentiel tables.

    Returns the run counters. ``writer`` is injected by the tests; in
    production the function wraps the session of the run in a
    :class:`ReferentielWriteRepository`.

    A silent no-op when ``DATA_DIFF_EXTERNAL_ENABLED`` is false: the guard
    lives here, so a manual trigger cannot bypass it either. Nothing is
    written and no status is touched, whatever the caller asked (a dry run
    included: it returns its rows to ``pending`` unchanged).
    """
    settings = get_rnb_referentiel_settings()
    run = _RunCounters(dry_run=dry_run)
    for table in EXTERNAL_TABLES:
        run._table(table)  # every drained table shows up, even with zeros

    if not settings.data_diff_external_enabled:
        logger.info(
            "External data-diff drain is disabled (DATA_DIFF_EXTERNAL_ENABLED=false)"
        )
        return run.result(enabled=False, pending_left=False)
    write_target = writer or ReferentielWriteRepository(session)
    deadline = monotonic() + settings.data_diff_external_budget_seconds
    for table in EXTERNAL_TABLES:
        await _drain_table(
            session,
            table,
            run=run,
            settings=settings,
            writer=write_target,
            deadline=deadline,
        )
    pending_left = await _has_pending_left(session)

    logger.info(
        "External data-diff drain finished: claimed=%s written=%s "
        "already_satisfied=%s skipped=%s drift=%s dry_run=%s pending_left=%s",
        run.claimed,
        run.written,
        run.already_satisfied,
        run.skipped,
        run.drift_old_mismatch,
        dry_run,
        pending_left,
    )
    return run.result(enabled=True, pending_left=pending_left)


async def _drain_table(
    session: AsyncSession,
    table: str,
    *,
    run: _RunCounters,
    settings: RnbReferentielSettings,
    writer: ReferentielWriteRepository,
    deadline: float,
) -> None:
    """Drain one table: reclaim the dead leases, then batch until empty."""
    reclaimed = await reclaim_stale_processing(
        session, (table,), settings.data_diff_external_stale_processing_seconds
    )
    if reclaimed:
        await session.commit()
        run.reclaimed += reclaimed
        logger.warning(
            "Reclaimed %s stale 'processing' diff(s) of %s (lease older than %ss)",
            reclaimed,
            table,
            settings.data_diff_external_stale_processing_seconds,
        )

    batch_cap = settings.data_diff_external_max_batches_per_run
    for _ in range(batch_cap):
        if monotonic() >= deadline:
            logger.info("External data-diff budget exhausted on %s", table)
            break
        batch = await claim_pending(
            session, table, settings.data_diff_external_batch_size
        )
        # The lease must be visible to the other workers before the first
        # write, which a concurrent run could otherwise claim as well.
        await session.commit()
        if not batch:
            break
        try:
            await _apply_batch(
                session,
                table,
                batch,
                run=run,
                settings=settings,
                writer=writer,
                dry_run=run.dry_run,
            )
        except Exception as exc:
            await _release_batch(session, table, batch, _shorten(exc))
            raise
        if run.dry_run:
            # A dry run gives its batch back to ``pending``: claiming again
            # would return the same rows (oldest first) and never progress.
            # One batch per table is the sample the counters describe.
            break
    else:
        # the loop consumed every allowed iteration: the cap, not the queue,
        # stopped this table (`pending_left` says whether work is left)
        logger.info(
            "External data-diff reached its batch cap (%s) on %s", batch_cap, table
        )


async def _apply_batch(
    session: AsyncSession,
    table: str,
    batch: list[ClaimedDiff],
    *,
    run: _RunCounters,
    settings: RnbReferentielSettings,
    writer: ReferentielWriteRepository,
    dry_run: bool,
) -> None:
    """Validate, plan, write and mark one claimed batch.

    The marks and the rows live in one database, so they are committed
    **together** at the end of the batch: a failure gives the whole batch back
    — decided rows included, their classification being deterministic — and
    nothing is ever half applied.
    """
    spec = EXTERNAL_TABLE_SPECS[table]
    run.count_claimed(table, len(batch))

    # 1. Contract validation (pure): out-of-contract rows are terminal now.
    validated: list[tuple[ClaimedDiff, ValidatedDiff]] = []
    invalid: dict[tuple[DataDiffSkipReasonEnum, str], list[int]] = defaultdict(list)
    for diff in batch:
        try:
            validated.append(
                (
                    diff,
                    load_external_diff_payload(
                        table_name=table,
                        diff_type=diff.diff_type,
                        payload=diff.payload,
                    ),
                )
            )
        except DiffPayloadError as exc:
            # group by (reason, message): each row keeps its own diagnostic
            invalid[(exc.skip_reason, _shorten(exc))].append(diff.id)

    # 2. Dedupe by key, keep the highest id: several events of the same
    #    row in one batch would make the upsert fail (21000). The
    #    superseded events are done — a later event carries the target state.
    plan: dict[tuple[Any, ...], tuple[ClaimedDiff, ValidatedDiff]] = {}
    superseded: list[int] = []
    for diff, parsed in sorted(validated, key=lambda item: item[0].id):
        key = tuple(parsed.key[column] for column in spec.key_columns)
        if key in plan:
            superseded.append(plan[key][0].id)
        plan[key] = (diff, parsed)

    for (reason, _), ids in invalid.items():
        run.count_skip(table, reason, len(ids))
    run.count_superseded(table, len(superseded))

    if not dry_run:
        for (reason, message), ids in invalid.items():
            await mark_skipped(session, ids, reason=reason, error=message)
        await mark_processed(session, superseded)

    # 3. Current state of the planned keys, in one query.
    #    Every write error is handled the same way: the batch goes back to the
    #    queue and the table stops (a permanent one included — a broken query
    #    would otherwise park the rows in `processing` with no diagnostic).
    try:
        current_rows = await writer.fetch_rows(
            table,
            spec.key_columns,
            list(plan),
            spec.writable_columns,
        )
    except _WRITE_FAILURES as exc:
        await _stop_table(session, table, batch, exc)
        raise

    # 4. Classification: what is already done, what must be written.
    to_write: list[tuple[ClaimedDiff, ValidatedDiff, dict[str, Any] | None]] = []
    already_satisfied: list[int] = []
    target_not_found: list[int] = []
    done_without_write: list[int] = []
    for key, (diff, parsed) in plan.items():
        current = current_rows.get(key)
        if current is None:
            if parsed.is_delete:
                done_without_write.append(diff.id)  # already absent
            elif parsed.diff_type is DataDiffTypeEnum.update:
                target_not_found.append(diff.id)  # never a create
            else:
                to_write.append((diff, parsed, current))
            continue

        if (
            not parsed.is_delete
            and settings.data_diff_external_skip_noop_writes
            and _holds(
                parsed.values,
                current,
                spec,
                settings.data_diff_external_geometry_tolerance_m,
            )
        ):
            already_satisfied.append(diff.id)  # target state already holds
            continue

        if parsed.previous and not _matches(parsed.previous, current, spec):
            run.drift_old_mismatch += 1  # the payload is stale, write anyway
        to_write.append((diff, parsed, current))

    # "Already satisfied" covers every row whose target state holds without a
    # write: the no-op, the superseded event of the same key and the delete of
    # a row that is already gone.
    run.count_already_satisfied(table, len(already_satisfied) + len(done_without_write))
    run.count_skip(
        table, DataDiffSkipReasonEnum.target_not_found, len(target_not_found)
    )

    if dry_run:
        # A dry run validates and classifies, then gives every claimed
        # row back to ``pending`` — nothing is written and nothing is consumed,
        # so a later live run applies the same rows. ``keep_error`` leaves the
        # previous diagnostics (a transient failure of an earlier run) in
        # place; only ``updated_at`` says the row was leased. The counters
        # describe what a live run would do, which is the whole point of the
        # exercise.
        run.count_written(table, len(to_write))
        await release_processing(session, [diff.id for diff in batch], keep_error=True)
        await session.commit()
        return

    # 5. The rows decided without a write are terminal before the write phase.
    await mark_processed(session, [*already_satisfied, *done_without_write])
    await mark_skipped(
        session,
        target_not_found,
        reason=DataDiffSkipReasonEnum.target_not_found,
        error="target row absent from the referentiels",
    )
    # 6. Write the rest, inside the batch's own transaction.
    try:
        written, rejected = await _write_batch(
            table,
            spec,
            to_write,
            settings=settings,
            writer=writer,
        )
    except _WRITE_FAILURES as exc:
        # Nothing is known about the rows of the failed statements: give the
        # batch back and stop the table (the task re-raises, so Procrastinate
        # retries a transient failure and an operator sees the others).
        await _stop_table(session, table, batch, exc)
        raise

    # 7. Mark the outcome of the write phase.
    await mark_processed(session, written)
    for message, ids in rejected.items():
        run.count_skip(table, DataDiffSkipReasonEnum.invalid_payload, len(ids))
        await mark_skipped(
            session,
            ids,
            reason=DataDiffSkipReasonEnum.invalid_payload,
            error=message,
        )
    await session.commit()
    run.count_written(table, len(written))


async def _release_batch(
    session: AsyncSession,
    table: str,
    batch: list[ClaimedDiff],
    error: str,
) -> None:
    """Safety net: no row of a failed batch may stay leased.

    Nothing of the batch is durable yet, so the rollback comes first — what the
    batch wrote is undone with the marks, and the replay starts from a clean
    state instead of half applying it.

    A failure can leave the transaction aborted (a database error), and the
    rollback that repairs it can fail too — the database is then the thing that
    broke. The original exception must survive that: it carries the retry
    decision, while the rows left leased are recovered by the next claim.
    One WARNING per stopped table — so nothing is logged when the batch handler
    already released everything.
    """
    ids = [diff.id for diff in batch]
    try:
        await session.rollback()
        released = await release_processing(session, ids, error=error)
        if not released:
            return
        await session.commit()
    except Exception as release_error:
        with suppress(Exception):
            await session.rollback()
        logger.warning(
            "External data-diff could not release the batch of %s (%s row(s), "
            "lease recovery will pick it up): %s (release failed: %s)",
            table,
            len(ids),
            error,
            release_error,
        )
        return
    logger.warning(
        "External data-diff stopped on %s (%s row(s) released): %s",
        table,
        released,
        error,
    )


async def _stop_table(
    session: AsyncSession,
    table: str,
    batch: list[ClaimedDiff],
    error: Exception,
) -> None:
    """Give the rows of a stopped table back to the queue, with the reason.

    Nothing of the batch is durable — the decisions included — so every row of
    the batch goes back to ``pending``.

    The rollback is deliberate, not merely a repair: a row-level failure
    happened inside a ``SAVEPOINT`` and did *not* abort the transaction, but
    undoing the writes already sent with it is what makes the batch all or
    nothing. It is also what makes the marks writable again when the failure
    did abort it (a session in a "rollback required" state refuses every
    statement).

    None of it may fail the caller: this runs while the batch's own failure is
    propagating, and a release that raises would replace a retryable write
    error with a driver error the worker does not retry. The applier writes the
    rows and the queue in one database, so the release can hit the very outage
    it is repairing. The rows then keep their lease until
    ``reclaim_stale_processing`` gives them back, which happens before the next
    claim but only once the lease is older than
    ``data_diff_external_stale_processing_seconds`` (15 minutes by default). The
    retries apply the newer events of that table in the meantime, so the
    recovery replays those older payloads on top of them: ``drift_old_mismatch``
    is what reports that the batch it receives is no longer current.
    """
    try:
        await session.rollback()
        released = await release_processing(
            session, [diff.id for diff in batch], error=_shorten(error)
        )
        await session.commit()
    except Exception as release_error:
        with suppress(Exception):
            await session.rollback()
        logger.warning(
            "External data-diff could not release the batch of %s (%s row(s), "
            "lease recovery will pick it up): %s (release failed: %s)",
            table,
            len(batch),
            error,
            release_error,
        )
        return
    logger.warning(
        "External data-diff stopped on %s (%s row(s) back to pending): %s",
        table,
        released,
        error,
    )


async def _write_batch(
    table: str,
    spec: ExternalTableSpec,
    to_write: list[tuple[ClaimedDiff, ValidatedDiff, dict[str, Any] | None]],
    *,
    settings: RnbReferentielSettings,
    writer: ReferentielWriteRepository,
) -> tuple[list[int], dict[str, list[int]]]:
    """Send the writes of one batch, isolating the refusals row by row.

    Returns ``(written queue ids, refused queue ids by error message)``. The
    refused rows are the ones a *permanent, row-level* error rejected: they
    are isolated one request at a time to find which row is at fault.
    Anything else (transient, configuration, or our own request-level bug) is
    raised, because replaying a row alone cannot fix it.

    Requests are sent **one after the other**: a single
    :class:`~sqlalchemy.ext.asyncio.AsyncSession` cannot run two statements at
    once, and each request of a batch is cheap enough that the round trip a
    pool would save does not exist here anyway.
    """
    requests: list[_UpsertRequest | _DeleteRequest] = []
    delete_items = [
        (diff.id, parsed.key[spec.key_columns[0]])
        for diff, parsed, _ in to_write
        if parsed.is_delete
    ]
    for chunk in _chunks(delete_items, settings.data_diff_external_delete_chunk_size):
        requests.append(_DeleteRequest(items=tuple(chunk)))

    upsert_items = [
        (diff.id, _build_write_row(spec, parsed, current))
        for diff, parsed, current in to_write
        if not parsed.is_delete
    ]
    requests.extend(
        _upsert_requests(upsert_items, settings.data_diff_external_max_request_bytes)
    )
    if not requests:
        return [], {}

    async def _send(request: _UpsertRequest | _DeleteRequest) -> None:
        """Send one request, typed by the request itself."""
        if isinstance(request, _DeleteRequest):
            await request.send(writer, table, spec.key_columns[0])
        else:
            await request.send(writer, table)

    # One statement at a time: the session is shared. Only a *row-level*
    # refusal is collected: the batch is rolled back and replayed whole
    # anyway, so a transient or a configuration failure must abort the loop
    # instead of spending the statement budget of a doomed batch on the
    # statements that follow (each one waits out the same timeout). A
    # cancellation (worker shutdown) propagates for the same reason; nothing
    # is lost, the committed lease brings the rows back on the next run.
    refusals: list[ReferentielWriteError | None] = []
    for request in requests:
        try:
            await _send(request)
        except ReferentielWriteError as exc:
            if not _is_row_level(exc):
                raise
            refusals.append(exc)
        else:
            refusals.append(None)

    written: list[int] = []
    rejected: dict[str, list[int]] = {}
    for request, refusal in zip(requests, refusals, strict=True):
        if refusal is None:
            written.extend(request.ids)
            continue
        # The loop above only collected the row-level refusals: replaying the
        # rows of this statement one at a time names the offenders.
        if isinstance(request, _DeleteRequest):
            request_written, request_rejected = await _isolate_items(
                request.items,
                partial(request.send_item, writer, table, spec.key_columns[0]),
            )
        else:
            request_written, request_rejected = await _isolate_items(
                request.items, partial(request.send_item, writer, table)
            )
        written.extend(request_written)
        for message, ids in request_rejected.items():
            rejected.setdefault(message, []).extend(ids)
    return written, rejected


async def _isolate_items[T](
    items: tuple[tuple[int, T], ...],
    send: Callable[[T], Awaitable[None]],
) -> tuple[list[int], dict[str, list[int]]]:
    """Replay one item at a time to find which of them the server refuses.

    Returns the queue ids that went through and, per error message, the ones
    that were refused: the caller marks the latter ``invalid_payload``.
    """
    written: list[int] = []
    rejected: dict[str, list[int]] = {}
    for queue_id, item in items:
        try:
            await send(item)
        except ReferentielWriteError as exc:
            if not _is_row_level(exc):
                # A permanent failure that is not row-level (a request-level
                # bug of ours, a broken answer, the delete set-mismatch) says
                # nothing about *this* row: replaying it alone cannot fix it,
                # and marking the data team's event ``skipped`` would lose it
                # silently. Stop the table instead. (Transient and configuration
                # failures are not ``ReferentielWriteError`` at all — the three
                # write exceptions are siblings.)
                raise
            rejected.setdefault(_shorten(exc), []).append(queue_id)
        else:
            written.append(queue_id)
    return written, rejected


async def _has_pending_left(session: AsyncSession) -> bool:
    """Tell whether external rows are still pending (budget/cap/more to do)."""
    stmt = (
        select(DataDiff.id)
        .where(
            DataDiff.table_name.in_(EXTERNAL_TABLES),
            DataDiff.status == DataDiffStatusEnum.pending.value,
        )
        .limit(1)
    )
    return (await session.scalar(stmt)) is not None


__all__ = [
    "EXTERNAL_TABLES",
    "drain_external_diffs",
]
