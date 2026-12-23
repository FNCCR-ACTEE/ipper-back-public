"""Unit tests for the consent-driven Enedis sync service."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.exceptions.enedis import (
    EnedisSgeConsentRefusedError,
    EnedisSgeHistoryDepthError,
    EnedisSgeInvalidRequestError,
    EnedisSgeMeasureUnavailableError,
    EnedisSgePointNotFoundError,
    EnedisSgeTimeoutError,
)
from app.integrations.enedis.index_service import LectureIndex
from app.integrations.enedis.mesures_service import MesureMensuelle
from app.services.consommation_pdl import UpsertAPIResult
from app.services.enedis_sync import (
    DISTRIBUTEUR_ENEDIS,
    backfill_all_consented_ops,
    compute_backfill_window,
    compute_sliding_window,
    defer_op_backfill,
    defer_op_verification,
    defer_pdl_backfill,
    defer_pdl_verification,
    first_of_current_month,
    is_enedis_pdl,
    is_prm_identifier,
    iter_chunks,
    mesures_to_releves,
    months_back,
    sync_pdl_readings,
    upsert_sync_state,
    verify_all_electricity_pdls,
)


def _mesure(
    annee: int, mois: int, valeur: float, nature: str | None
) -> MesureMensuelle:
    return MesureMensuelle(
        annee=annee,
        mois=mois,
        valeur_kwh=valeur,
        unite="kwh",
        nature=nature,
        date_debut=date(annee, mois, 1),
        date_fin=date(annee + (mois == 12), mois % 12 + 1, 1),
    )


def _fake_settings(**overrides):
    defaults = {
        "sync_enabled": True,
        "sync_start_date": date(2020, 1, 1),
        "sync_window_months": 6,
        "sync_chunk_months": 12,
        "sync_defer_spacing_seconds": 2,
        "index_fallback_enabled": True,
        "index_fallback_on_empty": True,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class TestWindowMath:
    def test_first_of_current_month(self):
        assert first_of_current_month(date(2026, 7, 30)) == date(2026, 7, 1)
        assert first_of_current_month(date(2026, 7, 1)) == date(2026, 7, 1)

    def test_months_back_within_year(self):
        assert months_back(date(2026, 8, 1), 6) == date(2026, 2, 1)

    def test_months_back_across_year_boundary(self):
        assert months_back(date(2026, 1, 1), 6) == date(2025, 7, 1)
        assert months_back(date(2026, 3, 15), 12) == date(2025, 3, 1)

    def test_compute_backfill_window_clamped_to_history_floor(self):
        # sync_start_date (2020-01-01) is older than the SGE 36-month rolling
        # depth: the start is clamped to the first complete month within it.
        with patch(
            "app.services.enedis_sync.get_enedis_sge_settings",
            return_value=_fake_settings(),
        ):
            assert compute_backfill_window(date(2026, 7, 30)) == (
                date(2023, 8, 1),
                date(2026, 7, 1),
            )

    def test_compute_backfill_window_recent_start_date_kept(self):
        with patch(
            "app.services.enedis_sync.get_enedis_sge_settings",
            return_value=_fake_settings(sync_start_date=date(2026, 1, 1)),
        ):
            assert compute_backfill_window(date(2026, 7, 30)) == (
                date(2026, 1, 1),
                date(2026, 7, 1),
            )

    def test_compute_sliding_window(self):
        assert compute_sliding_window(date(2026, 8, 1), 6) == (
            date(2026, 2, 1),
            date(2026, 8, 1),
        )

    def test_compute_sliding_window_across_year_boundary(self):
        assert compute_sliding_window(date(2026, 1, 15), 6) == (
            date(2025, 7, 1),
            date(2026, 1, 1),
        )

    def test_iter_chunks_newest_first(self):
        chunks = iter_chunks(date(2020, 1, 1), date(2021, 8, 1), 12)
        assert chunks == [
            (date(2020, 8, 1), date(2021, 8, 1)),
            (date(2020, 1, 1), date(2020, 8, 1)),
        ]

    def test_iter_chunks_single_window(self):
        assert iter_chunks(date(2026, 2, 1), date(2026, 8, 1), 12) == [
            (date(2026, 2, 1), date(2026, 8, 1)),
        ]

    def test_iter_chunks_empty_window(self):
        assert iter_chunks(date(2026, 8, 1), date(2026, 8, 1), 12) == []


class TestMesuresToReleves:
    def test_maps_fields_and_passes_raw_nature_through(self):
        """The raw SGE nature ('B'/'E'/'BRUT'...) is passed untouched:
        normalization onto the stored domain is upsert_from_api's job."""
        releves = mesures_to_releves(
            [
                _mesure(2025, 1, 120.5, "B"),
                _mesure(2025, 2, 98.0, "E"),
                _mesure(2025, 3, 100.0, "BRUT"),
                _mesure(2025, 4, 100.0, None),
            ]
        )
        assert [(r.annee, r.mois, r.valeur, r.nature) for r in releves] == [
            (2025, 1, 120.5, "B"),
            (2025, 2, 98.0, "E"),
            (2025, 3, 100.0, "BRUT"),
            (2025, 4, 100.0, None),
        ]

    def test_empty_list(self):
        assert mesures_to_releves([]) == []


class TestSyncPdlReadings:
    @pytest.fixture(autouse=True)
    def _no_remembered_source(self):
        """Default: PDL never synced (no watermark) and no INDEX readings, so
        the ENERGIE-only scenarios below behave as before the fallback."""
        with (
            patch(
                "app.services.enedis_sync.get_sync_state",
                AsyncMock(return_value=None),
            ),
            patch(
                "app.services.enedis_sync.consulter_index_lectures",
                AsyncMock(return_value=[]),
            ),
        ):
            yield

    def _pdl(self):
        return SimpleNamespace(id=uuid.uuid4(), pdl_identifier="12345678901234")

    def _patches(self, consulter_side_effect, upsert_results=None):
        """Patch the SGE call, the persistence upsert and the watermark write."""
        if upsert_results is not None:
            upsert = AsyncMock(side_effect=upsert_results)
        else:
            upsert = AsyncMock(return_value=UpsertAPIResult(created=1))
        return (
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "app.services.enedis_sync.consulter_mesures_mensuelles",
                AsyncMock(side_effect=consulter_side_effect),
            ),
            patch("app.services.enedis_sync.upsert_from_api", upsert),
            patch("app.services.enedis_sync.upsert_sync_state", AsyncMock()),
        )

    async def test_success_accumulates_counters_over_chunks(self):
        """GIVEN a 2-chunk window WHEN both SGE calls succeed
        THEN counters accumulate and the watermark records a success."""
        pdl = self._pdl()
        mesures = [_mesure(2025, 1, 100.0, "B")]
        p_settings, p_sge, p_upsert, p_state = self._patches(
            consulter_side_effect=[mesures, mesures],
            upsert_results=[
                UpsertAPIResult(created=12),
                UpsertAPIResult(created=5, updated=2),
            ],
        )
        with p_settings, p_sge as sge, p_upsert, p_state as state:
            result = await sync_pdl_readings(
                AsyncMock(), pdl, date(2020, 1, 1), date(2021, 8, 1)
            )

        assert result["status"] == "success"
        assert result["created"] == 17
        assert result["updated"] == 2
        assert sge.await_count == 2
        state.assert_awaited_once()
        assert state.await_args.kwargs["success"] is True

    async def test_history_depth_stops_iteration_and_keeps_newer_chunks(self):
        """GIVEN the older chunk exceeds the SGE history depth
        WHEN sync runs newest-first
        THEN the newer chunk is kept and the run ends as history_clamped."""
        pdl = self._pdl()
        p_settings, p_sge, p_upsert, p_state = self._patches(
            consulter_side_effect=[
                [_mesure(2025, 1, 100.0, "B")],
                EnedisSgeHistoryDepthError("SGT5O9"),
            ],
            upsert_results=[UpsertAPIResult(created=12)],
        )
        with p_settings, p_sge, p_upsert as upsert, p_state as state:
            result = await sync_pdl_readings(
                AsyncMock(), pdl, date(2020, 1, 1), date(2021, 8, 1)
            )

        assert result["status"] == "history_clamped"
        assert result["created"] == 12
        upsert.assert_awaited_once()
        assert state.await_args.kwargs["success"] is True

    async def test_consent_refused_records_rejection_without_raising(self):
        pdl = self._pdl()
        p_settings, p_sge, p_upsert, p_state = self._patches(
            consulter_side_effect=EnedisSgeConsentRefusedError(pdl.pdl_identifier),
        )
        with p_settings, p_sge, p_upsert as upsert, p_state as state:
            result = await sync_pdl_readings(
                AsyncMock(), pdl, date(2026, 2, 1), date(2026, 8, 1)
            )

        assert result["status"] == "rejected"
        assert result["sge_code"] == "SGT4G2"
        upsert.assert_not_awaited()
        assert state.await_args.kwargs["success"] is False
        assert state.await_args.kwargs["sge_code"] == "SGT4G2"

    async def test_point_not_found_records_rejection_without_raising(self):
        pdl = self._pdl()
        p_settings, p_sge, p_upsert, p_state = self._patches(
            consulter_side_effect=EnedisSgePointNotFoundError(pdl.pdl_identifier),
        )
        with p_settings, p_sge, p_upsert, p_state as state:
            result = await sync_pdl_readings(
                AsyncMock(), pdl, date(2026, 2, 1), date(2026, 8, 1)
            )

        assert result["status"] == "rejected"
        assert result["sge_code"] == "SGT4F6"
        assert state.await_args.kwargs["sge_code"] == "SGT4F6"

    async def test_transient_error_records_attempt_and_reraises(self):
        """Timeouts bubble up so the Procrastinate retry strategy takes over,
        but the failed attempt is still recorded on the watermark."""
        pdl = self._pdl()
        p_settings, p_sge, p_upsert, p_state = self._patches(
            consulter_side_effect=EnedisSgeTimeoutError(),
        )
        with p_settings, p_sge, p_upsert, p_state as state:
            with pytest.raises(EnedisSgeTimeoutError):
                await sync_pdl_readings(
                    AsyncMock(), pdl, date(2026, 2, 1), date(2026, 8, 1)
                )

        state.assert_awaited_once()
        assert state.await_args.kwargs["success"] is False

    async def test_backfill_flag_forwarded_to_success_watermark(self):
        pdl = self._pdl()
        p_settings, p_sge, p_upsert, p_state = self._patches(
            consulter_side_effect=[[_mesure(2025, 1, 100.0, "B")]],
        )
        with p_settings, p_sge, p_upsert, p_state as state:
            result = await sync_pdl_readings(
                AsyncMock(), pdl, date(2026, 2, 1), date(2026, 8, 1), backfill=True
            )

        assert result["status"] == "success"
        assert state.await_args.kwargs["success"] is True
        assert state.await_args.kwargs["backfill"] is True

    async def test_history_clamped_still_marks_backfill_complete(self):
        """Chunks beyond the SGE history depth are forever unfetchable, so a
        clamped backfill still counts as complete."""
        pdl = self._pdl()
        p_settings, p_sge, p_upsert, p_state = self._patches(
            consulter_side_effect=[
                [_mesure(2025, 1, 100.0, "B")],
                EnedisSgeHistoryDepthError("SGT5O9"),
            ],
            upsert_results=[UpsertAPIResult(created=12)],
        )
        with p_settings, p_sge, p_upsert, p_state as state:
            result = await sync_pdl_readings(
                AsyncMock(), pdl, date(2020, 1, 1), date(2021, 8, 1), backfill=True
            )

        assert result["status"] == "history_clamped"
        assert state.await_args.kwargs["success"] is True
        assert state.await_args.kwargs["backfill"] is True

    async def test_rejection_never_marks_backfill_complete(self):
        pdl = self._pdl()
        p_settings, p_sge, p_upsert, p_state = self._patches(
            consulter_side_effect=EnedisSgeConsentRefusedError(pdl.pdl_identifier),
        )
        with p_settings, p_sge, p_upsert, p_state as state:
            result = await sync_pdl_readings(
                AsyncMock(), pdl, date(2026, 2, 1), date(2026, 8, 1), backfill=True
            )

        assert result["status"] == "rejected"
        assert state.await_args.kwargs["success"] is False
        assert "backfill" not in state.await_args.kwargs


class TestSyncPdlReadingsIndexFallback:
    """ENERGIE -> INDEX fallback of ``sync_pdl_readings`` (C1-C4 meters)."""

    def _pdl(self):
        return SimpleNamespace(id=uuid.uuid4(), pdl_identifier="23582199672796")

    @staticmethod
    def _lecture(jour: date) -> LectureIndex:
        return LectureIndex(
            jour=jour,
            heure=None,
            valeur_wh=0,
            iv=0,
            calendrier="D",
            classe="BASE",
            contexte_releve="FMR",
            type_releve="RC",
            motif_releve=None,
        )

    def _patches(
        self,
        energie_side_effect,
        *,
        index_side_effect=None,
        convert_side_effect=None,
        state=None,
        settings=None,
    ):
        upsert = AsyncMock(return_value=UpsertAPIResult(created=3))
        return SimpleNamespace(
            settings=patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=settings or _fake_settings(),
            ),
            energie=patch(
                "app.services.enedis_sync.consulter_mesures_mensuelles",
                AsyncMock(side_effect=energie_side_effect),
            ),
            index=patch(
                "app.services.enedis_sync.consulter_index_lectures",
                AsyncMock(
                    side_effect=index_side_effect
                    if index_side_effect is not None
                    else [[self._lecture(date(2025, 1, 1))]] * 5
                ),
            ),
            convert=patch(
                "app.services.enedis_sync.index_vers_mesures_mensuelles",
                MagicMock(
                    side_effect=convert_side_effect
                    if convert_side_effect is not None
                    else lambda *a, **k: [_mesure(2025, 1, 10.0, "B")]
                ),
            ),
            state=patch(
                "app.services.enedis_sync.get_sync_state",
                AsyncMock(return_value=state),
            ),
            upsert=patch("app.services.enedis_sync.upsert_from_api", upsert),
            watermark=patch("app.services.enedis_sync.upsert_sync_state", AsyncMock()),
        )

    async def _run(self, p, pdl, *, backfill=False, window=None):
        debut, fin = window or (date(2020, 1, 1), date(2021, 8, 1))
        with (
            p.settings,
            p.energie as energie,
            p.index as index,
            p.convert as convert,
            p.state,
            p.upsert as upsert,
            p.watermark as watermark,
        ):
            result = await sync_pdl_readings(
                AsyncMock(), pdl, debut, fin, backfill=backfill
            )
        return result, SimpleNamespace(
            energie=energie,
            index=index,
            convert=convert,
            upsert=upsert,
            watermark=watermark,
        )

    async def test_measure_unavailable_on_newest_chunk_switches_to_index(self):
        """GIVEN ENERGIE refused on the newest chunk (SGT4G3)
        WHEN the 2-chunk sync runs
        THEN both chunks are read as INDEX, converted once, upserted once and
        the watermark remembers the INDEX source."""
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune")
        )

        result, mocks = await self._run(p, pdl)

        assert result["status"] == "success"
        assert result["source"] == "index"
        assert result["created"] == 3
        assert mocks.energie.await_count == 1
        assert mocks.index.await_count == 2
        # One probe conversion on the newest chunk + one final conversion.
        assert mocks.convert.call_count == 2
        final_call = mocks.convert.call_args_list[-1]
        assert final_call.args[1:3] == (date(2020, 1, 1), date(2021, 8, 1))
        mocks.upsert.assert_awaited_once()
        assert mocks.watermark.await_args.kwargs["readings_source"] == "index"
        assert mocks.watermark.await_args.kwargs["success"] is True

    async def test_empty_energie_probes_index(self):
        pdl = self._pdl()
        p = self._patches(energie_side_effect=[[]])

        result, mocks = await self._run(
            p, pdl, window=(date(2021, 1, 1), date(2021, 8, 1))
        )

        assert result["source"] == "index"
        assert mocks.index.await_count == 1

    async def test_empty_probe_on_empty_energie_continues_energie(self):
        """ENERGIE empty on the newest chunk (meter not yet commissioned?)
        and no INDEX either: older chunks are still tried in ENERGIE, INDEX
        is never probed again, and ENERGIE data found there wins."""
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=[[], [_mesure(2020, 6, 5.0, "B")]],
            index_side_effect=[[]],
            convert_side_effect=lambda *a, **k: [],
        )

        result, mocks = await self._run(p, pdl)

        assert result["status"] == "success"
        assert result["source"] == "energie"
        assert mocks.energie.await_count == 2
        assert mocks.index.await_count == 1
        assert mocks.watermark.await_args.kwargs["readings_source"] == "energie"

    async def test_refusal_without_index_is_a_rejection(self):
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune"),
            index_side_effect=[[]],
            convert_side_effect=lambda *a, **k: [],
        )

        result, mocks = await self._run(p, pdl)

        assert result["status"] == "rejected"
        assert result["sge_code"] == "SGT4G3"
        assert mocks.energie.await_count == 1  # nothing older is tried
        assert mocks.watermark.await_args.kwargs["success"] is False
        assert mocks.watermark.await_args.kwargs["sge_code"] == "SGT4G3"
        mocks.upsert.assert_not_awaited()

    async def test_refusal_on_older_chunk_after_energie_data_is_a_clamp(self):
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=[
                [_mesure(2021, 5, 5.0, "B")],
                EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune"),
            ]
        )

        result, mocks = await self._run(p, pdl)

        assert result["status"] == "history_clamped"
        assert result["source"] == "energie"
        mocks.index.assert_not_awaited()

    async def test_remembered_index_source_skips_energie_on_monthly_run(self):
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=AssertionError("ENERGIE must not be called"),
            state=SimpleNamespace(readings_source="index"),
        )

        result, mocks = await self._run(p, pdl)

        assert result["source"] == "index"
        mocks.energie.assert_not_awaited()
        assert mocks.index.await_count == 2
        assert mocks.convert.call_count == 1

    async def test_backfill_reprobes_energie_and_resets_the_source(self):
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=[[_mesure(2021, 5, 5.0, "B")]] * 2,
            state=SimpleNamespace(readings_source="index"),
        )

        result, mocks = await self._run(p, pdl, backfill=True)

        assert result["source"] == "energie"
        assert mocks.energie.await_count == 2
        mocks.index.assert_not_awaited()
        assert mocks.watermark.await_args.kwargs["readings_source"] == "energie"

    async def test_remembered_index_source_without_readings_reprobes_energie(self):
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=[[_mesure(2021, 5, 5.0, "B")]],
            index_side_effect=[[]],
            state=SimpleNamespace(readings_source="index"),
        )

        result, mocks = await self._run(
            p, pdl, window=(date(2021, 1, 1), date(2021, 8, 1))
        )

        assert result["source"] == "energie"
        assert mocks.watermark.await_args.kwargs["readings_source"] == "energie"

    async def test_fallback_disabled_records_rejection_without_raising(self):
        """Switched off, a refusal is the plain rejection it was before."""
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune"),
            settings=_fake_settings(index_fallback_enabled=False),
        )

        result, mocks = await self._run(p, pdl)

        assert result["status"] == "rejected"
        assert result["sge_code"] == "SGT4G3"
        mocks.index.assert_not_awaited()
        assert mocks.watermark.await_args.kwargs["success"] is False
        assert mocks.watermark.await_args.kwargs["sge_code"] == "SGT4G3"

    async def test_fallback_disabled_invalid_request_is_raised(self):
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=EnedisSgeInvalidRequestError("pas incorrects"),
            settings=_fake_settings(index_fallback_enabled=False),
        )

        with pytest.raises(EnedisSgeInvalidRequestError):
            await self._run(p, pdl)

    async def test_history_depth_inside_index_loop_clamps(self):
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune"),
            index_side_effect=[
                [self._lecture(date(2021, 5, 1))],
                EnedisSgeHistoryDepthError("SGT5O9"),
            ],
        )

        result, mocks = await self._run(p, pdl, backfill=True)

        assert result["status"] == "history_clamped"
        assert result["source"] == "index"
        assert mocks.watermark.await_args.kwargs["backfill"] is True

    async def test_consent_refused_inside_index_loop_is_rejected(self):
        pdl = self._pdl()
        p = self._patches(
            energie_side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune"),
            index_side_effect=[
                [self._lecture(date(2021, 5, 1))],
                EnedisSgeConsentRefusedError(pdl.pdl_identifier),
            ],
        )

        result, mocks = await self._run(p, pdl)

        assert result["status"] == "rejected"
        assert result["sge_code"] == "SGT4G2"
        mocks.upsert.assert_not_awaited()


class TestUpsertSyncState:
    def _db_with_state(self, state):
        db = AsyncMock()
        db.add = MagicMock()
        result = SimpleNamespace(scalar_one_or_none=lambda: state)
        db.execute.return_value = result
        return db

    async def test_success_with_backfill_sets_marker(self):
        db = self._db_with_state(None)

        await upsert_sync_state(
            db,
            uuid.uuid4(),
            window=(date(2023, 8, 1), date(2026, 8, 1)),
            success=True,
            backfill=True,
        )

        state = db.add.call_args.args[0]
        assert state.last_success_at is not None
        assert state.backfill_completed_at == state.last_success_at
        db.commit.assert_awaited_once()

    async def test_monthly_success_preserves_existing_marker(self):
        existing = SimpleNamespace(backfill_completed_at="sentinel")
        db = self._db_with_state(existing)

        await upsert_sync_state(
            db,
            uuid.uuid4(),
            window=(date(2026, 2, 1), date(2026, 8, 1)),
            success=True,
        )

        assert existing.backfill_completed_at == "sentinel"
        assert existing.last_success_at is not None

    async def test_failure_never_sets_marker(self):
        db = self._db_with_state(None)

        await upsert_sync_state(
            db,
            uuid.uuid4(),
            window=(date(2023, 8, 1), date(2026, 8, 1)),
            success=False,
            error="boom",
            backfill=True,
        )

        state = db.add.call_args.args[0]
        assert state.last_success_at is None
        assert state.backfill_completed_at is None

    async def test_code_longer_than_the_column_is_truncated(self):
        """``last_sge_code`` is a VARCHAR(10): an OAuth2 or upstream code
        (GRDF) must not turn the recorded failure into a database error."""
        db = self._db_with_state(None)

        await upsert_sync_state(
            db,
            uuid.uuid4(),
            window=(date(2026, 5, 1), date(2026, 11, 1)),
            success=False,
            error="GRDF indisponible",
            sge_code="temporarily_unavailable",
        )

        state = db.add.call_args.args[0]
        assert state.last_sge_code == "temporaril"
        assert state.last_error == "GRDF indisponible"


def _mock_task():
    """Mock a Procrastinate task's ``configure().defer_async()`` chain."""
    configured = AsyncMock()
    task = MagicMock()
    task.configure.return_value = configured
    return task, configured


class TestDeferOpBackfill:
    def _window(self):
        with patch(
            "app.services.enedis_sync.get_enedis_sge_settings",
            return_value=_fake_settings(),
        ):
            return compute_backfill_window(date.today())

    async def test_defers_with_dedicated_lock_and_backfill_flag(self):
        task, configured = _mock_task()
        date_debut, date_fin = self._window()

        with (
            patch("app.worker.tasks.enedis_sync.sync_enedis_op", task),
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
        ):
            assert await defer_op_backfill("123456789") is True

        task.configure.assert_called_once_with(
            queueing_lock="enedis-backfill-op-123456789"
        )
        configured.defer_async.assert_awaited_once_with(
            op_id="123456789",
            date_debut=date_debut.isoformat(),
            date_fin=date_fin.isoformat(),
            backfill=True,
        )

    async def test_already_enqueued_returns_false(self):
        from procrastinate.exceptions import AlreadyEnqueued

        task, configured = _mock_task()
        configured.defer_async.side_effect = AlreadyEnqueued("already queued")

        with (
            patch("app.worker.tasks.enedis_sync.sync_enedis_op", task),
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
        ):
            assert await defer_op_backfill("123456789") is False

    async def test_generic_defer_failure_swallowed(self):
        task, configured = _mock_task()
        configured.defer_async.side_effect = RuntimeError("broker down")

        with (
            patch("app.worker.tasks.enedis_sync.sync_enedis_op", task),
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
        ):
            assert await defer_op_backfill("123456789") is False


class TestDeferPdlBackfill:
    async def test_defers_with_dedicated_lock_spacing_and_flag(self):
        task, configured = _mock_task()
        pdl_id = uuid.uuid4()

        with (
            patch("app.worker.tasks.enedis_sync.sync_enedis_pdl", task),
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
        ):
            date_debut, date_fin = compute_backfill_window(date.today())
            assert (
                await defer_pdl_backfill(pdl_id, "123456789", schedule_in_seconds=4)
                is True
            )

        task.configure.assert_called_once_with(
            schedule_in={"seconds": 4},
            queueing_lock=f"enedis-backfill-pdl-{pdl_id}",
        )
        configured.defer_async.assert_awaited_once_with(
            pdl_id=str(pdl_id),
            date_debut=date_debut.isoformat(),
            date_fin=date_fin.isoformat(),
            backfill=True,
        )

    async def test_already_enqueued_returns_false(self):
        from procrastinate.exceptions import AlreadyEnqueued

        task, configured = _mock_task()
        configured.defer_async.side_effect = AlreadyEnqueued("already queued")

        with (
            patch("app.worker.tasks.enedis_sync.sync_enedis_pdl", task),
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
        ):
            assert await defer_pdl_backfill(uuid.uuid4(), "123456789") is False

    async def test_generic_defer_failure_swallowed(self):
        task, configured = _mock_task()
        configured.defer_async.side_effect = RuntimeError("broker down")

        with (
            patch("app.worker.tasks.enedis_sync.sync_enedis_pdl", task),
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
        ):
            assert await defer_pdl_backfill(uuid.uuid4(), "123456789") is False


class TestBackfillAllConsentedOps:
    def _session_with_rows(self, rows):
        session = AsyncMock()
        result = SimpleNamespace(all=lambda: rows)
        session.execute.return_value = result
        return session

    async def test_defers_pending_pdls_with_global_stagger(self):
        """GIVEN 3 pending PDLs across 2 OPs
        WHEN the sweep runs
        THEN each PDL is deferred with a globally staggered schedule and the
        counters aggregate per-PDL and per-OP totals."""
        p1, p2, p3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        session = self._session_with_rows(
            [(p1, "111111111"), (p2, "111111111"), (p3, "222222222")]
        )
        defer = AsyncMock(return_value=True)

        with (
            patch("app.services.enedis_sync.defer_pdl_backfill", defer),
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
        ):
            result = await backfill_all_consented_ops(session)

        assert result == {"total_ops": 2, "total_pdls": 3, "deferred": 3}
        defer.assert_any_await(p1, "111111111", schedule_in_seconds=0)
        defer.assert_any_await(p2, "111111111", schedule_in_seconds=2)
        defer.assert_any_await(p3, "222222222", schedule_in_seconds=4)

    async def test_counts_only_newly_deferred_jobs(self):
        p1, p2 = uuid.uuid4(), uuid.uuid4()
        session = self._session_with_rows([(p1, "111111111"), (p2, "111111111")])
        defer = AsyncMock(side_effect=[True, False])

        with (
            patch("app.services.enedis_sync.defer_pdl_backfill", defer),
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
        ):
            result = await backfill_all_consented_ops(session)

        assert result == {"total_ops": 1, "total_pdls": 2, "deferred": 1}

    async def test_no_pending_pdls_is_a_noop(self):
        session = self._session_with_rows([])
        defer = AsyncMock()

        with patch("app.services.enedis_sync.defer_pdl_backfill", defer):
            result = await backfill_all_consented_ops(session)

        assert result == {"total_ops": 0, "total_pdls": 0, "deferred": 0}
        defer.assert_not_awaited()


class TestSyncDisabledKillSwitch:
    """ENEDIS_SGE_SYNC_ENABLED=false stops jobs from ever being enqueued."""

    @staticmethod
    def _disabled_settings():
        return patch(
            "app.services.enedis_sync.get_enedis_sge_settings",
            return_value=_fake_settings(sync_enabled=False),
        )

    async def test_defer_op_backfill_does_not_enqueue(self):
        task, configured = _mock_task()

        with (
            patch("app.worker.tasks.enedis_sync.sync_enedis_op", task),
            self._disabled_settings(),
        ):
            assert await defer_op_backfill("123456789") is False

        task.configure.assert_not_called()
        configured.defer_async.assert_not_awaited()

    async def test_defer_pdl_backfill_does_not_enqueue(self):
        task, configured = _mock_task()

        with (
            patch("app.worker.tasks.enedis_sync.sync_enedis_pdl", task),
            self._disabled_settings(),
        ):
            assert await defer_pdl_backfill(uuid.uuid4(), "123456789") is False

        task.configure.assert_not_called()
        configured.defer_async.assert_not_awaited()

    async def test_backfill_sweep_is_a_noop(self):
        """The sweep returns before querying the pending PDLs at all."""
        session = AsyncMock()
        defer = AsyncMock()

        with (
            patch("app.services.enedis_sync.defer_pdl_backfill", defer),
            self._disabled_settings(),
        ):
            result = await backfill_all_consented_ops(session)

        assert result == {"total_ops": 0, "total_pdls": 0, "deferred": 0}
        session.execute.assert_not_awaited()


class TestEnedisEligibility:
    @pytest.mark.parametrize(
        ("identifier", "expected"),
        [
            ("12345678901234", True),
            ("1234567890123", False),
            ("123456789012345", False),
            ("1234567890123A", False),
            ("LOCAL-1234", False),
            ("", False),
            (None, False),
        ],
    )
    def test_is_prm_identifier(self, identifier, expected):
        assert is_prm_identifier(identifier) is expected

    @staticmethod
    def _pdl(**overrides):
        fields = {
            "pdl_identifier": "12345678901234",
            "est_communicant": True,
            "distributeur": DISTRIBUTEUR_ENEDIS,
        }
        return SimpleNamespace(**{**fields, **overrides})

    def test_enedis_pdl_requires_prm_and_distributor_only(self):
        """The ``est_communicant`` flag no longer gates the sync: any PRM verified
        as connected to Enedis is eligible, SGE decides per point."""
        assert is_enedis_pdl(self._pdl()) is True
        assert is_enedis_pdl(self._pdl(est_communicant=False)) is True
        assert is_enedis_pdl(self._pdl(distributeur=None)) is False
        assert is_enedis_pdl(self._pdl(distributeur="grdf")) is False
        assert is_enedis_pdl(self._pdl(pdl_identifier="ABC-1")) is False


class TestDeferPdlVerification:
    async def test_defers_with_dedicated_lock_and_spacing(self):
        task, configured = _mock_task()
        pdl_id = uuid.uuid4()

        with patch("app.worker.tasks.enedis_verify.verify_enedis_pdl", task):
            assert (
                await defer_pdl_verification(pdl_id, "123456789", schedule_in_seconds=6)
                is True
            )

        task.configure.assert_called_once_with(
            schedule_in={"seconds": 6},
            queueing_lock=f"enedis-verify-pdl-{pdl_id}",
        )
        configured.defer_async.assert_awaited_once_with(pdl_id=str(pdl_id))

    async def test_already_enqueued_returns_false(self):
        from procrastinate.exceptions import AlreadyEnqueued

        task, configured = _mock_task()
        configured.defer_async.side_effect = AlreadyEnqueued("already queued")

        with patch("app.worker.tasks.enedis_verify.verify_enedis_pdl", task):
            assert await defer_pdl_verification(uuid.uuid4(), "123456789") is False

    async def test_generic_defer_failure_swallowed(self):
        task, configured = _mock_task()
        configured.defer_async.side_effect = RuntimeError("broker down")

        with patch("app.worker.tasks.enedis_verify.verify_enedis_pdl", task):
            assert await defer_pdl_verification(uuid.uuid4(), "123456789") is False


class TestDeferOpVerification:
    async def test_defers_with_op_lock(self):
        task, configured = _mock_task()

        with patch("app.worker.tasks.enedis_verify.verify_enedis_op", task):
            assert await defer_op_verification("123456789") is True

        task.configure.assert_called_once_with(
            queueing_lock="enedis-verify-op-123456789"
        )
        configured.defer_async.assert_awaited_once_with(op_id="123456789")

    async def test_failures_are_swallowed(self):
        from procrastinate.exceptions import AlreadyEnqueued

        task, configured = _mock_task()
        configured.defer_async.side_effect = AlreadyEnqueued("already queued")
        with patch("app.worker.tasks.enedis_verify.verify_enedis_op", task):
            assert await defer_op_verification("123456789") is False

        configured.defer_async.side_effect = RuntimeError("broker down")
        with patch("app.worker.tasks.enedis_verify.verify_enedis_op", task):
            assert await defer_op_verification("123456789") is False


class TestVerifyAllElectricityPdls:
    @staticmethod
    def _patches(rows, *, total_prm, defer):
        return (
            patch(
                "app.services.enedis_sync.list_prm_electricity_pdl_ids",
                AsyncMock(return_value=rows),
            ),
            patch(
                "app.services.enedis_sync.count_prm_electricity_pdls",
                AsyncMock(return_value=total_prm),
            ),
            patch("app.services.enedis_sync.defer_pdl_verification", defer),
            patch(
                "app.services.enedis_sync.get_enedis_sge_settings",
                return_value=_fake_settings(),
            ),
        )

    async def test_defers_unverified_prm_pdls_with_global_stagger(self):
        p1, p2, p3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        rows = [(p1, "111111111"), (p2, "111111111"), (p3, "222222222")]
        defer = AsyncMock(return_value=True)
        session = AsyncMock()
        p_list, p_count, p_defer, p_settings = self._patches(
            rows, total_prm=5, defer=defer
        )

        with p_list as list_ids, p_count, p_defer, p_settings:
            result = await verify_all_electricity_pdls(session)

        # Default sweep: only never-verified PDLs, the rest is reported as skipped
        list_ids.assert_awaited_once_with(session, only_unverified=True)
        assert result == {
            "total_ops": 2,
            "total_pdls": 3,
            "deferred": 3,
            "skipped_verified": 2,
        }
        defer.assert_any_await(p1, "111111111", schedule_in_seconds=0)
        defer.assert_any_await(p2, "111111111", schedule_in_seconds=2)
        defer.assert_any_await(p3, "222222222", schedule_in_seconds=4)

    async def test_force_re_checks_every_prm_pdl(self):
        p1 = uuid.uuid4()
        defer = AsyncMock(return_value=True)
        session = AsyncMock()
        p_list, p_count, p_defer, p_settings = self._patches(
            [(p1, "111111111")], total_prm=1, defer=defer
        )

        with p_list as list_ids, p_count, p_defer, p_settings:
            result = await verify_all_electricity_pdls(session, force=True)

        list_ids.assert_awaited_once_with(session, only_unverified=False)
        assert result["skipped_verified"] == 0
        assert result["deferred"] == 1

    async def test_all_verified_is_a_noop(self):
        defer = AsyncMock()
        p_list, p_count, p_defer, p_settings = self._patches(
            [], total_prm=4, defer=defer
        )

        with p_list, p_count, p_defer, p_settings:
            result = await verify_all_electricity_pdls(AsyncMock())

        assert result == {
            "total_ops": 0,
            "total_pdls": 0,
            "deferred": 0,
            "skipped_verified": 4,
        }
        defer.assert_not_awaited()


class TestUpsertSyncStateReadingsSource:
    def _db_with_state(self, state):
        db = AsyncMock()
        db.add = MagicMock()
        db.execute.return_value = SimpleNamespace(scalar_one_or_none=lambda: state)
        return db

    async def test_success_writes_the_source(self):
        db = self._db_with_state(None)

        await upsert_sync_state(
            db,
            uuid.uuid4(),
            window=(date(2026, 2, 1), date(2026, 8, 1)),
            success=True,
            readings_source="index",
        )

        assert db.add.call_args.args[0].readings_source == "index"

    async def test_success_without_source_keeps_the_known_one(self):
        existing = SimpleNamespace(readings_source="index", backfill_completed_at=None)
        db = self._db_with_state(existing)

        await upsert_sync_state(
            db,
            uuid.uuid4(),
            window=(date(2026, 2, 1), date(2026, 8, 1)),
            success=True,
        )

        assert existing.readings_source == "index"

    async def test_failure_never_touches_the_source(self):
        existing = SimpleNamespace(
            readings_source="energie", backfill_completed_at=None
        )
        db = self._db_with_state(existing)

        await upsert_sync_state(
            db,
            uuid.uuid4(),
            window=(date(2026, 2, 1), date(2026, 8, 1)),
            success=False,
            error="boom",
            readings_source="index",
        )

        assert existing.readings_source == "energie"
