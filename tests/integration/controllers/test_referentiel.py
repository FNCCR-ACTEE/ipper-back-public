"""The referentiel endpoints: the contract at the HTTP level.

The factory dataset (``tests/factory/referentiel.py``) is loaded into the
``referentiel_*`` tables, and the routes answer from them. What is asserted
here is what a consumer can observe:

- the two filters of the RNB collection, and the 400 / 404 / 422 of each;
- the RNB discovery of a parcelle (the 25 % ratio) and its ordering;
- the address suggestions of both tiers, including the displayable predicate
  and the global ``limit`` budget;
- the parcelle detail and its 404 when the referentiel knows no outline;
- the 503 when the tables cannot be read, without leaking the SQL;
- the OpenAPI contract of the two documented collections.

The SQL semantics themselves are pinned in
``tests/integration/db/test_referentiel_repository.py``, and the parity with the
answers recorded from the data team's copy of the data in
``tests/integration/db/test_referentiel_parity.py``.
"""

import json
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
import pytest
from shapely.geometry import (
    MultiPolygon,
    shape as shapely_shape,
)
from sqlalchemy import text

from app.enums.role import RoleEnum
from app.exceptions.referentiel import ReferentielUnavailableError
from app.schemas.referentiel import EMPRISE_QUERY_EXAMPLE, MAX_REFERENCE_LENGTH
from app.services import referentiel_repository

from tests.factory.adresse import AdresseFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.referentiel import (
    ADRESSE_KEY,
    ADRESSE_NEIGHBOUR_KEY,
    ADRESSE_WITHOUT_NUMERO_KEY,
    ADRESSE_WITHOUT_POSITION_KEY,
    ADRESSE_WITHOUT_VOIE_KEY,
    AREA,
    CENTRE,
    INSIDE,
    PARCELLE_FAR_AWAY_KEY,
    PARCELLE_KEY,
    PARCELLE_WITHOUT_EMPRISE_KEY,
    RNB_KEY,
    RNB_WITHOUT_ADRESSE_KEY,
    RNB_WITHOUT_EMPRISE_KEY,
    create_referentiel_sample,
)
from tests.factory.user_role import UserRoleFactory
from tests.utils.api import build_api_url


RNBS_PATH = "/api/v1/referentiel/rnbs"
PARCELLES_PATH = "/api/v1/referentiel/parcelles"
SUGGESTIONS_PATH = "/api/v1/referentiel/adresses/suggestions"

#: The ``emprise`` family takes a MultiPolygon (the schema of the parameter),
#: around the area the factory dataset covers.
EMPRISE_PARAM = json.dumps(
    {"type": "MultiPolygon", "coordinates": [[list(AREA.exterior.coords)]]}
)


@pytest.fixture
async def referentiel_sample(integration_db_session):
    """The 12 rows of the factory dataset, visible to the request session."""
    return await create_referentiel_sample(integration_db_session)


class TestRnbEndpoint:
    """``GET /referentiel/rnbs``."""

    async def test_returns_the_building_with_its_addresses(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a building and two BAN addresses in the tables
        WHEN the rnbs endpoint is asked for that building
        THEN it answers the building, its position, its footprint and
        both addresses."""
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"rnbId": [RNB_KEY]}
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["rnbId"] == RNB_KEY
        assert item["hauteur"] is None
        assert item["position"]["type"] == "Point"
        assert item["emprise"]["type"] == "MultiPolygon"
        # Both addresses of the building are enriched, in the row order.
        assert [a["cleInteropBan"] for a in item["adresses"]] == sorted(
            [ADRESSE_KEY, ADRESSE_NEIGHBOUR_KEY]
        )

    async def test_serves_the_height_in_centimetres(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a building held at 1250 cm
        WHEN the rnbs endpoint serves it
        THEN the height is unchanged: the column name states no unit."""
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"rnbId": [RNB_WITHOUT_ADRESSE_KEY]}
        )

        assert response.status_code == 200, response.content
        assert response.json()["items"][0]["hauteur"] == 1250

    async def test_a_building_without_addresses_is_served_alone(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a building no BAN address resolves to
        WHEN the rnbs endpoint serves it
        THEN it comes back, with an empty address list."""
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"rnbId": [RNB_WITHOUT_ADRESSE_KEY]}
        )

        assert response.status_code == 200, response.content
        item = response.json()["items"][0]
        assert item["adresses"] == []
        assert item["emprise"]["type"] == "MultiPolygon"

    async def test_an_unknown_id_returns_an_empty_list(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN an id the tables do not know
        WHEN the rnbs endpoint is asked for it
        THEN it answers 200 with an empty list.

        An unknown id is not an error: it is an empty answer, not a
        missing resource."""
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"rnbId": ["RNB_UNKNOWN"]}
        )

        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0}

    async def test_the_parcelle_family_discovers_the_buildings(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a parcel covered by two buildings, and a third one only
        straddling it
        WHEN the rnbs endpoint is asked for that parcel
        THEN the two covering buildings are discovered and the straddling
        one is not."""
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"parcelle": PARCELLE_KEY}
        )

        assert response.status_code == 200, response.content
        discovered = {item["rnbId"] for item in response.json()["items"]}
        # Both cover the parcelle; RNB_STRADDLING covers ~14 % of it and
        # RNB_WITHOUT_EMPRISE cannot be classified at all.
        assert discovered == {RNB_KEY, RNB_WITHOUT_ADRESSE_KEY}

    async def test_a_parcelle_without_outline_is_a_404(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a parcel known without an outline
        WHEN the rnbs endpoint is asked for it
        THEN it answers 404."""
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"parcelle": PARCELLE_WITHOUT_EMPRISE_KEY}
        )

        assert response.status_code == 404
        assert response.json()["name"] == "ReferentielParcelleNotFoundError"

    async def test_a_parcelle_with_no_building_returns_an_empty_list(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a parcel no building covers
        WHEN the rnbs endpoint is asked for it
        THEN it answers 200 with an empty list."""
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"parcelle": PARCELLE_FAR_AWAY_KEY}
        )

        assert response.status_code == 200
        assert response.json()["total"] == 0

    async def test_an_unknown_reference_is_a_404(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a reference the tables do not know at all
        WHEN the rnbs endpoint is asked for it
        THEN it answers 404, like a known parcel without an outline."""
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"parcelle": "49328000AA9999"}
        )

        assert response.status_code == 404
        assert response.json()["name"] == "ReferentielParcelleNotFoundError"

    async def test_several_ids_are_served_together(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN two known ids and one unknown
        WHEN the rnbs endpoint is asked for all three
        THEN the two known buildings come back and the unknown one is absent."""
        response = await authenticated_async_client.get(
            RNBS_PATH,
            params={"rnbId": [RNB_KEY, RNB_WITHOUT_ADRESSE_KEY, "RNB_UNKNOWN"]},
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == 2
        assert {item["rnbId"] for item in body["items"]} == {
            RNB_KEY,
            RNB_WITHOUT_ADRESSE_KEY,
        }


class TestParcellesEndpoints:
    """``GET /referentiel/parcelles`` and ``/{reference}``."""

    async def test_lists_the_outlines_it_knows(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN two parcel references and one the tables do not know
        WHEN the parcelles endpoint is asked for them
        THEN the two known ones come back, one with an outline and one
        without."""
        response = await authenticated_async_client.get(
            PARCELLES_PATH,
            params=[
                ("reference", PARCELLE_KEY),
                ("reference", PARCELLE_WITHOUT_EMPRISE_KEY),
                ("reference", "UNKNOWN"),
            ],
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == 2
        by_reference = {item["referenceCadastrale"]: item for item in body["items"]}
        assert by_reference[PARCELLE_KEY]["emprise"]["type"] == "MultiPolygon"
        assert by_reference[PARCELLE_WITHOUT_EMPRISE_KEY]["emprise"] is None

    async def test_the_detail_carries_the_bbox_and_an_inner_point(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a parcel with an outline
        WHEN its detail is read
        THEN the payload carries a bounding box and a centroid inside it."""
        response = await authenticated_async_client.get(
            f"{PARCELLES_PATH}/{PARCELLE_KEY}"
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["referenceCadastrale"] == PARCELLE_KEY
        min_lon, min_lat, max_lon, max_lat = body["bbox"]
        assert min_lon < max_lon and min_lat < max_lat
        assert min_lon <= body["centroid"]["coordinates"][0] <= max_lon
        assert min_lat <= body["centroid"]["coordinates"][1] <= max_lat

    async def test_a_parcelle_without_outline_is_a_404_on_the_detail(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a parcel known without an outline
        WHEN its detail is read
        THEN it answers 404."""
        response = await authenticated_async_client.get(
            f"{PARCELLES_PATH}/{PARCELLE_WITHOUT_EMPRISE_KEY}"
        )

        assert response.status_code == 404
        assert response.json()["name"] == "ReferentielParcelleNotFoundError"


class TestSuggestionEndpoint:
    """``GET /referentiel/adresses/suggestions``."""

    async def test_the_rnb_family_returns_the_linked_addresses(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a building with two labelled addresses
        WHEN the suggestions of that building are asked
        THEN both come back as tier one, and tier two adds nothing."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH, params={"rnbId": [RNB_KEY]}
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["rattacheeRnbTotal"] == 2
        assert body["proximiteParcelleTotal"] == 0
        assert [item["adresse"]["cleInteropBan"] for item in body["items"]] == sorted(
            [ADRESSE_KEY, ADRESSE_NEIGHBOUR_KEY]
        )
        assert all(item["type"] == "rattachee_rnb" for item in body["items"])
        assert all(item["rnbId"] == RNB_KEY for item in body["items"])

    async def test_the_parcelle_family_hides_the_unlabelled_addresses(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a parcel whose nearby addresses are unlabelled or already
        attached to the discovered building
        WHEN its suggestions are asked
        THEN only the attached ones come back.

        Tier 2 only suggests addresses the front can render."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH, params={"reference": [PARCELLE_KEY]}
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["proximiteParcelleTotal"] == 0
        assert [item["adresse"]["cleInteropBan"] for item in body["items"]] == sorted(
            [ADRESSE_KEY, ADRESSE_NEIGHBOUR_KEY]
        )

    async def test_the_emprise_family_applies_the_same_rule(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN an emprise covering the dataset
        WHEN its suggestions are asked
        THEN the two attached addresses come back, as for the parcel
        family."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH, params={"emprise": EMPRISE_PARAM}
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert [item["adresse"]["cleInteropBan"] for item in body["items"]] == sorted(
            [ADRESSE_KEY, ADRESSE_NEIGHBOUR_KEY]
        )

    async def test_an_unknown_rnb_is_a_400(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN an id the tables do not know
        WHEN the suggestions of that building are asked
        THEN it answers 400."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH, params={"rnbId": ["RNB_UNKNOWN"]}
        )

        assert response.status_code == 400
        assert response.json()["name"] == "AdresseSuggestionRnbNotFoundError"

    async def test_an_address_without_position_is_not_a_suggestion(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN addresses linked to a building but unplaceable or unlabelled
        WHEN its suggestions are asked
        THEN none of them is suggested: no suggestion can place or show them."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH, params={"rnbId": [RNB_WITHOUT_EMPRISE_KEY]}
        )

        assert response.status_code == 200, response.content
        keys = {item["adresse"]["cleInteropBan"] for item in response.json()["items"]}
        assert ADRESSE_WITHOUT_POSITION_KEY not in keys
        assert ADRESSE_WITHOUT_VOIE_KEY not in keys
        assert ADRESSE_WITHOUT_NUMERO_KEY not in keys

    async def test_a_failing_nearby_search_degrades_to_the_linked_addresses(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a nearby query that fails on the request session itself
        WHEN the suggestions of a building are asked
        THEN the answer is still built from the linked addresses, with a
        200.

        Only tier 2 is tolerated, and the failure breaks the session the
        request reads and writes with: the answer must not turn into a
        500 on an aborted transaction."""
        broken_around = text(
            "SELECT 1/0 WHERE CAST(:exclude_keys AS text[]) IS NOT NULL"
            " AND CAST(:geom AS text) IS NOT NULL AND :rayon_m >= 0"
            " AND :limit >= 0"
        )
        with patch.object(referentiel_repository, "ADDRESSES_AROUND", broken_around):
            response = await authenticated_async_client.get(
                SUGGESTIONS_PATH, params={"rnbId": [RNB_KEY]}
            )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["rattacheeRnbTotal"] == 2
        assert body["proximiteParcelleTotal"] == 0
        assert all(item["type"] == "rattachee_rnb" for item in body["items"])


class TestSiteCreation:
    """The write flows read the emprise through the same facade.

    ``POST /sites`` derives the site emprise from its parcelles: it is the
    union of the outlines ``referentiel_parcelle`` holds. Exercised end to end,
    with no stub between the service and the tables.
    """

    async def _editor(self, session, new_user):
        op = await OrganismePublicFactory.create(session=session, nom="Test OP emprise")
        await UserRoleFactory.create(
            session=session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        return op

    async def test_the_emprise_is_the_parcelle_outline(
        self,
        referentiel_sample,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN an editor and a parcel of the tables
        WHEN a site is created from that parcel
        THEN the site emprise is exactly that parcel's outline."""
        op = await self._editor(integration_db_session, new_user)
        adresse = await AdresseFactory.create(session=integration_db_session)

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json={
                "opId": str(op.id),
                "nom": "Site créé depuis les tables référentiels",
                "estVerifie": False,
                "usagePrincipal": "administratif",
                "parcelles": [PARCELLE_KEY],
                "adressePrincipale": adresse.cle_interop_ban,
                "batiments": [],
            },
        )

        assert response.status_code == 201, response.content
        emprise = response.json()["emprise"]
        assert emprise["type"] == "MultiPolygon"
        # The parcelle of the sample covers the factory `INSIDE` square.
        geometry = shapely_shape(
            {"type": emprise["type"], "coordinates": emprise["coordinates"]}
        )
        assert geometry.equals_exact(MultiPolygon([INSIDE]), 1e-9)

    async def test_an_unknown_parcelle_is_a_422(
        self,
        referentiel_sample,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN a reference the tables do not know
        WHEN a site is created from it
        THEN it answers 422.

        Data semantics do not move: an unknown reference is client input."""
        op = await self._editor(integration_db_session, new_user)
        adresse = await AdresseFactory.create(session=integration_db_session)

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json={
                "opId": str(op.id),
                "nom": "Site avec une parcelle inconnue",
                "estVerifie": False,
                "usagePrincipal": "administratif",
                "parcelles": ["49328000ZZ9999"],
                "adressePrincipale": adresse.cle_interop_ban,
                "batiments": [],
            },
        )

        assert response.status_code == 422
        assert response.json()["name"] == "ParcelleNotFoundError"


class TestTheSuggestionContract:
    """The input validation of the suggestion endpoint.

    Family exclusivity, an unknown reference, an invalid emprise and an extent
    above 5 km are all 400s raised above the facade: they never reach the
    tables.
    """

    async def test_no_family_is_a_400(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN no family parameter
        WHEN suggestions are asked
        THEN it answers 400."""
        response = await authenticated_async_client.get(SUGGESTIONS_PATH)

        assert response.status_code == 400
        assert response.json()["name"] == "SingleFamilyRequiredError"

    async def test_two_families_are_a_400(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN an rnbId and a reference at once
        WHEN suggestions are asked
        THEN it answers 400."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH,
            params={"rnbId": [RNB_KEY], "reference": [PARCELLE_KEY]},
        )

        assert response.status_code == 400
        assert response.json()["name"] == "MultipleFamiliesError"

    async def test_an_unknown_reference_is_a_400(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a reference the tables do not know
        WHEN its suggestions are asked
        THEN it answers 400."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH, params={"reference": ["49328000ZZ9999"]}
        )

        assert response.status_code == 400
        assert response.json()["name"] == "AdresseSuggestionParcelleNotFoundError"

    async def test_a_parcelle_without_outline_is_a_400(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a parcel known without an outline
        WHEN its suggestions are asked
        THEN it answers 400."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH, params={"reference": [PARCELLE_WITHOUT_EMPRISE_KEY]}
        )

        assert response.status_code == 400
        assert response.json()["name"] == "AdresseSuggestionParcelleNoGeometryError"

    async def test_an_invalid_emprise_is_a_400(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a self-intersecting emprise
        WHEN suggestions are asked
        THEN it answers 400."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH,
            params={
                "emprise": json.dumps(
                    {
                        "type": "MultiPolygon",
                        "coordinates": [[[[0, 0], [1, 1], [0, 1], [1, 0], [0, 0]]]],
                    }
                )
            },
        )

        assert response.status_code == 400
        assert response.json()["name"] == "AdresseSuggestionInvalidEmpriseError"

    async def test_the_documented_emprise_example_is_accepted(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN the emprise the OpenAPI schema documents
        WHEN suggestions are asked with it
        THEN it is parsed and answered: a client can copy the example."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH, params={"emprise": EMPRISE_QUERY_EXAMPLE}
        )

        assert response.status_code == 200, response.content

    async def test_an_extent_above_five_kilometres_is_a_400(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN an emprise roughly 22 km wide
        WHEN suggestions are asked
        THEN it answers 400: the 5 km diagonal budget is exceeded."""
        # 0.2 deg on a side: ~22 km, well above the 5 km diagonal budget.
        half = 0.1
        ring = [
            [CENTRE[0] - half, CENTRE[1] - half],
            [CENTRE[0] + half, CENTRE[1] - half],
            [CENTRE[0] + half, CENTRE[1] + half],
            [CENTRE[0] - half, CENTRE[1] + half],
            [CENTRE[0] - half, CENTRE[1] - half],
        ]
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH,
            params={
                "emprise": json.dumps({"type": "MultiPolygon", "coordinates": [[ring]]})
            },
        )

        assert response.status_code == 400
        assert response.json()["name"] == "AdresseSuggestionEmpriseTooLargeError"


class TestTheUnavailableBackend:
    """An unreadable table is one 503 on every route."""

    @pytest.mark.parametrize(
        ("repository_function", "path", "params"),
        [
            ("fetch_rnb_rows", RNBS_PATH, {"rnbId": [RNB_KEY]}),
            ("fetch_parcelle_rows", PARCELLES_PATH, {"reference": PARCELLE_KEY}),
            ("fetch_parcelle_rows", f"{PARCELLES_PATH}/{PARCELLE_KEY}", None),
            (
                "fetch_rnbs_for_emprise_rows",
                SUGGESTIONS_PATH,
                {"emprise": EMPRISE_PARAM},
            ),
        ],
        ids=["rnbs", "parcelles", "parcelle-detail", "suggestions"],
    )
    async def test_a_broken_table_is_a_503(
        self,
        authenticated_async_client: AsyncClient,
        repository_function,
        path,
        params,
    ):
        """GIVEN a repository call that raises the unavailable error
        WHEN each of the four routes is asked
        THEN it answers 503, without leaking the SQL."""
        with patch.object(
            referentiel_repository,
            repository_function,
            AsyncMock(side_effect=ReferentielUnavailableError(repository_function)),
        ):
            response = await authenticated_async_client.get(path, params=params)

        assert response.status_code == 503, response.content
        assert response.json()["name"] == "ReferentielUnavailableError"
        # The SQL internals never reach the client.
        assert "SELECT" not in response.json()["message"]


class TestAccess:
    """Every referentiel route needs an authenticated user."""

    @pytest.mark.parametrize(
        ("path", "params"),
        [
            (RNBS_PATH, {"rnbId": [RNB_KEY]}),
            (PARCELLES_PATH, {"reference": PARCELLE_KEY}),
            (f"{PARCELLES_PATH}/{PARCELLE_KEY}", None),
            (SUGGESTIONS_PATH, {"rnbId": [RNB_KEY]}),
        ],
        ids=["rnbs", "parcelles", "parcelle-detail", "suggestions"],
    )
    async def test_an_anonymous_call_is_refused(
        self, async_integration_client: AsyncClient, path, params
    ):
        response = await async_integration_client.get(path, params=params)

        assert response.status_code == 401


class TestRnbFilters:
    """The two exclusive filters of the RNB collection."""

    async def test_no_filter_is_a_400(self, authenticated_async_client: AsyncClient):
        response = await authenticated_async_client.get(RNBS_PATH)

        assert response.status_code == 400
        body = response.json()
        assert body["name"] == "SingleFamilyRequiredError"
        assert "rnbId, parcelle" in body["message"]

    async def test_both_filters_are_a_400(
        self, authenticated_async_client: AsyncClient
    ):
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"rnbId": [RNB_KEY], "parcelle": PARCELLE_KEY}
        )

        assert response.status_code == 400
        assert response.json()["name"] == "MultipleFamiliesError"

    async def test_a_blank_reference_is_a_422(
        self, authenticated_async_client: AsyncClient
    ):
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"parcelle": ""}
        )

        assert response.status_code == 422

    async def test_a_reference_above_the_length_cap_is_a_422(
        self, authenticated_async_client: AsyncClient
    ):
        response = await authenticated_async_client.get(
            RNBS_PATH, params={"parcelle": "A" * (MAX_REFERENCE_LENGTH + 1)}
        )

        assert response.status_code == 422

    async def test_no_reference_on_the_parcelle_collection_is_a_400(
        self, authenticated_async_client: AsyncClient
    ):
        response = await authenticated_async_client.get(PARCELLES_PATH)

        assert response.status_code == 400
        assert response.json()["name"] == "ReferentielParcelleNoReferencesProvidedError"


class TestTheSuggestionBudget:
    """``limit`` caps the whole answer, never the attached addresses."""

    async def test_the_attached_addresses_are_returned_beyond_the_limit(
        self, referentiel_sample, authenticated_async_client: AsyncClient
    ):
        """GIVEN a building with two attached addresses
        WHEN its suggestions are asked with ``limit=1``
        THEN both are returned and the nearby tier is skipped entirely."""
        response = await authenticated_async_client.get(
            SUGGESTIONS_PATH, params={"rnbId": [RNB_KEY], "limit": 1}
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["total"] == 2
        assert body["rattacheeRnbTotal"] == 2
        assert body["proximiteParcelleTotal"] == 0


class TestOpenApi:
    """The two documented collections, as a spec-driven client reads them."""

    def test_the_rnb_collection_documents_its_filters(self, integration_app):
        operation = integration_app.openapi()["paths"][RNBS_PATH]["get"]

        parameters = {
            parameter["name"]: parameter for parameter in operation["parameters"]
        }
        # Flat design: one RNB collection, filtered by rnbId or by parcelle.
        assert set(parameters) == {"rnbId", "parcelle"}
        assert {"200", "400", "404", "422", "503"} <= set(operation["responses"])
        # Nothing upstream to fail any more: the gateway codes are gone.
        assert not {"502", "504"} & set(operation["responses"])
        response_schema = operation["responses"]["200"]["content"]["application/json"][
            "schema"
        ]
        assert response_schema["$ref"].endswith("/RnbListResponse")

    def test_the_suggestion_collection_documents_its_contract(self, integration_app):
        operation = integration_app.openapi()["paths"][SUGGESTIONS_PATH]["get"]

        assert {parameter["name"] for parameter in operation["parameters"]} == {
            "rnbId",
            "reference",
            "emprise",
            "rayonM",
            "limit",
        }
        assert {"200", "400", "422", "503"} <= set(operation["responses"])
        assert not {"502", "504"} & set(operation["responses"])
        limit_parameter = next(
            parameter
            for parameter in operation["parameters"]
            if parameter["name"] == "limit"
        )
        # Global budget, 10 by default (the nearby completion).
        assert limit_parameter["schema"]["default"] == 10
        # The description must not promise the removed API or its page cap.
        assert "API" not in limit_parameter["description"]
        assert "100 lignes" not in limit_parameter["description"]
        schemas = integration_app.openapi()["components"]["schemas"]
        assert {"items", "total", "rattacheeRnbTotal", "proximiteParcelleTotal"} == set(
            schemas["AdresseSuggestionListResponse"]["properties"]
        )
        assert {"type", "distanceM", "rnbId", "adresse"} == set(
            schemas["AdresseSuggestionItemResponse"]["properties"]
        )
