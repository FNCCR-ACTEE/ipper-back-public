"""SQL write path of the ``referentiel_*`` tables.

The external diff applier (:mod:`app.services.data_diff.external`) applies the
data team's events to the ``referentiel_rnb`` / ``referentiel_adresse`` /
``referentiel_parcelle`` tables of the main database: no second API to reach,
and the applier's batch and its ``data_diff`` marks ride **one transaction**.

This module is the write *port* of the applier, three operations on the session
the run already holds:

============================  ==========================================
applier call                  SQL
============================  ==========================================
``fetch_rows``                ``SELECT … WHERE pk = ANY(:keys)``
``upsert_rows``               ``INSERT … ON CONFLICT (pk) DO UPDATE
                              SET … = EXCLUDED.…``
``delete_rows``               ``DELETE … RETURNING pk``, the returned set
                              compared with the requested one
============================  ==========================================

Four properties of the port:

* **no chunking of the state read**: the state of a whole batch is one query;
* **statements are bounded before they arrive**: the applier groups rows and
  keys with ``data_diff_external_max_request_bytes`` and
  ``data_diff_external_delete_chunk_size``. What is left here is a hard limit
  rather than a knob: PostgreSQL accepts at most 65535 bind parameters per
  statement, so :meth:`ReferentielWriteRepository.upsert_rows` splits a group of
  rows under that ceiling whatever the batch size;
* **writes are not autocommitted**: the applier keeps its status marks and its
  rows in the batch's transaction;
* **geometries travel as hex EWKB** through
  ``ST_GeomFromEWKB(decode(:p, 'hex'))`` — the payload contract already emits
  that encoding, so there is no WKT round trip and no coordinate rounding. The
  state read hands geometries back as hex EWKB too, so the "already satisfied"
  comparison compares like with like.

Failures are mapped from **SQLSTATE**:

=============================  ==========================================
SQLSTATE                       exception
=============================  ==========================================
23502, 22001, 22023, 22P02,    ``ReferentielWriteError`` (permanent, *row
XX000                          level*: isolating the rows finds the
                               offender)
42P01, 42703, 42501            ``ReferentielWriteForbiddenError`` (table,
                               column or privilege: configuration, alert)
40001, 40P01, 57014, 55P03,    ``ReferentielWriteTransientError`` (retry):
57P01, 57P02, 57P03, 57P05,    a deadlock, a timeout, a lock held
25P03, 08xxx, 53xxx            elsewhere, a server that is going away,
                               restarting, closing an idle connection or
                               out of resources
every other                    ``ReferentielWriteError`` (permanent)
=============================  ==========================================

The split matters for the applier: a row-level code is the only one it may turn
into a ``skipped`` row, because marking the data team's events ``skipped`` on a
configuration failure would lose them silently. A failure with no SQLSTATE is
transient only when the driver reports it as a connection one
(``OperationalError``, ``InterfaceError``): it never reached a server. The pool
has a third such case, which is not a driver error at all: when no connection
could be lent within ``pool_timeout`` the statement was not even attempted, so
that is transient too.

Writes run inside a ``SAVEPOINT``: one refused row must not abort the batch's
transaction, otherwise the row-by-row isolation that finds the offender could
not replay the others. The session (and its transaction) belongs to the caller,
exactly like the read repository.
"""

from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager
from functools import lru_cache
import logging
from typing import Any

from sqlalchemy import Table, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import (
    DBAPIError,
    InterfaceError,
    OperationalError,
    PendingRollbackError,
    ResourceClosedError,
    TimeoutError as PoolTimeoutError,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import TextClause

from app.db.base import ReferentielBase
from app.exceptions.referentiel import (
    ReferentielWriteError,
    ReferentielWriteForbiddenError,
    ReferentielWriteTransientError,
)
from app.models.referentiel import (
    ReferentielAdresse,
    ReferentielParcelle,
    ReferentielRnb,
)
from app.schemas.data_diff.external_payload import (
    EXTERNAL_TABLE_SPECS,
    ExternalTableSpec,
)
from app.services.referentiel_repository import query_budget, query_timeout_ms


logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# SQLSTATE → applier action
# --------------------------------------------------------------------------- #

#: Row-level refusals: the *row* is at fault, and isolating it tells which one.
#: A ``22``-class code the list does not name is row-level too — see
#: :func:`classify_write_error` and the applier's ``_is_row_level``.
#: ``23502`` NOT NULL (the applier fills those columns from the current row, but
#: PostgreSQL validates them before the conflict), ``22001`` value too long,
#: ``22023`` invalid parameter value
#: (geometry type/SRID, and the undecodable hex ``decode`` refuses),
#: ``22P02`` invalid text representation (a text a scalar column cannot parse:
#: ``numero``, a boolean), ``XX000`` unparsable geometry at PostGIS level. Both
#: ``22P02`` and ``22023`` stay even though a bad hex payload measured on the
#: local server fails in ``decode`` (``22023``) or in ``ST_GeomFromEWKB``
#: (``XX000``): whichever step rejects an undecodable value, the row is what is
#: wrong, and stopping the whole table on it would park every later event behind
#: one bad value.
ROW_LEVEL_SQLSTATES = frozenset({"23502", "22001", "22023", "22P02", "XX000"})

#: The target itself is unusable — missing table or column, missing privilege.
#: No row is responsible, so rows must never be marked ``skipped``.
CONFIGURATION_SQLSTATES = frozenset({"42P01", "42703", "42501"})

#: Worth retrying: serialization failure, deadlock, statement timeout (the
#: budget of :func:`~app.services.referentiel_repository.query_budget`), a lock
#: that is held elsewhere right now (``55P03``), a server that is going away or
#: coming back (``57P01`` administrator shutdown, ``57P02`` crash shutdown,
#: ``57P03`` cannot connect now), and a connection the server or a pooler closed
#: for being idle (``57P05`` ``idle_session_timeout``, ``25P03``
#: ``idle_in_transaction_session_timeout``). All of them pass: they describe the
#: moment, not the data.
TRANSIENT_SQLSTATES = frozenset(
    {"40001", "40P01", "57014", "55P03", "57P01", "57P02", "57P03", "57P05", "25P03"}
)

#: SQLSTATE *classes* that only ever mean "not now": connection exception
#: (``08000``, ``08003``, ``08006``…) and insufficient resources (``53100``
#: disk full, ``53200`` out of memory, ``53300`` too many connections).
TRANSIENT_SQLSTATE_CLASSES = ("08", "53")

#: The wire protocol counts bind parameters in a 16-bit field: `65535` works,
#: `65536` is refused by psycopg *client-side*, with an ``OperationalError``
#: carrying no SQLSTATE at all — which reads as a connection failure and would
#: be retried forever. The upsert binds one parameter per column and row, so the
#: number of rows a statement may carry follows the column count
#: (``MAX_BIND_PARAMETERS // len(columns)``); the value below is a round number
#: under the ceiling rather than a tuning knob.
MAX_BIND_PARAMETERS = 60_000

#: The external tables, by physical name. The models are imported for their
#: metadata as much as for this tuple: declaring them here is what guarantees
#: the metadata holds them when this module is the first one imported.
_REFERENTIEL_TABLES = (
    ReferentielRnb.__tablename__,
    ReferentielAdresse.__tablename__,
    ReferentielParcelle.__tablename__,
)

#: Physical table → declared shape (types, array columns). Statements are built
#: from the models rather than from a hand-written column list that could
#: drift; ``alembic check`` keeps the models and the database in sync.
_TABLE_MODELS: dict[str, Table] = {
    name: ReferentielBase.metadata.tables[name] for name in _REFERENTIEL_TABLES
}


# --------------------------------------------------------------------------- #
# Error mapping
# --------------------------------------------------------------------------- #


def sqlstate_of(error: BaseException) -> str | None:
    """The PostgreSQL SQLSTATE of a driver error, when it carries one.

    The drivers expose it under different names (``sqlstate`` on psycopg 3,
    ``pgcode`` on psycopg 2 and on SQLAlchemy's asyncpg adapter), sometimes on
    a wrapped exception: both are inspected. A connection failure that never
    reached a server has no SQLSTATE at all, which the mapping treats apart.
    """
    for candidate in (error, *getattr(error, "args", ())):
        state = getattr(candidate, "sqlstate", None) or getattr(
            candidate, "pgcode", None
        )
        if isinstance(state, str) and len(state) == 5:
            return state
    return None


def classify_write_error(error: BaseException, *, operation: str) -> Exception:
    """Map a driver failure to the write exception the applier reacts to.

    See the module docstring for the table. ``error`` is the statement failure
    (the SQLAlchemy ``DBAPIError``, or anything carrying a SQLSTATE); the
    returned exception is one of the three write errors, with the SQLSTATE kept
    in ``code`` so the applier's row-level isolation recognises it.
    """
    orig = getattr(error, "orig", error)
    state = sqlstate_of(orig) or sqlstate_of(error)
    detail = f"{type(orig).__name__}: {orig}"
    message = (
        f"{operation} failed ({state}): {detail}"
        if state
        else f"{operation} failed: {detail}"
    )

    if state in CONFIGURATION_SQLSTATES:
        return ReferentielWriteForbiddenError(message, code=state)
    if state in ROW_LEVEL_SQLSTATES:
        return ReferentielWriteError(message, code=state)
    if state in TRANSIENT_SQLSTATES or (
        state is not None and state[:2] in TRANSIENT_SQLSTATE_CLASSES
    ):
        return ReferentielWriteTransientError(message, code=state)
    if state is None and _is_connection_error(error, orig):
        # The statement never reached a server (lost connection, broken
        # socket): the same situation as ``08xxx``, never the data team's row.
        return ReferentielWriteTransientError(message)
    # Anything else is permanent: replaying it cannot help.
    return ReferentielWriteError(message, code=state)


def _is_connection_error(*candidates: BaseException) -> bool:
    """Whether a stateless failure is a connectivity one.

    SQLAlchemy wraps a lost connection, an unreachable host or a broken socket
    in ``OperationalError``/``InterfaceError`` (the driver error is then
    ``.orig``). Anything else without a SQLSTATE is treated as permanent.
    """
    return any(
        isinstance(candidate, (OperationalError, InterfaceError))
        for candidate in candidates
    )


# --------------------------------------------------------------------------- #
# Statement construction
# --------------------------------------------------------------------------- #


def spec_for(table: str) -> ExternalTableSpec:
    """The external spec of ``table`` (the data team's name), or a loud failure.

    The applier speaks the data team's table names — ``data_diff.table_name``
    is their vocabulary — and the physical layout is a property of the target,
    resolved here through ``physical_table``. An unknown name is a caller bug,
    not a data problem: a ``ValueError`` is never dressed as a write error.
    """
    try:
        return EXTERNAL_TABLE_SPECS[table]
    except KeyError as exc:
        raise ValueError(f"Unknown external table: {table!r}") from exc


def _model_of(spec: ExternalTableSpec) -> Table:
    """The declared shape of the physical table (types, array columns)."""
    try:
        return _TABLE_MODELS[spec.physical_table]
    except KeyError as exc:  # pragma: no cover - pinned by a unit test
        raise ValueError(
            f"No model declares the physical table {spec.physical_table!r}"
        ) from exc


def _checked_columns(
    spec: ExternalTableSpec, key_columns: Sequence[str], columns: Sequence[str]
) -> tuple[str, ...]:
    """Refuse a column the table does not declare, before building SQL.

    Identifiers only ever come from the frozen spec, but a filter that silently
    ignored an unknown column would look like "no row matched".
    """
    declared = set(spec.key_columns) | set(spec.writable_columns)
    unknown = sorted({*key_columns, *columns} - declared)
    if unknown:
        raise ValueError(
            f"Column(s) {', '.join(unknown)} are not declared by {spec.physical_table}"
        )
    return tuple(dict.fromkeys(columns))


def single_key_column(key_columns: tuple[str, ...]) -> str:
    """The single key column of a referentiels table, or a loud failure.

    The three external tables have a one-column primary key; a composite one
    would need a different ``WHERE``/conflict shape, which nothing in the
    contract produces.
    """
    if len(key_columns) != 1:
        raise ValueError(
            "Expected a single-column primary key, got "
            f"{key_columns!r} (composite keys are out of the write port)"
        )
    return key_columns[0]


def _value_expression(
    column: str, parameter: str, spec: ExternalTableSpec, model: Table
) -> str:
    """The SQL expression writing one value of a row.

    Geometries are decoded from the payload's hex EWKB by the server
    (``ST_GeomFromEWKB``), arrays are cast to their element type (a list
    parameter has no type PostgreSQL could infer inside ``VALUES``), and every
    other column is a plain parameter: PostgreSQL then takes the type, and
    therefore the length limit, from the target column — a cast to
    ``varchar(30)`` would silently truncate instead of raising ``22001``.
    """
    if column in spec.geometry_columns:
        return f"ST_GeomFromEWKB(decode(:{parameter}, 'hex'))"
    column_type = model.c[column].type
    if isinstance(column_type, ARRAY):
        return f"CAST(:{parameter} AS {column_type.item_type.compile()}[])"
    return f":{parameter}"


@lru_cache(maxsize=64)
def _select_statement(
    table: str, key_columns: tuple[str, ...], columns: tuple[str, ...]
) -> TextClause:
    """``SELECT`` the current state of a key set (one statement per shape)."""
    spec = spec_for(table)
    # the key always comes back: it is what the applier indexes the answer by
    selected = _checked_columns(spec, key_columns, (*key_columns, *columns))
    key_column = single_key_column(key_columns)
    projections = ", ".join(
        f"encode(ST_AsEWKB({column}), 'hex') AS {column}"
        if column in spec.geometry_columns
        else column
        for column in selected
    )
    return text(
        f"SELECT {projections} FROM {spec.physical_table} "
        f"WHERE {key_column} = ANY(CAST(:keys AS text[]))"
    )


@lru_cache(maxsize=64)
def _upsert_template(table: str, columns: tuple[str, ...]) -> str:
    """``INSERT … ON CONFLICT DO UPDATE`` of a group of identical rows.

    The statement is a template: the ``VALUES`` tuple is repeated once per row
    at execution time (``{values}``), because the number of rows is only known
    then. Only the *written* columns are updated — a column absent from the
    payload keeps its current value, which is the whole point of a partial
    patch — and the conflict target is the primary key.
    """
    spec = spec_for(table)
    selected = _checked_columns(spec, spec.key_columns, columns)
    updates = [column for column in selected if column not in spec.key_columns]
    conflict = (
        "DO UPDATE SET "
        + ", ".join(f"{column} = EXCLUDED.{column}" for column in updates)
        if updates
        else "DO NOTHING"
    )
    return (
        f"INSERT INTO {spec.physical_table} ({', '.join(selected)}) "
        f"VALUES {{values}} "
        f"ON CONFLICT ({', '.join(spec.key_columns)}) {conflict}"
    )


def _values_clause(
    table: str, columns: Sequence[str], rows: Sequence[Mapping[str, Any]]
) -> tuple[str, dict[str, Any]]:
    """The ``VALUES`` clause of an upsert, and the parameters it binds.

    One tuple per row, with the parameters named ``v{row}_{column}``: the
    statement template is cached per column set, so the number of rows is only
    known here.
    """
    spec = spec_for(table)
    model = _model_of(spec)
    groups: list[str] = []
    parameters: dict[str, Any] = {}
    for index, row in enumerate(rows):
        groups.append(
            "("
            + ", ".join(
                _value_expression(column, f"v{index}_{column}", spec, model)
                for column in columns
            )
            + ")"
        )
        parameters.update({f"v{index}_{column}": row[column] for column in columns})
    return ", ".join(groups), parameters


@lru_cache(maxsize=8)
def _delete_statement(table: str, key_column: str) -> TextClause:
    """``DELETE … RETURNING``: the caller compares what was actually removed."""
    spec = spec_for(table)
    single_key_column((key_column,))
    return text(
        f"DELETE FROM {spec.physical_table} "
        f"WHERE {key_column} = ANY(CAST(:keys AS text[])) "
        f"RETURNING {key_column}"
    )


def _key_values(keys: Sequence[tuple[Any, ...]]) -> list[str]:
    """Extract the key value of each single-column key tuple."""
    values: list[str] = []
    for key in keys:
        if not isinstance(key, tuple) or len(key) != 1:
            raise TypeError(f"Expected a single-column key tuple, got {key!r}")
        if not isinstance(key[0], str):
            raise TypeError(f"Expected a string key, got {key[0]!r}")
        values.append(key[0])
    return values


# --------------------------------------------------------------------------- #
# The port
# --------------------------------------------------------------------------- #


class ReferentielWriteRepository:
    """Read and write the merged ``referentiel_*`` tables through SQL.

    One instance wraps one caller-owned :class:`AsyncSession`: the applier's
    status marks and its rows share it, so a batch is applied entirely or not
    at all.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def fetch_rows(
        self,
        table: str,
        key_columns: tuple[str, ...],
        keys: list[tuple[Any, ...]],
        columns: tuple[str, ...],
    ) -> dict[tuple[Any, ...], dict[str, Any]]:
        """The current state of ``keys``, indexed by key tuple.

        One query, whatever the number of keys. Geometries come back as hex
        EWKB — the encoding the payload uses, so the applier compares like with
        like — and an absent key simply does not appear: "the row does not
        exist" is never an error.
        """
        spec = spec_for(table)
        single_key_column(key_columns)
        values = _key_values(keys)
        if not values:
            return {}
        rows = await self._execute(
            _select_statement(table, tuple(key_columns), tuple(columns)),
            {"keys": sorted(set(values))},
            operation=f"select {spec.physical_table}",
            savepoint=False,
        )
        return {tuple(row[column] for column in key_columns): row for row in rows}

    async def upsert_rows(self, table: str, rows: list[dict[str, Any]]) -> None:
        """Insert or update ``rows`` (``ON CONFLICT (pk) DO UPDATE``).

        ``rows`` is one group of identical column sets, as the applier builds
        it: one statement, one savepoint, so a row-level refusal leaves the
        batch's transaction usable for the isolation pass.

        The group is split when it would cross the bind-parameter ceiling of the
        protocol, because a batch size is an operator's setting while the
        ceiling is PostgreSQL's: each statement then gets its own savepoint, so
        a refusal in one of them still isolates row by row, and all of them stay
        in the batch's transaction.
        """
        if not rows:
            return
        spec = spec_for(table)
        columns = _common_columns(rows)
        _checked_columns(spec, spec.key_columns, columns)
        rows_per_statement = max(1, MAX_BIND_PARAMETERS // len(columns))
        for start in range(0, len(rows), rows_per_statement):
            values, parameters = _values_clause(
                table, columns, rows[start : start + rows_per_statement]
            )
            await self._execute(
                text(_upsert_template(table, columns).format(values=values)),
                parameters,
                operation=f"upsert {spec.physical_table}",
                savepoint=True,
            )

    async def delete_rows(self, table: str, key_column: str, keys: list[str]) -> None:
        """Delete ``keys``, and prove that no other row was removed.

        The check is in the answer: the statement returns the keys it removed,
        and a key that was *not* asked for is worth stopping the table for,
        belt and braces: the statement filters on the requested keys alone
        (``CAST(:keys AS text[])`` against a text primary key), so it cannot
        return a key nobody asked for — the guard is there in case that filter
        ever stops being that simple.

        A key that vanished between the state read and the delete is not that:
        the target state — the row is absent — already holds. Failing there
        would roll the whole batch back, stop the run and fail the job for a
        concurrent reload or an operator's cleanup that did what the event
        asked for.
        """
        single_key_column((key_column,))
        values = sorted(set(_key_values([(key,) for key in keys])))
        if not values:
            return
        spec = spec_for(table)
        removed = await self._execute(
            _delete_statement(table, key_column),
            {"keys": values},
            operation=f"delete {spec.physical_table}",
            savepoint=True,
        )
        deleted = {row[key_column] for row in removed}
        unexpected = sorted(deleted - set(values))
        if unexpected:
            raise ReferentielWriteError(
                f"delete {spec.physical_table} removed {len(deleted)} row(s) "
                f"for {len(values)} requested key(s), unexpected "
                f"{unexpected[:5]}"
            )
        missing = sorted(set(values) - deleted)
        if missing:
            logger.debug(
                "delete %s: %s requested key(s) were already gone",
                spec.physical_table,
                len(missing),
            )

    async def _execute(
        self,
        statement: TextClause,
        params: Mapping[str, Any],
        *,
        operation: str,
        savepoint: bool,
    ) -> list[dict[str, Any]]:
        """Run one statement, mapping every driver failure.

        ``savepoint`` protects the batch's transaction from a row-level refusal
        (the applier then isolates the rows one by one, each in its own
        savepoint); the state read does not need one — a failed ``SELECT``
        aborts the batch anyway, and the applier gives the whole batch back.
        """
        try:
            async with _statement_scope(self._session, savepoint):
                async with query_budget(self._session, query_timeout_ms()):
                    result = await self._session.execute(statement, dict(params))
                    try:
                        return [dict(row) for row in result.mappings()]
                    except ResourceClosedError:
                        # an upsert returns nothing: only the deletes carry a
                        # ``RETURNING`` the caller inspects
                        return []
        except DBAPIError as exc:
            logger.debug(
                "Referentiel write '%s' failed: %s", operation, exc, exc_info=True
            )
            raise classify_write_error(exc, operation=operation) from exc
        except PoolTimeoutError as exc:
            # No connection could be lent within ``pool_timeout``: the
            # statement was never attempted, so it is the same situation as a
            # lost connection — the caller retries, and the pool drains.
            logger.debug(
                "Referentiel write '%s' found no pooled connection: %s",
                operation,
                exc,
            )
            raise ReferentielWriteTransientError(
                f"{operation} failed: no connection available in the pool"
            ) from exc
        except PendingRollbackError as exc:
            # The session is unusable until the caller rolls back — which is
            # exactly what the applier does on a transient failure. Letting it
            # escape would leave the rows leased until the 15-minute recovery.
            logger.debug("Referentiel write '%s': session needs a rollback", operation)
            raise ReferentielWriteTransientError(
                f"{operation} failed: the session must be rolled back first"
            ) from exc


@asynccontextmanager
async def _statement_scope(session: AsyncSession, savepoint: bool):
    """Run one statement inside a ``SAVEPOINT``, or in the plain transaction."""
    if not savepoint:
        yield
        return
    async with session.begin_nested():
        yield


def _common_columns(rows: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """The shared column set of a group of rows, or a loud failure.

    The applier groups its rows by identical column set, so a heterogeneous
    list is a caller bug — and a silent one if it went through: the missing
    columns would be written as NULL.
    """
    first = frozenset(rows[0])
    for row in rows:
        if frozenset(row) != first:
            raise ValueError(
                "Rows of one upsert must carry the same columns, got "
                f"{sorted(first)} and {sorted(row)}"
            )
    return tuple(sorted(first))


__all__ = [
    "CONFIGURATION_SQLSTATES",
    "MAX_BIND_PARAMETERS",
    "ROW_LEVEL_SQLSTATES",
    "TRANSIENT_SQLSTATES",
    "TRANSIENT_SQLSTATE_CLASSES",
    "ReferentielWriteRepository",
    "classify_write_error",
    "single_key_column",
    "spec_for",
    "sqlstate_of",
]
