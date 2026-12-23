"""Integration tests for GET /pdls/facteurs-conversion-energie."""

from app.constants.energie import UNIT_TO_KWH_RATE, UNIT_TO_KWH_RATE_VERSION

from tests.utils import build_api_url


class TestListFacteursConversionEnergie:
    """GET /pdls/facteurs-conversion-energie — referentiel of the kWh rates."""

    URL = build_api_url("pdls/facteurs-conversion-energie")

    async def test_every_line_of_the_table_is_returned_with_the_version(
        self, authenticated_async_client
    ):
        """
        GIVEN the UNIT_TO_KWH_RATE table and its version
        WHEN listing the conversion factors
        THEN every (energy, unit) pair is returned once with its rate, the
             version and the regulatory source
        """
        response = await authenticated_async_client.get(self.URL)

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == len(UNIT_TO_KWH_RATE)
        assert len(body["items"]) == len(UNIT_TO_KWH_RATE)
        assert body["version"] == UNIT_TO_KWH_RATE_VERSION
        assert "legifrance" in body["source"]
        assert {(i["typeEnergie"], i["unit"], i["facteur"]) for i in body["items"]} == {
            (energie.value, unit.value, rate)
            for (energie, unit), rate in UNIT_TO_KWH_RATE.items()
        }
        assert {"typeEnergie": "gaz_naturel", "unit": "kwh", "facteur": 0.9} in body[
            "items"
        ]
        assert {
            "typeEnergie": "fioul_domestique",
            "unit": "litre",
            "facteur": 9.97,
        } in body["items"]

    async def test_route_is_not_shadowed_by_the_pdl_id_route(
        self, authenticated_async_client
    ):
        """
        GIVEN /pdls/{pdl_id} declared on the same router
        WHEN calling /pdls/facteurs-conversion-energie
        THEN the referentiel answers 200, not a 422 on an invalid UUID
        """
        response = await authenticated_async_client.get(self.URL)

        assert response.status_code == 200, response.content

    async def test_requires_authentication(self, async_integration_client):
        """
        GIVEN no credentials
        WHEN listing the conversion factors
        THEN the route answers 401
        """
        async_integration_client.headers.pop("Authorization", None)

        response = await async_integration_client.get(self.URL)

        assert response.status_code == 401
