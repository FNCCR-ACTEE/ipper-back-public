"""Unit tests for the scheduled adresse synchronization service."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from geoalchemy2.shape import from_shape
import pytest
from shapely.geometry import Point as ShapelyPoint
from sqlalchemy.dialects.postgresql import dialect as postgresql_dialect

from app.constants.geo import SRID_WGS_84
from app.exceptions.referentiel import ReferentielUnavailableError
from app.models import Adresse
from app.schemas.geojson import Point as GeoJSONPoint
from app.services import adresse as adresse_service


class _FakeResult:
    """Minimal stand-in for a SQLAlchemy AsyncResult in scripted scenarios."""

    def __init__(self, scalars_all=None, rowcount=0):
        self._scalars_all = scalars_all
        self.rowcount = rowcount

    def scalars(self):
        result = MagicMock()
        result.all.return_value = self._scalars_all or []
        return result


class _ScriptedDb:
    """AsyncSession double executing a pre-scripted sequence of results."""

    def __init__(self, script):
        self.script = list(script)
        self.execute = AsyncMock(side_effect=self._execute)
        self.commit = AsyncMock()
        self.rollback = AsyncMock()

    def _execute(self, *args, **kwargs):
        action = self.script.pop(0)
        if isinstance(action, Exception):
            raise action
        return action


def _make_adresse(cle_interop_ban: str, **kwargs) -> Adresse:
    """Helper to build an Adresse model instance."""
    defaults = {
        "cle_interop_ban": cle_interop_ban,
        "numero": 1,
        "rep": None,
        "nom_voie": "Rue Test",
        "code_postal": "75001",
        "code_insee": "75056",
        "nom_commune": "Paris",
        "nom_ld": None,
        "position": None,
    }
    defaults.update(kwargs)
    return Adresse(**defaults)


def _referentiel_data(cle_interop_ban: str, **overrides) -> dict:
    """Helper to build a raw referentiel row."""
    data = {
        "cle_interop_ban": cle_interop_ban,
        "numero": 1,
        "rep": None,
        "nom_voie": "Rue Test",
        "code_postal": "75001",
        "code_insee": "75056",
        "nom_commune": "Paris",
        "nom_ld": None,
    }
    data.update(overrides)
    return data


class TestAdresseValuesFromReferentielData:
    def test_maps_all_fields_including_position(self):
        data = _referentiel_data(
            "ADR_001",
            numero=42,
            rep="bis",
            nom_voie="Rue API",
            position={"type": "Point", "coordinates": [2.3522, 48.8566]},
        )

        values = adresse_service._adresse_values_from_referentiel_data(data)

        assert values == {
            "cle_interop_ban": "ADR_001",
            "numero": 42,
            "rep": "bis",
            "nom_voie": "Rue API",
            "code_postal": "75001",
            "code_insee": "75056",
            "nom_commune": "Paris",
            "nom_ld": None,
            "position": GeoJSONPoint(
                type="Point", coordinates=[2.3522, 48.8566]
            ).as_wkb(),
        }

    def test_missing_position_maps_to_none(self):
        values = adresse_service._adresse_values_from_referentiel_data(
            _referentiel_data("A")
        )
        assert values["position"] is None


class TestPositionDiffers:
    def test_a_row_without_position_is_never_a_change(self):
        stored = GeoJSONPoint(type="Point", coordinates=[1.0, 1.0]).as_wkb()
        assert adresse_service._position_differs(stored, None) is False

    def test_stored_none_and_a_position_is_a_change(self):
        new = GeoJSONPoint(type="Point", coordinates=[1.0, 1.0]).as_wkb()
        assert adresse_service._position_differs(None, new) is True

    def test_equal_positions_are_unchanged(self):
        pos = GeoJSONPoint(type="Point", coordinates=[1.0, 1.0]).as_wkb()
        assert adresse_service._position_differs(pos, pos) is False

    def test_different_positions_are_a_change(self):
        old = GeoJSONPoint(type="Point", coordinates=[1.0, 1.0]).as_wkb()
        new = GeoJSONPoint(type="Point", coordinates=[2.0, 2.0]).as_wkb()
        assert adresse_service._position_differs(old, new) is True

    def test_the_stored_ewkb_and_the_fresh_wkb_compare_equal(self):
        """The same point, serialised the way each side produces it.

        PostGIS hands a geometry back as EWKB (SRID included), the referentiel
        payload becomes plain WKB: the bytes differ for the same point, so a
        byte comparison would rewrite every referenced address on every sync.
        """
        lon, lat = -0.10795685163744, 47.25409352063037
        stored = from_shape(ShapelyPoint(lon, lat), srid=SRID_WGS_84, extended=True)
        fresh = GeoJSONPoint(type="Point", coordinates=[lon, lat]).as_wkb()
        assert stored.desc != fresh.desc

        assert adresse_service._position_differs(stored, fresh) is False

    def test_a_rounded_coordinate_is_a_change(self):
        """The tolerance stays far below a loss of precision."""
        stored = from_shape(
            ShapelyPoint(-0.10795685163744, 47.25),
            srid=SRID_WGS_84,
            extended=True,
        )
        rounded = GeoJSONPoint(type="Point", coordinates=[-0.107956852, 47.25]).as_wkb()

        assert adresse_service._position_differs(stored, rounded) is True

    def test_a_position_still_held_as_wkt_is_compared(self):
        """A row created earlier in the session holds the value it was given."""
        lon, lat = -0.10795685163744, 47.25409352063037
        fresh = GeoJSONPoint(type="Point", coordinates=[lon, lat]).as_wkb()

        assert adresse_service._position_differs(f"POINT ({lon} {lat})", fresh) is False
        assert (
            adresse_service._position_differs(f"SRID=4326;POINT ({lon} {lat})", fresh)
            is False
        )


class TestReferentielDataDiffers:
    def test_identical_data_is_unchanged(self):
        existing = _make_adresse("ADR_001")
        values = adresse_service._adresse_values_from_referentiel_data(
            _referentiel_data("ADR_001")
        )
        assert adresse_service._referentiel_data_differs(existing, values) is False

    def test_changed_scalar_is_detected(self):
        existing = _make_adresse("ADR_001", nom_voie="Old Street")
        values = adresse_service._adresse_values_from_referentiel_data(
            _referentiel_data("ADR_001", nom_voie="New Street")
        )
        assert adresse_service._referentiel_data_differs(existing, values) is True

    def test_changed_position_is_detected(self):
        existing = _make_adresse(
            "ADR_001",
            position=GeoJSONPoint(type="Point", coordinates=[1.0, 1.0]).as_wkb(),
        )
        values = adresse_service._adresse_values_from_referentiel_data(
            _referentiel_data(
                "ADR_001", position={"type": "Point", "coordinates": [2.0, 2.0]}
            )
        )
        assert adresse_service._referentiel_data_differs(existing, values) is True

    def test_api_without_position_is_unchanged_even_with_stored_position(self):
        existing = _make_adresse(
            "ADR_001",
            position=GeoJSONPoint(type="Point", coordinates=[1.0, 1.0]).as_wkb(),
        )
        values = adresse_service._adresse_values_from_referentiel_data(
            _referentiel_data("ADR_001")
        )
        assert adresse_service._referentiel_data_differs(existing, values) is False


class TestBuildUpsertStmt:
    def test_upsert_updates_fields_and_preserves_position_when_missing(self):
        stmt = adresse_service._build_upsert_stmt(
            [
                adresse_service._adresse_values_from_referentiel_data(
                    _referentiel_data("A")
                )
            ]
        )
        compiled = str(
            stmt.compile(
                dialect=postgresql_dialect(), compile_kwargs={"literal_binds": True}
            )
        )

        assert "ON CONFLICT (cle_interop_ban) DO UPDATE" in compiled
        assert "nom_voie = excluded.nom_voie" in compiled
        assert "updated_at = now()" in compiled
        # Local position survives when the referentiel row carries none.
        assert "coalesce(excluded.position, adresse.position)" in compiled


class TestFetchAdresses:
    async def test_merges_the_chunks_on_the_session_handed_over(self):
        """GIVEN chunked keys
        WHEN the sync fetches them
        THEN every chunk is queried on the sync's own session and merged."""
        db = AsyncMock()

        with patch(
            "app.services.adresse.fetch_adresses_data",
            AsyncMock(
                side_effect=lambda *, cle_interop_bans, **kwargs: {
                    key: _referentiel_data(key) for key in sorted(cle_interop_bans)
                }
            ),
        ) as mock_fetch:
            merged = await adresse_service._fetch_adresses(db, [["A", "B"], ["C"]])

        assert set(merged) == {"A", "B", "C"}
        assert mock_fetch.await_count == 2
        # Every chunk is fetched on the session the sync handed over, so the
        # read reuses the connection instead of opening one per chunk.
        assert all(call.kwargs["session"] is db for call in mock_fetch.await_args_list)

    async def test_a_broken_referentiel_is_not_a_per_chunk_failure(self):
        """An unavailable referentiel propagates, it is not tolerated.

        A partial answer is not meaningful here: a broken referentiel table
        breaks every chunk, so counting it as "one failed chunk" would
        silently freeze the whole sync.
        """
        db = AsyncMock()
        error = ReferentielUnavailableError("fetch_adresse")

        with patch(
            "app.services.adresse.fetch_adresses_data",
            AsyncMock(side_effect=error),
        ):
            with pytest.raises(ReferentielUnavailableError):
                await adresse_service._fetch_adresses(db, [["A"]])

    async def test_the_chunks_never_overlap(self):
        """One session, one query at a time (SQLAlchemy refuses concurrency)."""
        db = AsyncMock()
        in_flight = 0
        overlaps = 0

        async def _fetch(*, cle_interop_bans, **kwargs):
            nonlocal in_flight, overlaps
            in_flight += 1
            overlaps = max(overlaps, in_flight)
            # Yield to the loop: a concurrent coroutine would slip in here.
            await asyncio.sleep(0)
            in_flight -= 1
            return {key: _referentiel_data(key) for key in cle_interop_bans}

        with patch(
            "app.services.adresse.fetch_adresses_data",
            AsyncMock(side_effect=_fetch),
        ):
            merged = await adresse_service._fetch_adresses(db, [["A"], ["B"], ["C"]])

        assert set(merged) == {"A", "B", "C"}
        assert overlaps == 1


class TestUpsertAdresses:
    @pytest.mark.asyncio
    async def test_splits_insert_update_unchanged(self):
        """GIVEN one new key, one changed key and one unchanged key
        WHEN _upsert_adresses runs
        THEN only the first two are written and counts are returned."""
        existing = [_make_adresse("UNCHANGED"), _make_adresse("CHANGED")]
        data = {
            "NEW": _referentiel_data("NEW"),
            "CHANGED": _referentiel_data("CHANGED", nom_voie="Rue Nouvelle"),
            "UNCHANGED": _referentiel_data("UNCHANGED"),
        }
        # Order of the upsert keys follows the dict insertion order.
        data = {
            "NEW": data["NEW"],
            "CHANGED": data["CHANGED"],
            "UNCHANGED": data["UNCHANGED"],
        }

        db = AsyncMock()
        existing_result = _FakeResult(scalars_all=existing)
        db.execute = AsyncMock(side_effect=[existing_result, _FakeResult()])

        inserted, updated, unchanged = await adresse_service._upsert_adresses(db, data)

        assert (inserted, updated, unchanged) == (1, 1, 1)
        # First execute: load existing rows; second: the upsert statement.
        assert db.execute.await_count == 2

    @pytest.mark.asyncio
    async def test_empty_data_is_a_noop(self):
        db = AsyncMock()
        inserted, updated, unchanged = await adresse_service._upsert_adresses(db, {})
        assert (inserted, updated, unchanged) == (0, 0, 0)
        db.execute.assert_not_awaited()


class TestUpsertAdressesChunkedLookup:
    @pytest.mark.asyncio
    async def test_existing_rows_lookup_is_chunked(self, monkeypatch):
        """GIVEN more fetched keys than the per-statement chunk size
        WHEN _upsert_adresses runs
        THEN the existing-rows lookup is split into several SELECT statements,
        each staying below PostgreSQL's 65535 bind-parameters-per-statement
        limit (production dataset: >200k referenced keys)."""
        monkeypatch.setattr(adresse_service, "MAX_KEYS_PER_SELECT", 2)

        keys = [f"K{i}" for i in range(5)]
        data = {key: _referentiel_data(key) for key in keys}
        # Every row already exists with identical values: nothing to write.
        existing = [_make_adresse(key) for key in keys]

        db = AsyncMock()
        db.execute = AsyncMock(
            side_effect=[
                _FakeResult(scalars_all=existing[0:2]),  # chunk [K0, K1]
                _FakeResult(scalars_all=existing[2:4]),  # chunk [K2, K3]
                _FakeResult(scalars_all=existing[4:5]),  # chunk [K4]
            ]
        )

        inserted, updated, unchanged = await adresse_service._upsert_adresses(db, data)

        assert (inserted, updated, unchanged) == (0, 0, 5)
        # 5 keys / chunk size 2 → exactly 3 SELECT statements, no upsert.
        assert db.execute.await_count == 3

        dialect = postgresql_dialect()
        param_counts = [
            len(
                call.args[0]
                .compile(dialect=dialect, compile_kwargs={"render_postcompile": True})
                .params
            )
            for call in db.execute.await_args_list
        ]
        # Each statement stays far below the protocol limit.
        assert param_counts == [2, 2, 1]

    @pytest.mark.asyncio
    async def test_chunked_lookup_keeps_insert_update_unchanged_split(
        self, monkeypatch
    ):
        """GIVEN keys spread across several lookup chunks with mixed states
        WHEN _upsert_adresses runs
        THEN the insert/update/unchanged classification is unaffected by the
        chunking (rows found in later chunks are still compared)."""
        monkeypatch.setattr(adresse_service, "MAX_KEYS_PER_SELECT", 2)

        data = {
            "K0_NEW": _referentiel_data("K0_NEW"),
            "K1_CHANGED": _referentiel_data("K1_CHANGED", nom_voie="Rue Nouvelle"),
            "K2_UNCHANGED": _referentiel_data("K2_UNCHANGED"),
            "K3_UNCHANGED": _referentiel_data("K3_UNCHANGED"),
            "K4_NEW": _referentiel_data("K4_NEW"),
        }
        existing = [
            _make_adresse("K1_CHANGED"),
            _make_adresse("K2_UNCHANGED"),
            _make_adresse("K3_UNCHANGED"),
        ]

        db = AsyncMock()
        db.execute = AsyncMock(
            side_effect=[
                _FakeResult(scalars_all=[existing[0]]),  # chunk [K0_NEW, K1_CHANGED]
                _FakeResult(scalars_all=existing[1:]),  # chunk [K2, K3]
                _FakeResult(scalars_all=[]),  # chunk [K4_NEW]: not in DB
                _FakeResult(),  # single upsert batch (2 rows)
            ]
        )

        inserted, updated, unchanged = await adresse_service._upsert_adresses(db, data)

        assert (inserted, updated, unchanged) == (2, 1, 2)
        assert db.execute.await_count == 4


class TestDeleteUnreferencedAdresses:
    @pytest.mark.asyncio
    async def test_deletes_candidates_in_batches(self):
        """GIVEN two candidates and a batch size of 2
        WHEN _delete_unreferenced_adresses runs
        THEN the candidates temp table is built, the batch is deleted and the
        temp table dropped."""
        db = _ScriptedDb(
            [
                # Setup: drop/create temp table + candidates scan.
                _FakeResult(),
                _FakeResult(),
                _FakeResult(),
                # Batch 1: select 2 keys → delete them.
                _FakeResult(scalars_all=["K1", "K2"]),
                _FakeResult(),
                # Batch 2: nothing left.
                _FakeResult(scalars_all=[]),
                # Teardown.
                _FakeResult(),
            ]
        )

        deleted = await adresse_service._delete_unreferenced_adresses(
            db, grace_days=7, batch_size=2
        )

        assert deleted == 2
        assert db.commit.await_count == 4  # candidates, batch, empty batch, teardown
        assert db.rollback.await_count == 0
        assert db.execute.await_count == 7

    @pytest.mark.asyncio
    async def test_retries_batch_after_fk_race(self):
        """GIVEN a candidate becomes referenced between the scan and its batch
        WHEN the batch delete hits a FK violation
        THEN the now-referenced candidate is dropped from the temp table and
        the batch is retried with the remaining keys."""
        from sqlalchemy.exc import IntegrityError

        db = _ScriptedDb(
            [
                # Setup.
                _FakeResult(),
                _FakeResult(),
                _FakeResult(),
                # Batch 1: K1+K2 selected, delete fails on the FK.
                _FakeResult(scalars_all=["K1", "K2"]),
                IntegrityError("DELETE", {}, Exception("fk")),
                # Recovery: drop now-referenced candidates (K1 removed).
                _FakeResult(rowcount=1),
                # Retry: only K2 left.
                _FakeResult(scalars_all=["K2"]),
                _FakeResult(),
                # Batch 2: nothing left.
                _FakeResult(scalars_all=[]),
                # Teardown.
                _FakeResult(),
            ]
        )

        deleted = await adresse_service._delete_unreferenced_adresses(
            db, grace_days=7, batch_size=10
        )

        assert deleted == 1
        assert db.rollback.await_count == 1

    @pytest.mark.asyncio
    async def test_raises_when_fk_violation_is_not_a_race(self):
        """GIVEN a persistent FK violation with no candidate to remove
        WHEN the recovery step removes nothing
        THEN the error is re-raised instead of looping forever."""
        from sqlalchemy.exc import IntegrityError

        db = _ScriptedDb(
            [
                _FakeResult(),
                _FakeResult(),
                _FakeResult(),
                _FakeResult(scalars_all=["K1"]),
                IntegrityError("DELETE", {}, Exception("fk")),
                # Recovery removes nothing → the violation is not a race.
                _FakeResult(rowcount=0),
            ]
        )

        with pytest.raises(IntegrityError):
            await adresse_service._delete_unreferenced_adresses(
                db, grace_days=7, batch_size=10
            )

        assert db.rollback.await_count == 1


class TestSyncAdresses:
    @pytest.mark.asyncio
    async def test_orchestrates_fetch_upsert_cleanup(self):
        """GIVEN referenced keys resolved by the mocked internals
        WHEN sync_adresses runs
        THEN it commits after the upsert and returns the aggregated stats."""
        db = AsyncMock()
        mock_settings = MagicMock()
        mock_settings.adresse_sync_cleanup_grace_days = 7
        mock_settings.adresse_sync_cleanup_batch_size = 10000

        with (
            patch(
                "app.services.adresse.get_rnb_referentiel_settings",
                return_value=mock_settings,
            ),
            patch(
                "app.services.adresse._get_referenced_cle_interop_bans",
                AsyncMock(return_value=["A", "B", "C"]),
            ),
            patch(
                "app.services.adresse._fetch_adresses",
                AsyncMock(return_value={"A": _referentiel_data("A")}),
            ),
            patch(
                "app.services.adresse._upsert_adresses",
                AsyncMock(return_value=(1, 0, 1)),
            ),
            patch(
                "app.services.adresse._delete_unreferenced_adresses",
                AsyncMock(return_value=5),
            ) as mock_cleanup,
        ):
            result = await adresse_service.sync_adresses(db)

        assert result == {
            "referenced_total": 3,
            "fetched": 1,
            "inserted": 1,
            "updated": 0,
            "unchanged": 1,
            "missing_from_referentiel": 2,  # B and C: referenced, not returned
            "deleted_unreferenced": 5,
        }
        db.commit.assert_awaited_once()
        mock_cleanup.assert_awaited_once_with(db, grace_days=7, batch_size=10000)
