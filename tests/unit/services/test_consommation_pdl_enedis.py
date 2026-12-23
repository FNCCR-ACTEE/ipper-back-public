"""Unit tests for the Enedis consumption retrieval service.

The SGE wrapper, the consent lookup, the Procrastinate app and the job
manager are mocked; the database session is mocked as well. These tests
cover the enqueue orchestration, the job-status lookup, the execution-core
orchestration, date-bound computation and measure filtering/normalization —
the actual upsert SQL is exercised by the integration tests.
"""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from procrastinate.exceptions import AlreadyEnqueued
import pytest

from app.enums.pdl_class import PDLClassEnum
from app.enums.worker_job_status import WorkerJobStatusEnum
from app.exceptions.consommation_pdl import (
    ConsommationFetchEnCoursError,
    ConsommationFetchJobNotFoundError,
)
from app.exceptions.enedis import (
    EnedisConsentRequiredError,
    EnedisSgeInvalidPeriodError,
    EnedisSgeMeasureUnavailableError,
    EnedisSyncDisabledError,
    PDLNotElectriciteError,
)
from app.integrations.enedis.mesures_service import MesureMensuelle
from app.services.consommation_pdl_enedis import (
    FETCH_CONSOMMATIONS_ENEDIS_TASK_NAME,
    _build_rows,
    _compute_bounds,
    _filter_mesures,
    enqueue_fetch_consommations_enedis,
    fetch_and_upsert_consommations_enedis,
    fetch_consommations_lock,
    get_fetch_consommations_job,
)


_TODAY = date(2026, 7, 28)

_WRAPPER_PATH = "app.services.consommation_pdl_enedis.consulter_mesures_mensuelles"
_INDEX_PATH = "app.services.consommation_pdl_enedis.consulter_index_mensuels"
_SETTINGS_PATH = "app.services.consommation_pdl_enedis.get_enedis_sge_settings"
_CONSENT_PATH = (
    "app.services.consommation_pdl_enedis"
    ".consentement_service.get_active_consentement_by_op_id"
)
_APP_PATH = "app.services.consommation_pdl_enedis.procrastinate_app"
_CLIMAT_PATH = "app.services.consommation_pdl_enedis.queue_pdl_sites_climat_refresh"


@pytest.fixture(autouse=True)
def _sans_refresh_climat():
    """GIVEN a mocked database, the climatic refresh queued after an upsert
    is neutralised (it is the worker's business)."""
    with patch(_CLIMAT_PATH, AsyncMock(return_value=0)):
        yield


_HAS_RUNNING_PATH = "app.services.worker_job.has_running_job"
_GET_JOB_PATH = "app.services.worker_job.get_job"


def _pdl(energy_class: PDLClassEnum = PDLClassEnum.electricite) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        op_id="123456789",
        pdl_identifier="12345678901234",
        energy_class=energy_class,
    )


def _mesure(
    annee: int, mois: int, kwh: float = 350.0, nature: str | None = "B"
) -> MesureMensuelle:
    fin = date(annee + (mois == 12), (mois % 12) + 1, 1)
    return MesureMensuelle(
        annee=annee,
        mois=mois,
        valeur_kwh=kwh,
        unite="kwh",
        nature=nature,
        date_debut=date(annee, mois, 1),
        date_fin=fin,
    )


def _mock_db(existing_keys: set[tuple[int, int]] | None = None) -> AsyncMock:
    """AsyncSession mock whose first execute() answers the existing-months
    select and whose second execute() swallows the upsert."""
    select_result = MagicMock()
    select_result.all.return_value = list(existing_keys or set())
    db = AsyncMock()
    db.execute.side_effect = [select_result, MagicMock()]
    return db


def _mock_app(job_id: int = 42) -> MagicMock:
    """Procrastinate app mock whose ``configure_task(...).defer_async(...)``
    resolves to ``job_id``."""
    app = MagicMock()
    app.configure_task.return_value.defer_async = AsyncMock(return_value=job_id)
    return app


def _job(
    pdl_id,
    status: str = "todo",
    task_name: str = FETCH_CONSOMMATIONS_ENEDIS_TASK_NAME,
) -> SimpleNamespace:
    return SimpleNamespace(
        status=status,
        task_name=task_name,
        task_kwargs={"pdl_id": str(pdl_id)},
    )


class TestComputeBounds:
    def test_defaults(self):
        """
        GIVEN no requested dates
        WHEN _compute_bounds resolves the range
        THEN it spans the SGE history floor (first complete month within
             today - 36 months) to the last completed month, no warning
        """
        # GIVEN / WHEN
        debut, fin, warnings = _compute_bounds(None, None, today=_TODAY)

        # THEN
        assert debut == date(2023, 8, 1)
        assert fin == date(2026, 7, 1)
        assert warnings == []

    def test_date_debut_before_floor_is_clamped_with_warning(self):
        """
        GIVEN a date_debut before the SGE 36-month history floor
        WHEN _compute_bounds resolves the range
        THEN the start is clamped to the floor and a dateDebut warning is added
        """
        # GIVEN / WHEN
        debut, _, warnings = _compute_bounds(date(2020, 6, 1), None, today=_TODAY)

        # THEN
        assert debut == date(2023, 8, 1)
        assert len(warnings) == 1
        assert "dateDebut" in warnings[0]

    def test_date_fin_in_current_month_is_truncated_with_warning(self):
        """
        GIVEN a date_fin inside the current (incomplete) month
        WHEN _compute_bounds resolves the range
        THEN the end is truncated to the last completed month with a warning
        """
        # GIVEN / WHEN
        _, fin, warnings = _compute_bounds(None, date(2026, 7, 15), today=_TODAY)

        # THEN
        assert fin == date(2026, 7, 1)
        assert len(warnings) == 1
        assert "dateFin" in warnings[0]

    def test_date_fin_month_is_inclusive(self):
        """
        GIVEN a date_fin inside a past month
        WHEN _compute_bounds resolves the range
        THEN that whole month is included (exclusive bound = next month's 1st)
        """
        # GIVEN / WHEN
        _, fin, warnings = _compute_bounds(None, date(2026, 5, 10), today=_TODAY)

        # THEN
        assert fin == date(2026, 6, 1)
        assert warnings == []

    def test_mid_month_date_debut_normalized_to_month_start(self):
        """
        GIVEN a date_debut in the middle of a month
        WHEN _compute_bounds resolves the range
        THEN the start is floored to the first day of that month
        """
        # GIVEN / WHEN
        debut, _, _ = _compute_bounds(date(2024, 3, 15), None, today=_TODAY)

        # THEN
        assert debut == date(2024, 3, 1)

    def test_january_rollback_to_previous_year(self):
        """
        GIVEN a current date in January
        WHEN _compute_bounds resolves the default end bound
        THEN the last completed month rolls back to December of previous year
        """
        # GIVEN / WHEN
        _, fin, _ = _compute_bounds(None, None, today=date(2026, 1, 10))

        # THEN
        assert fin == date(2026, 1, 1)

    def test_empty_range_raises(self):
        """
        GIVEN a range whose truncated end falls before its start
        WHEN _compute_bounds resolves the range
        THEN EnedisSgeInvalidPeriodError is raised
        """
        # WHEN / THEN
        with pytest.raises(EnedisSgeInvalidPeriodError):
            _compute_bounds(date(2026, 7, 1), date(2026, 6, 30), today=_TODAY)

    def test_debut_after_fin_raises(self):
        """
        GIVEN a date_debut after the date_fin
        WHEN _compute_bounds resolves the range
        THEN EnedisSgeInvalidPeriodError is raised
        """
        # WHEN / THEN
        with pytest.raises(EnedisSgeInvalidPeriodError):
            _compute_bounds(date(2025, 6, 1), date(2025, 2, 1), today=_TODAY)


class TestFilterMesures:
    def test_keeps_positive_values(self):
        """
        GIVEN measures with strictly positive values
        WHEN _filter_mesures filters them
        THEN all measures are kept and no warning is added
        """
        # GIVEN
        warnings: list[str] = []

        # WHEN
        kept = _filter_mesures([_mesure(2024, 1), _mesure(2024, 2)], warnings)

        # THEN
        assert len(kept) == 2
        assert warnings == []

    def test_keeps_zero_values_without_warning(self):
        """
        GIVEN a measure at zero (unoccupied building) and a positive one
        WHEN _filter_mesures filters them
        THEN both are kept and no warning is added (ER_040: zero is a value)
        """
        # GIVEN
        warnings: list[str] = []

        # WHEN
        kept = _filter_mesures([_mesure(2024, 1, kwh=0.0), _mesure(2024, 2)], warnings)

        # THEN
        assert [(m.annee, m.mois) for m in kept] == [(2024, 1), (2024, 2)]
        assert warnings == []

    def test_drops_negative_values_with_warning(self):
        """
        GIVEN measures with zero, negative and positive values
        WHEN _filter_mesures filters them
        THEN only the negative measure is dropped and listed in one warning
        """
        # GIVEN
        warnings: list[str] = []

        # WHEN
        kept = _filter_mesures(
            [_mesure(2024, 1, kwh=0.0), _mesure(2024, 2, kwh=-5.0), _mesure(2024, 3)],
            warnings,
        )

        # THEN
        assert [(m.annee, m.mois) for m in kept] == [(2024, 1), (2024, 3)]
        assert len(warnings) == 1
        assert "02/2024" in warnings[0]
        assert "01/2024" not in warnings[0]


class TestBuildRows:
    def test_rows_contain_only_api_fields(self):
        """
        GIVEN one measure
        WHEN _build_rows builds the upsert values
        THEN the row contains only the API fields (never the manual ones)
        """
        # GIVEN
        pdl_id = uuid4()
        now = datetime.now(UTC)

        # WHEN
        rows = _build_rows(pdl_id, [_mesure(2024, 1, kwh=421.5)], now)

        # THEN
        assert rows == [
            {
                "pdl_id": pdl_id,
                "annee": 2024,
                "mois": 1,
                "consommation_api": 421.5,
                "api_provider": "enedis",
                "api_updated_at": now,
                "api_nature": "B",
            }
        ]

    @pytest.mark.parametrize(
        ("nature", "expected"),
        [("B", "B"), ("E", "E"), ("BRUT", None), (None, None)],
    )
    def test_nature_normalized_to_known_codes(self, nature, expected):
        """
        GIVEN a measure whose nature is a known code, unknown code or None
        WHEN _build_rows builds the upsert values
        THEN api_nature keeps known codes ('B'/'E') and nulls anything else
        """
        # GIVEN / WHEN
        rows = _build_rows(
            uuid4(),
            [_mesure(2024, 1, nature=nature)],
            datetime.now(UTC),
        )

        # THEN
        assert rows[0]["api_nature"] == expected


class TestEnqueueFetchConsommationsEnedis:
    @pytest.mark.asyncio
    async def test_sync_disabled_rejected_before_any_defer(self):
        """
        GIVEN the global kill switch ENEDIS_SGE_SYNC_ENABLED is off
        WHEN enqueue_fetch_consommations_enedis is called
        THEN EnedisSyncDisabledError is raised and no job is deferred
        """
        # GIVEN
        db = AsyncMock()
        app = _mock_app()

        # WHEN / THEN
        with (
            patch(
                "app.services.consommation_pdl_enedis.get_enedis_sge_settings",
                return_value=SimpleNamespace(sync_enabled=False),
            ),
            patch(_APP_PATH, app),
        ):
            with pytest.raises(EnedisSyncDisabledError):
                await enqueue_fetch_consommations_enedis(db, _pdl())
        app.configure_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_electricite_pdl_rejected_before_any_defer(self):
        """
        GIVEN a non-electricity PDL
        WHEN enqueue_fetch_consommations_enedis is called
        THEN PDLNotElectriciteError is raised and no job is deferred
        """
        # GIVEN
        db = AsyncMock()
        app = _mock_app()

        # WHEN / THEN
        with patch(_APP_PATH, app):
            with pytest.raises(PDLNotElectriciteError):
                await enqueue_fetch_consommations_enedis(
                    db, _pdl(PDLClassEnum.gaz_naturel)
                )
        app.configure_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_consent_rejected_before_defer(self):
        """
        GIVEN an electricity PDL whose OP has no active Enedis consent
        WHEN enqueue_fetch_consommations_enedis is called
        THEN EnedisConsentRequiredError is raised and no job is deferred
        """
        # GIVEN
        db = AsyncMock()
        app = _mock_app()

        # WHEN / THEN
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=None),
            patch(_APP_PATH, app),
        ):
            with pytest.raises(EnedisConsentRequiredError):
                await enqueue_fetch_consommations_enedis(db, _pdl())
        app.configure_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_invalid_range_rejected_before_defer(self):
        """
        GIVEN a date range whose start is after its end
        WHEN enqueue_fetch_consommations_enedis is called
        THEN EnedisSgeInvalidPeriodError is raised and no job is deferred
        """
        # GIVEN
        db = AsyncMock()
        app = _mock_app()

        # WHEN / THEN
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_APP_PATH, app),
        ):
            with pytest.raises(EnedisSgeInvalidPeriodError):
                await enqueue_fetch_consommations_enedis(
                    db,
                    _pdl(),
                    date_debut=date(2025, 6, 1),
                    date_fin=date(2025, 2, 1),
                )
        app.configure_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_nominal_defers_and_returns_queued_summary(self):
        """
        GIVEN a valid electricity PDL with an active consent and a valid range
        WHEN enqueue_fetch_consommations_enedis is called
        THEN the task is deferred by name under the per-PDL lock and a queued
             summary with the effective bounds is returned
        """
        # GIVEN
        pdl = _pdl()
        db = AsyncMock()
        app = _mock_app(job_id=42)

        # WHEN
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_APP_PATH, app),
            patch(
                _HAS_RUNNING_PATH, new_callable=AsyncMock, return_value=False
            ) as has_running,
        ):
            result = await enqueue_fetch_consommations_enedis(
                db, pdl, date_debut=date(2025, 1, 15), date_fin=date(2025, 3, 31)
            )

        # THEN
        lock = fetch_consommations_lock(pdl.id)
        has_running.assert_awaited_once_with(lock)
        app.configure_task.assert_called_once_with(
            FETCH_CONSOMMATIONS_ENEDIS_TASK_NAME, queueing_lock=lock, lock=lock
        )
        app.configure_task.return_value.defer_async.assert_awaited_once_with(
            pdl_id=str(pdl.id),
            date_debut="2025-01-15",
            date_fin="2025-03-31",
        )
        assert result.job_id == 42
        assert result.status == WorkerJobStatusEnum.queued
        assert result.date_debut_effective == date(2025, 1, 1)
        assert result.date_fin_effective == date(2025, 3, 31)
        assert result.avertissements == []

    @pytest.mark.asyncio
    async def test_none_dates_deferred_as_none(self):
        """
        GIVEN no requested dates
        WHEN enqueue_fetch_consommations_enedis is called
        THEN the job is deferred with None dates (bounds recomputed at run time)
        """
        # GIVEN
        pdl = _pdl()
        app = _mock_app()

        # WHEN
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_APP_PATH, app),
            patch(_HAS_RUNNING_PATH, new_callable=AsyncMock, return_value=False),
        ):
            await enqueue_fetch_consommations_enedis(AsyncMock(), pdl)

        # THEN
        app.configure_task.return_value.defer_async.assert_awaited_once_with(
            pdl_id=str(pdl.id), date_debut=None, date_fin=None
        )

    @pytest.mark.asyncio
    async def test_already_enqueued_raises_409(self):
        """
        GIVEN a job already waiting in the queue for this PDL (queueing lock)
        WHEN enqueue_fetch_consommations_enedis defers the task
        THEN ConsommationFetchEnCoursError is raised
        """
        # GIVEN
        pdl = _pdl()
        app = _mock_app()
        app.configure_task.return_value.defer_async.side_effect = AlreadyEnqueued("dup")

        # WHEN / THEN
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_APP_PATH, app),
            patch(_HAS_RUNNING_PATH, new_callable=AsyncMock, return_value=False),
        ):
            with pytest.raises(ConsommationFetchEnCoursError):
                await enqueue_fetch_consommations_enedis(AsyncMock(), pdl)

    @pytest.mark.asyncio
    async def test_running_job_raises_409_before_defer(self):
        """
        GIVEN a job currently executing for this PDL
        WHEN enqueue_fetch_consommations_enedis is called
        THEN ConsommationFetchEnCoursError is raised and no job is deferred
        """
        # GIVEN
        pdl = _pdl()
        app = _mock_app()

        # WHEN / THEN
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_APP_PATH, app),
            patch(_HAS_RUNNING_PATH, new_callable=AsyncMock, return_value=True),
        ):
            with pytest.raises(ConsommationFetchEnCoursError):
                await enqueue_fetch_consommations_enedis(AsyncMock(), pdl)
        app.configure_task.assert_not_called()


class TestGetFetchConsommationsJob:
    @pytest.mark.parametrize(
        ("job_status", "expected"),
        [
            ("todo", WorkerJobStatusEnum.queued),
            ("doing", WorkerJobStatusEnum.running),
            ("succeeded", WorkerJobStatusEnum.succeeded),
        ],
    )
    @pytest.mark.asyncio
    async def test_maps_job_status_to_shared_vocabulary(self, job_status, expected):
        """
        GIVEN a retrieval job of this PDL in a given Procrastinate status
        WHEN get_fetch_consommations_job is called
        THEN the status is mapped to the shared WorkerJobStatusEnum vocabulary
        (the exhaustive mapping is covered by test_worker_job.py)
        """
        # GIVEN
        pdl = _pdl()

        # WHEN
        with patch(
            _GET_JOB_PATH,
            new_callable=AsyncMock,
            return_value=_job(pdl.id, status=job_status),
        ) as get_job:
            result = await get_fetch_consommations_job(pdl, 42)

        # THEN
        get_job.assert_awaited_once_with(42)
        assert result.job_id == 42
        assert result.status == expected

    @pytest.mark.asyncio
    async def test_unknown_job_raises_404(self):
        """
        GIVEN a job id unknown to the job manager
        WHEN get_fetch_consommations_job is called
        THEN ConsommationFetchJobNotFoundError is raised
        """
        # WHEN / THEN
        with patch(_GET_JOB_PATH, new_callable=AsyncMock, return_value=None):
            with pytest.raises(ConsommationFetchJobNotFoundError):
                await get_fetch_consommations_job(_pdl(), 42)

    @pytest.mark.asyncio
    async def test_job_of_another_task_raises_404(self):
        """
        GIVEN a job id belonging to another Procrastinate task
        WHEN get_fetch_consommations_job is called
        THEN ConsommationFetchJobNotFoundError is raised
        """
        # GIVEN
        pdl = _pdl()

        # WHEN / THEN
        with patch(
            _GET_JOB_PATH,
            new_callable=AsyncMock,
            return_value=_job(
                pdl.id, task_name="app.worker.tasks.email_task.send_email"
            ),
        ):
            with pytest.raises(ConsommationFetchJobNotFoundError):
                await get_fetch_consommations_job(pdl, 42)

    @pytest.mark.asyncio
    async def test_job_of_another_pdl_raises_404(self):
        """
        GIVEN a retrieval job targeting another PDL
        WHEN get_fetch_consommations_job is called
        THEN ConsommationFetchJobNotFoundError is raised
        """
        # WHEN / THEN
        with patch(_GET_JOB_PATH, new_callable=AsyncMock, return_value=_job(uuid4())):
            with pytest.raises(ConsommationFetchJobNotFoundError):
                await get_fetch_consommations_job(_pdl(), 42)


class TestFetchAndUpsertConsommationsEnedis:
    @pytest.mark.asyncio
    async def test_missing_consent_rejected_before_sge_call(self):
        """
        GIVEN an OP whose Enedis consent was revoked since the defer
        WHEN fetch_and_upsert_consommations_enedis runs
        THEN EnedisConsentRequiredError is raised and SGE is never called
        """
        # GIVEN
        db = AsyncMock()

        # WHEN / THEN
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=None),
            patch(_WRAPPER_PATH, new_callable=AsyncMock) as wrapper,
        ):
            with pytest.raises(EnedisConsentRequiredError):
                await fetch_and_upsert_consommations_enedis(db, _pdl())
        wrapper.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_nominal_counts_and_summary(self):
        """
        GIVEN SGE returning two measures, one month already existing in DB
        WHEN fetch_and_upsert_consommations_enedis runs
        THEN one row is counted created, one updated, the upsert is committed
             and SGE is called with the resolved bounds
        """
        # GIVEN
        pdl = _pdl()
        db = _mock_db(existing_keys={(2026, 5)})
        mesures = [_mesure(2026, 5), _mesure(2026, 6)]

        # WHEN
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(
                _WRAPPER_PATH, new_callable=AsyncMock, return_value=mesures
            ) as wrapper,
        ):
            result = await fetch_and_upsert_consommations_enedis(
                db, pdl, date_debut=date(2026, 5, 1), date_fin=date(2026, 6, 30)
            )

        # THEN
        assert result.mois_recuperes == 2
        assert result.mois_crees == 1
        assert result.mois_mis_a_jour == 1
        assert result.date_debut_effective == date(2026, 5, 1)
        assert result.avertissements == []
        db.commit.assert_awaited_once()
        wrapper.assert_awaited_once_with(
            pdl.pdl_identifier,
            date(2026, 5, 1),
            date(2026, 7, 1),
            cadre_acces="ACCORD_CLIENT",
            corrigees=False,
        )

    @pytest.mark.asyncio
    async def test_no_measure_returns_zero_summary_with_warning(self):
        """
        GIVEN SGE returning no exploitable measure
        WHEN fetch_and_upsert_consommations_enedis runs
        THEN a zeroed summary with a warning is returned and nothing is written
        """
        # GIVEN
        db = AsyncMock()

        # WHEN
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_WRAPPER_PATH, new_callable=AsyncMock, return_value=[]),
        ):
            result = await fetch_and_upsert_consommations_enedis(db, _pdl())

        # THEN
        assert result.mois_recuperes == 0
        assert result.mois_crees == 0
        assert result.mois_mis_a_jour == 0
        assert any("Aucune mesure" in w for w in result.avertissements)
        db.commit.assert_not_awaited()


class TestIndexFallbackOnDemand:
    def _settings(self, enabled=True, on_empty=True):
        return SimpleNamespace(
            index_fallback_enabled=enabled, index_fallback_on_empty=on_empty
        )

    @pytest.mark.asyncio
    async def test_measure_unavailable_switches_to_index(self):
        """GIVEN ENERGIE answering SGT4G3 (C1-C4 meter)
        WHEN the on-demand fetch runs
        THEN INDEX months are upserted and the caller is warned."""
        pdl = _pdl()
        db = _mock_db(existing_keys=set())
        mesures = [_mesure(2026, 5), _mesure(2026, 6)]
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_SETTINGS_PATH, return_value=self._settings()),
            patch(
                _WRAPPER_PATH,
                new_callable=AsyncMock,
                side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune"),
            ),
            patch(_INDEX_PATH, new_callable=AsyncMock, return_value=mesures) as index,
        ):
            result = await fetch_and_upsert_consommations_enedis(
                db, pdl, date_debut=date(2026, 5, 1), date_fin=date(2026, 6, 30)
            )

        assert result.mois_recuperes == 2
        assert result.mois_crees == 2
        assert any("index du compteur" in w for w in result.avertissements)
        index.assert_awaited_once_with(
            pdl.pdl_identifier, date(2026, 5, 1), date(2026, 7, 1)
        )
        db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_empty_energie_probes_index(self):
        pdl = _pdl()
        db = _mock_db(existing_keys=set())
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_SETTINGS_PATH, return_value=self._settings()),
            patch(_WRAPPER_PATH, new_callable=AsyncMock, return_value=[]),
            patch(_INDEX_PATH, new_callable=AsyncMock, return_value=[_mesure(2026, 5)]),
        ):
            result = await fetch_and_upsert_consommations_enedis(db, pdl)

        assert result.mois_recuperes == 1

    @pytest.mark.asyncio
    async def test_neither_energie_nor_index_warns(self):
        db = AsyncMock()
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_SETTINGS_PATH, return_value=self._settings()),
            patch(
                _WRAPPER_PATH,
                new_callable=AsyncMock,
                side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune"),
            ),
            patch(
                _INDEX_PATH,
                new_callable=AsyncMock,
                side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune"),
            ),
        ):
            result = await fetch_and_upsert_consommations_enedis(db, _pdl())

        assert result.mois_recuperes == 0
        assert any("ni INDEX" in w and "SGT4G3" in w for w in result.avertissements)
        db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fallback_disabled_propagates_the_error(self):
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_SETTINGS_PATH, return_value=self._settings(enabled=False)),
            patch(
                _WRAPPER_PATH,
                new_callable=AsyncMock,
                side_effect=EnedisSgeMeasureUnavailableError("SGT4G3", "Aucune"),
            ),
            patch(_INDEX_PATH, new_callable=AsyncMock) as index,
        ):
            with pytest.raises(EnedisSgeMeasureUnavailableError):
                await fetch_and_upsert_consommations_enedis(AsyncMock(), _pdl())
        index.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_empty_energie_without_on_empty_does_not_probe(self):
        db = AsyncMock()
        with (
            patch(_CONSENT_PATH, new_callable=AsyncMock, return_value=object()),
            patch(_SETTINGS_PATH, return_value=self._settings(on_empty=False)),
            patch(_WRAPPER_PATH, new_callable=AsyncMock, return_value=[]),
            patch(_INDEX_PATH, new_callable=AsyncMock) as index,
        ):
            result = await fetch_and_upsert_consommations_enedis(db, _pdl())
        assert result.mois_recuperes == 0
        index.assert_not_awaited()
