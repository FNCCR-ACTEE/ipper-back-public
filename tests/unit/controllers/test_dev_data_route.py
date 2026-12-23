"""Unit tests for the dev-data helper routes (/dev-data/fill-conso)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
import pytest
from starlette.testclient import TestClient

from app.controllers.dependencies.authorization import current_user_dependency
from app.controllers.v1.routes import dev_data
from app.core.settings import EnedisSgeSettings


#: ADEME production environments where the dev-data helpers must never run.
BLOCKED_ENVIRONMENTS = ["ademe-production", "ademe-preproduction"]

#: Deployed environment names that are not ADEME production-like.
NON_BLOCKED_ENVIRONMENTS = ["local", "develop", "staging", "e2e"]


def _make_client(monkeypatch, *, environment: str, mock_enabled: bool) -> TestClient:
    """Bare app exposing the dev-data router, auth and DB dependencies stubbed."""
    app = FastAPI()
    app.include_router(dev_data.router)
    app.dependency_overrides[current_user_dependency] = lambda: None
    app.dependency_overrides[dev_data.get_db] = lambda: None
    monkeypatch.setattr(
        dev_data,
        "get_settings",
        lambda: SimpleNamespace(environment=environment),
    )
    monkeypatch.setattr(
        dev_data,
        "get_enedis_sge_settings",
        lambda: EnedisSgeSettings(mock_enabled=mock_enabled),
    )
    return TestClient(app)


class TestFillConsoRoute:
    @pytest.mark.parametrize("environment", BLOCKED_ENVIRONMENTS)
    def test_blocked_on_ademe_production_environments(self, monkeypatch, environment):
        """ADEME production environments are refused, even with the mock on."""
        client = _make_client(monkeypatch, environment=environment, mock_enabled=True)

        response = client.post("/dev-data/fill-conso")

        assert response.status_code == 403
        assert response.json()["detail"] == (
            "Dev-data endpoints are not available on this environment."
        )

    @pytest.mark.parametrize("environment", NON_BLOCKED_ENVIRONMENTS)
    def test_not_blocked_by_environment_name(self, monkeypatch, environment):
        """Other environments are never refused by name: only the mock guard (409)."""
        client = _make_client(monkeypatch, environment=environment, mock_enabled=False)

        response = client.post("/dev-data/fill-conso")

        assert response.status_code == 409
        assert "ENEDIS_SGE_MOCK_ENABLED" in response.json()["detail"]

    def test_enqueues_mock_backfills_when_sge_mock_enabled(self, monkeypatch):
        """Mock enabled outside production: backfills are enqueued for the OP ids."""
        defer_mock = AsyncMock(
            return_value={
                "deferred_op_ids": ["op-1"],
                "already_queued_op_ids": ["op-2"],
            }
        )
        monkeypatch.setattr(dev_data, "defer_mock_conso_backfills", defer_mock)
        client = _make_client(monkeypatch, environment="develop", mock_enabled=True)

        response = client.post("/dev-data/fill-conso", json={"opIds": ["op-1"]})

        assert response.status_code == 202
        assert response.json() == {
            "deferredOpIds": ["op-1"],
            "alreadyQueuedOpIds": ["op-2"],
        }
        defer_mock.assert_awaited_once_with(None, ["op-1"])
