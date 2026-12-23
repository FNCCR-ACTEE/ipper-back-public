from urllib.parse import urlencode

from geoalchemy2.shape import from_shape
from shapely import MultiPolygon, Polygon

from app.constants.geo import GEOJSON_MEDIA_TYPE, SRID_WGS_84
from app.constants.mvt import MVT_MEDIA_TYPE
from app.enums.role import RoleEnum
from app.enums.usage_batiment import UsageBatimentEnum

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.distribution_pdl import (
    DistributionPDLBatimentsFactory,
    DistributionPDLSitesFactory,
)
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLEauFactory, PDLFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils.api import build_api_url


# Large emprise (1 degree x 1 degree): the factory's default batiment emprise is a
# real ~15 m footprint, which collapses below one tile unit at low zoom and gets
# dropped by ST_AsMVTGeom — a world tile (z0) would come back empty.
LARGE_EMPRISE = from_shape(
    MultiPolygon([Polygon([(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)])]),
    srid=SRID_WGS_84,
)


def tile_url(layer: str, z: int, x: int, y: int, op_id: str | None) -> str:
    url = build_api_url(f"carto/tiles/{layer}/{z}/{x}/{y}.mvt")
    if op_id is not None:
        url += f"?opId={op_id}"
    return url


def points_url(op_id: str | None) -> str:
    url = build_api_url("carto/sites/points")
    if op_id is not None:
        url += f"?opId={op_id}"
    return url


def search_url(op_id: str | None, q: str | None, **filters: str | list[str]) -> str:
    """URL of the site search; list values are repeated query parameters."""
    params: list[tuple[str, str]] = []
    if op_id is not None:
        params.append(("opId", op_id))
    if q is not None:
        params.append(("q", q))
    for key, value in filters.items():
        values = value if isinstance(value, list) else [value]
        params.extend((key, item) for item in values)
    return f"{build_api_url('carto/sites/search')}?{urlencode(params)}"


class TestGetVectorTile:
    async def test_sites_tile_returns_mvt(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN an organisation the user can read, with a site that has an emprise
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Carto Site"
        )
        await integration_db_session.commit()

        # WHEN requesting the world tile (z0 covers every geometry) for that op
        response = await authenticated_async_client.get(
            tile_url("sites", 0, 0, 0, str(op.id))
        )

        # THEN a non-empty MVT tile is returned with cache headers
        assert response.status_code == 200
        assert response.headers["content-type"] == MVT_MEDIA_TYPE
        assert len(response.content) > 0
        assert response.headers["etag"]
        assert response.headers["cache-control"] == "private, max-age=86400"

    async def test_batiments_tile_returns_mvt(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN an organisation with a site and a batiment that has an emprise
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Carto Site"
        )
        _ = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Carto Batiment",
            emprise=LARGE_EMPRISE,
        )
        await integration_db_session.commit()

        # WHEN requesting the batiments world tile for that op
        response = await authenticated_async_client.get(
            tile_url("batiments", 0, 0, 0, str(op.id))
        )

        # THEN a non-empty MVT tile is returned
        assert response.status_code == 200
        assert response.headers["content-type"] == MVT_MEDIA_TYPE
        assert len(response.content) > 0

    async def test_batiments_of_a_site_without_emprise_are_not_returned(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site without emprise whose batiment has one
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        site = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Site sans emprise",
            est_non_localise=True,
            emprise=None,
        )
        _ = await BatimentFactory.create(
            session=integration_db_session,
            site=site,
            nom="Batiment seul",
            emprise=LARGE_EMPRISE,
        )
        await integration_db_session.commit()

        # WHEN requesting the batiments world tile for that op
        response = await authenticated_async_client.get(
            tile_url("batiments", 0, 0, 0, str(op.id))
        )

        # THEN the batiment is not on the map, like its site
        assert response.status_code == 204

    async def test_tile_is_scoped_to_the_requested_organisation(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN two organisations the user can read; only op_b has a site
        op_a = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP A"
        )
        op_b = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP B"
        )
        for op in (op_a, op_b):
            _ = await UserRoleFactory.create(
                session=integration_db_session,
                organisme_public=op,
                user=new_user,
                role=RoleEnum.editor,
            )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op_b, nom="Site B"
        )
        await integration_db_session.commit()

        # WHEN requesting the same world tile for each organisation
        response_a = await authenticated_async_client.get(
            tile_url("sites", 0, 0, 0, str(op_a.id))
        )
        response_b = await authenticated_async_client.get(
            tile_url("sites", 0, 0, 0, str(op_b.id))
        )

        # THEN op_a gets an empty tile and op_b gets the feature
        assert response_a.status_code == 204
        assert response_b.status_code == 200

    async def test_empty_tile_returns_204(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN an organisation whose only site is outside the requested tile
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Carto Site"
        )
        await integration_db_session.commit()

        # WHEN requesting a z10 tile far from the site emprise (lon/lat 0..1)
        response = await authenticated_async_client.get(
            tile_url("sites", 10, 0, 0, str(op.id))
        )

        # THEN the tile is empty
        assert response.status_code == 204

    async def test_tile_coords_out_of_grid_returns_422(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN an organisation the user can read
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        await integration_db_session.commit()

        # WHEN requesting a tile column outside the z2 grid (max index 3)
        response = await authenticated_async_client.get(
            tile_url("sites", 2, 99, 0, str(op.id))
        )

        # THEN the request is rejected
        assert response.status_code == 422

    async def test_zoom_above_max_returns_422(self, authenticated_async_client):
        # GIVEN an authenticated user
        # WHEN requesting a tile above the maximum zoom (22)
        response = await authenticated_async_client.get(
            tile_url("sites", 23, 0, 0, "000000000")
        )

        # THEN path validation rejects the request
        assert response.status_code == 422

    async def test_unknown_layer_returns_422(self, authenticated_async_client):
        # GIVEN an authenticated user
        # WHEN requesting a layer that is not in the whitelist
        response = await authenticated_async_client.get(
            tile_url("parcelles", 0, 0, 0, "000000000")
        )

        # THEN the layer enum rejects the request
        assert response.status_code == 422

    async def test_missing_op_id_returns_422(self, authenticated_async_client):
        # GIVEN an authenticated user
        # WHEN requesting a tile without the opId query parameter
        response = await authenticated_async_client.get(
            tile_url("sites", 0, 0, 0, None)
        )

        # THEN the request is rejected
        assert response.status_code == 422

    async def test_unknown_op_id_returns_422(self, authenticated_async_client):
        # GIVEN an authenticated user and an op_id absent from the database
        # WHEN requesting a tile for that op
        response = await authenticated_async_client.get(
            tile_url("sites", 0, 0, 0, "999999999")
        )

        # THEN authorization rejects the request
        assert response.status_code == 422

    async def test_op_without_role_returns_422(
        self, authenticated_async_client, integration_db_session
    ):
        # GIVEN an organisation the user has NO role on
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Forbidden OP"
        )
        await integration_db_session.commit()

        # WHEN requesting a tile for that op
        response = await authenticated_async_client.get(
            tile_url("sites", 0, 0, 0, str(op.id))
        )

        # THEN authorization rejects the request
        assert response.status_code == 422

    async def test_unauthenticated_returns_401(self, async_integration_client):
        # GIVEN no Authorization header
        # WHEN requesting a tile
        response = await async_integration_client.get(
            tile_url("sites", 0, 0, 0, "000000000")
        )

        # THEN the request is rejected
        assert response.status_code == 401


class TestGetSitesPoints:
    async def test_returns_feature_collection_of_site_points(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN an organisation the user can read, with a localised site
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Carto Site"
        )
        await integration_db_session.commit()

        # WHEN requesting the site points for that op
        response = await authenticated_async_client.get(points_url(str(op.id)))

        # THEN a GeoJSON FeatureCollection with one Point feature is returned
        assert response.status_code == 200
        assert response.headers["content-type"] == GEOJSON_MEDIA_TYPE
        assert response.headers["etag"]
        assert response.headers["cache-control"] == "private, max-age=86400"
        body = response.json()
        assert body["type"] == "FeatureCollection"
        assert len(body["features"]) == 1
        feature = body["features"][0]
        assert feature["type"] == "Feature"
        assert feature["geometry"]["type"] == "Point"

    async def test_point_is_inside_the_emprise(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site whose default emprise is the [0,1]x[0,1] square
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op, nom="Carto Site"
        )
        await integration_db_session.commit()

        # WHEN requesting the site points
        response = await authenticated_async_client.get(points_url(str(op.id)))

        # THEN the representative point lies inside the emprise (lon/lat 0..1)
        lon, lat = response.json()["features"][0]["geometry"]["coordinates"]
        assert 0 <= lon <= 1
        assert 0 <= lat <= 1

    async def test_scoped_to_requested_organisation(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN two readable organisations; only op_b has a site
        op_a = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP A"
        )
        op_b = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP B"
        )
        for op in (op_a, op_b):
            _ = await UserRoleFactory.create(
                session=integration_db_session,
                organisme_public=op,
                user=new_user,
                role=RoleEnum.editor,
            )
        _ = await SiteFactory.create(
            session=integration_db_session, op=op_b, nom="Site B"
        )
        await integration_db_session.commit()

        # WHEN requesting the site points for each organisation
        response_a = await authenticated_async_client.get(points_url(str(op_a.id)))
        response_b = await authenticated_async_client.get(points_url(str(op_b.id)))

        # THEN op_a is empty and op_b carries the feature
        assert response_a.status_code == 200
        assert response_a.json()["features"] == []
        assert response_b.status_code == 200
        assert len(response_b.json()["features"]) == 1

    async def test_org_without_sites_returns_empty_collection(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a readable organisation with no site
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Empty OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        await integration_db_session.commit()

        # WHEN requesting its site points
        response = await authenticated_async_client.get(points_url(str(op.id)))

        # THEN a valid empty FeatureCollection is returned (not 204)
        assert response.status_code == 200
        body = response.json()
        assert body["type"] == "FeatureCollection"
        assert body["features"] == []

    async def test_site_without_emprise_is_excluded(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN an organisation whose only site has no emprise
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Non localise",
            emprise=None,
            est_non_localise=True,
        )
        await integration_db_session.commit()

        # WHEN requesting the site points
        response = await authenticated_async_client.get(points_url(str(op.id)))

        # THEN the non-localised site is omitted
        assert response.status_code == 200
        assert response.json()["features"] == []

    async def test_properties_expose_expected_fields(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site with known properties
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Carto OP"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        _ = await SiteFactory.create(
            session=integration_db_session,
            op=op,
            nom="Known Site",
            usage_principal=UsageBatimentEnum.administratif,
            surface_totale=500,
            est_verifie=True,
        )
        await integration_db_session.commit()

        # WHEN requesting the site points
        response = await authenticated_async_client.get(points_url(str(op.id)))

        # THEN the feature exposes the expected camelCase properties
        props = response.json()["features"][0]["properties"]
        assert props["nom"] == "Known Site"
        assert props["usagePrincipal"] == UsageBatimentEnum.administratif.value
        assert props["surfaceTotale"] == 500
        assert props["estVerifie"] is True
        assert "id" in props

    async def test_missing_op_id_returns_422(self, authenticated_async_client):
        # GIVEN an authenticated user
        # WHEN requesting site points without the opId query parameter
        response = await authenticated_async_client.get(points_url(None))

        # THEN the request is rejected
        assert response.status_code == 422

    async def test_unknown_op_id_returns_422(self, authenticated_async_client):
        # GIVEN an authenticated user and an op_id absent from the database
        # WHEN requesting site points for that op
        response = await authenticated_async_client.get(points_url("999999999"))

        # THEN authorization rejects the request
        assert response.status_code == 422

    async def test_op_without_role_returns_422(
        self, authenticated_async_client, integration_db_session
    ):
        # GIVEN an organisation the user has NO role on
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Forbidden OP"
        )
        await integration_db_session.commit()

        # WHEN requesting its site points
        response = await authenticated_async_client.get(points_url(str(op.id)))

        # THEN authorization rejects the request
        assert response.status_code == 422

    async def test_unauthenticated_returns_401(self, async_integration_client):
        # GIVEN no Authorization header
        # WHEN requesting site points
        response = await async_integration_client.get(points_url("000000000"))

        # THEN the request is rejected
        assert response.status_code == 401


class TestSearchSites:
    async def _op_with_role(self, integration_db_session, new_user, nom="Search OP"):
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom=nom
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        return op

    async def _site(self, session, op, nom, **kwargs):
        return await SiteFactory.create(session=session, op=op, nom=nom, **kwargs)

    async def _pdl_on_sites(self, session, op, pdl_identifier, sites, **kwargs):
        pdl = await PDLFactory.create(
            session=session, op=op, pdl_identifier=pdl_identifier, unit="kWh", **kwargs
        )
        for site in sites:
            await DistributionPDLSitesFactory.create(
                session=session, pdl=pdl, site=site
            )
        return pdl

    async def test_prefix_of_word_matches_name_ignoring_accents(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site whose name starts with an accented capital
        op = await self._op_with_role(integration_db_session, new_user)
        site = await self._site(integration_db_session, op, "École Jules Ferry")
        await integration_db_session.commit()

        # WHEN searching the unaccented prefix of its first word
        response = await authenticated_async_client.get(search_url(str(op.id), "ecole"))

        # THEN the site is found on its name
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert body["items"][0]["id"] == str(site.id)
        assert body["items"][0]["nom"] == "École Jules Ferry"
        assert body["items"][0]["matchedField"] == "nom"
        assert body["items"][0]["usagePrincipal"] == UsageBatimentEnum.administratif

    async def test_does_not_match_inside_a_word(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN two sites, one starting with "Ce", one containing "c" mid-word,
        # without address (the search matches the address words too)
        op = await self._op_with_role(integration_db_session, new_user)
        centre = await self._site(
            integration_db_session, op, "Centre culturel", adresse_principale=None
        )
        _ = await self._site(
            integration_db_session, op, "École Jules Ferry", adresse_principale=None
        )
        await integration_db_session.commit()

        # WHEN searching "ce"
        response = await authenticated_async_client.get(search_url(str(op.id), "ce"))

        # THEN only the site whose word starts with "ce" is returned
        assert response.status_code == 200
        assert [item["id"] for item in response.json()["items"]] == [str(centre.id)]

    async def test_several_words_any_order_linking_words_ignored(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site named with a linking word
        op = await self._op_with_role(integration_db_session, new_user)
        mairie = await self._site(integration_db_session, op, "Mairie de Saumur")
        _ = await self._site(integration_db_session, op, "Mairie de Angers")
        await integration_db_session.commit()

        # WHEN searching two words without the linking word, in both orders
        for q in ("mairie saumur", "saumur mairie", "sau mai"):
            response = await authenticated_async_client.get(search_url(str(op.id), q))

            # THEN only that site is found
            assert response.status_code == 200, q
            assert [i["id"] for i in response.json()["items"]] == [str(mairie.id)], q

    async def test_ranking_name_first_then_position_then_address(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN sites matching "mairie" at the start of the name, later in the
        # name, and only in the address
        op = await self._op_with_role(integration_db_session, new_user)
        salle = await self._site(
            integration_db_session, op, "Salle des fêtes de la mairie"
        )
        rue = await AdresseFactory.create(
            session=integration_db_session, nom_voie="rue de la Mairie", numero=4
        )
        gymnase = await self._site(
            integration_db_session, op, "Gymnase", adresse_principale=rue
        )
        mairie = await self._site(integration_db_session, op, "Mairie de Saumur")
        _ = await self._site(integration_db_session, op, "Piscine")
        await integration_db_session.commit()

        # WHEN searching "mairie"
        response = await authenticated_async_client.get(
            search_url(str(op.id), "mairie")
        )

        # THEN name matches come first (earlier match first), then address matches
        assert response.status_code == 200
        items = response.json()["items"]
        assert [i["id"] for i in items] == [
            str(mairie.id),
            str(salle.id),
            str(gymnase.id),
        ]
        assert [i["matchedField"] for i in items] == ["nom", "nom", "adresse"]
        assert items[2]["adresse"] == "4 rue de la Mairie, 75001 Paris"

    async def test_ties_are_ordered_by_name(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN two sites matching at the same position
        op = await self._op_with_role(integration_db_session, new_user)
        zulu = await self._site(integration_db_session, op, "Mairie Zulu")
        alpha = await self._site(integration_db_session, op, "Mairie Alpha")
        await integration_db_session.commit()

        # WHEN searching "mairie"
        response = await authenticated_async_client.get(
            search_url(str(op.id), "mairie")
        )

        # THEN they are listed alphabetically
        assert [i["id"] for i in response.json()["items"]] == [
            str(alpha.id),
            str(zulu.id),
        ]

    async def test_pdl_prefix_returns_every_attached_site_once(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a PDL shared by 3 sites, one of which also has a second matching PDL
        op = await self._op_with_role(integration_db_session, new_user)
        sites = [
            await self._site(integration_db_session, op, f"Site PDL {i}")
            for i in range(3)
        ]
        _ = await self._pdl_on_sites(
            integration_db_session, op, "12345000000001", sites
        )
        _ = await self._pdl_on_sites(
            integration_db_session, op, "12345000000002", sites[:1]
        )
        _ = await self._pdl_on_sites(
            integration_db_session, op, "99999000000001", sites[:1]
        )
        await integration_db_session.commit()

        # WHEN searching the start of the shared number
        response = await authenticated_async_client.get(search_url(str(op.id), "12345"))

        # THEN the 3 sites are returned once each, on the pdl field
        assert response.status_code == 200
        items = response.json()["items"]
        assert sorted(i["id"] for i in items) == sorted(str(s.id) for s in sites)
        assert {i["matchedField"] for i in items} == {"pdl"}

    async def test_pdl_number_must_match_from_the_start(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site with a PDL
        op = await self._op_with_role(integration_db_session, new_user)
        site = await self._site(integration_db_session, op, "Site PDL")
        _ = await self._pdl_on_sites(
            integration_db_session, op, "12345000000001", [site]
        )
        await integration_db_session.commit()

        # WHEN searching digits from the middle of the number
        response = await authenticated_async_client.get(search_url(str(op.id), "345"))

        # THEN nothing is returned
        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0}

    async def test_site_matching_name_and_address_appears_once_on_name(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site whose name and address both match
        op = await self._op_with_role(integration_db_session, new_user)
        place = await AdresseFactory.create(
            session=integration_db_session, nom_voie="place de la Mairie"
        )
        site = await self._site(
            integration_db_session, op, "Mairie", adresse_principale=place
        )
        _ = await self._pdl_on_sites(integration_db_session, op, "MAIRIE01", [site])
        await integration_db_session.commit()

        # WHEN searching "mairie"
        response = await authenticated_async_client.get(
            search_url(str(op.id), "mairie")
        )

        # THEN the site appears once, with its best match
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert body["items"][0]["id"] == str(site.id)
        assert body["items"][0]["matchedField"] == "nom"

    async def test_usage_filter_excludes_non_matching_sites(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN two sites matching "mairie" with different usages
        op = await self._op_with_role(integration_db_session, new_user)
        _ = await self._site(
            integration_db_session,
            op,
            "Mairie de Saumur",
            usage_principal=UsageBatimentEnum.mairie,
        )
        ecole = await self._site(
            integration_db_session,
            op,
            "Mairie annexe (école)",
            usage_principal=UsageBatimentEnum.ecole,
        )
        await integration_db_session.commit()

        # WHEN searching with the usage filter set to écoles
        response = await authenticated_async_client.get(
            search_url(str(op.id), "mairie", usages="ecole")
        )

        # THEN only the école is returned
        assert response.status_code == 200
        assert [i["id"] for i in response.json()["items"]] == [str(ecole.id)]

    async def test_energy_type_filter_keeps_sites_with_a_matching_pdl(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN three sites: gas PDL, electricity PDL, no PDL
        op = await self._op_with_role(integration_db_session, new_user)
        gaz = await self._site(integration_db_session, op, "Mairie gaz")
        elec = await self._site(integration_db_session, op, "Mairie elec")
        _ = await self._site(integration_db_session, op, "Mairie sans pdl")
        _ = await self._pdl_on_sites(
            integration_db_session,
            op,
            "GAZ0000000001",
            [gaz],
            type_energie="gaz_naturel",
        )
        _ = await self._pdl_on_sites(
            integration_db_session,
            op,
            "ELEC000000001",
            [elec],
            type_energie="electricite",
        )
        await integration_db_session.commit()

        # WHEN filtering on gas only, then on gas and electricity (repeated param)
        only_gaz = await authenticated_async_client.get(
            search_url(str(op.id), "mairie", typesEnergie="gaz_naturel")
        )
        both = await authenticated_async_client.get(
            search_url(
                str(op.id), "mairie", typesEnergie=["gaz_naturel", "electricite"]
            )
        )

        # THEN only sites with at least one PDL of a selected type remain
        assert only_gaz.status_code == 200
        assert [i["id"] for i in only_gaz.json()["items"]] == [str(gaz.id)]
        assert both.status_code == 200
        assert sorted(i["id"] for i in both.json()["items"]) == sorted(
            [str(gaz.id), str(elec.id)]
        )

    async def test_energy_type_filter_keeps_the_sites_with_a_water_meter(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """The filter reads the meter's type, whatever its attachment mode."""
        # GIVEN two sites: one with a water meter on its building, one with an
        # electricity PDL
        op = await self._op_with_role(integration_db_session, new_user)
        eau_site = await self._site(integration_db_session, op, "Mairie eau")
        batiment = await BatimentFactory.create(
            session=integration_db_session, site=eau_site
        )
        elec = await self._site(integration_db_session, op, "Mairie elec")
        eau = await PDLEauFactory.create(
            session=integration_db_session, op=op, pdl_identifier="CPT-EAU-0001"
        )
        await DistributionPDLBatimentsFactory.create(
            session=integration_db_session, pdl=eau, batiment=batiment
        )
        _ = await self._pdl_on_sites(
            integration_db_session,
            op,
            "ELEC000000001",
            [elec],
            type_energie="electricite",
        )
        await integration_db_session.commit()

        # WHEN filtering on the water type
        response = await authenticated_async_client.get(
            search_url(str(op.id), "mairie", typesEnergie="eau")
        )

        # THEN only the site carrying the water meter remains
        assert response.status_code == 200
        assert [i["id"] for i in response.json()["items"]] == [str(eau_site.id)]

    async def test_surface_filter_treats_missing_surface_as_zero(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN sites with a surface, and one without
        op = await self._op_with_role(integration_db_session, new_user)
        small = await self._site(
            integration_db_session, op, "Mairie 50", surface_totale=50
        )
        big = await self._site(
            integration_db_session, op, "Mairie 500", surface_totale=500
        )
        none = await self._site(
            integration_db_session, op, "Mairie none", surface_totale=None
        )
        await integration_db_session.commit()

        # WHEN filtering on a surface range
        at_least_one = await authenticated_async_client.get(
            search_url(str(op.id), "mairie", surfaceMin="1")
        )
        up_to_100 = await authenticated_async_client.get(
            search_url(str(op.id), "mairie", surfaceMin="0", surfaceMax="100")
        )

        # THEN bounds apply, a missing surface counts as 0
        assert sorted(i["id"] for i in at_least_one.json()["items"]) == sorted(
            [str(small.id), str(big.id)]
        )
        assert sorted(i["id"] for i in up_to_100.json()["items"]) == sorted(
            [str(small.id), str(none.id)]
        )

    async def test_sites_of_another_op_are_never_returned(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN the same site name in the user's OP and in another OP
        op = await self._op_with_role(integration_db_session, new_user)
        other_op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Other OP"
        )
        mine = await self._site(integration_db_session, op, "Mairie de Saumur")
        _ = await self._site(integration_db_session, other_op, "Mairie de Saumur")
        await integration_db_session.commit()

        # WHEN searching in the user's OP
        response = await authenticated_async_client.get(
            search_url(str(op.id), "mairie")
        )

        # THEN only the user's site is returned
        assert [i["id"] for i in response.json()["items"]] == [str(mine.id)]

    async def test_never_more_than_twenty_results(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN 25 matching sites
        op = await self._op_with_role(integration_db_session, new_user)
        for i in range(25):
            _ = await self._site(integration_db_session, op, f"Mairie annexe {i:02d}")
        await integration_db_session.commit()

        # WHEN searching
        response = await authenticated_async_client.get(
            search_url(str(op.id), "mairie")
        )

        # THEN the list is capped
        assert response.status_code == 200
        body = response.json()
        assert len(body["items"]) == 20
        assert body["total"] == 20

    async def test_manual_and_imported_addresses_are_searchable(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site with a manual address and one with an imported address
        op = await self._op_with_role(integration_db_session, new_user)
        manual = await self._site(
            integration_db_session,
            op,
            "Atelier",
            adresse_principale=None,
            adresse_principale_id=None,
            adresse_manuelle="Lieu-dit Les Landes, 49400 Saumur",
        )
        imported = await self._site(
            integration_db_session,
            op,
            "Dépôt",
            adresse_principale=None,
            adresse_principale_id=None,
            adresse_label_import="2 place de l'Église",
            code_postal_import="49400",
            nom_commune_import="Saumur",
        )
        await integration_db_session.commit()

        # WHEN searching the commune, then an accented word of the import label
        commune = await authenticated_async_client.get(search_url(str(op.id), "saumur"))
        eglise = await authenticated_async_client.get(search_url(str(op.id), "eglise"))

        # THEN both address sources match and are rendered for display
        by_id = {i["id"]: i for i in commune.json()["items"]}
        assert set(by_id) == {str(manual.id), str(imported.id)}
        assert by_id[str(manual.id)]["adresse"] == "Lieu-dit Les Landes, 49400 Saumur"
        assert by_id[str(imported.id)]["adresse"] == "2 place de l'Église, 49400 Saumur"
        assert {i["matchedField"] for i in by_id.values()} == {"adresse"}
        assert [i["id"] for i in eglise.json()["items"]] == [str(imported.id)]

    async def test_no_match_returns_empty_list(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site
        op = await self._op_with_role(integration_db_session, new_user)
        _ = await self._site(integration_db_session, op, "Mairie de Saumur")
        await integration_db_session.commit()

        # WHEN searching something else
        response = await authenticated_async_client.get(
            search_url(str(op.id), "piscine")
        )

        # THEN the list is empty
        assert response.status_code == 200
        assert response.json() == {"items": [], "total": 0}

    async def test_query_shorter_than_two_chars_returns_422(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN an OP the user can read
        op = await self._op_with_role(integration_db_session, new_user)
        await integration_db_session.commit()

        # WHEN searching with a too short or missing text
        for q in ("a", " a ", None):
            response = await authenticated_async_client.get(search_url(str(op.id), q))

            # THEN validation rejects the request
            assert response.status_code == 422, q

    async def test_op_without_role_returns_422(
        self, authenticated_async_client, integration_db_session
    ):
        # GIVEN an organisation the user has NO role on
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="Forbidden OP"
        )
        await integration_db_session.commit()

        # WHEN searching its sites
        response = await authenticated_async_client.get(
            search_url(str(op.id), "mairie")
        )

        # THEN authorization rejects the request
        assert response.status_code == 422

    async def test_unauthenticated_returns_401(self, async_integration_client):
        # GIVEN no Authorization header
        # WHEN searching
        response = await async_integration_client.get(search_url("000000000", "mairie"))

        # THEN the request is rejected
        assert response.status_code == 401

    async def test_query_without_letter_or_digit_returns_empty_list(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN an OP with a site
        op = await self._op_with_role(integration_db_session, new_user)
        _ = await self._site(integration_db_session, op, "Mairie de Saumur")
        await integration_db_session.commit()

        # WHEN searching a text made only of punctuation (long enough to pass
        # the 2-character validation)
        for q in ("##", "--", "%%", " - - "):
            response = await authenticated_async_client.get(search_url(str(op.id), q))

            # THEN nothing matches and nothing crashes
            assert response.status_code == 200, q
            assert response.json() == {"items": [], "total": 0}, q

    async def test_pdl_prefix_ignores_typed_spaces(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN a site with a PDL
        op = await self._op_with_role(integration_db_session, new_user)
        site = await self._site(integration_db_session, op, "Site PDL")
        _ = await self._pdl_on_sites(
            integration_db_session, op, "12345000000001", [site]
        )
        await integration_db_session.commit()

        # WHEN typing the start of the number with spaces in it
        response = await authenticated_async_client.get(
            search_url(str(op.id), "12345 000 00")
        )

        # THEN the site is found on its PDL
        assert response.status_code == 200
        items = response.json()["items"]
        assert [i["id"] for i in items] == [str(site.id)]
        assert items[0]["matchedField"] == "pdl"

    async def test_ties_are_ordered_by_name_regardless_of_accents(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        # GIVEN two sites matching at the same offset, one starting with an
        # accented capital (sorted after "Z" by a byte-wise collation)
        op = await self._op_with_role(integration_db_session, new_user)
        zoo = await self._site(integration_db_session, op, "Zoo Mairie")
        eco = await self._site(integration_db_session, op, "Éco Mairie")
        await integration_db_session.commit()

        # WHEN searching "mairie"
        response = await authenticated_async_client.get(
            search_url(str(op.id), "mairie")
        )

        # THEN the accented name is sorted as its unaccented form
        assert [i["id"] for i in response.json()["items"]] == [
            str(eco.id),
            str(zoo.id),
        ]
