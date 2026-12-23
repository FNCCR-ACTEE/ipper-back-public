from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.main import app_lifespan, ipper

from tests.utils import build_api_url


@pytest.fixture(autouse=True)
def _referentiel_guard():
    """Stub the referentiel startup guard.

    Every ``app_lifespan`` entry runs it, and the mocked engine these tests
    plug in cannot answer the probe. The guard-failure test patches the same
    name itself, which takes precedence.
    """
    with patch("app.main.check_referentiel_ready", AsyncMock()):
        yield


class TestMain:
    def test_ipper_app_creation(self):
        """Test that the ipper FastAPI app is created successfully."""
        assert isinstance(ipper, FastAPI)
        assert hasattr(ipper, "router")

    @pytest.mark.asyncio
    async def test_app_lifespan_startup_and_shutdown(self):
        """Test the application lifespan context manager."""
        mock_app = AsyncMock(spec=FastAPI)

        # Mock the database engine and session factory
        mock_engine = MagicMock()
        mock_session_factory = MagicMock()

        with patch("app.main.connect_to_postgres") as mock_connect:
            with patch("app.main.close_postgres_connection") as mock_close:
                with patch("app.main.db.engine", mock_engine):
                    with patch("app.main.db.session_factory", mock_session_factory):
                        with patch("app.main.procrastinate_app") as mock_proc:
                            mock_proc.open_async.return_value = AsyncMock()
                            # Test the lifespan context manager
                            async with app_lifespan(mock_app):
                                # During startup, connect_to_postgres should be called
                                mock_connect.assert_called_once()
                                mock_close.assert_not_called()

                            # After exiting context, close should be called
                            mock_close.assert_called_once()

    @pytest.mark.asyncio
    async def test_app_lifespan_startup_only(self):
        """Test that startup is called when entering the lifespan context."""
        mock_app = AsyncMock(spec=FastAPI)

        # Mock the database engine and session factory
        mock_engine = MagicMock()
        mock_session_factory = MagicMock()

        with patch("app.main.connect_to_postgres") as mock_connect:
            with patch("app.main.close_postgres_connection") as mock_close:
                with patch("app.main.db.engine", mock_engine):
                    with patch("app.main.db.session_factory", mock_session_factory):
                        with patch("app.main.procrastinate_app") as mock_proc:
                            mock_proc.open_async.return_value = AsyncMock()
                            # Create the async context manager but don't exit it yet
                            lifespan_context = app_lifespan(mock_app)

                            # Enter the context
                            await lifespan_context.__aenter__()

                            # Verify startup was called
                            mock_connect.assert_called_once()
                            mock_close.assert_not_called()

                            # Exit the context
                            await lifespan_context.__aexit__(None, None, None)

                            # Verify shutdown was called
                            mock_close.assert_called_once()

    def test_app_lifespan_function_exists(self):
        """Test that app_lifespan function is properly defined."""
        assert callable(app_lifespan)

        # Test that it's an async context manager by checking if it has the required methods
        # app_lifespan is a function that returns an async context manager
        # we need to call it to get the context manager and then check its methods
        mock_app = FastAPI()
        context_manager = app_lifespan(mock_app)
        assert hasattr(context_manager, "__aenter__")
        assert hasattr(context_manager, "__aexit__")

    @pytest.mark.asyncio
    async def test_a_startup_guard_failure_disposes_the_pool(self):
        """GIVEN the referentiel guard refuses to boot the API
        WHEN the lifespan context is entered
        THEN the error propagates and the pool opened just before is disposed
        instead of being abandoned with the process."""
        with (
            patch("app.main.connect_to_postgres") as mock_connect,
            patch("app.main.close_postgres_connection") as mock_close,
            patch("app.main.db.engine", MagicMock()),
            patch(
                "app.main.check_referentiel_ready",
                AsyncMock(side_effect=RuntimeError("referentiel_rnb is empty")),
            ),
        ):
            with pytest.raises(RuntimeError, match="referentiel_rnb is empty"):
                async with app_lifespan(AsyncMock(spec=FastAPI)):
                    pass

        mock_connect.assert_called_once()
        mock_close.assert_called_once()

    def test_health_endpoint_response(self):
        """Test that the /health endpoint returns a healthy status."""
        # This test uses the test client to make a request to the health endpoint
        # We need to mock the database connection for this test
        with patch("app.db.database.connect_to_postgres"):
            with patch("app.db.database.db.engine", None):
                with patch("app.db.database.db.session_factory", None):
                    client = TestClient(ipper, raise_server_exceptions=False)
                    response = client.get("/health")
                    # The endpoint should return 200 OK even without database
                    # because the health check doesn't require database access
                    assert response.status_code == 200
                    data = response.json()
                    assert "status" in data
                    assert data["status"] == "healthy"


def _statut_enum_for_endpoint(spec: dict, path_suffix: str) -> set[str]:
    """Resolve the enum values advertised for `statut` in a PDL-level
    /annuelles endpoint's 200 response schema.

    The match is exact (prefix + suffix) so that the site-scoped
    `/sites/{site_id}/consommations-pdl/annuelles` route, whose items nest
    the aggregations, is never picked up."""
    expected_path = build_api_url(path_suffix.lstrip("/"))
    paths = [path for path in spec["paths"] if path == expected_path]
    assert len(paths) == 1, f"expected one /annuelles route for {path_suffix}"
    response = spec["paths"][paths[0]]["get"]["responses"]["200"]
    items_ref = response["content"]["application/json"]["schema"]["$ref"].split("/")[-1]
    items_schema = spec["components"]["schemas"][items_ref]
    statut_ref = items_schema["properties"]["items"]["items"]["$ref"].split("/")[-1]
    aggregation_schema = spec["components"]["schemas"][statut_ref]
    statut_prop = aggregation_schema["properties"]["statut"]
    if "enum" in statut_prop:
        return set(statut_prop["enum"])
    enum_ref = statut_prop["$ref"].split("/")[-1]
    return set(spec["components"]["schemas"][enum_ref]["enum"])


class TestAgregationOpenAPIContract:
    """The /annuelles Swagger only advertises the statuses each endpoint
    can produce (regression: the annual-consumption schema listed the
    delivery-only 'aucune_livraison' status)."""

    def test_consommation_annuelles_statut_excludes_delivery_only_value(self):
        """GET /consommations-pdl/annuelles never documents
        'aucune_livraison'."""
        spec = ipper.openapi()
        assert _statut_enum_for_endpoint(spec, "/consommations-pdl/annuelles") == {
            "renseignee",
            "annee_en_cours",
            "conflit",
            "donnee_manquante",
        }

    def test_livraison_annuelles_statut_excludes_consumption_only_values(self):
        """GET /livraisons-pdl/annuelles never documents the consumption-only
        'conflit' and 'donnee_manquante' statuses."""
        spec = ipper.openapi()
        assert _statut_enum_for_endpoint(spec, "/livraisons-pdl/annuelles") == {
            "renseignee",
            "annee_en_cours",
            "aucune_livraison",
        }
