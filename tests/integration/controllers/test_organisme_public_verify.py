"""Integration tests for /verify endpoint (SIREN external verification)."""

from unittest.mock import AsyncMock, patch

import httpx
from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.type_op import TypeOpEnum
from app.schemas.organisme_public import OrganismePublicExternalVerificationSchema

from tests.factory.organisme_public import OrganismePublicFactory
from tests.utils import build_api_url


class TestVerifyEndpointKnownOP:
    """Tests for /verify endpoint when OP exists in database."""

    @pytest.mark.asyncio
    async def test_verify_known_op_in_database(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP exists in IPPER database
        WHEN: GET /organismes-publics/verify/{siren} is called
        THEN: Returns status='known_op', source='database', type='public'
        """
        # Create OP in database
        siren = "784383304"
        await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Fédération Nationale des Collectivités",
            type_op=TypeOpEnum.syndicat_mixte,
            id=siren,  # id is the SIREN for OrganismePublic
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/verify/{siren}")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "known_op"
        assert data["opName"] == "Fédération Nationale des Collectivités"
        assert data["type"] == "public"
        assert data["source"] == "database"
        assert data["siren"] == siren


class TestVerifyEndpointExternalAPI:
    """Tests for /verify endpoint when calling external API."""

    @pytest.mark.asyncio
    async def test_verify_public_op_external(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: OP not in DB but exists as public entity in external API
        WHEN: GET /organismes-publics/verify/{siren} is called
        THEN: Returns status='public_op_external', source='external_api', type='public'
        """
        siren = "110068012"

        # Mock external API response
        mock_external_info = OrganismePublicExternalVerificationSchema(
            siren=siren,
            nom_complet="MINISTERE DE LA TRANSITION ECOLOGIQUE",
            type="public",
            nature_juridique="7113",
            est_administration=True,
            etat_administratif="A",
        )

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            new=AsyncMock(return_value=mock_external_info),
        ):
            response = await authenticated_async_client.get(
                build_api_url(f"organismes-publics/verify/{siren}")
            )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "public_op_external"
        assert data["opName"] == "MINISTERE DE LA TRANSITION ECOLOGIQUE"
        assert data["type"] == "public"
        assert data["source"] == "external_api"
        assert data["siren"] == siren

    @pytest.mark.asyncio
    async def test_verify_private_entity(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: Entity not in DB and is private in external API
        WHEN: GET /organismes-publics/verify/{siren} is called
        THEN: Returns status='private_entity', source='external_api', type='private'
        """
        siren = "479766842"

        # Mock external API response for private entity
        mock_external_info = OrganismePublicExternalVerificationSchema(
            siren=siren,
            nom_complet="CAPGEMINI TECHNOLOGY SERVICES",
            type="private",
            nature_juridique="5710",
            est_administration=False,
            etat_administratif="A",
        )

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            new=AsyncMock(return_value=mock_external_info),
        ):
            response = await authenticated_async_client.get(
                build_api_url(f"organismes-publics/verify/{siren}")
            )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "private_entity"
        assert data["opName"] == "CAPGEMINI TECHNOLOGY SERVICES"
        assert data["type"] == "private"
        assert data["source"] == "external_api"
        assert data["siren"] == siren

    @pytest.mark.asyncio
    async def test_verify_siren_not_found(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: SIREN not in DB and not found in external API
        WHEN: GET /organismes-publics/verify/{siren} is called
        THEN: Returns status='not_found', opName='', type=null
        """
        siren = "000000001"

        # Mock external API returning None (not found)
        with patch(
            "app.services.organisme_public.lookup_siren_external",
            new=AsyncMock(return_value=None),
        ):
            response = await authenticated_async_client.get(
                build_api_url(f"organismes-publics/verify/{siren}")
            )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "not_found"
        assert data["opName"] == ""
        assert data["type"] is None
        assert data["source"] == "external_api"
        assert data["siren"] == siren


class TestVerifyEndpointErrorHandling:
    """Tests for /verify endpoint error handling."""

    @pytest.mark.asyncio
    async def test_verify_external_api_unavailable(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: External API is unavailable (raises exception)
        WHEN: GET /organismes-publics/verify/{siren} is called
        THEN: Returns 503 Service Unavailable
        """
        siren = "110068012"

        # Mock external API raising exception
        with patch(
            "app.services.organisme_public.lookup_siren_external",
            new=AsyncMock(side_effect=httpx.TimeoutException("API timeout")),
        ):
            response = await authenticated_async_client.get(
                build_api_url(f"organismes-publics/verify/{siren}")
            )

        assert response.status_code == 503
        data = response.json()
        assert "detail" in data
        assert "unavailable" in data["detail"].lower()

    @pytest.mark.asyncio
    async def test_verify_missing_siren_parameter(
        self,
        authenticated_async_client: AsyncClient,
    ):
        """
        GIVEN: SIREN parameter is missing in path
        WHEN: GET /organismes-publics/verify (without siren) is called
        THEN: Returns 404 (route not found)
        """
        response = await authenticated_async_client.get(
            build_api_url("organismes-publics/verify")
        )

        assert response.status_code == 404
