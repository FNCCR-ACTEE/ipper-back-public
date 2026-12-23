"""Integration tests for the external data-diff drain.

The classification rules, the counters and the recovery are pinned against a
real database: the applier reads the current state from ``referentiel_*``,
upserts with ``ON CONFLICT DO UPDATE`` and deletes with ``RETURNING``, and a
batch's rows and its status marks are committed **together**.

The applier's settings are stubbed per test, so no environment variable leaks
between them.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.data_diff import DataDiffSkipReasonEnum
from app.exceptions.referentiel import (
    ReferentielWriteError,
    ReferentielWriteForbiddenError,
)
from app.models.data_diff import DataDiff
from app.schemas.data_diff.external_payload import (
    EXTERNAL_TABLE_SPECS,
    ExternalTableSpec,
)
from app.services.data_diff import external as external_service
from app.services.data_diff.external import drain_external_diffs
from app.services.data_diff.queue import (
    claim_pending,
    collect_stats,
    mark_processed,
    mark_skipped,
    reclaim_stale_processing,
    release_processing,
)
from app.services.referentiel_write_repository import ReferentielWriteRepository

from tests.factory.data_diff import DataDiffFactory


# --- real payload fixtures ---------------------------------------------------

POINT_HEX = "0101000020E61000005ebef561bd01124069c878944a324640"
#: Same point, 15 cm away: a "phantom" position, inside the tolerance.
PHANTOM_POINT_HEX = "0101000020E610000005bbab68bd011240d408a2934a324640"
OTHER_POINT_HEX = "0101000020E6100000DB4FC6F830BB0A4057790261A7444740"
#: A point whose coordinates are both NaN: decodable, and never equal to (nor
#: at any distance from) a real coordinate.
NAN_POINT_HEX = "0101000020e6100000000000000000f87f000000000000f87f"
MULTIPOLYGON_HEX = (
    "0106000020e6100000010000000103000000010000000600000011f758fad0b51340"
    "a952c46f5c164740e3288aa1e6b5134059268acc6416474078edc15a6bb61340860dcc"
    "fc611647403181b63066b6134096c6ac096016474094f47a4155b61340ef7bd49b5916"
    "474011f758fad0b51340a952c46f5c164740"
)
POLYGON_HEX = (
    "0103000020E6100000010000000600000011f758fad0b51340a952c46f5c164740"
    "e3288aa1e6b5134059268acc6416474078edc15a6bb61340860dccfc611647403181b6"
    "3066b6134096c6ac096016474094f47a4155b61340ef7bd49b5916474011f758fad0b5"
    "1340a952c46f5c164740"
)
ADRESSE_KEY = "01004_0650_00029"
#: A second seeded address, so a scenario can put one row in each bucket.
SATISFIED_KEY = "01004_0650_00030"
#: A write-worthy update: the seeded target differs from ``new``, and ``old``
#: matches the seeded state (so the drift counter stays at zero).
ADRESSE_PAYLOAD = {
    "key": {"cle_interop_ban": ADRESSE_KEY},
    "new": {"position": POINT_HEX, "numero": 30},
    "old": {"position": OTHER_POINT_HEX, "numero": 29},
}
RNB_HEIGHT_KEY = "ZZTESTRNB"
RNB_HEIGHT_PAYLOAD = {
    "key": {"rnb_id": RNB_HEIGHT_KEY},
    "new": {
        "rnb_id": RNB_HEIGHT_KEY,
        "position": POINT_HEX,
        "cle_interop_ban": ["75115_8669_00001"],
        "hauteur": 1200,
    },
}


# --- the merged tables, seeded and read through SQL --------------------------


async def seed_adresse(session: AsyncSession, key: str, **columns) -> None:
    """One ``referentiel_adresse`` row, as the data team's writer leaves it."""
    values = {
        "numero": 29,
        "rep": None,
        "nom_voie": "Rue de la Paix",
        "code_postal": "01000",
        "code_insee": "01004",
        "nom_commune": "Bourg-en-Bresse",
        "nom_ld": None,
        "position": OTHER_POINT_HEX,
    } | columns
    await session.execute(
        text(
            "INSERT INTO referentiel_adresse (cle_interop_ban, numero, rep,"
            " nom_voie, code_postal, code_insee, nom_commune, nom_ld, position)"
            " VALUES (:key, :numero, :rep, :nom_voie, :code_postal, :code_insee,"
            " :nom_commune, :nom_ld,"
            " ST_GeomFromEWKB(decode(CAST(:position AS text), 'hex')))"
        ),
        {"key": key, **values},
    )
    await session.commit()


async def seed_rnb(session: AsyncSession, rnb_id: str, **columns) -> None:
    values = {
        "emprise": MULTIPOLYGON_HEX,
        "position": POINT_HEX,
        "cle_interop_ban": [],
        "hauteur": None,
    } | columns
    await session.execute(
        text(
            "INSERT INTO referentiel_rnb (rnb_id, emprise, position,"
            " cle_interop_ban, hauteur)"
            " VALUES (:rnb_id,"
            " ST_GeomFromEWKB(decode(CAST(:emprise AS text), 'hex')),"
            " ST_GeomFromEWKB(decode(:position, 'hex')),"
            " CAST(:keys AS text[]), :hauteur)"
        ),
        {"rnb_id": rnb_id, "keys": list(values["cle_interop_ban"]), **values},
    )
    await session.commit()


async def adresse_row(session: AsyncSession, key: str) -> dict | None:
    """The stored row, geometries as hex EWKB — the payload's own encoding."""
    row = (
        await session.execute(
            text(
                "SELECT cle_interop_ban, numero, rep, nom_voie, code_postal,"
                " code_insee, nom_commune, nom_ld,"
                " encode(ST_AsEWKB(position), 'hex') AS position"
                " FROM referentiel_adresse WHERE cle_interop_ban = :key"
            ),
            {"key": key},
        )
    ).mappings()
    found = row.all()
    return dict(found[0]) if found else None


async def rnb_row(session: AsyncSession, rnb_id: str) -> dict | None:
    row = (
        await session.execute(
            text(
                "SELECT rnb_id, cle_interop_ban, hauteur,"
                " encode(ST_AsEWKB(emprise), 'hex') AS emprise,"
                " encode(ST_AsEWKB(position), 'hex') AS position"
                " FROM referentiel_rnb WHERE rnb_id = :rnb_id"
            ),
            {"rnb_id": rnb_id},
        )
    ).mappings()
    found = row.all()
    return dict(found[0]) if found else None


async def parcelle_row(session: AsyncSession, reference: str) -> dict | None:
    row = (
        await session.execute(
            text(
                "SELECT reference_cadastrale,"
                " encode(ST_AsEWKB(emprise), 'hex') AS emprise"
                " FROM referentiel_parcelle WHERE reference_cadastrale = :reference"
            ),
            {"reference": reference},
        )
    ).mappings()
    found = row.all()
    return dict(found[0]) if found else None


# --- fixtures ----------------------------------------------------------------


def _settings(**overrides) -> SimpleNamespace:
    values = {
        "referentiel_query_timeout_ms": 10_000,
        "data_diff_external_enabled": True,
        "data_diff_external_budget_seconds": 3000,
        "data_diff_external_max_batches_per_run": 30_000,
        "data_diff_external_batch_size": 500,
        "data_diff_external_max_request_bytes": 2_000_000,
        "data_diff_external_delete_chunk_size": 100,
        "data_diff_external_stale_processing_seconds": 900,
        "data_diff_external_geometry_tolerance_m": 1.0,
        "data_diff_external_skip_noop_writes": True,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture
def merged_settings(monkeypatch):
    """Serve the applier's settings from this test's stub."""

    def _apply(**overrides) -> SimpleNamespace:
        values = _settings(**overrides)
        monkeypatch.setattr(
            external_service, "get_rnb_referentiel_settings", lambda: values
        )
        return values

    return _apply


@pytest.fixture
async def seeded_adresse(integration_db_session: AsyncSession) -> str:
    """The target row every scenario starts from (``numero`` 29, other point)."""
    await seed_adresse(integration_db_session, ADRESSE_KEY)
    return ADRESSE_KEY


async def _create(
    session: AsyncSession,
    *,
    table_name: str = "adresse",
    diff_type: str = "update",
    payload: dict | None = None,
    **overrides,
) -> DataDiff:
    return await DataDiffFactory.create(
        session=session,
        table_name=table_name,
        diff_type=diff_type,
        diff_payload=payload if payload is not None else ADRESSE_PAYLOAD,
        **overrides,
    )


async def _reload(session: AsyncSession, *ids: int) -> dict[int, DataDiff]:
    await session.commit()
    session.expire_all()
    rows = (
        (
            await session.execute(
                select(DataDiff).where(DataDiff.id.in_(ids)).order_by(DataDiff.id)
            )
        )
        .scalars()
        .all()
    )
    return {row.id: row for row in rows}


def _drain(session: AsyncSession, **kwargs):
    """Drain through the SQL writer of the run, built from the session."""
    return drain_external_diffs(
        session, writer=ReferentielWriteRepository(session), **kwargs
    )


class TestQueueHelpers:
    async def test_claim_pending_takes_the_oldest_first_and_respects_the_limit(
        self, integration_db_session: AsyncSession
    ):
        first = await _create(integration_db_session)
        second = await _create(integration_db_session)
        await _create(integration_db_session, table_name="rnb", payload={"key": {}})

        claimed = await claim_pending(integration_db_session, "adresse", 1)

        assert [diff.id for diff in claimed] == [first.id]
        assert claimed[0].diff_type == "update"
        assert claimed[0].payload == ADRESSE_PAYLOAD
        rows = await _reload(integration_db_session, first.id, second.id)
        assert rows[first.id].status == "processing"
        assert rows[second.id].status == "pending"

    async def test_claim_pending_skips_the_rows_already_leased(
        self, integration_db_session: AsyncSession
    ):
        first = await _create(integration_db_session)
        second = await _create(integration_db_session)

        # oldest first, one at a time
        assert [
            diff.id
            for diff in await claim_pending(integration_db_session, "adresse", 1)
        ] == [first.id]
        assert [
            diff.id
            for diff in await claim_pending(integration_db_session, "adresse", 1)
        ] == [second.id]
        # nothing is claimed twice, and an empty queue is not an error
        assert await claim_pending(integration_db_session, "adresse", 1) == []

    async def test_claim_pending_refuses_a_limit_below_one(
        self, integration_db_session: AsyncSession
    ):
        with pytest.raises(ValueError):
            await claim_pending(integration_db_session, "adresse", 0)

    async def test_a_stale_lease_is_reclaimed_and_a_live_one_is_not(
        self, integration_db_session: AsyncSession
    ):
        stale = await _create(integration_db_session)
        live = await _create(integration_db_session)
        await claim_pending(integration_db_session, "adresse", 10)
        await integration_db_session.execute(
            text(
                "UPDATE data_diff SET updated_at = now() - make_interval(secs => 3600)"
                " WHERE id = :id"
            ),
            {"id": stale.id},
        )
        await integration_db_session.commit()

        reclaimed = await reclaim_stale_processing(
            integration_db_session, ("adresse",), stale_seconds=900
        )

        assert reclaimed == 1
        rows = await _reload(integration_db_session, stale.id, live.id)
        assert rows[stale.id].status == "pending"
        assert rows[stale.id].last_error == "reclaimed: stale processing lease"
        assert rows[live.id].status == "processing"

    async def test_reclaim_can_be_restricted_to_one_table(
        self, integration_db_session: AsyncSession
    ):
        adresse = await _create(integration_db_session)
        rnb = await _create(integration_db_session, table_name="rnb", payload={})
        await integration_db_session.execute(
            text(
                "UPDATE data_diff SET status = 'processing',"
                " updated_at = now() - make_interval(secs => 3600)"
            )
        )
        await integration_db_session.commit()

        assert (
            await reclaim_stale_processing(
                integration_db_session, ("adresse",), stale_seconds=900
            )
            == 1
        )
        rows = await _reload(integration_db_session, adresse.id, rnb.id)
        assert rows[adresse.id].status == "pending"
        assert rows[rnb.id].status == "processing"

    async def test_marks_drive_the_row_lifecycle(
        self, integration_db_session: AsyncSession
    ):
        processed = await _create(integration_db_session)
        skipped = await _create(integration_db_session)

        await mark_processed(integration_db_session, [processed.id])
        await mark_skipped(
            integration_db_session,
            [skipped.id],
            reason=DataDiffSkipReasonEnum.target_not_found,
            error="absent",
        )

        rows = await _reload(integration_db_session, processed.id, skipped.id)
        assert rows[processed.id].status == "processed"
        assert rows[processed.id].processed_at is not None
        assert rows[processed.id].diff_payload == ADRESSE_PAYLOAD  # kept
        assert rows[skipped.id].status == "skipped"
        assert rows[skipped.id].skip_reason == "target_not_found"
        assert rows[skipped.id].last_error == "absent"
        assert rows[skipped.id].diff_payload is not None  # kept for diagnostics
        assert rows[skipped.id].processed_at is None

    async def test_marks_without_ids_do_nothing(
        self, integration_db_session: AsyncSession
    ):
        await mark_processed(integration_db_session, [])
        await mark_skipped(
            integration_db_session, [], reason=DataDiffSkipReasonEnum.target_not_found
        )

    async def test_collect_stats_on_an_empty_queue(
        self, integration_db_session: AsyncSession
    ):
        stats = await collect_stats(integration_db_session)

        assert (stats.pending, stats.processing, stats.processed, stats.skipped) == (
            0,
            0,
            0,
            0,
        )
        assert stats.oldest_pending_at is None
        assert stats.last_processed_at is None
        assert stats.pending_by_table == {}

    async def test_mark_processed_keeps_the_payload(
        self, integration_db_session: AsyncSession
    ):
        row = await _create(integration_db_session, changed_columns=["numero"])

        await mark_processed(integration_db_session, [row.id])

        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"
        assert rows[row.id].diff_payload == ADRESSE_PAYLOAD
        assert rows[row.id].changed_columns == ["numero"]

    async def test_release_processing_only_touches_the_leased_rows(
        self, integration_db_session: AsyncSession
    ):
        leased = await _create(integration_db_session, last_error="502 upstream")
        done = await _create(integration_db_session)
        await claim_pending(integration_db_session, "adresse", 10)
        await mark_processed(integration_db_session, [done.id])

        released = await release_processing(
            integration_db_session,
            [leased.id, done.id],
            error="safety net",
        )

        assert released == 1
        rows = await _reload(integration_db_session, leased.id, done.id)
        assert rows[leased.id].status == "pending"
        assert rows[leased.id].last_error == "safety net"
        assert rows[done.id].status == "processed"

    async def test_release_processing_can_keep_the_last_error(
        self, integration_db_session: AsyncSession
    ):
        """The dry run returns its rows exactly as they were: the diagnostic of
        a previous failure must survive the claim/release cycle."""
        leased = await _create(integration_db_session, last_error="502 upstream")
        await claim_pending(integration_db_session, "adresse", 10)

        released = await release_processing(
            integration_db_session, [leased.id], keep_error=True
        )

        assert released == 1
        rows = await _reload(integration_db_session, leased.id)
        assert rows[leased.id].status == "pending"
        assert rows[leased.id].last_error == "502 upstream"

    async def test_collect_stats(self, integration_db_session: AsyncSession):
        pending = await _create(integration_db_session)
        skipped = await _create(integration_db_session)
        processed = await _create(integration_db_session, table_name="rnb", payload={})
        await mark_skipped(
            integration_db_session,
            [skipped.id],
            reason=DataDiffSkipReasonEnum.target_not_found,
        )
        await mark_processed(integration_db_session, [processed.id])

        stats = await collect_stats(integration_db_session)

        assert stats.pending >= 1
        assert stats.skipped >= 1
        assert stats.processed >= 1
        assert stats.pending_by_table.get("adresse", 0) >= 1
        assert stats.oldest_pending_at is not None
        assert stats.last_processed_at is not None
        assert pending.id is not None


class TestClassification:
    """Classification and the NOT NULL fill, against the merged tables."""

    async def test_update_is_applied_and_the_payload_is_kept(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a seeded address row and an update diff asking for another numero
        and position
        WHEN the drain runs on the SQL writer
        THEN the row is updated, the diff is processed and its payload is kept."""
        merged_settings()
        row = await _create(integration_db_session)

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["numero"] == 30
        assert stored["position"] == POINT_HEX.lower()
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"
        assert rows[row.id].processed_at is not None
        assert rows[row.id].diff_payload == ADRESSE_PAYLOAD

    async def test_the_state_is_read_from_the_merged_table(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a partial update diff on a seeded row
        WHEN the drain runs
        THEN the patch is written and the columns it does not carry are untouched.

        The target of an update is looked up in ``referentiel_adresse``."""
        merged_settings()
        payload = {"key": {"cle_interop_ban": ADRESSE_KEY}, "new": {"numero": 30}}
        await _create(integration_db_session, payload=payload)

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["numero"] == 30
        # the untouched columns are still the seeded ones: a partial patch
        assert stored["nom_voie"] == "Rue de la Paix"
        assert stored["code_postal"] == "01000"

    async def test_update_without_target_is_skipped(
        self, integration_db_session, merged_settings
    ):
        """GIVEN an update diff whose key the table does not hold
        WHEN the drain runs
        THEN it is skipped as target_not_found and no row is created.

        An update never creates the row."""
        merged_settings()
        payload = {"key": {"cle_interop_ban": "ZZTEST_absent"}, "new": {"numero": 1}}
        row = await _create(integration_db_session, payload=payload)

        result = await _drain(integration_db_session)

        assert result["skipped"] == {"target_not_found": 1}
        assert result["written"] == 0
        assert await adresse_row(integration_db_session, "ZZTEST_absent") is None
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "skipped"
        assert rows[row.id].skip_reason == "target_not_found"
        assert rows[row.id].diff_payload is not None

    async def test_insert_of_an_existing_row_is_an_upsert(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN an insert diff for a key the table already holds
        WHEN the drain runs
        THEN the existing row is updated and the diff is processed.

        The diff converges the row, ``ON CONFLICT`` included."""
        merged_settings()
        payload = {
            "key": {"cle_interop_ban": ADRESSE_KEY},
            "new": {
                "numero": 31,
                "code_postal": "01000",
                "code_insee": "01004",
                "nom_commune": "Bourg-en-Bresse",
            },
        }
        row = await _create(integration_db_session, diff_type="insert", payload=payload)

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["numero"] == 31
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"

    async def test_insert_of_a_new_row_creates_it(
        self, integration_db_session, merged_settings
    ):
        """GIVEN an insert diff for an unknown key
        WHEN the drain runs
        THEN the row is created with its values."""
        merged_settings()
        key = "ZZTEST_new_row"
        payload = {
            "key": {"cle_interop_ban": key},
            "new": {
                "numero": 1,
                "nom_voie": "Chemin de Fromenteau",
                "code_postal": "03400",
                "code_insee": "03286",
                "nom_commune": "Toulon-sur-Allier",
                "position": OTHER_POINT_HEX,
            },
        }
        await _create(integration_db_session, diff_type="insert", payload=payload)

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        stored = await adresse_row(integration_db_session, key)
        assert stored["numero"] == 1
        assert stored["position"] == OTHER_POINT_HEX.lower()

    async def test_delete_removes_the_row_even_when_its_position_moved(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a delete diff whose old position does not match the stored one
        WHEN the drain runs
        THEN the row is deleted and the drift is counted.

        ``old`` does not gate the write, it only feeds the drift."""
        merged_settings()
        payload = {
            "key": {"cle_interop_ban": ADRESSE_KEY},
            "old": {"position": POINT_HEX, "numero": 29},
        }
        row = await _create(integration_db_session, diff_type="delete", payload=payload)

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        assert result["drift_old_mismatch"] == 1
        assert await adresse_row(integration_db_session, ADRESSE_KEY) is None
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"

    async def test_delete_of_an_absent_row_is_done(
        self, integration_db_session, merged_settings
    ):
        """GIVEN a delete diff for a key the table does not hold
        WHEN the drain runs
        THEN nothing is written, nothing is skipped, and the diff is processed."""
        merged_settings()
        payload = {"key": {"cle_interop_ban": "ZZTEST_gone"}}
        row = await _create(integration_db_session, diff_type="delete", payload=payload)

        result = await _drain(integration_db_session)

        assert result["written"] == 0
        assert result["skipped"] == {}
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"

    async def test_target_already_up_to_date_is_not_written(
        self, integration_db_session, merged_settings
    ):
        """GIVEN a target already holding the requested value, 15 cm from the
        payload's point
        WHEN the drain runs
        THEN the write is skipped as already satisfied and the stored point stays as it
        was.

        The same point re-serialised 15 cm away is a no-op."""
        merged_settings()
        await seed_adresse(integration_db_session, ADRESSE_KEY, position=POINT_HEX)
        payload = {
            "key": {"cle_interop_ban": ADRESSE_KEY},
            "new": {"position": PHANTOM_POINT_HEX, "nom_voie": "Rue de la Paix"},
        }
        row = await _create(integration_db_session, payload=payload)

        result = await _drain(integration_db_session)

        assert result["already_satisfied"] == 1
        assert result["written"] == 0
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["position"] == POINT_HEX.lower()  # untouched
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"

    async def test_two_diffs_on_one_key_apply_the_last_one(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN two diffs on the same key, the second carrying the newer value
        WHEN the drain runs
        THEN the last one materialises the row, and both diffs are processed."""
        merged_settings()
        old = await _create(
            integration_db_session,
            payload={"key": {"cle_interop_ban": ADRESSE_KEY}, "new": {"numero": 30}},
        )
        new = await _create(
            integration_db_session,
            payload={"key": {"cle_interop_ban": ADRESSE_KEY}, "new": {"numero": 31}},
        )

        result = await _drain(integration_db_session)

        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["numero"] == 31
        rows = await _reload(integration_db_session, old.id, new.id)
        # the superseded event is done, the newest one carried the target state
        assert rows[old.id].status == "processed"
        assert rows[new.id].status == "processed"
        assert result["written"] == 1
        assert result["already_satisfied"] == 1

    async def test_a_partial_update_fills_the_not_null_columns(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a partial update diff missing the NOT NULL columns
        WHEN the drain runs
        THEN the missing columns are filled from the current row and the upsert goes
        through.

        PostgreSQL validates NOT NULL before the conflict, even on an existing row —
        the NOT NULL columns missing from ``new`` come from the current row, so the
        upsert goes through."""
        merged_settings()
        payload = {"key": {"cle_interop_ban": ADRESSE_KEY}, "new": {"numero": 30}}
        row = await _create(integration_db_session, payload=payload)

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        assert result["skipped"] == {}
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"

    async def test_a_stored_geometry_with_a_nan_coordinate_is_a_difference(
        self, integration_db_session, merged_settings
    ):
        """GIVEN a stored point whose coordinates are NaN and a payload asking for a
        real point
        WHEN the drain runs
        THEN the comparison counts a difference and the row is converged.

        The tolerance converges the row instead of aborting the run."""
        merged_settings()
        await seed_adresse(integration_db_session, ADRESSE_KEY, position=NAN_POINT_HEX)
        payload = {
            "key": {"cle_interop_ban": ADRESSE_KEY},
            # the stored point has NaN coordinates: decodable, but never within
            # any tolerance of the target, and comparing it must not raise
            "new": {"position": POINT_HEX},
        }
        row = await _create(integration_db_session, payload=payload)

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["position"] == POINT_HEX.lower()
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"

    async def test_invalid_payload_is_skipped_and_the_batch_goes_on(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN one diff carrying an unknown column and one valid diff
        WHEN the drain runs
        THEN the first is skipped as unknown_column and the second is written."""
        merged_settings()
        broken = await _create(
            integration_db_session,
            payload={"key": {"cle_interop_ban": ADRESSE_KEY}, "new": {"nope": 1}},
        )
        valid = await _create(integration_db_session)

        result = await _drain(integration_db_session)

        assert result["skipped"] == {"unknown_column": 1}
        assert result["written"] == 1
        rows = await _reload(integration_db_session, broken.id, valid.id)
        assert rows[broken.id].status == "skipped"
        assert rows[broken.id].skip_reason == "unknown_column"
        assert rows[valid.id].status == "processed"


class TestEveryTable:
    """The three merged tables travel through the same port."""

    async def test_a_run_drains_every_external_table(
        self, integration_db_session, merged_settings
    ):
        """GIVEN one diff per external table
        WHEN the drain runs
        THEN the three rows are written, the height and the address array round-trip,
        and the Polygon is promoted to a MultiPolygon."""
        merged_settings()
        await seed_adresse(integration_db_session, ADRESSE_KEY)
        adresse = await _create(integration_db_session)
        rnb = await _create(
            integration_db_session,
            table_name="rnb",
            diff_type="insert",
            payload=RNB_HEIGHT_PAYLOAD,
        )
        parcelle = await _create(
            integration_db_session,
            table_name="parcelle",
            diff_type="insert",
            payload={
                "key": {"reference_cadastrale": "ZZTEST0000000045"},
                "new": {"emprise": POLYGON_HEX},
            },
        )

        result = await _drain(integration_db_session)

        assert result["written"] == 3
        assert result["skipped"] == {}
        assert set(result["per_table"]) == {"adresse", "rnb", "parcelle"}
        rows = await _reload(integration_db_session, adresse.id, rnb.id, parcelle.id)
        assert all(row.status == "processed" for row in rows.values())
        # the height and the address array round-trip through the array cast
        stored = await rnb_row(integration_db_session, RNB_HEIGHT_KEY)
        assert stored["hauteur"] == 1200
        assert stored["cle_interop_ban"] == ["75115_8669_00001"]
        # a Polygon was promoted to MultiPolygon by the payload contract
        outline = await parcelle_row(integration_db_session, "ZZTEST0000000045")
        assert outline["emprise"] == MULTIPOLYGON_HEX.lower()

    async def test_an_empty_geometry_is_written_as_null(
        self, integration_db_session, merged_settings
    ):
        """GIVEN an rnb row holding an outline, and a diff carrying an explicit null
        WHEN the drain runs
        THEN the outline is cleared.

        ``emprise`` is nullable: an explicit null is a value, not a no-op."""
        merged_settings()
        await seed_rnb(integration_db_session, RNB_HEIGHT_KEY)
        row = await _create(
            integration_db_session,
            table_name="rnb",
            payload={"key": {"rnb_id": RNB_HEIGHT_KEY}, "new": {"emprise": None}},
        )

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        stored = await rnb_row(integration_db_session, RNB_HEIGHT_KEY)
        assert stored["emprise"] is None
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"


class TestErrorMapping:
    """SQLSTATE decides the recovery."""

    async def test_a_not_null_violation_is_isolated_and_skipped(
        self, integration_db_session, merged_settings
    ):
        """GIVEN a NOT NULL column and two diffs in the batch, one of them partial
        WHEN the drain runs
        THEN the partial one is skipped as invalid_payload carrying ``23502``, and the
        full one is written.

        ``23502`` is row-level: the offender is skipped, the batch goes on.

        ``rep`` is nullable in the merged table, so the test makes it strict: a
        payload that does not carry it then fails the NOT NULL check, which
        PostgreSQL evaluates *before* the conflict — the same failure class as a NOT
        NULL column the contract cannot know is required. The other row of the batch
        (a full patch) still goes through."""
        merged_settings()
        # the constraint has to hold for the rows already there, and it is what
        # the first payload below then fails to satisfy (two keys: one event per
        # key is claimed per batch, so the pair cannot share a target)
        other_key = "ZZTEST_partial"
        await seed_adresse(integration_db_session, ADRESSE_KEY, rep="A")
        await seed_adresse(integration_db_session, other_key, rep="B")
        await integration_db_session.execute(
            text("ALTER TABLE referentiel_adresse ALTER COLUMN rep SET NOT NULL")
        )
        await integration_db_session.commit()
        offender = await _create(
            integration_db_session,
            payload={"key": {"cle_interop_ban": other_key}, "new": {"numero": 30}},
        )
        full = await _create(
            integration_db_session,
            payload={
                "key": {"cle_interop_ban": ADRESSE_KEY},
                "new": {"numero": 31, "rep": "bis"},
            },
        )
        offender_id, full_id = offender.id, full.id

        result = await _drain(integration_db_session)

        assert result["skipped"] == {"invalid_payload": 1}
        assert result["written"] == 1
        rows = await _reload(integration_db_session, offender_id, full_id)
        assert rows[offender_id].status == "skipped"
        assert rows[offender_id].skip_reason == "invalid_payload"
        assert "23502" in (rows[offender_id].last_error or "")
        assert rows[full_id].status == "processed"
        # the offender's row is untouched, the full patch was applied
        assert (await adresse_row(integration_db_session, other_key))["numero"] == 29
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["numero"] == 31
        assert stored["rep"] == "bis"

    async def test_the_decided_rows_go_back_to_the_queue_too(
        self, integration_db_session, merged_settings
    ):
        """GIVEN one diff the contract rejects and one the CHECK constraint refuses
        WHEN the drain stops on the write error
        THEN both rows are back to pending, the skipped mark rolled back with the rest.

        One transaction per batch: a decision is not durable either. The
        out-of-contract row is classified ``skipped`` in step 2, *before* any write;
        Its mark rides the batch's transaction, so the rollback takes it back
        to ``pending`` — the whole batch is replayed, and the classification is
        deterministic, so the row is skipped again."""
        merged_settings()
        await seed_adresse(integration_db_session, ADRESSE_KEY, rep="A")
        await integration_db_session.execute(
            text(
                "ALTER TABLE referentiel_adresse ADD CONSTRAINT"
                " zztest_numero CHECK (numero < 1000)"
            )
        )
        await integration_db_session.commit()
        # both rows are ``adresse``: the adresse table stops the run, so an
        # rnb row would simply never be claimed and prove nothing
        invalid = await _create(
            integration_db_session,
            payload={"key": {"cle_interop_ban": "ZZTEST_broken"}, "new": {"nope": 1}},
        )
        refused = await _create(
            integration_db_session,
            payload={
                "key": {"cle_interop_ban": ADRESSE_KEY},
                "new": {"numero": 5000, "nom_voie": "Rue Trop Grande"},
            },
        )
        invalid_id, refused_id = invalid.id, refused.id

        with pytest.raises(ReferentielWriteError):
            await _drain(integration_db_session)

        rows = await _reload(integration_db_session, invalid_id, refused_id)
        assert rows[invalid_id].status == "pending"  # not skipped: rolled back
        assert rows[invalid_id].skip_reason is None
        assert rows[refused_id].status == "pending"
        await integration_db_session.execute(
            text("ALTER TABLE referentiel_adresse DROP CONSTRAINT zztest_numero")
        )
        await integration_db_session.commit()

    async def test_a_missing_table_is_a_configuration_failure(
        self, integration_db_session, merged_settings
    ):
        """GIVEN the referentiel_adresse table renamed away
        WHEN the drain runs
        THEN it raises the configuration error, and the diff stays pending with the
        state in its last_error.

        ``42P01`` proves the target is unusable: raise, never skip a row."""
        merged_settings()
        row = await _create(integration_db_session)
        row_id = row.id  # the drain's rollback expires the ORM object
        await integration_db_session.execute(
            text("ALTER TABLE referentiel_adresse RENAME TO referentiel_adresse_off")
        )
        await integration_db_session.commit()

        with pytest.raises(ReferentielWriteForbiddenError) as exc_info:
            await _drain(integration_db_session)

        assert exc_info.value.code == "42P01"
        rows = await _reload(integration_db_session, row_id)
        assert rows[row.id].status == "pending"
        assert rows[row.id].processed_at is None
        assert "42P01" in (rows[row.id].last_error or "")
        await integration_db_session.execute(
            text("ALTER TABLE referentiel_adresse_off RENAME TO referentiel_adresse")
        )
        await integration_db_session.commit()

    async def test_a_failed_batch_is_rolled_back_entirely(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a CHECK constraint and a batch whose second row violates it
        WHEN the drain stops on the write error
        THEN the write of the first row is undone and both diffs are back to pending.

        One transaction per batch: a refused row undoes the whole batch. A ``23514``
        (CHECK) is permanent but *not* row-level — replaying the row alone cannot
        help — so the run stops. The write of the other row, which had already gone
        through in the same transaction, must be gone too: writes and marks share one
        transaction."""
        merged_settings()
        other_key = "ZZTEST_valid_row"
        await seed_adresse(integration_db_session, other_key)
        await integration_db_session.execute(
            text(
                "ALTER TABLE referentiel_adresse ADD CONSTRAINT"
                " zztest_numero CHECK (numero < 1000)"
            )
        )
        await integration_db_session.commit()
        # two different keys, so both are written and each in its own statement:
        # the first goes through, the second is refused
        first = await _create(
            integration_db_session,
            payload={"key": {"cle_interop_ban": other_key}, "new": {"numero": 10}},
        )
        second = await _create(
            integration_db_session,
            payload={
                "key": {"cle_interop_ban": ADRESSE_KEY},
                "new": {"numero": 5000, "nom_voie": "Rue Trop Grande"},
            },
        )

        first_id, second_id = first.id, second.id

        with pytest.raises(ReferentielWriteError):
            await _drain(integration_db_session)

        # the write that had already gone through is rolled back with the rest
        assert (await adresse_row(integration_db_session, other_key))["numero"] == 29
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["numero"] == 29
        assert stored["nom_voie"] == "Rue de la Paix"
        rows = await _reload(integration_db_session, first_id, second_id)
        assert rows[first_id].status == "pending"
        assert rows[second_id].status == "pending"
        assert rows[first_id].last_error is not None
        await integration_db_session.execute(
            text("ALTER TABLE referentiel_adresse DROP CONSTRAINT zztest_numero")
        )
        await integration_db_session.commit()


class TestRunGuard:
    """What disables the drain."""

    async def test_the_drain_needs_no_write_token(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a configured drain
        WHEN it runs
        THEN it writes the merged tables: SQL does not authenticate."""
        merged_settings()
        row = await _create(integration_db_session)

        result = await _drain(integration_db_session)

        assert result["enabled"] is True
        assert result["written"] == 1
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"

    async def test_a_disabled_drain_is_a_silent_noop(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN the drain disabled
        WHEN it runs
        THEN it reports no work, writes nothing and leaves the diff pending."""
        merged_settings(data_diff_external_enabled=False)
        row = await _create(integration_db_session)

        result = await _drain(integration_db_session)

        assert result["enabled"] is False
        assert result["claimed"] == 0
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["numero"] == 29
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "pending"

    async def test_no_injected_writer_still_writes_the_merged_tables(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN no writer injected by the test
        WHEN the drain runs
        THEN it builds the repository from the session the run already holds
        and writes the merged tables."""
        merged_settings()
        row = await _create(integration_db_session)

        result = await drain_external_diffs(integration_db_session)

        assert result["written"] == 1
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["numero"] == 30
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"


class TestDryRun:
    async def test_dry_run_writes_nothing_and_leaves_the_queue_untouched(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a pending diff and a dry run
        WHEN the drain runs
        THEN it counts the write a live run would do and leaves the queue and the
        tables as they were."""
        merged_settings()
        row = await _create(integration_db_session, last_error="502 upstream")

        result = await _drain(integration_db_session, dry_run=True)

        assert result["dry_run"] is True
        assert result["written"] == 1  # what a live run would do
        stored = await adresse_row(integration_db_session, ADRESSE_KEY)
        assert stored["numero"] == 29
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "pending"
        assert rows[row.id].skip_reason is None
        assert rows[row.id].processed_at is None
        assert rows[row.id].diff_payload == ADRESSE_PAYLOAD
        assert rows[row.id].last_error == "502 upstream"  # diagnostics kept


class TestQueueInteraction:
    async def test_internal_diffs_are_left_pending(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a site diff and an external one
        WHEN the drain runs
        THEN only the external one is claimed and processed.

        The applier claims its own family only."""
        merged_settings()
        internal = await _create(
            integration_db_session,
            table_name="site",
            payload={"key": {"id": str(uuid4())}, "new": {"nom": "Site"}},
        )
        external = await _create(integration_db_session)

        result = await _drain(integration_db_session)

        assert result["claimed"] == 1
        rows = await _reload(integration_db_session, internal.id, external.id)
        assert rows[internal.id].status == "pending"
        assert rows[external.id].status == "processed"

    async def test_an_expired_lease_is_reclaimed_before_the_claim(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a diff leased an hour ago
        WHEN the drain runs
        THEN the lease is reclaimed and the diff is processed."""
        merged_settings()
        row = await _create(integration_db_session)
        await integration_db_session.execute(
            text(
                "UPDATE data_diff SET status = 'processing',"
                " updated_at = now() - make_interval(secs => 3600)"
            )
        )
        await integration_db_session.commit()

        result = await _drain(integration_db_session)

        assert result["reclaimed"] == 1
        assert result["written"] == 1
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"

    async def test_pending_left_is_true_when_the_run_stops_on_the_cap(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN a batch cap of one and two pending diffs
        WHEN the drain runs
        THEN one diff is processed and pending_left says the queue has more."""
        merged_settings(
            data_diff_external_batch_size=1, data_diff_external_max_batches_per_run=1
        )
        first = await _create(integration_db_session)
        second = await _create(
            integration_db_session,
            payload={"key": {"cle_interop_ban": "ZZTEST_second"}, "new": {"numero": 1}},
        )

        result = await _drain(integration_db_session)

        assert result["claimed"] == 1
        assert result["pending_left"] is True
        rows = await _reload(integration_db_session, first.id, second.id)
        assert rows[first.id].status == "processed"
        assert rows[second.id].status == "pending"


class TestSpecSanity:
    def test_every_external_table_has_a_merged_twin(self):
        """GIVEN the external table specs
        WHEN each physical table is read
        THEN it is named referentiel_<table>."""
        for table, spec in EXTERNAL_TABLE_SPECS.items():
            assert spec.physical_table == f"referentiel_{table}"

    def test_the_drain_covers_exactly_the_external_tables(self):
        assert external_service.EXTERNAL_TABLES == ("adresse", "parcelle", "rnb")
        assert set(external_service.EXTERNAL_TABLES) == set(EXTERNAL_TABLE_SPECS)

    def test_geometry_columns_drive_the_no_op_detection(self):
        spec: ExternalTableSpec = EXTERNAL_TABLE_SPECS["adresse"]
        assert set(spec.geometry_columns) == {"position"}


class TestTheCountersInvariant:
    async def test_written_plus_satisfied_plus_skipped_is_claimed(
        self, integration_db_session, seeded_adresse, merged_settings
    ):
        """GIVEN four diffs, one per bucket, on distinct keys
        WHEN the drain runs
        THEN the written, satisfied and skipped counters add up to the claimed rows.

        One row per bucket, on distinct keys: no bucket hides another."""
        merged_settings()
        # already satisfied by the geometry tolerance, not by deduplication:
        # the stored point is 15 cm from the one the payload asks for
        await seed_adresse(
            integration_db_session, SATISFIED_KEY, position=POINT_HEX, numero=29
        )
        await _create(integration_db_session)  # written
        await _create(  # already satisfied
            integration_db_session,
            payload={
                "key": {"cle_interop_ban": SATISFIED_KEY},
                "new": {"position": PHANTOM_POINT_HEX, "numero": 29},
            },
        )
        await _create(  # skipped (contract)
            integration_db_session,
            payload={"key": {"cle_interop_ban": "ZZTEST_broken"}, "new": {"nope": 1}},
        )
        await _create(  # target_not_found
            integration_db_session,
            payload={"key": {"cle_interop_ban": "ZZTEST_absent"}, "new": {"numero": 1}},
        )

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        assert result["already_satisfied"] == 1
        # superseded counts inside ``already_satisfied``: an event deduplicated
        # away is not the geometry-tolerance no-op tested here
        assert result["superseded"] == 0
        assert result["skipped"] == {"unknown_column": 1, "target_not_found": 1}
        assert result["claimed"] == 4
        assert (
            result["written"]
            + result["already_satisfied"]
            + sum(result["skipped"].values())
            == result["claimed"]
        )

    async def test_a_stuck_processing_row_does_not_count_as_pending_left(
        self, integration_db_session, merged_settings
    ):
        """GIVEN a diff leased by another worker
        WHEN the drain runs
        THEN it claims nothing and reports no pending left.

        ``pending_left`` reports the *pending* backlog: a fresh lease is
        another worker's business (the lease recovery handles the dead ones)."""
        merged_settings()
        row = await _create(integration_db_session)
        await integration_db_session.execute(
            text("UPDATE data_diff SET status = 'processing'")
        )
        await integration_db_session.commit()

        result = await _drain(integration_db_session)

        assert result["claimed"] == 0
        assert result["pending_left"] is False
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processing"


class TestRnbHeight:
    """``referentiel.rnb.hauteur`` (int4, nullable) round-trips through the drain.

    The data team's writer ships full rows on insert/delete: an undeclared
    ``hauteur`` used to skip the whole payload as ``unknown_column``, taking
    the ``position``/``emprise`` change of the same row with it.
    """

    async def test_a_full_row_insert_writes_the_height(
        self, integration_db_session, merged_settings
    ):
        """GIVEN a full rnb row insert carrying a height
        WHEN the drain runs
        THEN the height is written, like any other column."""
        merged_settings()
        row = await _create(
            integration_db_session,
            table_name="rnb",
            diff_type="insert",
            payload=RNB_HEIGHT_PAYLOAD,
        )

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        assert result["skipped"] == {}
        assert (await rnb_row(integration_db_session, RNB_HEIGHT_KEY))[
            "hauteur"
        ] == 1200
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"

    async def test_the_same_height_again_is_already_satisfied(
        self, integration_db_session, merged_settings
    ):
        """GIVEN the same rnb insert replayed after a first drain
        WHEN the drain runs
        THEN nothing is written and the replay counts as already satisfied."""
        merged_settings()
        await _create(
            integration_db_session,
            table_name="rnb",
            diff_type="insert",
            payload=RNB_HEIGHT_PAYLOAD,
        )
        await _drain(integration_db_session)
        replay = await _create(
            integration_db_session,
            table_name="rnb",
            diff_type="insert",
            payload=RNB_HEIGHT_PAYLOAD,
        )

        result = await _drain(integration_db_session)

        assert result["written"] == 0
        assert result["already_satisfied"] == 1
        rows = await _reload(integration_db_session, replay.id)
        assert rows[replay.id].status == "processed"

    async def test_a_height_change_is_written(
        self, integration_db_session, merged_settings
    ):
        """GIVEN a target holding a height of 1200 and a diff asking for 1500
        WHEN the drain runs
        THEN the new height is written and the diff is processed."""
        merged_settings()
        await seed_rnb(integration_db_session, RNB_HEIGHT_KEY, hauteur=1200)
        row = await _create(
            integration_db_session,
            table_name="rnb",
            payload={
                "key": {"rnb_id": RNB_HEIGHT_KEY},
                "new": {"hauteur": 1500},
                "old": {"hauteur": 1200},
            },
        )

        result = await _drain(integration_db_session)

        assert result["written"] == 1
        assert (await rnb_row(integration_db_session, RNB_HEIGHT_KEY))[
            "hauteur"
        ] == 1500
        rows = await _reload(integration_db_session, row.id)
        assert rows[row.id].status == "processed"
