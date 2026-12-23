"""Unit tests of the SQL write port's decisions (no database).

Three things are pinned here without a connection:

- the **SQLSTATE → exception** table, which is what selects the applier's
  recovery (isolate the row / retry / alert) — the one place where a mistake
  silently loses data the data team sent;
- what a statement looks like: the conflict target, that only the written
  columns are updated, that geometries are decoded from hex EWKB and that array
  columns are cast (a list parameter inside ``VALUES`` has no inferable type);
- the consistency between an ``ExternalTableSpec`` and the model that declares
  the merged table, so a renamed table cannot pass unnoticed.

The SQL *semantics* (does the upsert converge the row, does the delete prove
what it removed) live in
``tests/integration/db/test_referentiel_write_repository.py``: they need a
server.
"""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import OperationalError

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
from app.schemas.data_diff.external_payload import EXTERNAL_TABLE_SPECS
from app.services import referentiel_write_repository as module
from app.services.referentiel_write_repository import (
    _common_columns,
    _delete_statement,
    _key_values,
    _select_statement,
    _upsert_template,
    _values_clause,
    classify_write_error,
    single_key_column,
    spec_for,
    sqlstate_of,
)


ADRESSE_KEY = "01004_0650_00029"


def _driver_error(sqlstate: str | None, *, pgcode: str | None = None):
    """A driver exception, whichever attribute the driver exposes."""
    error = Exception("injected")
    error.sqlstate = sqlstate
    error.pgcode = pgcode
    return error


class TestSqlstate:
    def test_psycopg_exposes_sqlstate(self):
        """GIVEN a driver error exposing a sqlstate
        WHEN that code is read
        THEN it is returned as is."""
        assert sqlstate_of(_driver_error("23502")) == "23502"

    def test_the_asyncpg_adapter_exposes_pgcode(self):
        """GIVEN a driver error exposing only a pgcode
        WHEN that code is read
        THEN it is returned."""
        assert sqlstate_of(_driver_error(None, pgcode="42P01")) == "42P01"

    def test_a_wrapped_error_is_unwrapped(self):
        """GIVEN a driver error chained in another exception's args
        WHEN that code is read
        THEN the inner code is returned.

        SQLAlchemy chains the driver error in ``args``."""

        class WrapperError(Exception):
            def __init__(self, orig):
                super().__init__(orig)
                self.orig = orig

        assert sqlstate_of(WrapperError(_driver_error("22023"))) == "22023"

    def test_a_connection_failure_has_no_sqlstate(self):
        """GIVEN a driver error carrying no code at all
        WHEN that code is read
        THEN the answer is None."""
        error = _driver_error(None)
        assert sqlstate_of(error) is None

    def test_a_non_five_character_code_is_not_a_sqlstate(self):
        """GIVEN a code longer than the five characters of a SQLSTATE
        WHEN it is read
        THEN it is not a SQLSTATE, and the answer is None."""
        assert sqlstate_of(_driver_error("PGRST102")) is None


class TestErrorMapping:
    """The SQLSTATE → exception table, row by row."""

    @pytest.mark.parametrize(
        "sqlstate",
        ["23502", "22001", "22023", "22P02", "XX000"],
    )
    def test_row_level_states_are_permanent_and_isolable(self, sqlstate):
        """GIVEN a row-level SQLSTATE
        WHEN the driver error carrying it is classified
        THEN it is a permanent write error, keeping the state."""
        error = classify_write_error(_driver_error(sqlstate), operation="upsert")

        assert type(error) is ReferentielWriteError
        assert error.code == sqlstate

    @pytest.mark.parametrize("sqlstate", ["42P01", "42703", "42501"])
    def test_configuration_states_stop_the_table(self, sqlstate):
        """GIVEN a configuration SQLSTATE
        WHEN the driver error carrying it is classified for a select
        THEN it is the forbidden error, keeping the state."""
        error = classify_write_error(_driver_error(sqlstate), operation="select")

        assert isinstance(error, ReferentielWriteForbiddenError)
        assert error.code == sqlstate

    @pytest.mark.parametrize(
        "sqlstate",
        [
            # deadlock, serialization, statement timeout
            "40001",
            "40P01",
            "57014",
            # a lock held elsewhere, a server going away or coming back,
            # an idle connection closed under us
            "55P03",
            "57P01",
            "57P02",
            "57P03",
            "57P05",
            "25P03",
            # connection exception and insufficient resources classes
            "08000",
            "08006",
            "08003",
            "53100",
            "53200",
            "53300",
        ],
    )
    def test_transient_states_are_retried(self, sqlstate):
        """GIVEN a transient SQLSTATE: a deadlock, a timeout, a server going away
        WHEN the driver error carrying it is classified
        THEN it is the transient error, keeping the state."""
        error = classify_write_error(_driver_error(sqlstate), operation="upsert")

        assert isinstance(error, ReferentielWriteTransientError)
        assert error.code == sqlstate

    @pytest.mark.parametrize("sqlstate", ["57P01", "57P03", "53300"])
    def test_a_server_outage_carried_by_an_operational_error_is_retried(self, sqlstate):
        """GIVEN a server-outage SQLSTATE carried by an OperationalError
        WHEN it is classified
        THEN it is the transient error, keeping the state.

        The driver reports these *with* a SQLSTATE: the class must win. A restart,
        a recovery or an exhausted server is not a bad row, and failing the job on
        it loses the batch until an operator looks."""
        error = classify_write_error(
            OperationalError("SELECT 1", {}, _driver_error(sqlstate)),
            operation="upsert",
        )

        assert isinstance(error, ReferentielWriteTransientError)
        assert error.code == sqlstate

    def test_an_unknown_state_is_permanent(self):
        """GIVEN a state no table of the classifier names
        WHEN the driver error carrying it is classified
        THEN it is a permanent write error.

        Replaying a statement that is not understood cannot help."""
        error = classify_write_error(_driver_error("23514"), operation="upsert")

        assert type(error) is ReferentielWriteError
        assert error.code == "23514"

    def test_a_stateless_connection_error_is_transient(self):
        """GIVEN an OperationalError with no SQLSTATE, a lost connection
        WHEN it is classified
        THEN it is the transient error, with no state."""
        error = classify_write_error(
            OperationalError("SELECT 1", {}, Exception("connection lost")),
            operation="select",
        )

        assert isinstance(error, ReferentielWriteTransientError)
        assert error.code is None

    def test_a_stateless_unknown_error_is_permanent(self):
        """GIVEN an error that is not a driver error
        WHEN it is classified
        THEN it is a permanent write error, with no state.

        A bug of ours must not be dressed as an incident worth retrying."""
        error = classify_write_error(ValueError("bad statement"), operation="select")

        assert type(error) is ReferentielWriteError
        assert error.code is None

    def test_the_message_names_the_operation_and_the_state(self):
        """GIVEN a driver error classified for one operation
        WHEN its message is read
        THEN it names that operation and the SQLSTATE."""
        error = classify_write_error(
            _driver_error("23502"), operation="upsert referentiel_adresse"
        )

        assert "upsert referentiel_adresse" in str(error)
        assert "23502" in str(error)


class TestSpecsAndModels:
    def test_every_spec_maps_onto_a_declared_model(self):
        """GIVEN the external table specs
        WHEN each of their physical tables is looked up among the models
        THEN every spec has one, named referentiel_<table>."""
        models = {
            model.__tablename__: model
            for model in (ReferentielRnb, ReferentielAdresse, ReferentielParcelle)
        }
        for table, spec in EXTERNAL_TABLE_SPECS.items():
            assert spec.physical_table in models, table
            assert spec.physical_table == f"referentiel_{table}"

    def test_an_unknown_table_is_a_loud_failure(self):
        """GIVEN a table name the specs do not know
        WHEN its spec is asked for
        THEN it raises ValueError naming it."""
        with pytest.raises(ValueError, match="inconnue"):
            spec_for("inconnue")

    def test_a_composite_key_is_out_of_the_port(self):
        """GIVEN a two-column key
        WHEN its single key column is resolved
        THEN it raises ValueError."""
        with pytest.raises(ValueError, match="single-column"):
            single_key_column(("cle_interop_ban", "numero"))

    def test_a_key_must_be_a_string(self):
        """GIVEN a key value that is not a string
        WHEN the key values are built
        THEN it raises TypeError."""
        with pytest.raises(TypeError):
            _key_values([(1,)])

    def test_a_key_must_be_a_single_column_tuple(self):
        """GIVEN a key tuple holding two values
        WHEN the key values are built
        THEN it raises TypeError."""
        with pytest.raises(TypeError):
            _key_values([(ADRESSE_KEY, ADRESSE_KEY)])


class TestStatements:
    def test_the_select_returns_the_key_and_hex_geometries(self):
        """GIVEN the adresse table and two columns of it
        WHEN the select statement is built
        THEN it selects that key beside the hex-encoded geometry, filtered on a
        key array."""
        sql = str(
            _select_statement("adresse", ("cle_interop_ban",), ("numero", "position"))
        )

        assert "FROM referentiel_adresse" in sql
        assert "cle_interop_ban, numero," in sql
        assert "encode(ST_AsEWKB(position), 'hex') AS position" in sql
        assert "WHERE cle_interop_ban = ANY(CAST(:keys AS text[]))" in sql

    def test_an_undeclared_column_is_refused(self):
        """GIVEN a column the adresse spec does not declare
        WHEN the select statement is built with it
        THEN it raises ValueError naming it."""
        with pytest.raises(ValueError, match="nope"):
            _select_statement("adresse", ("cle_interop_ban",), ("nope",))

    def test_the_upsert_conflicts_on_the_key_and_updates_only_what_it_writes(self):
        """GIVEN three written columns
        WHEN the upsert template is built
        THEN it conflicts on the key and only the other written columns land in the
        SET list."""
        template = _upsert_template(
            "adresse", ("cle_interop_ban", "numero", "position")
        )

        assert template.startswith(
            "INSERT INTO referentiel_adresse (cle_interop_ban, numero, position)"
        )
        assert "VALUES {values}" in template
        assert "ON CONFLICT (cle_interop_ban)" in template
        assert "DO UPDATE SET numero = EXCLUDED.numero" in template
        # the key is never in the SET list
        assert "cle_interop_ban = EXCLUDED" not in template

    def test_the_upsert_decodes_geometries_and_casts_arrays(self):
        """GIVEN two rnb rows carrying geometries and an address array
        WHEN the values clause is built
        THEN the geometries are decoded from hex, the array is cast, and each row
        gets its own set of parameters.

        The values clause is where the per-column SQL is built."""
        values, parameters = _values_clause(
            "rnb",
            ("rnb_id", "cle_interop_ban", "emprise", "position"),
            [
                {
                    "rnb_id": "A",
                    "cle_interop_ban": ["a", "b"],
                    "emprise": None,
                    "position": "00",
                },
                {
                    "rnb_id": "B",
                    "cle_interop_ban": [],
                    "emprise": "01",
                    "position": "02",
                },
            ],
        )

        assert "ST_GeomFromEWKB(decode(:v0_emprise, 'hex'))" in values
        assert "ST_GeomFromEWKB(decode(:v1_position, 'hex'))" in values
        assert "CAST(:v0_cle_interop_ban AS TEXT[])" in values
        assert values.count("(") >= 2  # one tuple per row
        assert parameters == {
            "v0_rnb_id": "A",
            "v0_cle_interop_ban": ["a", "b"],
            "v0_emprise": None,
            "v0_position": "00",
            "v1_rnb_id": "B",
            "v1_cle_interop_ban": [],
            "v1_emprise": "01",
            "v1_position": "02",
        }

    def test_a_key_only_row_does_nothing_on_conflict(self):
        """GIVEN a row carrying only the key
        WHEN the upsert template is built
        THEN it ends with ``ON CONFLICT DO NOTHING``.

        Nothing to update, and the statement must still be valid SQL."""
        template = _upsert_template("adresse", ("cle_interop_ban",))

        assert template.endswith("ON CONFLICT (cle_interop_ban) DO NOTHING")

    def test_the_delete_returns_the_keys_it_removed(self):
        """GIVEN the parcelle table and its key column
        WHEN the delete statement is built
        THEN it returns the keys it removed."""
        sql = str(_delete_statement("parcelle", "reference_cadastrale"))

        assert "DELETE FROM referentiel_parcelle" in sql
        assert "RETURNING reference_cadastrale" in sql

    def test_the_statements_are_cached_per_shape(self):
        """GIVEN the same statement asked for twice
        WHEN both are built
        THEN the second call answers the very first object."""
        first = _select_statement("adresse", ("cle_interop_ban",), ("numero",))
        second = _select_statement("adresse", ("cle_interop_ban",), ("numero",))

        assert first is second


class TestRowGroups:
    def test_the_common_column_set_is_sorted_and_unique(self):
        """GIVEN two rows holding the same columns in another order
        WHEN their common column set is computed
        THEN it is sorted and unique."""
        rows = [
            {"cle_interop_ban": "a", "numero": 1},
            {"numero": 2, "cle_interop_ban": "b"},
        ]

        assert _common_columns(rows) == ("cle_interop_ban", "numero")

    def test_heterogeneous_rows_are_refused(self):
        """GIVEN two rows with different column sets
        WHEN their common column set is computed
        THEN it raises ValueError."""
        with pytest.raises(ValueError, match="same columns"):
            _common_columns(
                [
                    {"cle_interop_ban": "a", "numero": 1},
                    {"cle_interop_ban": "b", "nom_voie": "Rue"},
                ]
            )


class TestThePortContract:
    def test_the_writer_exposes_the_applier_port(self):
        """GIVEN the SQL repository
        WHEN the port is inspected
        THEN it exposes exactly the three operations of the applier.

        Nothing to open or close: the session (and its pool) belongs to the
        caller."""
        from app.services.referentiel_write_repository import (
            ReferentielWriteRepository,
        )

        for name in ("fetch_rows", "upsert_rows", "delete_rows"):
            assert hasattr(ReferentielWriteRepository, name)
        # The session belongs to the caller: the port has nothing to close.
        assert not hasattr(ReferentielWriteRepository, "aclose")


class TestTheStatementFailures:
    """Failures raised before a statement ever reaches the server."""

    @pytest.fixture
    def repository_without_budget(self, monkeypatch):
        """A port whose statement budget is a no-op, so the fake session is
        asked for the statement itself and not for ``statement_timeout``."""
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def no_budget(session, timeout_ms):
            yield

        def build(error: Exception):
            monkeypatch.setattr(module, "query_budget", no_budget)
            session = AsyncMock()
            session.execute = AsyncMock(side_effect=error)
            return module.ReferentielWriteRepository(session)

        return build

    @pytest.mark.asyncio
    async def test_a_session_that_needs_a_rollback_is_a_transient_failure(
        self, repository_without_budget
    ):
        """GIVEN a session that answers ``PendingRollbackError``
        WHEN a statement goes through the port
        THEN it is raised as transient, so the applier rolls the batch back and
        retries instead of leaving its rows leased until the 15-minute recovery."""
        from sqlalchemy.exc import PendingRollbackError

        repository = repository_without_budget(
            PendingRollbackError("this session needs a rollback")
        )

        with pytest.raises(ReferentielWriteTransientError):
            await repository.fetch_rows(
                "adresse", ("cle_interop_ban",), [(ADRESSE_KEY,)], ("numero",)
            )


def test_the_module_exports_its_error_codes():
    """GIVEN the write repository module
    WHEN its three SQLSTATE tables and its exports are read
    THEN they hold the documented states and classes, and the constants the
    statements use are exported."""
    assert module.ROW_LEVEL_SQLSTATES == frozenset(
        {"23502", "22001", "22023", "22P02", "XX000"}
    )
    assert module.CONFIGURATION_SQLSTATES == frozenset({"42P01", "42703", "42501"})
    assert module.TRANSIENT_SQLSTATES == frozenset(
        {
            "40001",
            "40P01",
            "57014",
            "55P03",
            "57P01",
            "57P02",
            "57P03",
            "57P05",
            "25P03",
        }
    )
    assert module.TRANSIENT_SQLSTATE_CLASSES == ("08", "53")
    # the curated list follows the constants: a new one has to be added there
    assert {"MAX_BIND_PARAMETERS", "TRANSIENT_SQLSTATE_CLASSES"} <= set(module.__all__)


class TestTheTwoErrorTablesAgree:
    """The classifier's sets and the applier's isolation set must line up.

    The applier decides whether to isolate a row from ``error.code`` and its own
    ``_ROW_LEVEL_ERROR_CODES``; the repository decides which exception to raise
    from its SQLSTATE sets. They live in two modules, so this is the one place
    that catches "the code was added to the wrong table" — the edit whose
    consequence is a stopped table (or, worse, silently skipped data).
    """

    def test_every_row_level_state_is_isolable_by_the_applier(self):
        """GIVEN the row-level states of the repository
        WHEN they are compared with the codes the applier isolates
        THEN every one of them is isolable there."""
        from app.services.data_diff.external import _ROW_LEVEL_ERROR_CODES

        assert module.ROW_LEVEL_SQLSTATES <= _ROW_LEVEL_ERROR_CODES

    def test_a_state_is_never_in_two_tables(self):
        """GIVEN the three SQLSTATE tables
        WHEN any two of them are intersected
        THEN no state appears in both."""
        row_level = module.ROW_LEVEL_SQLSTATES
        assert not row_level & module.CONFIGURATION_SQLSTATES
        assert not row_level & module.TRANSIENT_SQLSTATES
        assert not module.CONFIGURATION_SQLSTATES & module.TRANSIENT_SQLSTATES

    def test_the_configuration_and_transient_states_are_not_isolable(self):
        """GIVEN the configuration and the transient states
        WHEN they are compared with the codes the applier isolates
        THEN none of them is isolable.

        Skipping a row on those would lose the data team's events."""
        from app.services.data_diff.external import _ROW_LEVEL_ERROR_CODES

        assert not module.CONFIGURATION_SQLSTATES & _ROW_LEVEL_ERROR_CODES
        assert not module.TRANSIENT_SQLSTATES & _ROW_LEVEL_ERROR_CODES

    @pytest.mark.parametrize("sqlstate", ["22003", "22007", "22P05"])
    def test_an_unlisted_data_exception_is_still_isolable(self, sqlstate):
        """GIVEN a data exception the repository's list does not name
        WHEN the applier decides whether that row is isolable
        THEN it is isolable.

        The whole ``22`` class is row level, listed or not. Stopping the table on
        a value PostgreSQL refuses would park every later event of the queue behind
        it, forever."""
        from app.services.data_diff.external import _is_row_level

        assert sqlstate not in module.ROW_LEVEL_SQLSTATES
        assert _is_row_level(ReferentielWriteError("boom", code=sqlstate)) is True

    @pytest.mark.parametrize("code", ["23514", "PGRST124", "42P01", None])
    def test_a_non_data_state_is_not_isolable(self, code):
        """GIVEN a state outside the data classes, or no state at all
        WHEN the applier decides whether that row is isolable
        THEN it is not."""
        from app.services.data_diff.external import _is_row_level

        assert _is_row_level(ReferentielWriteError("boom", code=code)) is False


class TestTheGeometryColumnsAreKnown:
    def test_every_geometry_column_of_a_model_is_declared_by_its_spec(self):
        """GIVEN every external table spec
        WHEN the geometry columns of its model are compared with the spec
        THEN both sets are the same.

        A geometry column missing from ``geometry_columns`` is written as a hex
        *string* (``42804``): a permanent, non-row-level error that stops the table
        instead of skipping the row."""
        from geoalchemy2 import Geometry

        for table, spec in EXTERNAL_TABLE_SPECS.items():
            model = module._TABLE_MODELS[spec.physical_table]
            declared = {
                column.name
                for column in model.columns
                if isinstance(column.type, Geometry)
            }
            assert declared == set(spec.geometry_columns), table


class TestTheBindParameterCeiling:
    """A statement must stay under the protocol's 65535 bind parameters.

    Neither the batch size nor the request byte cap protects it: the first is
    an operator's setting, the second bounds an HTTP body. A statement over the
    ceiling is refused *client-side*, with no SQLSTATE, which would make an
    unusable statement look like a connection failure — retried forever.
    """

    @staticmethod
    def _rows(count: int) -> list[dict]:
        return [
            {
                "cle_interop_ban": f"ZZTEST_{index}",
                "numero": index,
                "rep": None,
                "nom_voie": "Rue de la Paix",
                "code_postal": "01000",
                "code_insee": "01004",
                "nom_commune": "Bourg-en-Bresse",
                "nom_ld": None,
                "position": "0101000020E61000005EBEF561BD01124069C878944A324640",
            }
            for index in range(count)
        ]

    def test_the_ceiling_leaves_room_under_the_protocol_limit(self):
        """GIVEN the bind-parameter ceiling of a statement
        WHEN it is read
        THEN it is positive and stays under the protocol's 65 535."""
        assert 0 < module.MAX_BIND_PARAMETERS < 65_535

    async def test_a_group_is_split_into_legal_statements(self, monkeypatch):
        """GIVEN a ceiling of ten parameters and three addresses of nine columns
        WHEN they are upserted
        THEN each row is sent alone, and in order."""
        repository = module.ReferentielWriteRepository(object())
        sent: list[dict] = []

        async def execute(statement, params, *, operation, savepoint):
            sent.append(params)
            return []

        monkeypatch.setattr(repository, "_execute", execute)
        # nine columns per ``adresse`` row: ten parameters allow one row each
        monkeypatch.setattr(module, "MAX_BIND_PARAMETERS", 10)

        await repository.upsert_rows("adresse", self._rows(3))

        assert [len(params) for params in sent] == [9, 9, 9]
        # every row is written exactly once, and in order
        assert [params["v0_cle_interop_ban"] for params in sent] == [
            "ZZTEST_0",
            "ZZTEST_1",
            "ZZTEST_2",
        ]

    async def test_a_group_under_the_ceiling_is_one_statement(self, monkeypatch):
        """GIVEN three rows under the bind-parameter ceiling
        WHEN they are upserted
        THEN one statement carries them all."""
        repository = module.ReferentielWriteRepository(object())
        sent: list[dict] = []

        async def execute(statement, params, *, operation, savepoint):
            sent.append(params)
            return []

        monkeypatch.setattr(repository, "_execute", execute)

        await repository.upsert_rows("adresse", self._rows(3))

        assert len(sent) == 1


class TestExecuteFailures:
    """The failures that are not a driver error at all."""

    async def test_a_pool_timeout_is_transient(self, monkeypatch):
        """GIVEN a pool timeout instead of a driver error
        WHEN a row is fetched
        THEN it is the transient error.

        No connection lent in time: the statement was never attempted."""
        from contextlib import asynccontextmanager

        from sqlalchemy.exc import TimeoutError as PoolTimeoutError

        @asynccontextmanager
        async def no_budget(session, timeout_ms):
            yield

        monkeypatch.setattr(module, "query_budget", no_budget)
        session = AsyncMock()
        session.execute.side_effect = PoolTimeoutError(
            "SELECT 1", {}, Exception("QueuePool limit reached")
        )
        repository = module.ReferentielWriteRepository(session)

        with pytest.raises(ReferentielWriteTransientError):
            await repository.fetch_rows(
                "adresse", ("cle_interop_ban",), [(ADRESSE_KEY,)], ("numero",)
            )
