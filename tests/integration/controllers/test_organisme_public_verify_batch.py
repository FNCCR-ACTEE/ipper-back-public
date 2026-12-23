"""Integration tests for POST /organismes-publics/verify (batch SIREN check)."""

from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import ORGANISME_PUBLIC_VERIFY_MAX_SIRENS
from app.enums.type_op import TypeOpEnum

from tests.factory.organisme_public import OrganismePublicFactory
from tests.utils import build_api_url


VERIFY_URL = build_api_url("organismes-publics/verify")


class TestVerifySirensBatchEndpoint:
    @pytest.mark.asyncio
    async def test_all_known_sirens_are_found(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: Two OPs exist in the IPPER database
        WHEN: POST /organismes-publics/verify is called with their SIRENs
        THEN: Both are found, in order, with siren, nom and typeOp
        """
        await OrganismePublicFactory.create(
            session=integration_db_session,
            id="200054781",
            nom="Métropole du Grand Paris",
            type_op=TypeOpEnum.metro,
        )
        await OrganismePublicFactory.create(
            session=integration_db_session,
            id="784383304",
            nom="Fédération Nationale des Collectivités",
            type_op=TypeOpEnum.syndicat_mixte,
        )

        response = await authenticated_async_client.post(
            VERIFY_URL, json={"sirens": ["784383304", "200054781"]}
        )

        assert response.status_code == 200
        assert response.json() == {
            "results": [
                {
                    "input": "784383304",
                    "siren": "784383304",
                    "status": "found",
                    "op": {
                        "siren": "784383304",
                        "nom": "Fédération Nationale des Collectivités",
                        "typeOp": "syndicat_mixte",
                    },
                    "error": None,
                },
                {
                    "input": "200054781",
                    "siren": "200054781",
                    "status": "found",
                    "op": {
                        "siren": "200054781",
                        "nom": "Métropole du Grand Paris",
                        "typeOp": "metro",
                    },
                    "error": None,
                },
            ],
            "summary": {"total": 2, "found": 2, "errors": 0},
        }

    @pytest.mark.asyncio
    async def test_mixed_list_returns_200_in_order(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: One known OP
        WHEN: The list mixes it with a duplicate, a bad format and an unknown SIREN
        THEN: 200, one result per input in the order received, without external call
        """
        await OrganismePublicFactory.create(
            session=integration_db_session,
            id="200054781",
            nom="Métropole du Grand Paris",
            type_op=TypeOpEnum.metro,
        )

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            new_callable=AsyncMock,
        ) as mock_lookup:
            response = await authenticated_async_client.post(
                VERIFY_URL,
                json={"sirens": ["200054781", "200 054 781", "12345", "999999999"]},
            )

        assert response.status_code == 200
        mock_lookup.assert_not_called()
        assert response.json() == {
            "results": [
                {
                    "input": "200054781",
                    "siren": "200054781",
                    "status": "found",
                    "op": {
                        "siren": "200054781",
                        "nom": "Métropole du Grand Paris",
                        "typeOp": "metro",
                    },
                    "error": None,
                },
                {
                    "input": "200 054 781",
                    "siren": "200054781",
                    "status": "error",
                    "op": None,
                    "error": {
                        "code": "duplicate",
                        "message": "SIREN déjà présent dans la liste",
                    },
                },
                {
                    "input": "12345",
                    "siren": None,
                    "status": "error",
                    "op": None,
                    "error": {
                        "code": "invalid_format",
                        "message": "Le SIREN doit contenir 9 chiffres",
                    },
                },
                {
                    "input": "999999999",
                    "siren": "999999999",
                    "status": "error",
                    "op": None,
                    "error": {
                        "code": "not_found",
                        "message": "OP inconnu dans IPPER",
                    },
                },
            ],
            "summary": {"total": 4, "found": 1, "errors": 3},
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", ["200 054 781", "200-054-781"])
    async def test_formatted_siren_is_recognized(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        raw: str,
    ):
        """
        GIVEN: A known OP
        WHEN: Its SIREN is sent with spaces or dashes
        THEN: It is found under its normalized SIREN
        """
        await OrganismePublicFactory.create(
            session=integration_db_session,
            id="200054781",
            nom="Métropole du Grand Paris",
            type_op=TypeOpEnum.metro,
        )

        response = await authenticated_async_client.post(
            VERIFY_URL, json={"sirens": [raw]}
        )

        assert response.status_code == 200
        result = response.json()["results"][0]
        assert result["input"] == raw
        assert result["siren"] == "200054781"
        assert result["status"] == "found"

    @pytest.mark.asyncio
    async def test_empty_list_returns_422(
        self, authenticated_async_client: AsyncClient
    ):
        """
        GIVEN: An authenticated user
        WHEN: An empty list is sent
        THEN: 422
        """
        response = await authenticated_async_client.post(
            VERIFY_URL, json={"sirens": []}
        )

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_too_many_sirens_returns_422(
        self, authenticated_async_client: AsyncClient
    ):
        """
        GIVEN: An authenticated user
        WHEN: One SIREN more than the limit is sent
        THEN: 422
        """
        sirens = [f"{i:09d}" for i in range(ORGANISME_PUBLIC_VERIFY_MAX_SIRENS + 1)]

        response = await authenticated_async_client.post(
            VERIFY_URL, json={"sirens": sirens}
        )

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_list_at_the_limit_returns_200(
        self, authenticated_async_client: AsyncClient
    ):
        """
        GIVEN: An authenticated user
        WHEN: Exactly the maximum number of SIRENs is sent
        THEN: 200 with one result per SIREN
        """
        # 9xxxxxxxx: no factory or fixture OP uses this range.
        sirens = [f"9{i:08d}" for i in range(ORGANISME_PUBLIC_VERIFY_MAX_SIRENS)]

        response = await authenticated_async_client.post(
            VERIFY_URL, json={"sirens": sirens}
        )

        assert response.status_code == 200
        data = response.json()
        assert [r["input"] for r in data["results"]] == sirens
        assert data["summary"]["total"] == ORGANISME_PUBLIC_VERIFY_MAX_SIRENS

    @pytest.mark.asyncio
    async def test_unauthenticated_returns_401(
        self, async_integration_client: AsyncClient
    ):
        """
        GIVEN: No authentication
        WHEN: POST /organismes-publics/verify is called
        THEN: 401
        """
        response = await async_integration_client.post(
            VERIFY_URL, json={"sirens": ["200054781"]}
        )

        assert response.status_code == 401
