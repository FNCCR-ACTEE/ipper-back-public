"""Unit tests of the GRDF consumption sync service (windows, per-PDL sync)."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import SYSTEM_ACTOR_GRDF
from app.enums.consentement_provider import ConsentementProviderEnum
from app.exceptions.grdf import (
    GrdfApiError,
    GrdfDroitAccesRequiredError,
    GrdfHistoryDepthError,
    GrdfRateLimitError,
    GrdfRestitutionRetryError,
    GrdfTimeoutError,
)
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.models.pdl import PDLGazNaturel
from app.services import grdf_sync as service
from app.services.consommation_pdl import ReleveAPI, UpsertAPIResult


SERVICE = "app.services.grdf_sync"
PCE = "09999999900617"
TODAY = date(2026, 11, 24)


def _settings(**overrides):
    values = {
        "sync_enabled": True,
        "sync_start_date": date(2020, 1, 1),
        "sync_window_months": 6,
        "sync_chunk_months": 12,
        "sync_defer_spacing_seconds": 2,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture(autouse=True)
def settings():
    with patch(f"{SERVICE}.get_grdf_adict_settings", return_value=_settings()):
        yield


@pytest.fixture
def db():
    session = AsyncMock(spec=AsyncSession)
    session.add = MagicMock()
    return session


def _droit(**overrides) -> GrdfDroitAcces:
    values = {
        "etat": "active",
        "date_debut_perimetre_conso": None,
        "a_perimetre_publiees": True,
        "a_perimetre_informatives": True,
    }
    values.update(overrides)
    return GrdfDroitAcces(**values)


def _pdl(frequence: str | None = "1M") -> PDLGazNaturel:
    return PDLGazNaturel(
        id=uuid.uuid4(), pdl_identifier=PCE, frequence_releve=frequence
    )


class TestBackfillWindow:
    def test_published_data_go_back_five_years(self):
        assert service.compute_backfill_window(TODAY, service.FAMILLE_PUBLIEES) == (
            date(2021, 12, 1),
            date(2026, 11, 1),
        )

    def test_informative_data_go_back_three_years(self):
        assert service.compute_backfill_window(TODAY, service.FAMILLE_INFORMATIVES) == (
            date(2023, 12, 1),
            date(2026, 11, 1),
        )

    def test_bounded_by_sync_start_date(self):
        with patch(
            f"{SERVICE}.get_grdf_adict_settings",
            return_value=_settings(sync_start_date=date(2025, 3, 15)),
        ):
            debut, _ = service.compute_backfill_window(TODAY, service.FAMILLE_PUBLIEES)

        assert debut == date(2025, 4, 1)

    def test_bounded_by_the_perimeter_of_the_right(self):
        droit = _droit(date_debut_perimetre_conso=date(2023, 11, 24))

        debut, _ = service.compute_backfill_window(
            TODAY, service.FAMILLE_PUBLIEES, droit
        )

        assert debut == date(2023, 12, 1)


class TestSlidingWindow:
    def test_published_data_cover_the_last_complete_months(self):
        assert service.compute_sliding_window(
            TODAY, "1M", service.FAMILLE_PUBLIEES
        ) == (date(2026, 5, 1), date(2026, 11, 1))

    def test_6m_meter_spans_a_whole_semester_block(self):
        assert service.compute_sliding_window(
            TODAY, "6M", service.FAMILLE_PUBLIEES
        ) == (date(2025, 11, 1), date(2026, 11, 1))

    @pytest.mark.parametrize(
        ("frequence", "famille", "today", "fin"),
        [
            # 1M informative data are published at D+3: on the 3rd the
            # previous month is not complete yet, on the 4th it is.
            ("1M", "informatives", date(2026, 11, 3), date(2026, 10, 1)),
            ("1M", "informatives", date(2026, 11, 4), date(2026, 11, 1)),
            # MM at D+2.
            ("MM", "informatives", date(2026, 11, 2), date(2026, 10, 1)),
            ("MM", "informatives", date(2026, 11, 3), date(2026, 11, 1)),
            # JJ published data at D+1.
            ("JJ", "publiees", date(2026, 11, 1), date(2026, 10, 1)),
            ("JJ", "publiees", date(2026, 11, 2), date(2026, 11, 1)),
        ],
    )
    def test_publication_delay_postpones_the_last_month(
        self, frequence, famille, today, fin
    ):
        assert service.compute_sliding_window(today, frequence, famille)[1] == fin


class TestResolveWindow:
    def test_requested_window_is_clamped_to_the_history(self):
        window = service.resolve_window(
            TODAY,
            service.FAMILLE_INFORMATIVES,
            None,
            date(2019, 1, 1),
            date(2030, 1, 1),
        )

        assert window == (date(2023, 12, 1), date(2026, 11, 1))

    def test_empty_window_is_none(self):
        assert (
            service.resolve_window(
                TODAY,
                service.FAMILLE_INFORMATIVES,
                None,
                date(2021, 1, 1),
                date(2022, 1, 1),
            )
            is None
        )


class TestFamilles:
    @pytest.mark.parametrize(
        ("frequence", "expected"),
        [
            ("1M", ["publiees", "informatives"]),
            ("MM", ["publiees", "informatives"]),
            (None, ["publiees", "informatives"]),
            ("6M", ["publiees"]),
            ("JJ", ["publiees"]),
        ],
    )
    def test_informative_data_only_for_the_meters_serving_them(
        self, frequence, expected
    ):
        assert service.familles_for(_droit(), frequence) == expected

    def test_perimeter_of_the_right_is_honoured(self):
        droit = _droit(a_perimetre_publiees=False, a_perimetre_informatives=False)

        assert service.familles_for(droit, "1M") == []


class TestSyncPdlReadings:
    async def _sync(self, db, pdl, client, *, droit=None, releves=None, **kwargs):
        upsert = AsyncMock(return_value=UpsertAPIResult(created=len(releves or [])))
        state = AsyncMock()
        with (
            patch(
                f"{SERVICE}.grdf_droit_acces_service.get_active_droit",
                AsyncMock(return_value=droit),
            ),
            patch(f"{SERVICE}.releves_to_mensuel", return_value=releves or []),
            patch(f"{SERVICE}.upsert_from_api", upsert),
            patch(f"{SERVICE}.upsert_sync_state", state),
            patch(f"{SERVICE}.date") as date_mock,
        ):
            date_mock.today.return_value = TODAY
            try:
                result = await service.sync_pdl_readings(db, client, pdl, **kwargs)
            except Exception as exc:
                return exc, upsert, state
        return result, upsert, state

    async def test_without_an_active_right_grdf_is_not_called(self, db):
        client = AsyncMock()

        result, upsert, state = await self._sync(db, _pdl(), client, droit=None)

        assert result == {"status": "skipped_no_active_right"}
        client.consos_publiees.assert_not_awaited()
        upsert.assert_not_awaited()
        state.assert_not_awaited()

    async def test_backfill_is_chunked_and_written_as_grdf(self, db):
        pdl, client = _pdl("1M"), AsyncMock()
        client.consos_publiees.return_value = []
        client.consos_informatives.return_value = []
        releves = [ReleveAPI(annee=2026, mois=10, valeur=45.0, nature="B")]

        result, upsert, state = await self._sync(
            db, pdl, client, droit=_droit(), releves=releves, backfill=True
        )

        # 5 years of published data and 3 of informative ones, 12 months per
        # call, newest first.
        assert client.consos_publiees.await_count == 5
        assert client.consos_informatives.await_count == 3
        first = client.consos_publiees.await_args_list[0].args
        assert first[0] == PCE
        assert (first[1].date_debut, first[1].date_fin) == (
            date(2025, 11, 1),
            date(2026, 11, 1),
        )
        upsert.assert_awaited_once_with(
            db,
            pdl.id,
            releves,
            provider=ConsentementProviderEnum.grdf,
            system_actor=SYSTEM_ACTOR_GRDF,
        )
        assert state.await_args.kwargs == {
            "window": (date(2021, 12, 1), date(2026, 11, 1)),
            "success": True,
            "provider": ConsentementProviderEnum.grdf,
            "backfill": True,
        }
        assert result["status"] == "success"
        assert result["created"] == 1

    async def test_readings_before_2020_are_not_sent_to_the_upsert(self, db):
        client = AsyncMock()
        client.consos_publiees.return_value = []
        releves = [
            ReleveAPI(annee=2019, mois=12, valeur=1.0),
            ReleveAPI(annee=2020, mois=1, valeur=2.0),
        ]

        _, upsert, _ = await self._sync(
            db, _pdl("6M"), client, droit=_droit(), releves=releves
        )

        assert upsert.await_args.args[2] == releves[1:]

    async def test_history_depth_keeps_the_newer_chunks(self, db):
        client = AsyncMock()
        client.consos_publiees.side_effect = [[], GrdfHistoryDepthError(code="1000010")]

        result, upsert, state = await self._sync(
            db, _pdl("6M"), client, droit=_droit(), backfill=True
        )

        assert client.consos_publiees.await_count == 2
        assert result["status"] == "history_clamped"
        upsert.assert_awaited_once()
        assert state.await_args.kwargs["success"] is True

    @pytest.mark.parametrize(
        "code", ["1000001", "1000002", "1000003", "1000005", "1000009", "1000010"]
    )
    async def test_definitive_code_is_recorded_without_raising(self, db, code):
        client = AsyncMock()
        client.consos_publiees.side_effect = GrdfDroitAccesRequiredError(
            pce=PCE, code=code, message="refus"
        )

        result, upsert, state = await self._sync(db, _pdl("6M"), client, droit=_droit())

        assert result["status"] == "rejected"
        assert result["code"] == code
        upsert.assert_not_awaited()
        kwargs = state.await_args.kwargs
        assert kwargs["success"] is False
        assert kwargs["sge_code"] == code
        assert kwargs["provider"] == ConsentementProviderEnum.grdf

    async def test_definitive_code_is_raised_for_the_on_demand_fetch(self, db):
        client = AsyncMock()
        client.consos_publiees.side_effect = GrdfDroitAccesRequiredError(
            pce=PCE, code="1000001"
        )

        outcome, _, state = await self._sync(
            db, _pdl("6M"), client, droit=_droit(), raise_rejections=True
        )

        assert isinstance(outcome, GrdfDroitAccesRequiredError)
        assert state.await_args.kwargs["success"] is False

    @pytest.mark.parametrize(
        "error",
        [
            GrdfTimeoutError(),
            GrdfApiError("HTTP 500", upstream_status=500),
            GrdfRateLimitError(),
            GrdfRestitutionRetryError(pce=PCE),
        ],
    )
    async def test_transient_error_is_recorded_then_raised(self, db, error):
        client = AsyncMock()
        client.consos_publiees.side_effect = error

        outcome, upsert, state = await self._sync(
            db, _pdl("6M"), client, droit=_droit()
        )

        assert outcome is error
        upsert.assert_not_awaited()
        kwargs = state.await_args.kwargs
        assert kwargs["success"] is False
        assert kwargs["provider"] == ConsentementProviderEnum.grdf
        assert kwargs["sge_code"] == error.code

    async def test_informative_data_outside_the_perimeter_are_skipped(self, db):
        """GRDF refuses the informative data of a PCE not serving them: the
        published data are still stored."""
        client = AsyncMock()
        client.consos_publiees.return_value = []
        client.consos_informatives.side_effect = GrdfDroitAccesRequiredError(
            pce=PCE, code="1000010"
        )

        result, upsert, _ = await self._sync(db, _pdl(None), client, droit=_droit())

        assert result["status"] == "success"
        upsert.assert_awaited_once()

    @pytest.mark.parametrize("frequence", ["1M", "MM", None])
    async def test_sliding_sync_always_fetches_both_families(self, db, frequence):
        """The monthly rule (exact definitive block > informative sum >
        prorata) only holds when both streams are aggregated together: a
        single-family run would overwrite the months of the other one."""
        client = AsyncMock()
        client.consos_publiees.return_value = []
        client.consos_informatives.return_value = []

        await self._sync(
            db,
            _pdl(frequence),
            client,
            droit=_droit(),
            date_debut=date(2026, 5, 1),
            date_fin=date(2026, 11, 1),
        )

        client.consos_publiees.assert_awaited_once()
        client.consos_informatives.assert_awaited_once()

    async def test_both_streams_reach_the_monthly_aggregation(self, db):
        client = AsyncMock()
        publiees, informatives = [MagicMock()], [MagicMock()]
        client.consos_publiees.return_value = publiees
        client.consos_informatives.return_value = informatives
        mensuel = MagicMock(return_value=[])

        with (
            patch(
                f"{SERVICE}.grdf_droit_acces_service.get_active_droit",
                AsyncMock(return_value=_droit()),
            ),
            patch(f"{SERVICE}.releves_to_mensuel", mensuel),
            patch(
                f"{SERVICE}.upsert_from_api",
                AsyncMock(return_value=UpsertAPIResult()),
            ),
            patch(f"{SERVICE}.upsert_sync_state", AsyncMock()),
        ):
            await service.sync_pdl_readings(
                db, client, _pdl("MM"), date(2026, 5, 1), date(2026, 11, 1)
            )

        mensuel.assert_called_once_with(informatives, publiees, "MM")


class TestSweeps:
    async def test_daily_sweep_covers_every_meter_but_the_6m(self, db):
        """1M, MM and unknown-frequency meters are synced with both families
        in one job (never one family at a time), JJ meters every day too; the
        monthly run is left with the 6M meters."""
        ids = {frequence: uuid.uuid4() for frequence in ("6M", "1M", "MM", "JJ", None)}
        rows = [(pdl_id, "219400801", frequence) for frequence, pdl_id in ids.items()]
        db.execute.return_value.all = MagicMock(return_value=rows)
        defer = AsyncMock(return_value=True)

        with patch(f"{SERVICE}.defer_pdl_sync", defer):
            monthly = await service.sync_publiees_monthly(db)
            monthly_calls = [call.args for call in defer.await_args_list]
            defer.reset_mock()
            daily = await service.sync_informatives_daily(db)
            daily_calls = [call.args for call in defer.await_args_list]

        assert [args[0] for args in monthly_calls] == [ids["6M"]]
        assert monthly == {"status": "fanned_out", "total": 1, "deferred": 1}
        assert [args[0] for args in daily_calls] == [
            ids["1M"],
            ids["MM"],
            ids["JJ"],
            ids[None],
        ]
        # (pdl_id, date_debut, date_fin): no family is carried by the job.
        assert all(len(args) == 3 for args in monthly_calls + daily_calls)
        assert daily == {"status": "fanned_out", "total": 4, "deferred": 4}

    async def test_op_sync_covers_every_frequency(self, db):
        rows = [
            (uuid.uuid4(), "219400801", frequence)
            for frequence in ("6M", "1M", "MM", "JJ", None)
        ]
        db.execute.return_value.all = MagicMock(return_value=rows)
        defer = AsyncMock(return_value=True)

        with patch(f"{SERVICE}.defer_pdl_sync", defer):
            result = await service.sync_op(db, "219400801")

        assert result == {"status": "fanned_out", "total": 5, "deferred": 5}

    async def test_window_is_the_envelope_of_the_served_families(self, db):
        """On the 2nd, the 1M informative data of the previous month are not
        published yet (D+3) while the published ones are: the job window
        spans both, each family is clamped again at execution time."""
        rows = [(uuid.uuid4(), "219400801", "1M"), (uuid.uuid4(), "219400801", "JJ")]
        db.execute.return_value.all = MagicMock(return_value=rows)
        defer = AsyncMock(return_value=True)

        with (
            patch(f"{SERVICE}.defer_pdl_sync", defer),
            patch(f"{SERVICE}.date") as date_mock,
        ):
            date_mock.today.return_value = date(2026, 11, 2)
            await service.sync_informatives_daily(db)

        windows = [call.args[1:3] for call in defer.await_args_list]
        assert windows == [
            (date(2026, 4, 1), date(2026, 11, 1)),
            (date(2026, 5, 1), date(2026, 11, 1)),
        ]

    async def test_fan_out_is_spaced(self, db):
        rows = [(uuid.uuid4(), "219400801", "6M") for _ in range(3)]
        db.execute.return_value.all = MagicMock(return_value=rows)
        defer = AsyncMock(return_value=True)

        with patch(f"{SERVICE}.defer_pdl_sync", defer):
            await service.sync_publiees_monthly(db)

        assert [
            call.kwargs["schedule_in_seconds"] for call in defer.await_args_list
        ] == [0, 2, 4]

    async def test_backfill_sweep_is_a_noop_when_sync_is_disabled(self, db):
        with patch(
            f"{SERVICE}.get_grdf_adict_settings",
            return_value=_settings(sync_enabled=False),
        ):
            result = await service.backfill_all_grdf_ops(db)

        assert result == {"total_ops": 0, "total_pdls": 0, "deferred": 0}
        db.execute.assert_not_awaited()

    async def test_backfill_sweep_only_picks_pending_active_rights(self, db):
        db.execute.return_value.all = MagicMock(return_value=[])

        await service.backfill_all_grdf_ops(db)

        statement = str(
            db.execute.await_args.args[0].compile(
                compile_kwargs={"literal_binds": True}
            )
        )
        assert "grdf_droit_acces.etat = 'active'" in statement
        assert "consentement_collecte.status = 'active'" in statement
        assert (
            "consentement_collecte.id = grdf_droit_acces.consentement_id" in statement
        )
        assert "pdl_sync_state.provider = 'grdf'" in statement
        assert "pdl_sync_state.backfill_completed_at IS NULL" in statement
        # GRDF readings are kWh: a PDL counted in m3 is left out.
        assert "pdl.unit = 'kwh'" in statement
