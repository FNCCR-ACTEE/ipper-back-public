"""Unit tests for the external data-diff applier's planning logic.

The queue helpers and the write port are replaced: these tests pin the
decisions (dedupe, D2, D3, D5, D8), the request construction (grouping, byte
cap, NOT NULL fill) and the run counters, without any database or socket.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import shapely
from shapely.geometry import MultiPolygon, Point  # noqa: F401 - fixture values
from sqlalchemy.exc import OperationalError

from app.enums.data_diff import DataDiffSkipReasonEnum
from app.exceptions.referentiel import (
    ReferentielWriteError,
    ReferentielWriteForbiddenError,
    ReferentielWriteTransientError,
)
from app.schemas.data_diff.external_payload import EXTERNAL_TABLE_SPECS
from app.services.data_diff import external as external_service
from app.services.data_diff.external import drain_external_diffs
from app.services.data_diff.queue import ClaimedDiff
from app.services.referentiel_write_repository import ReferentielWriteRepository


POINT_HEX = "0101000020E61000005ebef561bd01124069c878944a324640"
#: Same point 15 cm away: the "phantom" of D5.
PHANTOM_POINT_HEX = "0101000020E610000005bbab68bd011240d408a2934a324640"
MULTIPOLYGON_HEX = (
    "0106000020e6100000010000000103000000010000000600000011f758fad0b51340"
    "a952c46f5c164740e3288aa1e6b5134059268acc6416474078edc15a6bb61340860dcc"
    "fc611647403181b63066b6134096c6ac096016474094f47a4155b61340ef7bd49b5916"
    "474011f758fad0b51340a952c46f5c164740"
)
POLYGON_HEX = (
    "0103000020e6100000010000000600000011f758fad0b51340a952c46f5c164740"
    "e3288aa1e6b5134059268acc6416474078edc15a6bb61340860dccfc611647403181b6"
    "3066b6134096c6ac096016474094f47a4155b61340ef7bd49b5916474011f758fad0b5"
    "1340a952c46f5c164740"
)
ADRESSE_KEY = "01004_0650_00029"
#: A second key, so a scenario can put one row in each bucket.
OTHER_KEY = "ZZTEST_OTHER"


def _geojson(hex_value: str) -> dict:
    """The GeoJSON mapping of a stored geometry, as the state read hands it."""
    return shapely.geometry.mapping(shapely.wkb.loads(bytes.fromhex(hex_value)))


def _diff(
    queue_id: int, *, table: str = "adresse", diff_type: str = "update", payload: dict
) -> ClaimedDiff:
    return ClaimedDiff(
        id=queue_id,
        diff_id=uuid4(),
        table_name=table,
        diff_type=diff_type,
        payload=payload,
    )


def _adresse_update(queue_id: int = 1, key: str = ADRESSE_KEY, **new) -> ClaimedDiff:
    return _diff(
        queue_id,
        diff_type="update",
        payload={"key": {"cle_interop_ban": key}, "new": new},
    )


def _other_key(queue_id: int) -> str:
    """A key distinct from ``ADRESSE_KEY`` (one event per key per batch)."""
    return f"ZZTEST_{queue_id}"


def _current_adresse(**values) -> dict:
    row = {
        "numero": 29,
        "rep": None,
        "nom_voie": "Rue de la Paix",
        "code_postal": "01000",
        "code_insee": "01004",
        "nom_commune": "Bourg-en-Bresse",
        "nom_ld": None,
        "position": _geojson(POINT_HEX),
    }
    row.update(values)
    return row


def _settings(**overrides) -> SimpleNamespace:
    values = {
        "data_diff_external_enabled": True,
        "data_diff_external_budget_seconds": 3000,
        "data_diff_external_max_batches_per_run": 10,
        "data_diff_external_batch_size": 500,
        "data_diff_external_max_request_bytes": 2_000_000,
        "data_diff_external_delete_chunk_size": 100,
        "data_diff_external_stale_processing_seconds": 900,
        "data_diff_external_geometry_tolerance_m": 1.0,
        "data_diff_external_skip_noop_writes": True,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@dataclass
class FakeWriter:
    """Stand-in for the applier's write port: records the writes."""

    current: dict[str, dict] = field(default_factory=dict)
    upserts: list[tuple[str, list[dict]]] = field(default_factory=list)
    deletes: list[tuple[str, list[str]]] = field(default_factory=list)
    fail_upsert: Exception | None = None
    fail_delete: Exception | None = None
    fail_fetch: Exception | None = None
    fetch_calls: list[tuple[str, list[tuple]]] = field(default_factory=list)

    async def fetch_rows(self, table, key_columns, keys, columns):
        self.fetch_calls.append((table, list(keys)))
        if self.fail_fetch is not None:
            raise self.fail_fetch
        return {key: self.current[key[0]] for key in keys if key[0] in self.current}

    async def upsert_rows(self, table, rows):
        if self.fail_upsert is not None:
            raise self.fail_upsert
        self.upserts.append((table, rows))

    async def delete_rows(self, table, key_column, keys):
        if self.fail_delete is not None:
            raise self.fail_delete
        self.deletes.append((table, list(keys)))


@dataclass
class QueueState:
    """Records what the applier does to the queue, and feeds the batches."""

    batches: dict[str, list[list[ClaimedDiff]]] = field(default_factory=dict)
    processed: list[list[int]] = field(default_factory=list)
    skipped: list[tuple[list[int], str, str | None]] = field(default_factory=list)
    released: list[tuple[list[int], str | None]] = field(default_factory=list)
    reclaimed: list[tuple[tuple[str, ...], int]] = field(default_factory=list)
    claimed_tables: list[str] = field(default_factory=list)

    async def reclaim(self, session, tables, stale_seconds):
        self.reclaimed.append((tuple(tables), stale_seconds))
        return 0

    async def claim(self, session, table, limit):
        self.claimed_tables.append(table)
        queued = self.batches.get(table, [])
        return queued.pop(0) if queued else []

    async def mark_processed(self, session, ids):
        self.processed.append(list(ids))

    async def mark_skipped(self, session, ids, *, reason, error=None):
        self.skipped.append((list(ids), reason.value, error))

    async def release_processing(self, session, ids, *, error=None, keep_error=False):
        self.released.append((list(ids), error, keep_error))
        return len(ids)

    # -- assertions helpers ---------------------------------------------------

    @property
    def processed_ids(self) -> set[int]:
        return {queue_id for ids in self.processed for queue_id in ids}

    @property
    def skipped_ids(self) -> set[int]:
        return {queue_id for ids, _, _ in self.skipped for queue_id in ids}

    @property
    def released_ids(self) -> set[int]:
        return {queue_id for ids, _, _ in self.released for queue_id in ids}

    def skip_reasons(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for ids, reason, _ in self.skipped:
            counts[reason] = counts.get(reason, 0) + len(ids)
        return counts


@pytest.fixture
def queue(monkeypatch) -> QueueState:
    state = QueueState()
    monkeypatch.setattr(external_service, "reclaim_stale_processing", state.reclaim)
    monkeypatch.setattr(external_service, "claim_pending", state.claim)
    monkeypatch.setattr(external_service, "mark_processed", state.mark_processed)
    monkeypatch.setattr(external_service, "mark_skipped", state.mark_skipped)
    monkeypatch.setattr(
        external_service, "release_processing", state.release_processing
    )
    monkeypatch.setattr(
        external_service, "_has_pending_left", AsyncMock(return_value=False)
    )
    return state


@pytest.fixture
def settings(monkeypatch):
    def _apply(**overrides) -> SimpleNamespace:
        values = _settings(**overrides)
        monkeypatch.setattr(
            external_service, "get_rnb_referentiel_settings", lambda: values
        )
        return values

    return _apply


def _session() -> AsyncMock:
    return AsyncMock()


class TestSettings:
    """The applier reads its configuration from ``RnbReferentielSettings``.

    The other tests patch the settings with a stub: this one pins the real
    object, so a renamed or forgotten field is caught here rather than in
    production (§7.2).
    """

    def test_every_field_the_applier_uses_exists_with_its_documented_default(
        self,
    ):
        from app.core.settings import RnbReferentielSettings

        settings = RnbReferentielSettings()

        assert settings.data_diff_external_enabled is False
        assert settings.data_diff_external_cron == "0 * * * *"
        assert settings.data_diff_external_budget_seconds == 3000
        assert settings.data_diff_external_max_batches_per_run == 30_000
        assert settings.data_diff_external_batch_size == 500
        assert settings.data_diff_external_max_request_bytes == 2_000_000
        assert settings.data_diff_external_delete_chunk_size == 100
        assert settings.data_diff_external_stale_processing_seconds == 900
        assert settings.data_diff_external_geometry_tolerance_m == 1.0
        assert settings.data_diff_external_skip_noop_writes is True

    def test_the_budget_stays_below_the_cron_period(self):
        """A pass must end before the next tick, whatever the cron is."""
        from croniter import croniter

        from app.core.settings import RnbReferentielSettings

        settings = RnbReferentielSettings()
        cron = croniter(
            settings.data_diff_external_cron, datetime(2026, 1, 1, tzinfo=UTC)
        )
        first = cron.get_next(datetime)
        period = (cron.get_next(datetime) - first).total_seconds()

        assert settings.data_diff_external_budget_seconds < period

    def test_the_batch_cap_cannot_bind_before_the_budget(self):
        """The cap is a guard-rail, the budget is the limit: the cap must allow
        a full budget of batches at a slow pace (at least one batch per second),
        or a pass would stop early and idle until the next hourly tick."""
        from app.core.settings import RnbReferentielSettings

        settings = RnbReferentielSettings()

        assert (
            settings.data_diff_external_max_batches_per_run
            >= settings.data_diff_external_budget_seconds
        )


class TestRunGuard:
    async def test_disabled_drain_is_a_silent_noop(self, queue, settings):
        """GIVEN the drain disabled
        WHEN it runs
        THEN it reports itself disabled and touches neither the queue nor the writer."""
        settings(data_diff_external_enabled=False)
        client = FakeWriter()

        result = await drain_external_diffs(_session(), writer=client)

        assert result["enabled"] is False
        assert result["claimed"] == 0
        assert queue.claimed_tables == []
        assert client.upserts == [] and client.deletes == []
        assert queue.processed == [] and queue.skipped == [] and queue.released == []

    async def test_every_external_table_is_drained_in_a_stable_order(
        self, queue, settings
    ):
        """GIVEN the drain enabled
        WHEN it runs
        THEN the three external tables are claimed in a stable order."""
        settings()

        await drain_external_diffs(_session(), writer=FakeWriter())

        assert queue.claimed_tables == ["adresse", "parcelle", "rnb"]

    async def test_the_reclaim_runs_before_the_first_claim(self, queue, settings):
        """GIVEN a stale-lease threshold of 42 seconds
        WHEN the drain runs
        THEN each of the three tables is reclaimed with that threshold."""
        settings(data_diff_external_stale_processing_seconds=42)

        await drain_external_diffs(_session(), writer=FakeWriter())

        assert queue.reclaimed == [
            (("adresse",), 42),
            (("parcelle",), 42),
            (("rnb",), 42),
        ]


class TestTheWriteTarget:
    """Without an injected writer, the run writes through its own session."""

    async def test_the_run_wraps_its_session_in_the_sql_repository(
        self, queue, settings, monkeypatch
    ):
        """GIVEN a run with no injected writer
        WHEN the drain drains the three tables
        THEN each of them is drained through a ``ReferentielWriteRepository``
        bound to the session of the run."""
        settings()
        session = _session()
        writers: list[ReferentielWriteRepository] = []

        async def _drain_table(session, table, *, run, settings, writer, deadline):
            writers.append(writer)

        monkeypatch.setattr(external_service, "_drain_table", _drain_table)

        await drain_external_diffs(session)

        assert len(writers) == 3
        # One writer per run, shared by the three tables, on the run's session.
        assert len({id(writer) for writer in writers}) == 1
        assert isinstance(writers[0], ReferentielWriteRepository)
        assert writers[0]._session is session


class TestClassification:
    async def test_update_is_written_when_the_target_row_exists(self, queue, settings):
        """GIVEN an update diff on a key the target holds
        WHEN the drain runs
        THEN the row is upserted with the new value and its NOT NULL columns, and the
        diff is processed."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(numero=30)]]}
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert client.upserts == [
            (
                "adresse",
                [
                    {
                        "cle_interop_ban": ADRESSE_KEY,
                        "numero": 30,
                        "code_postal": "01000",
                        "code_insee": "01004",
                        "nom_commune": "Bourg-en-Bresse",
                    }
                ],
            )
        ]
        assert result["written"] == 1
        assert queue.processed_ids == {1}

    async def test_update_without_target_is_skipped(self, queue, settings):
        """GIVEN an update diff whose key the target does not hold
        WHEN the drain runs
        THEN it is skipped as target_not_found and nothing is written.

        An update never creates the row."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(numero=30)]]}
        client = FakeWriter(current={})

        result = await drain_external_diffs(_session(), writer=client)

        assert client.upserts == []
        assert queue.skipped_ids == {1}
        assert queue.skip_reasons() == {"target_not_found": 1}
        assert result["skipped"] == {"target_not_found": 1}
        assert result["written"] == 0

    async def test_insert_without_target_is_written(self, queue, settings):
        """GIVEN an insert diff for a key the target does not hold
        WHEN the drain runs
        THEN the row is upserted with the values of the payload."""
        settings()
        payload = {
            "key": {"cle_interop_ban": "ZZTEST_new"},
            "new": {
                "numero": 1,
                "code_postal": "01000",
                "code_insee": "01004",
                "nom_commune": "Bourg-en-Bresse",
            },
        }
        queue.batches = {"adresse": [[_diff(7, diff_type="insert", payload=payload)]]}
        client = FakeWriter(current={})

        result = await drain_external_diffs(_session(), writer=client)

        assert client.upserts[0][1] == [
            {
                "cle_interop_ban": "ZZTEST_new",
                "numero": 1,
                "code_postal": "01000",
                "code_insee": "01004",
                "nom_commune": "Bourg-en-Bresse",
            }
        ]
        assert result["written"] == 1

    async def test_insert_on_an_existing_row_is_an_upsert(self, queue, settings):
        """GIVEN an insert diff for a key the target already holds
        WHEN the drain runs
        THEN the row is upserted instead of refused on the conflict.

        The diff converges the row instead of failing on the conflict."""
        settings()
        payload = {
            "key": {"cle_interop_ban": ADRESSE_KEY},
            "new": {
                "numero": 31,
                "code_postal": "01000",
                "code_insee": "01004",
                "nom_commune": "Bourg-en-Bresse",
            },
        }
        queue.batches = {"adresse": [[_diff(2, diff_type="insert", payload=payload)]]}
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        await drain_external_diffs(_session(), writer=client)

        assert client.upserts[0][1][0]["numero"] == 31

    async def test_delete_removes_the_row(self, queue, settings):
        """GIVEN a delete diff on an existing row
        WHEN the drain runs
        THEN the key is deleted, counted as written and the diff is processed."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _diff(
                        3,
                        diff_type="delete",
                        payload={"key": {"cle_interop_ban": ADRESSE_KEY}},
                    )
                ]
            ]
        }
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert client.deletes == [("adresse", [ADRESSE_KEY])]
        assert result["written"] == 1
        assert queue.processed_ids == {3}

    async def test_delete_of_an_absent_row_is_done(self, queue, settings):
        """GIVEN a delete diff for a key the target does not hold
        WHEN the drain runs
        THEN nothing is written, nothing is skipped and the diff is processed.

        The target state already holds."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _diff(
                        4,
                        diff_type="delete",
                        payload={"key": {"cle_interop_ban": "gone"}},
                    )
                ]
            ]
        }

        result = await drain_external_diffs(_session(), writer=FakeWriter(current={}))

        assert result["written"] == 0
        assert result["skipped"] == {}
        assert queue.processed_ids == {4}

    async def test_already_up_to_date_text_is_not_written(self, queue, settings):
        """GIVEN an update diff whose value the target already holds
        WHEN the drain runs
        THEN no upsert is sent and the diff counts as already satisfied.

        The target already holds the new value."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(nom_voie="Rue de la Paix")]]}
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert client.upserts == []
        assert result["already_satisfied"] == 1
        assert queue.processed_ids == {1}

    async def test_sub_metre_geometry_is_not_written(self, queue, settings):
        """GIVEN a point 15 cm away from the stored one
        WHEN the drain runs
        THEN nothing is written and the diff counts as already satisfied.

        A "phantom" position within the tolerance is a no-op."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(position=PHANTOM_POINT_HEX)]]}
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert client.upserts == []
        assert result["already_satisfied"] == 1

    async def test_geometry_tolerance_zero_rewrites_everything(self, queue, settings):
        """GIVEN a geometry tolerance of zero
        WHEN an update carries the very same point
        THEN the row is written anyway."""
        settings(data_diff_external_geometry_tolerance_m=0)
        queue.batches = {"adresse": [[_adresse_update(position=POINT_HEX)]]}
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert result["written"] == 1
        assert result["already_satisfied"] == 0

    async def test_skip_noop_writes_false_rewrites_everything(self, queue, settings):
        """GIVEN the no-op skipping turned off
        WHEN an update carries a value the target already holds
        THEN the row is written anyway."""
        settings(data_diff_external_skip_noop_writes=False)
        queue.batches = {"adresse": [[_adresse_update(nom_voie="Rue de la Paix")]]}
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert result["written"] == 1

    async def test_a_moved_geometry_is_written(self, queue, settings):
        """GIVEN a point about 150 km away from the stored one
        WHEN the drain runs
        THEN the row is written with that point."""
        settings()
        # ~150 km away, i.e. well beyond the 1 m tolerance
        other_point = shapely.to_wkb(Point(4.0, 46.0), hex=True)
        queue.batches = {"adresse": [[_adresse_update(position=other_point)]]}
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert result["written"] == 1
        written = client.upserts[0][1][0]["position"]
        assert shapely.from_wkb(bytes.fromhex(written)).equals_exact(
            Point(4.0, 46.0), tolerance=0
        )

    async def test_a_value_over_a_null_column_is_written(self, queue, settings):
        """GIVEN a target holding NULL where the payload carries a value
        WHEN the drain runs
        THEN that value is written."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(nom_ld="Fromenteau")]]}
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse(nom_ld=None)})

        result = await drain_external_diffs(_session(), writer=client)

        assert result["written"] == 1
        assert client.upserts[0][1][0]["nom_ld"] == "Fromenteau"

    async def test_drift_is_counted_when_old_does_not_match(self, queue, settings):
        """GIVEN one diff whose old value does not match the target, and one whose old
        value matches
        WHEN the drain runs
        THEN both are written and only the mismatch is counted as drift.

        ``old`` never gates the write, it feeds the drift counter."""
        settings()
        drifted = _diff(
            5,
            diff_type="update",
            payload={
                "key": {"cle_interop_ban": ADRESSE_KEY},
                "new": {"numero": 30},
                "old": {"numero": 12},
            },
        )
        matching = _diff(
            6,
            diff_type="update",
            payload={
                "key": {"cle_interop_ban": _other_key(6)},
                "new": {"nom_voie": "Rue de la Paix II"},
                "old": {"nom_voie": "Rue de la Paix"},
            },
        )
        queue.batches = {"adresse": [[drifted, matching]]}
        client = FakeWriter(
            current={
                ADRESSE_KEY: _current_adresse(),
                _other_key(6): _current_adresse(),
            }
        )

        result = await drain_external_diffs(_session(), writer=client)

        assert result["drift_old_mismatch"] == 1
        assert result["written"] == 2

    async def test_drift_is_not_counted_on_a_noop_write(self, queue, settings):
        """GIVEN a no-op write whose old value does not match the target
        WHEN the drain runs
        THEN it counts as already satisfied, with no drift."""
        settings()
        noop_with_stale_old = _diff(
            8,
            diff_type="update",
            payload={
                "key": {"cle_interop_ban": ADRESSE_KEY},
                "new": {"nom_voie": "Rue de la Paix"},
                "old": {"nom_voie": "Rue d'Avant"},
            },
        )
        queue.batches = {"adresse": [[noop_with_stale_old]]}

        result = await drain_external_diffs(
            _session(), writer=FakeWriter(current={ADRESSE_KEY: _current_adresse()})
        )

        assert result["already_satisfied"] == 1
        assert result["drift_old_mismatch"] == 0

    async def test_invalid_payload_is_skipped_with_its_reason(self, queue, settings):
        """GIVEN one diff carrying an unknown column and one valid diff
        WHEN the drain runs
        THEN the first is skipped with its reason and the second is written."""
        settings()
        queue.batches = {
            "adresse": [[_adresse_update(nope=1), _adresse_update(numero=30)]]
        }
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert result["skipped"] == {"unknown_column": 1}
        assert result["written"] == 1
        assert queue.skipped[0][0] == [1]
        assert "nope" in queue.skipped[0][2]

    async def test_dedupe_keeps_the_highest_id(self, queue, settings):
        """GIVEN two diffs on the same key in one batch
        WHEN the drain runs
        THEN only the newer one is written, and both are processed.

        Two events of the same row in one batch would fail with 500/21000."""
        settings()
        queue.batches = {
            "adresse": [
                [_adresse_update(1, numero=30), _adresse_update(2, nom_voie="Rue B")]
            ]
        }
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert len(client.upserts[0][1]) == 1
        assert client.upserts[0][1][0]["nom_voie"] == "Rue B"
        # the superseded event is done: the newer one carries the target state
        assert queue.processed_ids == {1, 2}
        assert result["written"] == 1
        assert result["claimed"] == 2

    async def test_not_null_columns_are_filled_from_the_current_row(
        self, queue, settings
    ):
        """GIVEN an update diff that does not carry the NOT NULL columns
        WHEN the drain runs
        THEN the written row carries them, taken from the current row.

        PostgreSQL validates NOT NULL before the upsert conflict."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(numero=30)]]}
        client = FakeWriter(current={ADRESSE_KEY: _current_adresse()})

        await drain_external_diffs(_session(), writer=client)

        row = client.upserts[0][1][0]
        assert row["code_postal"] == "01000"
        assert row["code_insee"] == "01004"
        assert row["nom_commune"] == "Bourg-en-Bresse"
        assert set(row) == {
            "cle_interop_ban",
            "numero",
            "code_postal",
            "code_insee",
            "nom_commune",
        }

    async def test_counters_add_up_to_the_claimed_rows(self, queue, settings):
        """GIVEN three diffs, one to write, one a no-op and one invalid
        WHEN the drain runs
        THEN the written, satisfied and skipped counters add up to the claimed rows.

        ``written + already_satisfied + skipped == claimed``."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _adresse_update(1, key=_other_key(1), numero=30),
                    _adresse_update(2, key=_other_key(2), nom_voie="Rue de la Paix"),
                    _adresse_update(3, key=_other_key(3), nope=1),
                ]
            ]
        }
        client = FakeWriter(
            current={_other_key(index): _current_adresse() for index in (1, 2, 3)}
        )

        result = await drain_external_diffs(_session(), writer=client)

        assert result["claimed"] == 3
        assert (
            result["written"]
            + result["already_satisfied"]
            + sum(result["skipped"].values())
            == result["claimed"]
        )

    @pytest.mark.parametrize("dry_run", [False, True])
    async def test_every_bucket_of_the_invariant_is_covered(
        self, queue, settings, dry_run
    ):
        """GIVEN one diff per bucket: written, no-op, already absent, superseded and
        invalid
        WHEN the drain runs, live or as a dry run
        THEN the counters add up to the claimed rows, per table too.

        Written, no-op, already-absent, superseded, invalid: the counters must add
        up in a live run *and* in a dry run."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _adresse_update(1, key=_other_key(1), numero=30),  # written
                    _adresse_update(2, key=_other_key(2), nom_voie="Rue de la Paix"),
                    _diff(  # D3: the row is already gone
                        3,
                        diff_type="delete",
                        payload={"key": {"cle_interop_ban": _other_key(3)}},
                    ),
                    _adresse_update(4, key=_other_key(4), numero=31),  # superseded
                    _adresse_update(5, key=_other_key(4), numero=32),  # written
                    _adresse_update(6, key=_other_key(6), nope=1),  # invalid
                ]
            ]
        }
        client = FakeWriter(
            current={_other_key(index): _current_adresse() for index in (1, 2, 4, 5)}
        )

        result = await drain_external_diffs(_session(), writer=client, dry_run=dry_run)

        assert result["claimed"] == 6
        assert result["written"] == 2
        assert result["already_satisfied"] == 3  # no-op, deleted-absent, superseded
        assert result["superseded"] == 1
        assert result["skipped"] == {"unknown_column": 1}
        assert (
            result["written"]
            + result["already_satisfied"]
            + sum(result["skipped"].values())
            == result["claimed"]
        )
        per_table = result["per_table"]["adresse"]
        assert (
            per_table["written"] + per_table["already_satisfied"] + per_table["skipped"]
            == per_table["claimed"]
        )


class TestRequestConstruction:
    async def test_rows_are_grouped_by_identical_column_set(self, queue, settings):
        """GIVEN three updates whose column sets differ
        WHEN the drain runs
        THEN the rows are grouped by identical column set, into two requests."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _adresse_update(1, key=_other_key(1), numero=30),
                    _adresse_update(2, key=_other_key(2), nom_voie="Rue B"),
                    _adresse_update(3, key=_other_key(3), numero=31),
                ]
            ]
        }
        client = FakeWriter(
            current={_other_key(index): _current_adresse() for index in (1, 2, 3)}
        )

        await drain_external_diffs(_session(), writer=client)

        groups = [len(rows) for _, rows in client.upserts]
        assert sorted(groups) == [1, 2]

    async def test_large_rows_are_split_under_the_byte_cap(self, queue, settings):
        """GIVEN a request byte cap of 200 and five rows
        WHEN the drain runs
        THEN the rows are split into several requests, and all five travel."""
        settings(data_diff_external_max_request_bytes=200)
        queue.batches = {
            "adresse": [
                [
                    _adresse_update(
                        index, key=_other_key(index), nom_voie=f"Rue {index}"
                    )
                    for index in range(5)
                ]
            ]
        }
        client = FakeWriter(
            current={_other_key(index): _current_adresse() for index in range(5)}
        )

        await drain_external_diffs(_session(), writer=client)

        assert len(client.upserts) > 1
        assert sum(len(rows) for _, rows in client.upserts) == 5

    async def test_deletes_are_sent_separately_from_upserts(self, queue, settings):
        """GIVEN a delete and an update in one batch
        WHEN the drain runs
        THEN the delete is sent alone and the update follows."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _diff(
                        1,
                        diff_type="delete",
                        payload={"key": {"cle_interop_ban": ADRESSE_KEY}},
                    ),
                    _diff(
                        2,
                        diff_type="update",
                        payload={
                            "key": {"cle_interop_ban": "other"},
                            "new": {"numero": 1},
                        },
                    ),
                ]
            ]
        }
        client = FakeWriter(
            current={ADRESSE_KEY: _current_adresse(), "other": _current_adresse()}
        )

        await drain_external_diffs(_session(), writer=client)

        assert client.deletes == [("adresse", [ADRESSE_KEY])]
        assert client.upserts[0][1][0]["cle_interop_ban"] == "other"

    async def test_emprise_polygon_is_promoted_in_the_written_row(
        self, queue, settings
    ):
        """GIVEN a parcelle payload holding a Polygon
        WHEN the drain runs
        THEN the written emprise is a MultiPolygon.

        A MULTIPOLYGON column refuses a Polygon."""
        settings()
        payload = {
            "key": {"reference_cadastrale": "75115000AB0045"},
            "new": {"emprise": POLYGON_HEX},
        }
        queue.batches = {
            "parcelle": [
                [_diff(1, table="parcelle", diff_type="insert", payload=payload)]
            ]
        }
        client = FakeWriter(current={})

        await drain_external_diffs(_session(), writer=client)

        written = client.upserts[0][1][0]["emprise"]
        assert written == MULTIPOLYGON_HEX
        assert shapely.wkb.loads(bytes.fromhex(written)).geom_type == "MultiPolygon"


class TestFailureHandling:
    async def test_transient_error_gives_the_batch_back_and_stops_the_table(
        self, queue, settings
    ):
        """GIVEN a writer failing with a transient error, and two tables queued
        WHEN the drain runs
        THEN the adresse row goes back to pending and the run stops before the next
        table."""
        settings()
        queue.batches = {
            "adresse": [[_adresse_update(numero=30)]],
            "rnb": [
                [
                    _diff(
                        9,
                        table="rnb",
                        payload={
                            "key": {"rnb_id": "A"},
                            "new": {"position": POINT_HEX},
                        },
                    )
                ]
            ],
        }
        client = FakeWriter(
            current={ADRESSE_KEY: _current_adresse()},
            fail_upsert=ReferentielWriteTransientError(
                "statement timeout", code="57014"
            ),
        )

        with pytest.raises(ReferentielWriteTransientError):
            await drain_external_diffs(_session(), writer=client)

        assert queue.released_ids == {1}
        # the run stops: the next table is never drained
        assert queue.claimed_tables == ["adresse"]

    async def test_configuration_error_gives_the_batch_back(self, queue, settings):
        """GIVEN a writer failing on a configuration error
        WHEN the drain runs
        THEN the error is raised and the row goes back to pending, unprocessed."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(numero=30)]]}
        client = FakeWriter(
            current={ADRESSE_KEY: _current_adresse()},
            fail_upsert=ReferentielWriteForbiddenError("missing GRANT", code="42501"),
        )

        with pytest.raises(ReferentielWriteForbiddenError):
            await drain_external_diffs(_session(), writer=client)

        assert queue.released_ids == {1}
        assert queue.processed_ids == set()

    async def test_the_whole_batch_goes_back_to_pending(self, queue, settings):
        """GIVEN a batch of three rows: one satisfied, one invalid, one open
        WHEN the write fails with a transient error
        THEN all three go back to pending.

        The batch is rolled back whole, marks included, and its classification
        is deterministic: replaying the decided rows costs nothing and loses
        nothing."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _adresse_update(1, key=_other_key(1), nom_voie="Rue de la Paix"),
                    _adresse_update(2, key=_other_key(2), nope=1),
                    _adresse_update(3, key=_other_key(3), numero=30),
                ]
            ]
        }
        client = FakeWriter(
            current={_other_key(index): _current_adresse() for index in (1, 2, 3)},
            fail_upsert=ReferentielWriteTransientError("timeout"),
        )

        with pytest.raises(ReferentielWriteTransientError):
            await drain_external_diffs(_session(), writer=client)

        assert queue.released_ids == {1, 2, 3}

    async def test_row_level_refusal_isolates_the_offender(self, queue, settings):
        """GIVEN a request refused with ``23502`` because one of its rows is invalid
        WHEN the drain replays the rows one by one
        THEN the offender is skipped as invalid_payload and the other row is written.

        A ``23502`` fails the whole request; isolating finds the row."""
        settings()
        good = _adresse_update(1, key=_other_key(1), numero=30)

        class IsolatingClient(FakeWriter):
            async def upsert_rows(self, table, rows):
                if len(rows) > 1 or rows[0]["numero"] == 999:
                    raise ReferentielWriteError(
                        "upsert referentiel_adresse failed (23502)", code="23502"
                    )
                self.upserts.append((table, rows))

        queue.batches = {
            "adresse": [[good, _adresse_update(2, key=_other_key(2), numero=999)]]
        }
        client = IsolatingClient(
            current={
                _other_key(1): _current_adresse(),
                _other_key(2): _current_adresse(),
            }
        )

        result = await drain_external_diffs(_session(), writer=client)

        assert [rows[0]["numero"] for _, rows in client.upserts] == [30]
        assert result["written"] == 1
        assert result["skipped"] == {"invalid_payload": 1}
        assert queue.skipped[-1][0] == [2]

    async def test_a_row_level_delete_refusal_is_isolated(self, queue, settings):
        """GIVEN a multi-key delete refused with a row-level code
        WHEN the drain replays the keys one by one
        THEN the refused key is skipped as invalid_payload and the other one is
        deleted.

        Same isolation as for the upserts, with the key as the item."""
        settings()

        class IsolatingWriter(FakeWriter):
            async def delete_rows(self, table, key_column, keys):
                if len(keys) > 1 or keys == [OTHER_KEY]:
                    raise ReferentielWriteError(
                        "delete on referentiel_adresse failed (22P02)", code="22P02"
                    )
                self.deletes.append((table, list(keys)))

        queue.batches = {
            "adresse": [
                [
                    _diff(
                        1,
                        diff_type="delete",
                        payload={"key": {"cle_interop_ban": ADRESSE_KEY}},
                    ),
                    _diff(
                        2,
                        diff_type="delete",
                        payload={"key": {"cle_interop_ban": OTHER_KEY}},
                    ),
                ]
            ]
        }
        writer = IsolatingWriter(
            current={ADRESSE_KEY: _current_adresse(), OTHER_KEY: _current_adresse()}
        )

        result = await drain_external_diffs(_session(), writer=writer)

        assert writer.deletes == [("adresse", [ADRESSE_KEY])]
        assert result["written"] == 1
        assert result["skipped"] == {"invalid_payload": 1}
        assert queue.skipped[-1][0] == [2]

    async def test_a_request_level_failure_during_the_isolation_is_raised(
        self, queue, settings
    ):
        """GIVEN a row-level refusal whose isolation then hits a request-level error
        WHEN the drain replays the rows one by one
        THEN the error is raised, nothing is skipped and both rows go back to pending.

        The isolation pass must not mark a row ``skipped`` on our own bug. A
        row-level refusal starts the row-by-row replay; if one of those replays fails
        with a *permanent but request-level* error (an encoding bug, the delete
        set-mismatch of the SQL writer, a broken answer), no row is responsible: the
        batch goes back to the queue and the table stops, instead of the data team's
        event being silently dropped."""
        settings()

        class FlakyClient(FakeWriter):
            async def upsert_rows(self, table, rows):
                if len(rows) > 1:
                    raise ReferentielWriteError(
                        "upsert referentiel_adresse failed (23502)", code="23502"
                    )
                raise ReferentielWriteError(
                    "delete on referentiel_adresse returned an unasked key"
                )

        # two rows, one request: the refusal starts the isolation pass
        queue.batches = {
            "adresse": [
                [
                    _adresse_update(1, key=_other_key(1), numero=30),
                    _adresse_update(2, key=_other_key(2), numero=31),
                ]
            ]
        }
        client = FlakyClient(
            current={
                _other_key(1): _current_adresse(),
                _other_key(2): _current_adresse(),
            }
        )

        with pytest.raises(ReferentielWriteError):
            await drain_external_diffs(_session(), writer=client)

        assert queue.skipped_ids == set()
        assert queue.released_ids == {1, 2}

    async def test_request_level_refusal_is_raised(self, queue, settings):
        """GIVEN a statement refused with a permanent, request-level error
        WHEN the drain runs
        THEN the error is raised and the row goes back to pending.

        A bug of ours must not be turned into row skips."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(numero=30)]]}
        client = FakeWriter(
            current={ADRESSE_KEY: _current_adresse()},
            fail_upsert=ReferentielWriteError(
                "delete on referentiel_adresse returned an unasked key"
            ),
        )

        with pytest.raises(ReferentielWriteError):
            await drain_external_diffs(_session(), writer=client)

        assert queue.released_ids == {1}

    async def test_a_permanent_read_failure_gives_the_batch_back(self, queue, settings):
        """GIVEN a state read that fails with a permanent error
        WHEN the drain runs
        THEN the error is raised and the row goes back to pending with its diagnostic.

        A broken state read must not park the rows in `processing`."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(numero=30)]]}
        client = FakeWriter(
            current={ADRESSE_KEY: _current_adresse()},
            fail_fetch=ReferentielWriteError(
                "select referentiel_adresse failed (42P01)", code="42P01"
            ),
        )

        with pytest.raises(ReferentielWriteError):
            await drain_external_diffs(_session(), writer=client)

        assert queue.released_ids == {1}
        assert queue.released[-1][1] is not None

    async def test_an_unexpected_error_still_releases_the_batch(self, queue, settings):
        """GIVEN a state read raising an unexpected error
        WHEN the drain runs
        THEN the rows are given back to pending and the error surfaces.

        A bug of ours must not leave a lease behind: the safety net gives the rows
        back and keeps the error."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(numero=30)]]}
        client = FakeWriter(
            current={ADRESSE_KEY: _current_adresse()},
            fail_fetch=ValueError("bad key"),
        )

        with pytest.raises(ValueError):
            await drain_external_diffs(_session(), writer=client)

        assert queue.released == [([1], "bad key", False)]
        assert queue.claimed_tables == ["adresse"]

    def test_the_byte_cap_sizes_utf8_bytes_not_characters(self):
        """An accented value costs more bytes than characters: the cap must
        count what httpx actually sends (UTF-8, compact separators)."""
        from app.services.data_diff.external import _upsert_requests

        row = {
            "nom_commune": "Saint-Étienne-du-Rouvray",
            "nom_voie": "Chemin des Écoliers de la Crêpe",
        }
        encoded = json.dumps(
            row, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        characters = len(encoded.decode("utf-8"))
        assert len(encoded) > characters  # the whole point of the fix
        # a cap between the character count and the byte count of two rows:
        # a character-based implementation would build one oversized request
        cap = 2 * len(encoded) + 2

        requests = list(_upsert_requests([(1, dict(row)), (2, dict(row))], cap))

        assert [request.ids for request in requests] == [[1], [2]]
        for request in requests:
            body = json.dumps(
                [item for _, item in request.items],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            assert len(body) <= cap

    async def test_a_row_larger_than_the_byte_cap_is_sent_alone(self, queue, settings):
        """GIVEN a row larger than the request byte cap
        WHEN the drain runs
        THEN it is sent alone, in one request, and written."""
        settings(data_diff_external_max_request_bytes=50)
        queue.batches = {
            "adresse": [[_adresse_update(1, key=_other_key(1), nom_voie="Rue" * 40)]]
        }
        client = FakeWriter(current={_other_key(1): _current_adresse()})

        result = await drain_external_diffs(_session(), writer=client)

        assert result["written"] == 1
        assert len(client.upserts) == 1
        assert len(client.upserts[0][1]) == 1

    async def test_a_zero_budget_claims_nothing(self, queue, settings, monkeypatch):
        """GIVEN a time budget of zero seconds
        WHEN the drain runs
        THEN it claims nothing, reads no state and reports the queue as pending."""
        settings(data_diff_external_budget_seconds=0)
        monkeypatch.setattr(
            external_service, "_has_pending_left", AsyncMock(return_value=True)
        )
        client = FakeWriter()

        result = await drain_external_diffs(_session(), writer=client)

        assert result["claimed"] == 0
        assert result["pending_left"] is True
        assert client.fetch_calls == []
        assert queue.processed == [] and queue.skipped == []

    async def test_delete_failure_gives_the_batch_back(self, queue, settings):
        """GIVEN a writer failing on a delete
        WHEN the drain runs
        THEN the error is raised and the row goes back to pending."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _diff(
                        1,
                        diff_type="delete",
                        payload={"key": {"cle_interop_ban": ADRESSE_KEY}},
                    )
                ]
            ]
        }
        client = FakeWriter(
            current={ADRESSE_KEY: _current_adresse()},
            fail_delete=ReferentielWriteTransientError("statement timeout"),
        )

        with pytest.raises(ReferentielWriteTransientError):
            await drain_external_diffs(_session(), writer=client)

        assert queue.released_ids == {1}


class TestDryRun:
    async def test_dry_run_writes_nothing_and_gives_every_row_back(
        self, queue, settings
    ):
        """GIVEN a batch of three rows and a dry run
        WHEN the drain runs
        THEN nothing is written, every row goes back to pending as it was, and the
        counters describe a live run."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _adresse_update(1, key=_other_key(1), numero=30),
                    _adresse_update(2, key=_other_key(2), nom_voie="Rue de la Paix"),
                    _adresse_update(3, key=_other_key(3), nope=1),
                ]
            ]
        }
        client = FakeWriter(
            current={_other_key(index): _current_adresse() for index in (1, 2, 3)}
        )

        result = await drain_external_diffs(_session(), writer=client, dry_run=True)

        assert client.upserts == [] and client.deletes == []
        # nothing is consumed: the whole batch goes back to pending, exactly
        # as it was (keep_error: a previous diagnostic must survive)
        assert queue.released == [(list(range(1, 4)), None, True)]
        assert queue.processed == [] and queue.skipped == []
        # the counters describe what a live run would do
        assert result["dry_run"] is True
        assert result["claimed"] == 3
        assert result["written"] == 1
        assert result["already_satisfied"] == 1
        assert result["skipped"] == {"unknown_column": 1}

    async def test_dry_run_claims_a_single_batch_per_table(self, queue, settings):
        """GIVEN two batches queued for the same table and a dry run
        WHEN the drain runs
        THEN only one batch is claimed, and its rows go back to pending.

        The rows are given back to pending: claiming again would return the same ones
        (oldest first) and the run would never terminate."""
        settings()
        queue.batches = {
            "adresse": [
                [_adresse_update(1, key=_other_key(1), numero=30)],
                [_adresse_update(2, key=_other_key(2), numero=31)],
            ]
        }
        client = FakeWriter(current={_other_key(1): _current_adresse()})

        await drain_external_diffs(_session(), writer=client, dry_run=True)

        # the second batch is still waiting: the dry run did not touch it
        assert len(queue.batches["adresse"]) == 1
        assert queue.released_ids == {1}

    async def test_dry_run_never_stops_on_a_write_failure(self, queue, settings):
        """GIVEN a writer failing with a transient error and a dry run
        WHEN the drain runs
        THEN it does not stop and the rows go back to pending as they were."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(numero=30)]]}
        client = FakeWriter(
            current={ADRESSE_KEY: _current_adresse()},
            fail_upsert=ReferentielWriteTransientError("statement timeout"),
        )

        result = await drain_external_diffs(_session(), writer=client, dry_run=True)

        assert result["enabled"] is True
        # nothing is decided: the rows are given back exactly as they were
        assert queue.released == [([1], None, True)]
        assert queue.skipped == []
        assert queue.released == [([1], None, True)]


class TestTheBatchTransaction:
    """The marks of a batch and its rows are committed together.

    Nothing is committed between the phases of one batch, and a failure gives
    the *whole* batch back — decided rows included.
    """

    async def test_one_batch_commits_exactly_once(self, queue, settings):
        """GIVEN a batch of one row
        WHEN the drain runs
        THEN the session commits twice: the claimed lease, then the batch.

        The marks of the classification and of the write ride the batch's own
        transaction with the rows."""
        settings()
        queue.batches = {
            "adresse": [[_adresse_update(1, key=_other_key(1), numero=30)]]
        }
        session = _session()

        result = await drain_external_diffs(
            session,
            writer=FakeWriter(current={_other_key(1): _current_adresse()}),
        )

        assert result["written"] == 1
        # One commit per claim, plus exactly one for the batch: the marks of
        # the classification and the rows are committed together, never before
        # the write.
        assert session.commit.await_count == len(queue.claimed_tables) + 1
        assert queue.processed_ids == {1}

    async def test_a_failure_releases_the_whole_batch(self, queue, settings):
        """GIVEN a writer failing on a batch holding a no-op, an invalid
        and an open row
        WHEN the drain runs
        THEN the session is rolled back and all three rows go back to pending.

        Decided rows included: the rollback undid their marks too."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _adresse_update(1, key=_other_key(1), nom_voie="Rue de la Paix"),
                    _adresse_update(2, key=_other_key(2), nope=1),
                    _adresse_update(3, key=_other_key(3), numero=30),
                ]
            ]
        }
        writer = FakeWriter(
            current={_other_key(index): _current_adresse() for index in (1, 2, 3)},
            fail_upsert=ReferentielWriteTransientError("timeout"),
        )
        session = _session()

        with pytest.raises(ReferentielWriteTransientError):
            await drain_external_diffs(session, writer=writer)

        session.rollback.assert_awaited()
        # all three rows, not only the open ones (2 is invalid, 1 is a no-op)
        assert queue.released[-1][0] == [1, 2, 3]

    async def test_an_unexpected_error_undoes_the_batch_before_releasing(
        self, queue, settings
    ):
        """GIVEN a writer raising an unexpected error
        WHEN the drain runs
        THEN the batch is rolled back before the rows are released.

        A bug of ours must not commit a half-applied batch. The safety net
        gives the rows back to ``pending``; the batch's transaction is rolled back
        first, so the retry replays the whole batch instead of resuming on a copy
        that only received part of it."""
        settings()
        queue.batches = {
            "adresse": [[_adresse_update(1, key=_other_key(1), numero=30)]]
        }
        writer = FakeWriter(
            current={_other_key(1): _current_adresse()},
            fail_upsert=ValueError("bad key"),
        )
        session = _session()

        with pytest.raises(ValueError):
            await drain_external_diffs(session, writer=writer)

        assert [name for name, *_ in session.mock_calls][-2:] == ["rollback", "commit"]
        assert queue.released[-1][0] == [1]

    async def test_a_release_that_fails_keeps_the_write_error(
        self, queue, settings, monkeypatch, caplog
    ):
        """GIVEN a writer failing to write, and a release that fails too
        WHEN the drain aborts
        THEN the write error surfaces and the log announces the lease recovery.

        The outage that fails the write can fail the release too: the rows
        and the status marks share one database, so a lost connection breaks both.
        The lease is then repaired by the stale-lease recovery, and what must survive
        is the *write* error: it is the one the worker retries."""

        async def broken_release(session, ids, *, error=None, keep_error=False):
            raise OperationalError(
                "UPDATE data_diff", {}, Exception("server closed the connection")
            )

        settings()
        monkeypatch.setattr(external_service, "release_processing", broken_release)
        queue.batches = {
            "adresse": [[_adresse_update(1, key=_other_key(1), numero=30)]]
        }
        writer = FakeWriter(
            current={_other_key(1): _current_adresse()},
            fail_upsert=ReferentielWriteTransientError("connection lost"),
        )
        session = _session()

        with caplog.at_level("WARNING", logger=external_service.__name__):
            with pytest.raises(ReferentielWriteTransientError):
                await drain_external_diffs(session, writer=writer)

        assert "lease recovery will pick it up" in caplog.text

    async def test_a_failing_rollback_does_not_mask_the_error(self, queue, settings):
        """GIVEN a writer raising an unexpected error and a rollback that fails
        WHEN the drain runs
        THEN the original error is the one that surfaces.

        The repair of an aborted transaction can fail as well."""
        settings()
        queue.batches = {
            "adresse": [[_adresse_update(1, key=_other_key(1), numero=30)]]
        }
        writer = FakeWriter(
            current={_other_key(1): _current_adresse()},
            fail_upsert=ValueError("bad key"),
        )
        session = _session()
        session.rollback.side_effect = OperationalError(
            "ROLLBACK", {}, Exception("connection already closed")
        )

        with pytest.raises(ValueError):
            await drain_external_diffs(session, writer=writer)


@dataclass
class RecordingClient(FakeWriter):
    """Fails the next upsert once, and records every attempt."""

    failure: Exception | None = None
    attempts: list[list[dict]] = field(default_factory=list)

    async def upsert_rows(self, table, rows):
        self.attempts.append(list(rows))
        if self.failure is not None:
            failure, self.failure = self.failure, None
            raise failure
        await FakeWriter.upsert_rows(self, table, rows)


class TestTheSequentialWriteLoop:
    """One statement at a time, on the session of the run.

    The batch is rolled back and replayed whole whatever the failure, so only a
    *row-level* refusal is worth continuing for: isolating it finds the row at
    fault, while a timeout or a lost connection repeats on every statement that
    follows.
    """

    @staticmethod
    def _two_requests() -> list[ClaimedDiff]:
        """Two rows with different column sets: two ``INSERT`` statements."""
        return [
            _adresse_update(1, key=_other_key(1), numero=30),
            _adresse_update(2, key=_other_key(2), nom_voie="Rue Neuve"),
        ]

    async def test_a_transient_failure_stops_the_loop(self, queue, settings):
        """GIVEN two statements to send and a transient failure on the first
        WHEN the drain runs
        THEN the second statement is not sent and the whole batch goes back to
        pending."""
        settings()
        queue.batches = {"adresse": [self._two_requests()]}
        writer = RecordingClient(
            current={_other_key(index): _current_adresse() for index in (1, 2)},
            failure=ReferentielWriteTransientError("statement timeout"),
        )

        with pytest.raises(ReferentielWriteTransientError):
            await drain_external_diffs(_session(), writer=writer)

        # the second statement is not sent: it would wait out the same timeout
        assert len(writer.attempts) == 1
        # the whole batch goes back, decided rows included
        assert queue.released_ids == {1, 2}

    async def test_a_row_level_refusal_leaves_the_loop_running(self, queue, settings):
        """GIVEN a row-level refusal on the first statement
        WHEN the drain runs
        THEN the other statements are still sent, then the refused row is replayed
        alone.

        The other statements of the batch are still worth sending."""
        settings()
        queue.batches = {"adresse": [self._two_requests()]}
        writer = RecordingClient(
            current={_other_key(index): _current_adresse() for index in (1, 2)},
            failure=ReferentielWriteError("value too long", code="22001"),
        )

        result = await drain_external_diffs(_session(), writer=writer)

        # both statements, then the isolated replay of the refused one
        assert len(writer.attempts) == 3
        assert result["written"] == 2


class TestPendingLeft:
    async def test_pending_left_reflects_the_queue(self, queue, settings, monkeypatch):
        """GIVEN a queue that still holds a pending row
        WHEN the drain runs
        THEN the result says pending_left."""
        settings()
        monkeypatch.setattr(
            external_service, "_has_pending_left", AsyncMock(return_value=True)
        )

        result = await drain_external_diffs(_session(), writer=FakeWriter())

        assert result["pending_left"] is True

    async def test_per_table_counters(self, queue, settings):
        """GIVEN two rows on distinct keys, one valid and one invalid
        WHEN the drain runs
        THEN the per-table counters describe them, an undrained table counting zero."""
        settings()
        queue.batches = {
            "adresse": [
                [
                    _adresse_update(1, key=_other_key(1), numero=30),
                    _adresse_update(2, key=_other_key(2), nope=1),
                ]
            ],
        }
        client = FakeWriter(
            current={_other_key(index): _current_adresse() for index in (1, 2)}
        )

        result = await drain_external_diffs(_session(), writer=client)

        assert result["per_table"]["adresse"] == {
            "claimed": 2,
            "written": 1,
            "already_satisfied": 0,
            "skipped": 1,
        }
        assert result["per_table"]["rnb"]["claimed"] == 0


class TestPayloadContractIntegration:
    async def test_unknown_column_reason_matches_the_contract(self, queue, settings):
        """GIVEN a payload carrying a column outside the table contract
        WHEN the drain runs
        THEN it is skipped with the unknown_column reason."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(nope=1)]]}

        result = await drain_external_diffs(_session(), writer=FakeWriter())

        assert result["skipped"] == {DataDiffSkipReasonEnum.unknown_column.value: 1}

    async def test_rnb_position_is_required_on_insert(self, queue, settings):
        """GIVEN an rnb insert payload without a position
        WHEN the drain runs
        THEN it is skipped as invalid_payload."""
        settings()
        payload = {"key": {"rnb_id": "ZZTEST"}, "new": {"cle_interop_ban": ["a"]}}
        queue.batches = {
            "rnb": [[_diff(1, table="rnb", diff_type="insert", payload=payload)]]
        }

        result = await drain_external_diffs(_session(), writer=FakeWriter())

        assert result["skipped"] == {"invalid_payload": 1}

    async def test_parcelle_emprise_is_optional(self, queue, settings):
        """GIVEN a parcelle insert carrying only an emprise
        WHEN the drain runs
        THEN the row is written: the table has no required column.

        ``parcelle`` has no NOT NULL column: a lone emprise update is valid."""
        settings()
        payload = {
            "key": {"reference_cadastrale": "75115000AB0045"},
            "new": {"emprise": MULTIPOLYGON_HEX},
        }
        queue.batches = {
            "parcelle": [
                [_diff(1, table="parcelle", diff_type="insert", payload=payload)]
            ]
        }
        client = FakeWriter(current={})

        result = await drain_external_diffs(_session(), writer=client)

        assert result["written"] == 1
        assert set(EXTERNAL_TABLE_SPECS["parcelle"].required_columns) == set()

    async def test_undecodable_current_geometry_is_treated_as_a_difference(
        self, queue, settings
    ):
        """GIVEN a stored geometry the applier cannot decode
        WHEN the drain runs
        THEN it counts a difference and writes the payload's geometry."""
        settings()
        queue.batches = {"adresse": [[_adresse_update(position=POINT_HEX)]]}
        client = FakeWriter(
            current={ADRESSE_KEY: _current_adresse(position="not-a-geometry")}
        )

        result = await drain_external_diffs(_session(), writer=client)

        # an undecodable current value is a difference: the write converges it
        assert result["written"] == 1
