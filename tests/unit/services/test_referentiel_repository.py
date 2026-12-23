"""Unit tests of the referentiel repository's failure handling.

A referentiel read has one infrastructure failure — ``ReferentielUnavailableError``
(503) — and it must not swallow a bug on the way. Each query also runs under
its own ``statement_timeout`` budget and inside a ``SAVEPOINT``, so a failed
read never aborts the caller's transaction.

The SQL semantics themselves are pinned against a real database in
``tests/integration/db/test_referentiel_repository.py``.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from shapely.geometry import Point as ShapelyPoint

from app.exceptions.referentiel import ReferentielUnavailableError
from app.services import referentiel_repository


#: The geometry the spatial queries are called with; only its presence matters
#: here (the SQL semantics are tested against PostGIS).
GEOM = ShapelyPoint(-0.1082, 47.2532).buffer(0.0005)


def session_double() -> AsyncMock:
    """An ``AsyncSession`` double with the attributes the repository reads.

    ``connection()`` answers the connection the savepoint of
    ``_statement_scope`` is taken on, and ``no_autoflush`` a usable context
    manager: a bare ``AsyncMock`` would silently skip both.
    """
    session = AsyncMock(name="session")
    savepoint = MagicMock()
    savepoint.__aenter__ = AsyncMock(return_value=None)
    savepoint.__aexit__ = AsyncMock(return_value=False)
    connection = MagicMock()
    connection.begin_nested = MagicMock(return_value=savepoint)
    session.connection = AsyncMock(return_value=connection)
    session.no_autoflush = MagicMock()
    return session


class TestTheErrorMapping:
    """The driver's failures surface as one retryable 503."""

    @pytest.mark.asyncio
    async def test_a_driver_error_becomes_a_503(self):
        """GIVEN a driver error on the query
        WHEN a referentiel read runs
        THEN it raises ReferentielUnavailableError (503), naming the
        operation."""
        from sqlalchemy.exc import OperationalError

        error = OperationalError("SELECT 1", {}, Exception("connection lost"))
        session = session_double()
        session.execute = AsyncMock(side_effect=error)

        with pytest.raises(ReferentielUnavailableError) as exc_info:
            await referentiel_repository.fetch_rnb_rows(session, ["RNB_A"])

        assert exc_info.value.status_code == 503
        assert exc_info.value.operation == "fetch_rnb"

    @pytest.mark.asyncio
    async def test_a_programming_error_is_not_dressed_as_unavailable(self):
        """GIVEN a programming error (a bug, not an outage)
        WHEN a referentiel read runs
        THEN the error surfaces as is, for a 500: a bug must not be
        reported as a retryable incident."""
        from sqlalchemy.exc import InvalidRequestError

        session = session_double()
        session.execute = AsyncMock(side_effect=InvalidRequestError("bad statement"))

        with pytest.raises(InvalidRequestError):
            await referentiel_repository.fetch_rnb_rows(session, ["RNB_A"])

    @pytest.mark.asyncio
    async def test_the_query_budget_is_set_and_restored(self):
        """GIVEN a session whose statement_timeout is 7 s
        WHEN a referentiel read runs under the 10 s budget
        THEN the budget is set around the query, and the previous value
        restored after it."""
        session = session_double()
        current = MagicMock()
        current.scalar_one.return_value = "7s"
        query = MagicMock()
        query.mappings.return_value = []
        session.execute = AsyncMock(
            side_effect=[current, MagicMock(), query, MagicMock()]
        )

        await referentiel_repository.fetch_rnb_rows(session, ["RNB_A"])

        statements = [str(call.args[0]) for call in session.execute.await_args_list]
        assert "current_setting" in statements[0]
        assert "set_config" in statements[1]
        assert statements[1].count("statement_timeout")
        assert session.execute.await_args_list[1].args[1] == {"timeout_ms": "10000"}
        assert statements[2] == str(referentiel_repository.FETCH_RNB)
        assert "set_config" in statements[3]
        # Restored to what the session had before, not to a hard-coded value.
        assert session.execute.await_args_list[3].args[1] == {"timeout_ms": "7s"}

    @pytest.mark.asyncio
    async def test_a_zero_budget_issues_no_extra_statement(self):
        """GIVEN a zero query budget (the bound is disabled)
        WHEN a referentiel read runs
        THEN it issues the query alone, with no bookkeeping statement."""
        session = session_double()
        result = MagicMock()
        result.mappings.return_value = []
        session.execute = AsyncMock(return_value=result)

        with patch(
            "app.services.referentiel_repository.query_timeout_ms", return_value=0
        ):
            await referentiel_repository.fetch_rnb_rows(session, ["RNB_A"])

        assert session.execute.await_count == 1

    @pytest.mark.asyncio
    async def test_a_failed_query_does_not_attempt_the_restore(self):
        """GIVEN a query that fails with a driver error
        WHEN a referentiel read runs
        THEN it raises the 503 and attempts no restore: the transaction
        is aborted, a restore statement could only fail."""
        from sqlalchemy.exc import OperationalError

        session = session_double()
        current = MagicMock()
        current.scalar_one.return_value = "7s"
        session.execute = AsyncMock(
            side_effect=[
                current,
                MagicMock(),
                OperationalError("SELECT 1", {}, Exception("cancelled")),
            ]
        )

        with pytest.raises(ReferentielUnavailableError):
            await referentiel_repository.fetch_rnb_rows(session, ["RNB_A"])

        # The two bookkeeping statements of the setup, then the failed query:
        # no doomed ``set_config`` restore after it.
        assert session.execute.await_count == 3

    @pytest.mark.asyncio
    async def test_a_query_always_runs_in_a_savepoint(self):
        """GIVEN a session and its connection
        WHEN a referentiel read runs
        THEN it takes a savepoint on the connection, and flushes nothing.

        The first statement of a request may be the one that fails, on a
        session that has not begun a transaction yet."""
        session = session_double()
        result = MagicMock()
        result.mappings.return_value = []
        session.execute = AsyncMock(return_value=result)

        await referentiel_repository.fetch_rnb_rows(session, ["RNB_A"])

        session.connection.assert_awaited_once_with()
        session.connection.return_value.begin_nested.assert_called_once_with()
        # On the connection, not on the session: ``Session.begin_nested()``
        # flushes the caller's pending writes first.
        session.no_autoflush.__enter__.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_a_pool_timeout_is_a_503_too(self):
        """GIVEN a pool timeout, which is not a DBAPIError
        WHEN a referentiel read runs
        THEN it is reported as the same 503."""
        from sqlalchemy.exc import TimeoutError as PoolTimeoutError

        session = session_double()
        session.execute = AsyncMock(side_effect=PoolTimeoutError("pool exhausted"))

        with pytest.raises(ReferentielUnavailableError):
            await referentiel_repository.fetch_addresses_around_rows(
                session, GEOM, 100, 10, None
            )

    def test_the_message_carries_no_sql_internals(self):
        """GIVEN an unavailable error raised for one operation
        WHEN its message is read
        THEN it names neither the operation nor the SQL."""
        error = ReferentielUnavailableError("addresses_around")

        assert "addresses_around" not in str(error)
        assert "SELECT" not in str(error)
