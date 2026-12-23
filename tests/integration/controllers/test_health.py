"""Integration tests for the health endpoint."""

from contextlib import asynccontextmanager
import logging
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
import pytest
from sqlalchemy import text

from app.core.settings import get_settings
from app.services import health as health_service


@pytest.fixture
def health_token() -> str:
    """Return a valid health token for testing."""
    # Override the settings to use a known token
    return "test-health-token-256bitssha2"


@pytest.fixture(autouse=True)
def _patch_health_token(health_token):
    """Patch health_token in settings for all tests in this module."""
    with patch.object(
        get_settings(),
        "health_token",
        health_token,
    ):
        yield


@pytest.fixture
def health_auth_headers(health_token) -> dict:
    """Return headers with valid health token."""
    return {"Authorization": f"Bearer {health_token}"}


class TestHealthEndpoint:
    """Integration tests for GET /api/v1/health."""

    @pytest.mark.asyncio
    async def test_missing_auth_returns_401(
        self, integration_app, async_integration_client: AsyncClient
    ):
        """Test that requests without Authorization header are rejected."""
        response = await async_integration_client.get(
            "/api/v1/health",
            params={"format": "JSON", "niveau": 1},
        )

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_invalid_token_returns_401(
        self, integration_app, async_integration_client: AsyncClient
    ):
        """Test that requests with an invalid token are rejected."""
        response = await async_integration_client.get(
            "/api/v1/health",
            params={"format": "JSON", "niveau": 1},
            headers={"Authorization": "Bearer wrong-token"},
        )

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_wrong_auth_scheme_returns_401(
        self, integration_app, async_integration_client: AsyncClient, health_token
    ):
        """Test that non-Bearer auth schemes are rejected."""
        response = await async_integration_client.get(
            "/api/v1/health",
            params={"format": "JSON", "niveau": 1},
            headers={"Authorization": f"Basic {health_token}"},
        )

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_invalid_format_returns_400(
        self,
        integration_app,
        async_integration_client: AsyncClient,
        health_auth_headers,
    ):
        """Test that invalid format parameter returns 400."""
        with patch.object(
            get_settings(),
            "health_token",
            health_auth_headers["Authorization"].split(" ", 1)[1],
        ):
            response = await async_integration_client.get(
                "/api/v1/health",
                params={"format": "XML", "niveau": 1},
                headers=health_auth_headers,
            )

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_invalid_niveau_returns_400(
        self,
        integration_app,
        async_integration_client: AsyncClient,
        health_auth_headers,
    ):
        """Test that invalid niveau parameter returns 400."""
        response = await async_integration_client.get(
            "/api/v1/health",
            params={"format": "JSON", "niveau": 2},
            headers=health_auth_headers,
        )

        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_all_probes_ok_returns_200(
        self,
        integration_app,
        async_integration_client: AsyncClient,
        health_auth_headers,
    ):
        """Test that when all probes pass, status is OK with 200."""
        with (
            patch(
                "app.services.health.check_database",
                return_value={
                    "title": "Acces BDD postgres",
                    "definition": "Test acces à la base de donnees applicative",
                    "status": "OK",
                    "vital": True,
                    "id_section": 0,
                    "level": 1,
                },
            ),
            patch(
                "app.services.health.check_rnb_referentiel",
                return_value={
                    "title": "Acces API referentiels (RNB)",
                    "definition": "Test l'acces à l'API referentiels RNB",
                    "status": "OK",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                },
            ),
            patch(
                "app.services.health.check_adresse_referentiel",
                return_value={
                    "title": "Acces API referentiels (Adresse)",
                    "definition": "Test l'acces à l'API referentiels Adresse",
                    "status": "OK",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                },
            ),
        ):
            response = await async_integration_client.get(
                "/api/v1/health",
                params={"format": "JSON", "niveau": 1},
                headers=health_auth_headers,
            )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "OK"
        assert "backend" not in data
        assert "sections" in data
        assert data["sections"]["0"] == "Database"
        assert data["sections"]["1"] == "Support APIs"
        assert len(data["probes"]) == 3

        # Verify all probes are OK
        for probe in data["probes"]:
            assert probe["status"] == "OK"
            assert "level" in probe
            assert probe["level"] == 1

    @pytest.mark.asyncio
    async def test_non_vital_probe_ko_returns_warning_200(
        self,
        integration_app,
        async_integration_client: AsyncClient,
        health_auth_headers,
    ):
        """Test that when only non-vital probes fail, status is Warning with 200."""
        with (
            patch(
                "app.services.health.check_database",
                return_value={
                    "title": "Acces BDD postgres",
                    "definition": "Test acces à la base de donnees applicative",
                    "status": "OK",
                    "vital": True,
                    "id_section": 0,
                    "level": 1,
                },
            ),
            patch(
                "app.services.health.check_rnb_referentiel",
                return_value={
                    "title": "Acces API referentiels (RNB)",
                    "definition": "Test l'acces à l'API referentiels RNB",
                    "status": "KO",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                    "message": "Connection timeout",
                },
            ),
            patch(
                "app.services.health.check_adresse_referentiel",
                return_value={
                    "title": "Acces API referentiels (Adresse)",
                    "definition": "Test l'acces à l'API referentiels Adresse",
                    "status": "OK",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                },
            ),
        ):
            response = await async_integration_client.get(
                "/api/v1/health",
                params={"format": "JSON", "niveau": 1},
                headers=health_auth_headers,
            )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "Warning"

        # The KO probe should have a message
        rnb_probe = next(p for p in data["probes"] if "RNB" in p["title"])
        assert rnb_probe["status"] == "KO"
        assert "message" in rnb_probe

    @pytest.mark.asyncio
    async def test_vital_probe_ko_returns_ko_503(
        self,
        integration_app,
        async_integration_client: AsyncClient,
        health_auth_headers,
    ):
        """Test that when a vital probe fails, status is KO with 503."""
        with (
            patch(
                "app.services.health.check_database",
                return_value={
                    "title": "Acces BDD postgres",
                    "definition": "Test acces à la base de donnees applicative",
                    "status": "KO",
                    "vital": True,
                    "id_section": 0,
                    "level": 1,
                    "message": "Connection refused",
                },
            ),
            patch(
                "app.services.health.check_rnb_referentiel",
                return_value={
                    "title": "Acces API referentiels (RNB)",
                    "definition": "Test l'acces à l'API referentiels RNB",
                    "status": "OK",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                },
            ),
            patch(
                "app.services.health.check_adresse_referentiel",
                return_value={
                    "title": "Acces API referentiels (Adresse)",
                    "definition": "Test l'acces à l'API referentiels Adresse",
                    "status": "OK",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                },
            ),
        ):
            response = await async_integration_client.get(
                "/api/v1/health",
                params={"format": "JSON", "niveau": 1},
                headers=health_auth_headers,
            )

        assert response.status_code == 503
        data = response.json()
        assert data["status"] == "KO"

        # The KO probe should have a message
        db_probe = next(p for p in data["probes"] if "BDD" in p["title"])
        assert db_probe["status"] == "KO"
        assert "message" in db_probe

    @pytest.mark.asyncio
    async def test_both_vital_and_non_vital_ko_returns_ko_503(
        self,
        integration_app,
        async_integration_client: AsyncClient,
        health_auth_headers,
    ):
        """Test that when both vital and non-vital probes fail, status is KO with 503."""
        with (
            patch(
                "app.services.health.check_database",
                return_value={
                    "title": "Acces BDD postgres",
                    "definition": "Test acces à la base de donnees applicative",
                    "status": "KO",
                    "vital": True,
                    "id_section": 0,
                    "level": 1,
                    "message": "Connection refused",
                },
            ),
            patch(
                "app.services.health.check_rnb_referentiel",
                return_value={
                    "title": "Acces API referentiels (RNB)",
                    "definition": "Test l'acces à l'API referentiels RNB",
                    "status": "KO",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                    "message": "Timeout",
                },
            ),
            patch(
                "app.services.health.check_adresse_referentiel",
                return_value={
                    "title": "Acces API referentiels (Adresse)",
                    "definition": "Test l'acces à l'API referentiels Adresse",
                    "status": "KO",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                    "message": "Not found",
                },
            ),
        ):
            response = await async_integration_client.get(
                "/api/v1/health",
                params={"format": "JSON", "niveau": 1},
                headers=health_auth_headers,
            )

        assert response.status_code == 503
        data = response.json()
        assert data["status"] == "KO"

    @pytest.mark.asyncio
    async def test_default_params_accepted(
        self,
        integration_app,
        async_integration_client: AsyncClient,
        health_auth_headers,
    ):
        """Test that the endpoint works without explicit query parameters."""
        with (
            patch(
                "app.services.health.check_database",
                return_value={
                    "title": "Acces BDD postgres",
                    "definition": "Test acces à la base de donnees applicative",
                    "status": "OK",
                    "vital": True,
                    "id_section": 0,
                    "level": 1,
                },
            ),
            patch(
                "app.services.health.check_rnb_referentiel",
                return_value={
                    "title": "Acces API referentiels (RNB)",
                    "definition": "Test l'acces à l'API referentiels RNB",
                    "status": "OK",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                },
            ),
            patch(
                "app.services.health.check_adresse_referentiel",
                return_value={
                    "title": "Acces API referentiels (Adresse)",
                    "definition": "Test l'acces à l'API referentiels Adresse",
                    "status": "OK",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                },
            ),
        ):
            response = await async_integration_client.get(
                "/api/v1/health",
                headers=health_auth_headers,
            )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "OK"

    @pytest.mark.asyncio
    async def test_case_insensitive_format(
        self,
        integration_app,
        async_integration_client: AsyncClient,
        health_auth_headers,
    ):
        """Test that format parameter is case-insensitive."""
        with (
            patch(
                "app.services.health.check_database",
                return_value={
                    "title": "Acces BDD postgres",
                    "definition": "Test acces à la base de donnees applicative",
                    "status": "OK",
                    "vital": True,
                    "id_section": 0,
                    "level": 1,
                },
            ),
            patch(
                "app.services.health.check_rnb_referentiel",
                return_value={
                    "title": "Acces API referentiels (RNB)",
                    "definition": "Test l'acces à l'API referentiels RNB",
                    "status": "OK",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                },
            ),
            patch(
                "app.services.health.check_adresse_referentiel",
                return_value={
                    "title": "Acces API referentiels (Adresse)",
                    "definition": "Test l'acces à l'API referentiels Adresse",
                    "status": "OK",
                    "vital": False,
                    "id_section": 1,
                    "level": 1,
                },
            ),
        ):
            response = await async_integration_client.get(
                "/api/v1/health",
                params={"format": "json", "niveau": 1},
                headers=health_auth_headers,
            )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "OK"


class TestReferentielProbes:
    """The two referentiel probes read the ``referentiel_*`` tables.

    The titles, ids and ``vital`` flag are what the monitoring maps onto its
    dashboards; the question is asked of ``referentiel_rnb`` and
    ``referentiel_adresse``.
    """

    @pytest.fixture
    def probe_session(self, integration_db_session):
        """Give the probes the session of the test database."""

        @asynccontextmanager
        async def _scope():
            yield integration_db_session

        # A fresh context manager per probe: ``check_rnb_referentiel`` and
        # ``check_adresse_referentiel`` each open their own session.
        with patch("app.services.health.session_scope", new=lambda: _scope()):
            yield integration_db_session

    async def _seed_rows(self, session) -> None:
        """One row in each table: the probe asks "is it readable", not a canary.

        A sample dataset legitimately holds no specific building or address, so
        the probes only require the tables not to be empty.
        """
        await session.execute(
            text(
                "INSERT INTO referentiel_rnb"
                " (rnb_id, position, cle_interop_ban)"
                " VALUES ('RNB_PROBE_ANY',"
                "  ST_SetSRID(ST_MakePoint(2.29, 48.85), 4326),"
                "  CAST(:keys AS text[]))"
            ),
            {"keys": []},
        )
        await session.execute(
            text(
                "INSERT INTO referentiel_adresse"
                " (cle_interop_ban, numero, nom_voie, code_postal, code_insee,"
                "  nom_commune, position)"
                " VALUES ('75115_0000_00001', 1, 'Rue Test', '75015', '75115',"
                "  'Paris', ST_SetSRID(ST_MakePoint(2.29, 48.85), 4326))"
            )
        )

    @pytest.mark.asyncio
    async def test_the_probes_are_ok_when_the_tables_hold_a_row(self, probe_session):
        """GIVEN one row in each table
        WHEN the two referentiel probes run
        THEN both answer OK."""
        await self._seed_rows(probe_session)

        assert (await health_service.check_rnb_referentiel())["status"] == "OK"
        assert (await health_service.check_adresse_referentiel())["status"] == "OK"

    @pytest.mark.asyncio
    async def test_an_empty_table_is_a_non_vital_ko(self, probe_session):
        """GIVEN empty referentiel tables
        WHEN the two probes run
        THEN both answer KO, and the rnb one is non vital and names the
        empty table.

        The probes are non vital: an empty table warns, it does not fail
        the container."""
        rnb_probe = await health_service.check_rnb_referentiel()
        adresse_probe = await health_service.check_adresse_referentiel()

        assert rnb_probe["status"] == "KO"
        assert rnb_probe["vital"] is False
        assert "referentiel_rnb is empty" in rnb_probe["message"]
        assert adresse_probe["status"] == "KO"

    @pytest.mark.asyncio
    async def test_the_payload_keeps_the_title_and_names_the_table(self, probe_session):
        """GIVEN one row in each table
        WHEN the two referentiel probes run
        THEN the titles the dashboards map stay as they were, and each
        definition names the table it reads."""
        await self._seed_rows(probe_session)

        rnb_probe = await health_service.check_rnb_referentiel()
        adresse_probe = await health_service.check_adresse_referentiel()

        assert rnb_probe["title"] == "Acces API referentiels (RNB)"
        assert "referentiel_rnb" in rnb_probe["definition"]
        assert adresse_probe["title"] == "Acces API referentiels (Adresse)"
        assert "referentiel_adresse" in adresse_probe["definition"]

    @pytest.mark.asyncio
    async def test_a_failed_probe_logs_its_label(self, probe_session, caplog):
        """GIVEN empty referentiel tables
        WHEN the two probes run
        THEN each failure is logged under the label the log line carries."""
        with caplog.at_level(logging.ERROR):
            await health_service.check_rnb_referentiel()
            await health_service.check_adresse_referentiel()

        messages = [record.getMessage() for record in caplog.records]
        assert any(
            m.startswith("RNB referentiel health check failed") for m in messages
        )
        assert any(
            m.startswith("Adresse referentiel health check failed") for m in messages
        )

    @pytest.mark.asyncio
    async def test_an_unreadable_table_is_a_non_vital_ko(self, probe_session):
        """GIVEN a repository call that raises the unavailable error
        WHEN the health probe runs
        THEN it reports KO instead of raising."""
        from app.exceptions.referentiel import ReferentielUnavailableError

        with patch(
            "app.services.referentiel_repository.referentiel_has_data",
            AsyncMock(side_effect=ReferentielUnavailableError("has_rnb")),
        ):
            probe = await health_service.check_rnb_referentiel()

        assert probe["status"] == "KO"
        assert "indisponibles" in probe["message"]
