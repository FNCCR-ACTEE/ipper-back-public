"""Unit tests for the address referentiel CLI command surface."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from click.testing import CliRunner
import pytest

import app.cli.referentiel_adresse as cli
from app.cli.referentiel_adresse import main
from app.exceptions.referentiel import ReferentielSyncCircuitBreakerError


MODULE = "app.cli.referentiel_adresse"


def _session():
    return AsyncMock()


def _session_factory(session) -> MagicMock:
    """Async-context factory handing out ``session``."""
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    return lambda: factory.return_value


DEFAULT_SETTINGS = SimpleNamespace(ban_sync_enabled=True)


def _invoke(arguments, *, service_name, service, session, settings=DEFAULT_SETTINGS):
    """Invoke the CLI group with a patched service and database."""
    connect = AsyncMock()
    close = AsyncMock()
    recorded: list[str] = []

    async def _recorded(session_arg, task_name, call):
        recorded.append(task_name)
        return await call(session_arg)

    @asynccontextmanager
    async def _open_procrastinate():
        yield

    with (
        patch(f"{MODULE}.connect_to_postgres", connect),
        patch(f"{MODULE}.close_postgres_connection", close),
        patch(
            f"{MODULE}.db",
            SimpleNamespace(session_factory=_session_factory(session)),
        ),
        patch(f"{MODULE}.{service_name}", service),
        patch(f"{MODULE}.get_rnb_referentiel_settings", return_value=settings),
        patch(f"{MODULE}.admin_task_service.run_recorded_task", _recorded),
        patch(f"{MODULE}.procrastinate_app.open_async", _open_procrastinate),
    ):
        result = CliRunner().invoke(main, arguments)
    return result, connect, close, recorded


class TestCommandSurface:
    def test_help_lists_the_three_passes(self):
        """GIVEN the command group
        WHEN its help is listed
        THEN ``load-bdnb``, ``sync`` and ``bootstrap`` are all exposed."""
        result = CliRunner().invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "load-bdnb" in result.output
        assert "sync" in result.output
        assert "bootstrap" in result.output

    def test_load_bdnb_defaults(self):
        """GIVEN no option
        WHEN load-bdnb runs
        THEN the BDNB sync service is called with no override and no force."""
        session = _session()
        service = AsyncMock(
            return_value={
                "etag": '"v1"',
                "rows_loaded": 12,
                "skipped_unchanged_etag": False,
            }
        )

        result, connect, close, recorded = _invoke(
            ["load-bdnb"],
            service_name="sync_bdnb_adresse",
            service=service,
            session=session,
        )

        assert result.exit_code == 0
        connect.assert_awaited_once()
        close.assert_awaited_once()
        assert service.await_args.args == (session,)
        assert service.await_args.kwargs["force"] is False
        assert service.await_args.kwargs["url"] is None
        assert service.await_args.kwargs["min_rows"] is None
        assert "rows_loaded" in result.output
        assert "BDNB address referentiel loaded" in result.output
        assert recorded == ["sync_referentiel_adresse_bdnb"]

    def test_load_bdnb_forwards_its_options(self):
        """GIVEN a URL, a floor and --force
        WHEN load-bdnb runs
        THEN the service receives them as they were given."""
        session = _session()
        service = AsyncMock(
            return_value={
                "etag": '"v1"',
                "rows_loaded": 12,
                "skipped_unchanged_etag": False,
            }
        )

        result, _, _, _ = _invoke(
            [
                "load-bdnb",
                "--url",
                "https://data.test/bdnb.tar.gz",
                "--min-rows",
                "7",
                "--force",
            ],
            service_name="sync_bdnb_adresse",
            service=service,
            session=session,
        )

        assert result.exit_code == 0
        kwargs = service.await_args.kwargs
        assert kwargs["url"] == "https://data.test/bdnb.tar.gz"
        assert kwargs["min_rows"] == 7
        assert kwargs["force"] is True
        assert callable(kwargs["on_progress"])

    def test_load_bdnb_failure_exits_1_and_closes_the_connection(self):
        """GIVEN a sync failing on its circuit breaker
        WHEN load-bdnb runs
        THEN the error is printed, the exit code is 1 and the connection is
        closed."""
        session = _session()
        service = AsyncMock(side_effect=ReferentielSyncCircuitBreakerError("too few"))

        result, connect, close, _ = _invoke(
            ["load-bdnb"],
            service_name="sync_bdnb_adresse",
            service=service,
            session=session,
        )

        assert result.exit_code == 1
        assert "too few" in result.output
        connect.assert_awaited_once()
        close.assert_awaited_once()

    @pytest.mark.parametrize("value", ["0", "-5"], ids=["zero", "negative"])
    def test_a_floor_below_one_is_refused(self, value):
        """GIVEN a --min-rows below the floor of the setting
        WHEN load-bdnb runs
        THEN the option is refused and no connection is opened."""
        service = AsyncMock(return_value={})

        result, connect, close, _ = _invoke(
            ["load-bdnb", "--min-rows", value],
            service_name="sync_bdnb_adresse",
            service=service,
            session=_session(),
        )

        assert result.exit_code == 2
        assert "is not in the range" in result.output
        connect.assert_not_awaited()
        close.assert_not_awaited()
        service.assert_not_awaited()

    def test_sync_defaults_to_a_live_forced_less_pass(self):
        session = _session()
        service = AsyncMock(
            return_value={
                "enabled": True,
                "dry_run": False,
                "inserted": 1,
                "updated": 2,
                "deleted": 0,
            }
        )

        result, connect, close, recorded = _invoke(
            ["sync"],
            service_name="sync_referentiel_adresse",
            service=service,
            session=session,
        )

        assert result.exit_code == 0
        connect.assert_awaited_once()
        close.assert_awaited_once()
        assert service.await_args.args == (session,)
        kwargs = service.await_args.kwargs
        assert kwargs["dry_run"] is False
        assert kwargs["force"] is False
        assert kwargs["allow_mass_delete"] is False
        assert kwargs["url"] is None
        assert callable(kwargs["on_progress"])
        assert "inserted" in result.output
        assert recorded == ["sync_referentiel_adresse"]

    def test_sync_forwards_all_flags(self):
        session = _session()
        service = AsyncMock(
            return_value={"enabled": True, "dry_run": True, "inserted": 0}
        )

        result, _, _, _ = _invoke(
            [
                "sync",
                "--dry-run",
                "--force",
                "--allow-mass-delete",
                "--ban-url",
                "https://data.test/adresses.csv.gz",
            ],
            service_name="sync_referentiel_adresse",
            service=service,
            session=session,
        )

        assert result.exit_code == 0
        kwargs = service.await_args.kwargs
        assert kwargs["dry_run"] is True
        assert kwargs["force"] is True
        assert kwargs["allow_mass_delete"] is True
        assert kwargs["url"] == "https://data.test/adresses.csv.gz"
        assert "dry run" in result.output

    def test_sync_disabled_exits_1_without_touching_the_database(self):
        """GIVEN BAN_SYNC_ENABLED=false
        WHEN sync runs
        THEN it reports the kill switch and exits 1 before connecting or
        recording anything."""
        session = _session()
        service = AsyncMock()

        result, connect, close, _ = _invoke(
            ["sync"],
            service_name="sync_referentiel_adresse",
            service=service,
            session=session,
            settings=SimpleNamespace(ban_sync_enabled=False),
        )

        assert result.exit_code == 1
        assert "BAN_SYNC_ENABLED=false" in result.output
        connect.assert_not_awaited()
        close.assert_not_awaited()
        service.assert_not_awaited()

    def test_bootstrap_forwards_its_options(self):
        session = _session()
        service = AsyncMock(return_value={"merged_rows": 3, "ban_rows_valid": 3})

        result, _, close, recorded = _invoke(
            [
                "bootstrap",
                "--ban-url",
                "https://data.test/adresses.csv.gz",
                "--min-rows",
                "4",
                "--skip-bdnb",
                "--force",
            ],
            service_name="bootstrap_referentiel_adresse",
            service=service,
            session=session,
        )

        assert result.exit_code == 0
        close.assert_awaited_once()
        assert service.await_args.args == (session,)
        kwargs = service.await_args.kwargs
        assert kwargs["url"] == "https://data.test/adresses.csv.gz"
        assert kwargs["min_rows"] == 4
        assert kwargs["skip_bdnb"] is True
        assert kwargs["force"] is True
        assert callable(kwargs["on_progress"])
        assert "merged_rows" in result.output
        assert recorded == ["sync_referentiel_adresse"]

    def test_bootstrap_failure_exits_1(self):
        session = _session()
        service = AsyncMock(side_effect=RuntimeError("table is populated"))

        result, _, close, _ = _invoke(
            ["bootstrap"],
            service_name="bootstrap_referentiel_adresse",
            service=service,
            session=session,
        )

        assert result.exit_code == 1
        assert "table is populated" in result.output
        close.assert_awaited_once()

    @pytest.mark.parametrize("value", ["0", "-5"], ids=["zero", "negative"])
    def test_a_bootstrap_floor_below_one_is_refused(self, value):
        """GIVEN a --min-rows below the floor of the setting
        WHEN bootstrap runs
        THEN the option is refused and no connection is opened."""
        service = AsyncMock(return_value={})

        result, connect, close, _ = _invoke(
            ["bootstrap", "--min-rows", value],
            service_name="bootstrap_referentiel_adresse",
            service=service,
            session=_session(),
        )

        assert result.exit_code == 2
        assert "is not in the range" in result.output
        connect.assert_not_awaited()
        close.assert_not_awaited()
        service.assert_not_awaited()


class TestConnectorLifecycle:
    @pytest.mark.parametrize("open_connector", [False, True])
    async def test_call_service_opens_connector_only_when_requested(
        self, open_connector
    ):
        session = _session()
        events = []

        @asynccontextmanager
        async def _open():
            events.append("open")
            yield
            events.append("close")

        with (
            patch(f"{MODULE}.connect_to_postgres", AsyncMock()),
            patch(f"{MODULE}.close_postgres_connection", AsyncMock()),
            patch(
                f"{MODULE}.db",
                SimpleNamespace(session_factory=_session_factory(session)),
            ),
            patch(
                f"{MODULE}.admin_task_service.run_recorded_task",
                AsyncMock(return_value={}),
            ),
            patch(
                f"{MODULE}.procrastinate_app.open_async",
                MagicMock(side_effect=_open),
            ) as open_mock,
        ):
            await cli._call_service(
                "task", AsyncMock(), open_procrastinate=open_connector
            )

        assert open_mock.call_count == int(open_connector)
        assert events == (["open", "close"] if open_connector else [])

    @pytest.mark.parametrize(("dry_run", "expected"), [(True, False), (False, True)])
    async def test_sync_opens_connector_only_for_a_live_pass(self, dry_run, expected):
        call = AsyncMock(return_value={"enabled": True, "dry_run": dry_run})

        with (
            patch(f"{MODULE}._call_service", call),
            patch(
                f"{MODULE}.get_rnb_referentiel_settings", return_value=DEFAULT_SETTINGS
            ),
        ):
            await cli._run_sync(
                dry_run=dry_run,
                force=False,
                allow_mass_delete=False,
                ban_url=None,
            )

        assert call.await_args.kwargs["open_procrastinate"] is expected

    async def test_bootstrap_opens_the_connector(self):
        call = AsyncMock(return_value={})

        with patch(f"{MODULE}._call_service", call):
            await cli._run_bootstrap(
                ban_url=None, min_rows=None, skip_bdnb=False, force=False
            )

        assert call.await_args.kwargs["open_procrastinate"] is True

    async def test_load_bdnb_does_not_open_the_connector(self):
        call = AsyncMock(return_value={})

        with patch(f"{MODULE}._call_service", call):
            await cli._run_load_bdnb(url=None, min_rows=None, force=False)

        assert call.await_args.kwargs.get("open_procrastinate", False) is False
