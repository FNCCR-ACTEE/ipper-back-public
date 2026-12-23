"""Unit tests pour l'entrypoint du worker (app.worker.run)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.worker import run as worker_run


@pytest.fixture(autouse=True)
def _referentiel_guard():
    """Stub the referentiel startup guard.

    ``_run`` probes the ``referentiel_*`` tables on every start, and the mocked
    engine these tests plug in cannot answer the probe. The guard-failure test
    patches the same name itself, which takes precedence.
    """
    with patch("app.worker.run.check_referentiel_ready", AsyncMock()):
        yield


class TestWorkerMain:
    def test_main_initializes_sentry_before_running(self):
        """GIVEN le worker démarre
        WHEN main() est exécuté
        THEN Sentry est initialisé (les échecs de tâches doivent remonter)."""
        with (
            patch("app.worker.run.setup_logging") as mock_logging,
            patch("app.worker.run.setup_sentry") as mock_setup_sentry,
            # new_callable=MagicMock: _run est async, un AsyncMock renverrait
            # une coroutine jamais attendue lors de l'appel via asyncio.run.
            patch("app.worker.run._run", new_callable=MagicMock) as mock_run_coro,
            patch("app.worker.run.asyncio.run") as mock_asyncio_run,
            patch("app.worker.run.sentry_sdk.flush"),
        ):
            worker_run.main()

        mock_logging.assert_called_once()
        mock_setup_sentry.assert_called_once()
        mock_asyncio_run.assert_called_once_with(mock_run_coro.return_value)

    def test_main_flushes_sentry_even_when_worker_crashes(self):
        """GIVEN le worker crashe au démarrage
        WHEN main() est exécuté
        THEN l'exception est propagée et Sentry est flushé (events en attente)."""
        with (
            patch("app.worker.run.setup_logging"),
            patch("app.worker.run.setup_sentry"),
            patch("app.worker.run._run"),
            patch("app.worker.run.asyncio.run", side_effect=RuntimeError("boom")),
            patch("app.worker.run.sentry_sdk.flush") as mock_flush,
        ):
            with pytest.raises(RuntimeError, match="boom"):
                worker_run.main()

        mock_flush.assert_called_once()


def _mock_procrastinate_app(run_worker_async: AsyncMock) -> MagicMock:
    """Build a mock procrastinate_app whose open_async() is a usable async
    context manager and whose run_worker_async is ``run_worker_async``."""
    app_mock = MagicMock()
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=None)
    context.__aexit__ = AsyncMock(return_value=False)
    app_mock.open_async = MagicMock(return_value=context)
    app_mock.run_worker_async = run_worker_async
    return app_mock


class TestWorkerRunReaping:
    @pytest.mark.asyncio
    async def test_run_reaps_stalled_jobs_before_consuming_the_queue(self):
        """GIVEN jobs orphaned in ``doing`` by a previous worker crash
        WHEN _run starts the worker
        THEN the reaping runs once, before the queue consumption starts."""
        order: list[str] = []
        reap = AsyncMock(side_effect=lambda: order.append("reap"))
        run_worker = AsyncMock(side_effect=lambda **_: order.append("run"))

        with (
            patch(
                "app.worker.run.get_procrastinate_settings",
                return_value=SimpleNamespace(concurrency=4),
            ),
            patch("app.worker.run.connect_to_postgres", new_callable=AsyncMock),
            patch("app.worker.run.close_postgres_connection", new_callable=AsyncMock),
            patch(
                "app.worker.run.procrastinate_app",
                _mock_procrastinate_app(run_worker),
            ),
            patch(
                "app.services.worker_job.reap_stalled_jobs",
                reap,
            ),
        ):
            await worker_run._run()

        assert order == ["reap", "run"]

    @pytest.mark.asyncio
    async def test_run_starts_even_when_reaping_fails(self):
        """GIVEN the startup reaping fails (e.g. transient database error)
        WHEN _run starts the worker
        THEN the failure is swallowed and the worker still starts."""
        run_worker = AsyncMock()

        with (
            patch(
                "app.worker.run.get_procrastinate_settings",
                return_value=SimpleNamespace(concurrency=4),
            ),
            patch("app.worker.run.connect_to_postgres", new_callable=AsyncMock),
            patch("app.worker.run.close_postgres_connection", new_callable=AsyncMock),
            patch(
                "app.worker.run.procrastinate_app",
                _mock_procrastinate_app(run_worker),
            ),
            patch(
                "app.services.worker_job.reap_stalled_jobs",
                AsyncMock(side_effect=RuntimeError("db down")),
            ),
        ):
            await worker_run._run()

        run_worker.assert_awaited_once_with(concurrency=4)


class TestWorkerRunDjuBootstrap:
    @pytest.mark.asyncio
    async def test_run_bootstraps_the_dju_refresh_after_reaping(self):
        """GIVEN a worker starting
        WHEN _run runs
        THEN the DJU refresh bootstrap runs after the reaping and before the
        queue consumption."""
        order: list[str] = []
        run_worker = AsyncMock(side_effect=lambda **_: order.append("run"))
        with (
            patch(
                "app.worker.run.get_procrastinate_settings",
                return_value=SimpleNamespace(concurrency=4),
            ),
            patch("app.worker.run.connect_to_postgres", new_callable=AsyncMock),
            patch("app.worker.run.close_postgres_connection", new_callable=AsyncMock),
            patch(
                "app.worker.run.procrastinate_app", _mock_procrastinate_app(run_worker)
            ),
            patch(
                "app.services.worker_job.reap_stalled_jobs",
                AsyncMock(side_effect=lambda: order.append("reap")),
            ),
            patch(
                "app.worker.run.bootstrap_dju_refresh",
                AsyncMock(side_effect=lambda **_: order.append("dju")),
            ),
        ):
            await worker_run._run()
        assert order == ["reap", "dju", "run"]

    @pytest.mark.asyncio
    async def test_run_starts_even_when_the_dju_bootstrap_fails(self):
        """GIVEN the DJU bootstrap fails (e.g. connector error)
        WHEN _run starts the worker
        THEN the failure is swallowed and the worker still starts."""
        run_worker = AsyncMock()
        with (
            patch(
                "app.worker.run.get_procrastinate_settings",
                return_value=SimpleNamespace(concurrency=4),
            ),
            patch("app.worker.run.connect_to_postgres", new_callable=AsyncMock),
            patch("app.worker.run.close_postgres_connection", new_callable=AsyncMock),
            patch(
                "app.worker.run.procrastinate_app", _mock_procrastinate_app(run_worker)
            ),
            patch("app.services.worker_job.reap_stalled_jobs", AsyncMock()),
            patch(
                "app.worker.run.bootstrap_dju_refresh",
                AsyncMock(side_effect=RuntimeError("connector down")),
            ),
        ):
            await worker_run._run()
        run_worker.assert_awaited_once_with(concurrency=4)


class TestWorkerRunStartupGuard:
    @pytest.mark.asyncio
    async def test_the_pool_is_disposed_when_the_referentiel_guard_fails(self):
        """GIVEN the referentiel tables are empty
        WHEN _run starts the worker
        THEN the error propagates and the pool opened just before is disposed
        instead of being abandoned with the process."""
        close = AsyncMock()
        run_worker = AsyncMock()
        with (
            patch(
                "app.worker.run.get_procrastinate_settings",
                return_value=SimpleNamespace(concurrency=4),
            ),
            patch("app.worker.run.connect_to_postgres", new_callable=AsyncMock),
            patch("app.worker.run.close_postgres_connection", close),
            patch(
                "app.worker.run.check_referentiel_ready",
                AsyncMock(side_effect=RuntimeError("referentiel_parcelle is empty")),
            ),
            patch(
                "app.worker.run.procrastinate_app",
                _mock_procrastinate_app(run_worker),
            ),
        ):
            with pytest.raises(RuntimeError, match="referentiel_parcelle is empty"):
                await worker_run._run()

        close.assert_awaited_once()
        run_worker.assert_not_awaited()
