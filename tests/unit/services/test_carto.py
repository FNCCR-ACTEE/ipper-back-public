from app.services.carto import (
    LAYER_CONFIGS,
    CartoLayer,
    _build_sites_points_query,
    _build_tile_query,
)


class TestBuildTileQuery:
    def test_sites_query_filters_by_organisation(self):
        # GIVEN the sites layer config
        config = LAYER_CONFIGS[CartoLayer.sites]

        # WHEN building the tile query
        query = _build_tile_query(CartoLayer.sites, config)

        # THEN it filters directly on the site op_id and binds parameters
        assert "t.op_id = :op_id" in query
        assert ":z" in query and ":x" in query and ":y" in query
        assert "ST_AsMVT(mvtgeom.*, 'sites'" in query

    def test_batiments_query_filters_via_parent_site(self):
        # GIVEN the batiments layer config
        config = LAYER_CONFIGS[CartoLayer.batiments]

        # WHEN building the tile query
        query = _build_tile_query(CartoLayer.batiments, config)

        # THEN the org filter goes through the parent site
        assert "s.op_id = :op_id" in query
        assert "s.id = t.site_id" in query
        assert "ST_AsMVT(mvtgeom.*, 'batiments'" in query

    def test_batiments_query_requires_a_parent_site_with_emprise(self):
        # GIVEN the batiments layer config
        config = LAYER_CONFIGS[CartoLayer.batiments]

        # WHEN building the tile query
        query = _build_tile_query(CartoLayer.batiments, config)

        # THEN a batiment is only kept when its parent site has an emprise too
        assert "s.emprise IS NOT NULL" in query
        assert "s.op_id = :op_id" in query
        assert "s.id = t.site_id" in query

    def test_batiments_properties_include_parent_site_id(self):
        # GIVEN the batiments layer config
        config = LAYER_CONFIGS[CartoLayer.batiments]

        # WHEN building the tile query
        query = _build_tile_query(CartoLayer.batiments, config)

        # THEN each feature embeds the parent site identifier
        assert "site_id::text" in query

    def test_every_layer_has_a_config(self):
        # GIVEN the public layer enum
        # WHEN comparing it to the config whitelist
        # THEN every layer is configured (and nothing more)
        assert set(LAYER_CONFIGS) == set(CartoLayer)

    def test_spatial_filter_uses_native_column_for_gist_index(self):
        # GIVEN any layer config
        for layer, config in LAYER_CONFIGS.items():
            # WHEN building the tile query
            query = _build_tile_query(layer, config)

            # THEN the bbox filter compares the native geometry column (GiST
            # index friendly), not a transformed expression
            assert f"t.{config.geom_column} && bounds.geom_4326" in query


class TestBuildSitesPointsQuery:
    def test_query_filters_by_organisation(self):
        # GIVEN nothing
        # WHEN building the site-points query
        query = _build_sites_points_query()

        # THEN it filters directly on the site op_id and binds :op_id
        assert "t.op_id = :op_id" in query

    def test_query_excludes_null_emprise(self):
        # GIVEN nothing
        # WHEN building the site-points query
        query = _build_sites_points_query()

        # THEN non-localised sites (no emprise) are excluded
        assert "t.emprise IS NOT NULL" in query

    def test_query_uses_point_on_surface_not_centroid(self):
        # GIVEN nothing
        # WHEN building the site-points query
        query = _build_sites_points_query()

        # THEN the representative point is guaranteed inside the emprise
        assert "ST_PointOnSurface" in query
        assert "ST_Centroid" not in query

    def test_query_builds_feature_collection(self):
        # GIVEN nothing
        # WHEN building the site-points query
        query = _build_sites_points_query()

        # THEN the whole GeoJSON FeatureCollection is assembled in PostGIS
        assert "'FeatureCollection'" in query
        assert "json_agg" in query
        assert "ST_AsGeoJSON" in query

    def test_query_emits_camelcase_property_keys(self):
        # GIVEN nothing
        # WHEN building the site-points query
        query = _build_sites_points_query()

        # THEN property keys already match the API camelCase convention
        assert "'usagePrincipal'" in query
        assert "'surfaceTotale'" in query

    def test_query_coalesces_empty_features(self):
        # GIVEN nothing
        # WHEN building the site-points query
        query = _build_sites_points_query()

        # THEN an org without sites still yields a valid empty features array
        assert "COALESCE(json_agg" in query
