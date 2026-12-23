"""Tests for the fill_conso_data CLI command."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from click.testing import CliRunner

from app.cli.fill_conso_data import fill_conso_data


def _settings(mock_enabled: bool) -> SimpleNamespace:
    return SimpleNamespace(mock_enabled=mock_enabled)


def _session_factory(op_ids: list[str]) -> MagicMock:
    """Async-context session factory whose execute() answers the consent
    select with ``op_ids``."""
    result = MagicMock()
    result.scalars.return_value = op_ids
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    return factory


def _procrastinate_app() -> MagicMock:
    app = MagicMock()
    app.open_async.return_value.__aenter__ = AsyncMock(return_value=None)
    app.open_async.return_value.__aexit__ = AsyncMock(return_value=False)
    return app


class TestFillConsoDataCommand:
    def test_refuses_when_mock_disabled(self):
        """
        GIVEN ENEDIS_SGE_MOCK_ENABLED=false
        WHEN the command runs
        THEN it exits 1 without touching the database
        """
        runner = CliRunner()
        connect = AsyncMock()
        with (
            patch(
                "app.cli.fill_conso_data.get_enedis_sge_settings",
                return_value=_settings(mock_enabled=False),
            ),
            patch("app.cli.fill_conso_data.connect_to_postgres", connect),
        ):
            result = runner.invoke(fill_conso_data, [])

        assert result.exit_code == 1
        assert "ENEDIS_SGE_MOCK_ENABLED" in result.output
        connect.assert_not_awaited()

    def test_defers_one_backfill_per_consented_op(self):
        """
        GIVEN two OPs with an active Enedis consent
        WHEN the command runs with the mock enabled
        THEN one backfill is deferred per OP inside an open connector
        """
        runner = CliRunner()
        defer = AsyncMock()
        with (
            patch(
                "app.cli.fill_conso_data.get_enedis_sge_settings",
                return_value=_settings(mock_enabled=True),
            ),
            patch("app.cli.fill_conso_data.connect_to_postgres", AsyncMock()),
            patch("app.cli.fill_conso_data.close_postgres_connection", AsyncMock()),
            patch(
                "app.cli.fill_conso_data.db",
                SimpleNamespace(
                    session_factory=_session_factory(["219400801", "219200466"])
                ),
            ),
            patch("app.cli.fill_conso_data.procrastinate_app", _procrastinate_app()),
            patch("app.services.enedis_sync.defer_op_backfill", defer),
        ):
            result = runner.invoke(fill_conso_data, [])

        assert result.exit_code == 0
        assert defer.await_count == 2
        defer.assert_any_await("219400801")
        defer.assert_any_await("219200466")

    def test_no_consented_op_is_a_noop(self):
        """
        GIVEN no OP with an active Enedis consent
        WHEN the command runs with the mock enabled
        THEN nothing is deferred and the command succeeds with a notice
        """
        runner = CliRunner()
        defer = AsyncMock()
        with (
            patch(
                "app.cli.fill_conso_data.get_enedis_sge_settings",
                return_value=_settings(mock_enabled=True),
            ),
            patch("app.cli.fill_conso_data.connect_to_postgres", AsyncMock()),
            patch("app.cli.fill_conso_data.close_postgres_connection", AsyncMock()),
            patch(
                "app.cli.fill_conso_data.db",
                SimpleNamespace(session_factory=_session_factory([])),
            ),
            patch("app.cli.fill_conso_data.procrastinate_app", _procrastinate_app()),
            patch("app.services.enedis_sync.defer_op_backfill", defer),
        ):
            result = runner.invoke(fill_conso_data, [])

        assert result.exit_code == 0
        defer.assert_not_awaited()
        assert "nothing" in result.output.lower()
