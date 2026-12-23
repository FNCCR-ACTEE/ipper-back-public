"""Unit tests of the referentiel sample builder.

The database work is covered by the integration suite; what is pinned here is
the part that decides *what* the sample contains — the cap of the spare
geography (and the geography taken without one), the ranking of the areas, the
GeoJSON filter, the key file, and the guard rails around the schema names —
plus the shape of ``coverage.json``, the predicates the materialisation sends,
and the order of the steps a refresh chains.
"""

from dataclasses import replace
import gzip
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Self

from pydantic import ValidationError
import pytest
from shapely.geometry import shape as shapely_shape

from app.core.settings import get_settings
import app.services.referentiel_sample as referentiel_sample_module
from app.services.referentiel_sample import (
    COMMUNE_AREA,
    DATASET_PATH,
    DEFAULT_SPARE_CAP_BYTES,
    EMPRISE_AREA,
    GEOJSON_AREA,
    MERGED_LAYOUT,
    RANK_BY_GEOJSON,
    RANK_BY_OPS,
    SAMPLE_ENVIRONMENTS,
    WORK_SCHEMA,
    AreaFootprint,
    AreaRank,
    AreaSelection,
    Artifact,
    GeoJSONFilter,
    ReferentielSampleError,
    SampleKeys,
    SamplePlan,
    TableFootprint,
    _create_work_schema,
    _drop_work_schema,
    _insert_adresse,
    _insert_parcelle,
    _insert_rnb,
    _libpq_environment,
    _merge_areas,
    check_load_environment,
    check_source_options,
    check_work_schema,
    coverage_payload,
    geojson_area,
    human_size,
    libpq_url,
    load_sample,
    parse_geojson,
    plan_areas,
    read_coverage,
    read_dataset,
    read_geojson,
    read_keys,
    refresh_sample,
    verify_artifact,
    write_keys,
)


#: The Saumur square the geography tests share, as a GeoJSON ring.
SQUARE = [
    [-0.1085, 47.2530],
    [-0.1078, 47.2530],
    [-0.1078, 47.2535],
    [-0.1085, 47.2535],
    [-0.1085, 47.2530],
]


@pytest.fixture
def environ(monkeypatch):
    """Declare the ``ENVIRONMENT`` of the process, as a container does.

    The settings are cached, so the declaration is only visible once the cache
    is cleared; the variable of the test process wins over the ``.env`` file.
    """

    def _declare(name: str) -> None:
        monkeypatch.setenv("ENVIRONMENT", name)
        get_settings.cache_clear()

    yield _declare
    get_settings.cache_clear()


def _polygon(ring: list[list[float]] = SQUARE) -> dict:
    return {"type": "Polygon", "coordinates": [ring]}


def _feature(geometry: dict | None = None, properties: dict | None = None) -> dict:
    return {
        "type": "Feature",
        "geometry": _polygon() if geometry is None else geometry,
        "properties": properties or {},
    }


def _geojson_filter(**geometry_kwargs) -> GeoJSONFilter:
    return parse_geojson(_feature(**geometry_kwargs), label="filter.geojson")


def _geojson_rank() -> AreaRank:
    return geojson_area(_geojson_filter())


def _sql_text(composable) -> str:
    """A built statement as text, as the driver would send it.

    ``str()`` on a composed statement returns the repr of its parts, so the
    statement is rendered explicitly: this is what makes the ``OR`` grouping of
    a WHERE clause assertable without a database.
    """
    return composable.as_string(None)


def _geojson_footprint(size_bytes: int = 10) -> AreaFootprint:
    rank = _geojson_rank()
    return AreaFootprint(
        rank=rank,
        bbox=rank.bbox,
        tables={"adresse": TableFootprint(rows=1, size_bytes=size_bytes)},
    )


def _commune(code_insee: str, size_bytes: int) -> AreaFootprint:
    return AreaFootprint(
        rank=AreaRank(
            kind=COMMUNE_AREA,
            label=f"{code_insee} Commune {code_insee}",
            code_insee=code_insee,
            bbox=None,
            sites=1,
        ),
        bbox=(0.0, 0.0, 1.0, 1.0),
        tables={"adresse": TableFootprint(rows=1, size_bytes=size_bytes)},
    )


def _emprise(op_id: str, size_bytes: int) -> AreaFootprint:
    return AreaFootprint(
        rank=AreaRank(
            kind=EMPRISE_AREA,
            label=f"{op_id} Organisme",
            code_insee=None,
            bbox=(0.0, 0.0, 2.0, 2.0),
            sites=0,
            users=3,
            op_id=op_id,
        ),
        bbox=(0.0, 0.0, 2.0, 2.0),
        tables={"adresse": TableFootprint(rows=1, size_bytes=size_bytes)},
    )


def _keys() -> SampleKeys:
    return SampleKeys(
        parcelle_references=("49328000AA0001", "49328000AA0002"),
        rnb_ids=("RNB49328SAMPLE1",),
        adresse_keys=("49328_0000_00001",),
        areas=(
            AreaRank(
                kind=COMMUNE_AREA,
                label="49328 Saumur",
                code_insee="49328",
                bbox=None,
                sites=2,
            ),
            AreaRank(
                kind=EMPRISE_AREA,
                label="219400801 Vincennes",
                code_insee=None,
                bbox=(1.0, 2.0, 3.0, 4.0),
                sites=5,
                users=4,
                op_id="219400801",
            ),
        ),
        generated_at="2026-11-10T08:00:00+00:00",
        database="db/gis",
        rank_by=RANK_BY_OPS,
        ops=("219400801",),
    )


class TestPlanAreas:
    """The cap of the spare geography: measured, in order, and it stops."""

    def test_keeps_only_the_areas_that_fit_under_the_cap(self):
        selection = plan_areas(
            [_commune("1", 10), _commune("2", 20), _commune("3", 30)], cap_bytes=25
        )

        assert [area.rank.label for area in selection.areas] == ["1 Commune 1"]
        assert selection.first_excluded.rank.label == "2 Commune 2"
        assert selection.size_bytes == 10

    def test_stops_measuring_at_the_first_area_that_does_not_fit(self):
        """The measurement is the expensive part: it stops with the selection."""
        measured = []

        def stream():
            for code_insee, size_bytes in (("1", 10), ("2", 20), ("3", 30)):
                measured.append(code_insee)
                yield _commune(code_insee, size_bytes)

        plan_areas(stream(), cap_bytes=25)

        assert measured == ["1", "2"]

    def test_keeps_everything_when_the_whole_list_fits(self):
        selection = plan_areas(
            [_emprise("219400801", 10), _commune("2", 20)], cap_bytes=100
        )

        assert [area.rank.kind for area in selection.areas] == [
            EMPRISE_AREA,
            COMMUNE_AREA,
        ]
        assert selection.first_excluded is None
        assert selection.size_bytes == 30

    def test_selects_nothing_when_the_first_area_exceeds_the_cap(self):
        selection = plan_areas([_commune("1", 10)], cap_bytes=5)

        assert selection.areas == ()
        assert selection.first_excluded.rank.code_insee == "1"
        assert selection.size_bytes == 0

    def test_no_cap_keeps_every_area_whatever_its_size(self):
        """A geojson geography is taken whole: the approach is the size it is."""
        selection = plan_areas(
            [_geojson_footprint(10**12), _commune("2", 20)], cap_bytes=None
        )

        assert [area.rank.kind for area in selection.areas] == [
            GEOJSON_AREA,
            COMMUNE_AREA,
        ]
        assert selection.first_excluded is None
        assert selection.size_bytes == 10**12 + 20

    def test_no_cap_measures_every_area(self):
        """There is no room to run out of: the whole geography is measured."""
        measured = []

        def stream():
            for code_insee in ("1", "2", "3"):
                measured.append(code_insee)
                yield _commune(code_insee, 10**12)

        plan_areas(stream(), cap_bytes=None)

        assert measured == ["1", "2", "3"]


def _merged(
    kind: str,
    label: str,
    code_insee: str | None,
    op_id: str | None,
    sites: int,
    users: int = 1,
) -> AreaRank:
    return AreaRank(
        kind=kind,
        label=label,
        code_insee=code_insee,
        bbox=(0.0, 0.0, 1.0, 1.0) if code_insee is None else None,
        sites=sites,
        users=users,
        op_id=op_id,
    )


class TestMergeAreas:
    """A commune shared by two OPs is one area, at the rank of the first."""

    def test_a_shared_commune_keeps_its_first_position_and_adds_its_sites(self):
        areas = _merge_areas(
            [
                _merged(COMMUNE_AREA, "49328 Saumur", "49328", "A", 5),
                _merged(COMMUNE_AREA, "75056 Paris", "75056", "A", 1),
                _merged(COMMUNE_AREA, "49328 Saumur", "49328", "B", 4),
            ]
        )

        assert [area.label for area in areas] == ["49328 Saumur", "75056 Paris"]
        assert areas[0].sites == 9
        assert areas[0].op_id == "A"

    def test_the_emprises_of_two_ops_stay_two_areas(self):
        """An emprise is one OP's territory: two OPs covering the same ground
        are two areas, and the cap counts both."""
        areas = _merge_areas(
            [
                _merged(EMPRISE_AREA, "A", None, "A", 0),
                _merged(EMPRISE_AREA, "B", None, "B", 0),
            ]
        )

        assert [area.op_id for area in areas] == ["A", "B"]

    def test_a_siren_named_twice_is_collapsed(self):
        areas = _merge_areas(
            [
                _merged(EMPRISE_AREA, "A", None, "A", 0),
                _merged(EMPRISE_AREA, "A", None, "A", 0),
            ]
        )

        assert len(areas) == 1


class TestPlanGeography:
    """A drawn area is a polygon, never the box around it."""

    def _plan(self, *footprints: AreaFootprint, rank_by: str = RANK_BY_OPS):
        return SamplePlan(
            closure={},
            selection=AreaSelection(
                areas=tuple(footprints),
                size_bytes=sum(area.size_bytes for area in footprints),
                first_excluded=None,
            ),
            cap_bytes=None,
            rank_by=rank_by,
        )

    def test_a_geojson_area_never_leaks_into_the_box_lists(self):
        """Its box is published, not selected with: a region's box holds the
        neighbouring départements."""
        plan = self._plan(_geojson_footprint(), rank_by=RANK_BY_GEOJSON)

        assert plan.boxes == ()
        assert plan.spatial_boxes == ()
        assert plan.commune_codes == ()
        assert plan.geometries == (_geojson_rank().geometry,)

    def test_the_other_areas_keep_their_boxes(self):
        plan = self._plan(_commune("49328", 10), _emprise("219400801", 10))

        assert plan.commune_codes == ("49328",)
        assert plan.spatial_boxes == ((0.0, 0.0, 2.0, 2.0),)
        assert len(plan.boxes) == 2
        assert plan.geometries == ()

    def _passes(self, insert, *footprints, rank_by: str = RANK_BY_OPS):
        """The two write passes of a table, by label, as text."""
        plan = self._plan(*footprints, rank_by=rank_by)
        return {
            insertion.label: _sql_text(insertion.statement)
            for insertion in insert(plan, MERGED_LAYOUT, WORK_SCHEMA)
        }

    @pytest.mark.parametrize(
        ("insert", "polygons"),
        [
            (_insert_parcelle, 1),
            (_insert_rnb, 2),
            (_insert_adresse, 1),
        ],
    )
    def test_a_geojson_area_is_selected_by_its_shape(self, insert, polygons: int):
        """GIVEN a plan whose only area is a polygon
        WHEN the geography pass is built
        THEN it matches the polygon, and no envelope appears: ``&&`` would take
        the box."""
        geography = self._passes(insert, _geojson_footprint(), rank_by=RANK_BY_GEOJSON)[
            "geography"
        ]

        assert geography.count("ST_Intersects(") == polygons
        assert "ST_GeomFromGeoJSON(" in geography
        assert "ST_MakeEnvelope(" not in geography

    @pytest.mark.parametrize("insert", [_insert_parcelle, _insert_rnb, _insert_adresse])
    def test_the_closure_and_the_geography_are_two_statements(self, insert):
        """GIVEN a plan with both a closure and an area
        WHEN the write is built
        THEN the closure and the area are two statements of their own: as two
        branches of one ``OR`` Postgres cannot use either access path, and reads
        the whole source table applying the spatial predicate to every row.

        The closure pass keeps no spatial test at all, and the geography pass
        takes only what the closure has not: that is what keeps the two
        statements disjoint without a sort or a unique index."""
        statements = self._passes(insert, _geojson_footprint(), rank_by=RANK_BY_GEOJSON)

        assert statements["closure"].count("sample_key_") == 1
        assert "ST_Intersects(" not in statements["closure"]
        assert 'NOT EXISTS (SELECT 1 FROM "sample_key_' in statements["geography"]
        assert "sample_key_" in statements["geography"]

    @pytest.mark.parametrize(
        ("insert", "key_table"),
        [
            (_insert_parcelle, "sample_key_parcelle"),
            (_insert_rnb, "sample_key_rnb"),
            (_insert_adresse, "sample_key_adresse"),
        ],
    )
    def test_the_closure_pass_reads_its_key_table(self, insert, key_table: str):
        """The key table is named in the subquery. Without a ``FROM``, Postgres
        resolves the key against the *outer* table — ``key IN (key)`` — and the
        pass writes the whole source instead of the closure."""
        closure = self._passes(insert)["closure"]

        assert f'FROM "{key_table}"' in closure

    @pytest.mark.parametrize("insert", [_insert_parcelle, _insert_rnb, _insert_adresse])
    def test_a_plan_without_an_area_writes_the_closure_alone(self, insert):
        """The geography pass is dropped when nothing was kept: an empty cap
        must not write the whole table."""
        statements = self._passes(insert)

        assert set(statements) == {"closure"}

    def test_every_column_of_a_building_gets_its_own_polygon_test(self):
        """A building is taken by its footprint *or* its position: the exact
        predicate has to be applied to both, like the box one."""
        geography = self._passes(
            _insert_rnb, _geojson_footprint(), rank_by=RANK_BY_GEOJSON
        )["geography"]

        assert "ST_Intersects(r.emprise," in geography
        assert "ST_Intersects(r.position," in geography

    def test_a_box_and_a_polygon_are_both_selected(self):
        """A mixed geography — an OP emprise and a drawn area — keeps both
        predicates: one area does not silently drop the other."""
        geography = self._passes(
            _insert_parcelle, _emprise("219400801", 10), _geojson_footprint()
        )["geography"]

        assert "ST_Intersects(p.emprise," in geography
        assert "ST_MakeEnvelope(" in geography
        assert ") OR (ST_Intersects(" in geography

    def test_the_addresses_of_a_commune_are_bound_where_they_are_used(self):
        """The INSEE code parameter belongs to the geography pass only: the
        closure pass binds nothing, and binding a parameter to a statement that
        has no placeholder is an error, not a no-op."""
        plan = self._plan(_commune("49328", 10))
        closure, geography = _insert_adresse(plan, MERGED_LAYOUT, WORK_SCHEMA)

        assert closure.params == ()
        assert geography.params == (["49328"],)


class TestParseGeoJSON:
    """The drawn filter: normalised into one area, refused before any SQL runs."""

    def test_a_feature_becomes_the_area_it_carries(self):
        parsed = parse_geojson(_feature(), label="region-ile-de-france.geojson")

        assert parsed.label == "region-ile-de-france.geojson"
        assert parsed.geometry["type"] == "Polygon"
        assert parsed.bbox == (-0.1085, 47.2530, -0.1078, 47.2535)

    @pytest.mark.parametrize(
        "payload",
        [
            {"type": "Polygon", "coordinates": [SQUARE]},
            {"type": "MultiPolygon", "coordinates": [[SQUARE]]},
        ],
    )
    def test_a_bare_geometry_is_accepted(self, payload: dict):
        """A GIS export is not always wrapped in a Feature: the geometry is
        enough when it says what it is. A one-part ``MultiPolygon`` is
        dissolved to the area it covers, which is a ``Polygon``."""
        parsed = parse_geojson(payload, label="f.geojson")

        assert parsed.geometry["type"] in ("Polygon", "MultiPolygon")
        # GEOS may reorder the ring: the area is what has to match, not the text
        assert shapely_shape(parsed.geometry).equals(shapely_shape(payload))
        assert parsed.bbox == (-0.1085, 47.2530, -0.1078, 47.2535)

    def test_a_feature_collection_becomes_one_multi_polygon(self):
        """GIVEN a region shipped as two polygons
        WHEN it is read as a filter
        THEN it is one area: the filter is one geography, and its box spans
        both parts."""
        payload = {
            "type": "FeatureCollection",
            "features": [
                _feature(_polygon([[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]])),
                _feature(_polygon([[5, 5], [6, 5], [6, 6], [5, 6], [5, 5]])),
            ],
        }

        parsed = parse_geojson(payload, label="f.geojson")

        assert parsed.geometry["type"] == "MultiPolygon"
        assert len(parsed.geometry["coordinates"]) == 2
        assert parsed.bbox == (0.0, 0.0, 6.0, 6.0)

    def test_a_collection_of_one_part_keeps_that_part(self):
        payload = {"type": "FeatureCollection", "features": [_feature()]}

        assert parse_geojson(payload, label="f").geometry["type"] == "Polygon"

    def test_a_feature_collection_of_adjacent_features_is_dissolved(self):
        """GIVEN a region exported as its départements — two polygons that share
        an edge
        WHEN it is read as a filter
        THEN it is one area: concatenating the parts would make a MultiPolygon
        whose members touch, which OGC calls invalid, and the filter would be
        refused for a defect it does not have."""
        payload = {
            "type": "FeatureCollection",
            "features": [
                _feature(
                    _polygon(
                        [
                            [-0.11, 47.25],
                            [-0.10, 47.25],
                            [-0.10, 47.26],
                            [-0.11, 47.26],
                            [-0.11, 47.25],
                        ]
                    )
                ),
                _feature(
                    _polygon(
                        [
                            [-0.10, 47.25],
                            [-0.09, 47.25],
                            [-0.09, 47.26],
                            [-0.10, 47.26],
                            [-0.10, 47.25],
                        ]
                    )
                ),
            ],
        }

        parsed = parse_geojson(payload, label="departements.geojson")

        assert parsed.geometry["type"] == "Polygon"
        assert parsed.bbox == (-0.11, 47.25, -0.09, 47.26)

    def test_a_multipolygon_of_adjacent_parts_is_dissolved(self):
        payload = {
            "type": "MultiPolygon",
            "coordinates": [
                [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]],
                [[[1.0, 0.0], [2.0, 0.0], [2.0, 1.0], [1.0, 1.0], [1.0, 0.0]]],
            ],
        }

        parsed = parse_geojson(payload, label="f.geojson")

        assert parsed.geometry["type"] == "Polygon"
        assert parsed.bbox == (0.0, 0.0, 2.0, 1.0)

    def test_overlapping_features_are_dissolved_once(self):
        """A nested export (a region and one of its communes) is still one
        area, not an invalid multi-part geometry."""
        payload = {
            "type": "FeatureCollection",
            "features": [
                _feature(_polygon([[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]])),
                _feature(_polygon([[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]])),
            ],
        }

        parsed = parse_geojson(payload, label="f.geojson")

        assert parsed.geometry["type"] == "Polygon"
        assert parsed.bbox == (0.0, 0.0, 4.0, 4.0)
        # the nested square is absorbed, not cut out of the area
        assert len(parsed.geometry["coordinates"]) == 1

    def test_a_hole_survives_a_multi_part_dissolve(self):
        """A region with an enclave *and* an island: dissolving the parts must
        keep the enclave open, or the filter would silently take it."""
        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [0.0, 0.0],
                                [4.0, 0.0],
                                [4.0, 4.0],
                                [0.0, 4.0],
                                [0.0, 0.0],
                            ],
                            [
                                [1.0, 1.0],
                                [2.0, 1.0],
                                [2.0, 2.0],
                                [1.0, 2.0],
                                [1.0, 1.0],
                            ],
                        ],
                    },
                },
                _feature(
                    _polygon(
                        [
                            [10.0, 10.0],
                            [11.0, 10.0],
                            [11.0, 11.0],
                            [10.0, 11.0],
                            [10.0, 10.0],
                        ]
                    )
                ),
            ],
        }

        parsed = parse_geojson(payload, label="f.geojson")

        shaped = shapely_shape(parsed.geometry)
        assert shaped.geom_type == "MultiPolygon"
        assert sum(len(part.interiors) for part in shaped.geoms) == 1

    def test_the_hole_of_a_polygon_is_kept(self):
        """A region with a hole — an enclave, a lake — must not be filled:
        dissolving the parts must not turn it into its envelope."""
        payload = {
            "type": "Polygon",
            "coordinates": [
                [[0.0, 0.0], [4.0, 0.0], [4.0, 4.0], [0.0, 4.0], [0.0, 0.0]],
                [[1.0, 1.0], [2.0, 1.0], [2.0, 2.0], [1.0, 2.0], [1.0, 1.0]],
            ],
        }

        parsed = parse_geojson(payload, label="f.geojson")

        assert len(shapely_shape(parsed.geometry).interiors) == 1

    def test_a_geometry_collection_is_merged_the_same_way(self):
        payload = {
            "type": "GeometryCollection",
            "geometries": [
                _polygon([[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]),
                _polygon([[5, 5], [6, 5], [6, 6], [5, 6], [5, 5]]),
            ],
        }

        parsed = parse_geojson(payload, label="f")

        assert parsed.geometry["type"] == "MultiPolygon"
        assert len(parsed.geometry["coordinates"]) == 2

    def test_a_multipolygon_of_multipolygons_is_flattened(self):
        """A ``GeometryCollection`` may hold a ``MultiPolygon``: the merge has to
        flatten its parts, not nest them."""
        payload = {
            "type": "GeometryCollection",
            "geometries": [
                {"type": "MultiPolygon", "coordinates": [[SQUARE]]},
                _polygon([[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]),
            ],
        }

        assert len(parse_geojson(payload, label="f").geometry["coordinates"]) == 2

    def test_the_geometry_is_plain_json(self):
        """It is written to keys.json and published in coverage.json: a tuple
        would survive the write and not the read."""
        parsed = _geojson_filter()

        assert json.loads(json.dumps(parsed.geometry)) == parsed.geometry
        json.dumps({"geometry": parsed.geometry})

    @pytest.mark.parametrize(
        ("payload", "message"),
        [
            (None, "carries no geometry"),
            ({"type": "Feature", "geometry": None}, "carries no geometry"),
            ([_feature()], "is not a GeoJSON document"),
            (
                {"type": "Point", "coordinates": [2.35, 48.85]},
                r"carries a 'Point' geometry",
            ),
            (
                _feature({"type": "LineString", "coordinates": [[0, 0], [1, 1]]}),
                r"carries a 'LineString' geometry",
            ),
            ({"type": "FeatureCollection", "features": []}, "empty FeatureCollection"),
            (
                {"type": "FeatureCollection", "features": {"type": "Feature"}},
                "is not a list",
            ),
            ({"type": "Polygon"}, "with no coordinates"),
        ],
    )
    def test_it_refuses_what_is_not_a_polygonal_area(
        self, payload: object, message: str
    ):
        with pytest.raises(ReferentielSampleError, match=message):
            parse_geojson(payload, label="f.geojson")

    def test_an_invalid_polygon_is_refused_with_the_reason(self):
        """GIVEN a self-intersecting ring
        WHEN it is read
        THEN it is refused here: GEOS accepts it, and every later
        ``ST_Intersects`` would fail on the source database instead."""
        bowtie = [[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]

        with pytest.raises(ReferentielSampleError, match="invalid polygon"):
            parse_geojson(_polygon(bowtie), label="f.geojson")

    def test_a_projected_export_is_refused(self):
        """GIVEN coordinates in metres (a Lambert-93 export)
        WHEN it is read
        THEN it is refused: read as degrees they select nothing, in silence."""
        lambert = [[650000, 6860000], [651000, 6860000], [651000, 6861000]]

        with pytest.raises(ReferentielSampleError, match="outside the WGS84"):
            parse_geojson(_polygon(lambert), label="f.geojson")

    def test_an_empty_polygon_is_refused(self):
        with pytest.raises(ReferentielSampleError, match="empty polygon"):
            parse_geojson({"type": "Polygon", "coordinates": []}, label="f.geojson")


class TestReadGeoJSONFile:
    """The filter as a file: what an operator actually passes."""

    def test_reads_a_plain_file_and_labels_it_with_its_name(self, tmp_path: Path):
        path = tmp_path / "region.geojson"
        path.write_text(json.dumps(_feature()), encoding="utf-8")

        parsed = read_geojson(path)

        assert parsed.label == "region.geojson"
        assert parsed.geometry["type"] == "Polygon"

    def test_reads_a_gzipped_file(self, tmp_path: Path):
        path = tmp_path / "region.geojson.gz"
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            json.dump(_feature(), handle)

        assert read_geojson(path).geometry["type"] == "Polygon"

    def test_a_missing_file_names_the_option_that_points_at_it(self, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="--geojson-file"):
            read_geojson(tmp_path / "absent.geojson")

    def test_a_file_that_is_not_json_is_refused_with_its_name(self, tmp_path: Path):
        path = tmp_path / "broken.geojson"
        path.write_text("{not json", encoding="utf-8")

        with pytest.raises(ReferentielSampleError, match="not valid JSON"):
            read_geojson(path)


class TestGeoJSONArea:
    """The filter becomes the single area of the geography."""

    def test_it_names_the_area_and_carries_its_polygon(self):
        area = _geojson_rank()

        assert area.kind == GEOJSON_AREA
        assert area.label == "filter.geojson"
        assert area.geometry == _geojson_filter().geometry
        # the envelope is published, never selected with
        assert area.bbox == _geojson_filter().bbox
        assert (area.code_insee, area.op_id, area.sites, area.users) == (
            None,
            None,
            0,
            0,
        )


class TestKeysFile:
    def test_round_trips_through_a_plain_file(self, tmp_path: Path):
        path = write_keys(tmp_path / "keys.json", _keys())

        assert read_keys(path) == _keys()

    def test_round_trips_through_a_gzipped_file(self, tmp_path: Path):
        path = write_keys(tmp_path / "keys.json.gz", _keys())

        assert path.read_bytes()[:2] == b"\x1f\x8b"
        assert read_keys(path) == _keys()

    def test_missing_file_names_the_run_that_writes_it(self, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="refresh"):
            read_keys(tmp_path / "absent.json")

    def test_rejects_a_json_file_that_is_not_a_keys_file(self, tmp_path: Path):
        path = tmp_path / "coverage.json"
        path.write_text(json.dumps({"mode": "fixtures"}), encoding="utf-8")

        with pytest.raises(ReferentielSampleError, match="not a keys file"):
            read_keys(path)

    def test_the_ranking_and_the_op_list_survive_the_round_trip(self, tmp_path: Path):
        path = write_keys(tmp_path / "keys.json", _keys())

        read = read_keys(path)

        assert read.rank_by == RANK_BY_OPS
        assert read.ops == ("219400801",)

    def test_a_geojson_geography_survives_the_round_trip(self, tmp_path: Path):
        """GIVEN a key set whose geography is a drawn area
        WHEN it is written and read again
        THEN the polygon is there: ``--keys`` rebuilds the same artefact
        without the file the filter came from."""
        keys = replace(
            _keys(),
            areas=(_geojson_rank(),),
            rank_by=RANK_BY_GEOJSON,
            ops=(),
        )

        read = read_keys(write_keys(tmp_path / "keys.json", keys))

        assert read == keys
        assert read.areas[0].geometry == _geojson_rank().geometry

    def test_a_geojson_area_is_the_only_one_that_carries_a_polygon(
        self, tmp_path: Path
    ):
        path = write_keys(tmp_path / "keys.json", _keys())

        areas = json.loads(path.read_text(encoding="utf-8"))["areas"]

        assert all("geometry" not in area for area in areas)

    @pytest.mark.parametrize(
        ("area", "message"),
        [
            ({"kind": "departement", "label": "x"}, "unknown area kind"),
            (
                {"kind": EMPRISE_AREA, "label": "x", "bbox": None},
                "no box to select on",
            ),
            (
                {"kind": COMMUNE_AREA, "label": "x", "bbox": None},
                "no INSEE code",
            ),
            (
                {"kind": COMMUNE_AREA, "label": "x", "code_insee": "1", "bbox": [1]},
                "has no box",
            ),
            ({"kind": GEOJSON_AREA, "label": "x"}, "carries no geometry"),
            (
                {
                    "kind": GEOJSON_AREA,
                    "label": "x",
                    "geometry": {"type": "Point", "coordinates": [0, 0]},
                },
                r"carries a 'Point' geometry",
            ),
            (
                {
                    "kind": GEOJSON_AREA,
                    "label": "x",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]],
                    },
                },
                "invalid polygon",
            ),
        ],
    )
    def test_a_hand_edited_area_is_refused_on_read(
        self, tmp_path: Path, area: dict, message: str
    ):
        """A keys file is edited by hand sooner or later: it is validated on
        read, so nothing downstream has to assert."""
        payload = {
            "parcelle_references": [],
            "rnb_ids": [],
            "adresse_keys": [],
            "areas": [area],
        }
        path = tmp_path / "keys.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(ReferentielSampleError, match=message):
            read_keys(path)

    def test_an_unknown_ranking_is_refused_on_read(self, tmp_path: Path):
        payload = {
            "parcelle_references": [],
            "rnb_ids": [],
            "adresse_keys": [],
            "areas": [],
            "rank_by": "departements",
        }
        path = tmp_path / "keys.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(ReferentielSampleError, match="unknown ranking"):
            read_keys(path)

    def test_a_geojson_ranking_without_a_polygon_is_refused(self, tmp_path: Path):
        """A geojson key set with no area would build the closure alone, then be
        loaded: an empty geography must not look like a success."""
        payload = {
            "parcelle_references": [],
            "rnb_ids": [],
            "adresse_keys": [],
            "areas": [],
            "rank_by": RANK_BY_GEOJSON,
        }
        path = tmp_path / "keys.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(ReferentielSampleError, match="carries no drawn polygon"):
            read_keys(path)

    def test_a_polygon_under_another_ranking_is_refused(self, tmp_path: Path):
        """coverage.json publishes the ranking: a polygon filed under ``ops``
        would publish a ranking the build did not use."""
        payload = {
            "parcelle_references": [],
            "rnb_ids": [],
            "adresse_keys": [],
            "rank_by": RANK_BY_OPS,
            "areas": [
                {
                    "kind": GEOJSON_AREA,
                    "label": "filter.geojson",
                    "bbox": [0.0, 0.0, 1.0, 1.0],
                    "sites": 0,
                    "geometry": _geojson_filter().geometry,
                }
            ],
        }
        path = tmp_path / "keys.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(ReferentielSampleError, match="only the geojson ranking"):
            read_keys(path)


class TestWorkSchemaGuardRails:
    """A builder must never drop a schema it does not own."""

    @pytest.mark.parametrize(
        "schema",
        ["public", "referentiel", "pg_catalog", "topology", "referentiel_", ""],
    )
    def test_refuses_a_schema_that_is_not_ours(self, schema: str):
        # ``conn=None`` on purpose: the guard runs before any SQL is sent.
        with pytest.raises(ReferentielSampleError, match=r"referentiel_\*"):
            _create_work_schema(None, schema)
        with pytest.raises(ReferentielSampleError, match=r"referentiel_\*"):
            _drop_work_schema(None, schema)

    @pytest.mark.parametrize("schema", ["referentiel_sample", "referentiel_load"])
    def test_accepts_the_names_of_our_own_work_schemas(self, schema: str):
        assert check_work_schema(schema) == schema


class TestLoadEnvironmentGuardRails:
    """A sample belongs in the environments that run on one, and nowhere else."""

    TARGET = "postgresql+psycopg://user:secret@prod:5432/gis"

    def test_the_allowlist_is_the_environments_that_run_on_a_sample(self):
        """One name per environment that runs on a sample, and no other: an
        environment added later has to be written in the list on purpose."""
        assert SAMPLE_ENVIRONMENTS == {
            "local",
            "ci",
            "develop",
            "staging",
            "e2e",
            "review",
        }

    @pytest.mark.parametrize("environment", sorted(SAMPLE_ENVIRONMENTS))
    def test_every_sample_environment_may_be_replaced(self, environment: str):
        check_load_environment(self.TARGET, environment)

    @pytest.mark.parametrize(
        "environment",
        [
            "ademe-production",
            "ademe-preproduction",
            "ademe-recette",
            "data-dev",
            "unknown",
        ],
    )
    def test_an_environment_serving_the_full_dataset_is_refused(self, environment: str):
        with pytest.raises(ReferentielSampleError, match="does not run on a sample"):
            check_load_environment(self.TARGET, environment)

    def test_the_refusal_names_the_target_and_never_its_credentials(self):
        with pytest.raises(ReferentielSampleError) as refused:
            check_load_environment(self.TARGET, "ademe-production")

        assert "prod/gis" in str(refused.value)
        assert "secret" not in str(refused.value)

    def test_a_declared_environment_is_refused_even_when_the_settings_reject_it(
        self, environ
    ):
        """A typo, or a name this code does not know, is a declared environment:
        reading it as "undeclared" would open the very door the guard closes."""
        environ("prod")

        assert referentiel_sample_module.environment_name() == "prod"
        with pytest.raises(ReferentielSampleError, match="ENVIRONMENT=prod"):
            check_load_environment(self.TARGET)

    def test_a_declared_ademe_environment_is_refused(self, environ):
        environ("ademe-production")

        with pytest.raises(ReferentielSampleError, match="does not run on a sample"):
            check_load_environment(self.TARGET)

    def test_declaring_no_environment_at_all_leaves_the_load_to_the_prompt(
        self, monkeypatch
    ):
        """A refresh that names both of its databases runs without a .env: the
        confirmation the CLI asks for is then the only guard."""

        def _no_settings():
            raise ValidationError.from_exception_data("Settings", [])

        monkeypatch.setattr(referentiel_sample_module, "get_settings", _no_settings)

        assert referentiel_sample_module.environment_name() is None
        check_load_environment(self.TARGET)


class TestCoverage:
    def test_describes_the_closure_the_geography_and_the_artifact(self, tmp_path: Path):
        artifact = Artifact(path=tmp_path / "sample.dump", size_bytes=1234, sha256="ab")
        plan = SamplePlan(
            closure={
                "rnb": TableFootprint(rows=2, size_bytes=100),
                "adresse": TableFootprint(rows=3, size_bytes=50),
            },
            selection=AreaSelection(
                areas=(_commune("49328", 10),), size_bytes=10, first_excluded=None
            ),
            cap_bytes=1024,
        )

        payload = coverage_payload(
            mode="source",
            keys=_keys(),
            plan=plan,
            layout=None,
            artifact=artifact,
            counts={"rnb": 2, "adresse": 3, "parcelle": 1},
        )

        # serialisable as is: it is written to coverage.json and published
        assert json.loads(json.dumps(payload)) == payload
        assert payload["artifact"]["sha256"] == "ab"
        assert payload["keys"]["parcelle_references"] == 2
        assert payload["closure"]["rnb"] == {"rows": 2, "size_bytes": 100}
        assert payload["geography"]["closure_bytes"] == 150
        assert payload["geography"]["spare_bytes"] == 10
        assert payload["geography"]["total_bytes"] == 160
        assert payload["geography"]["rank_by"] == RANK_BY_OPS
        assert payload["geography"]["areas"][0]["code_insee"] == "49328"
        assert payload["geography"]["areas"][0]["kind"] == COMMUNE_AREA
        assert payload["geography"]["first_excluded"] is None

    def test_records_the_commune_that_ended_the_geography(self, tmp_path: Path):
        artifact = Artifact(path=tmp_path / "sample.dump", size_bytes=1, sha256="ab")
        plan = SamplePlan(
            closure={},
            selection=AreaSelection(
                areas=(), size_bytes=0, first_excluded=_commune("75056", 99)
            ),
            cap_bytes=1024,
        )

        payload = coverage_payload(
            mode="fixtures",
            keys=None,
            plan=plan,
            layout=None,
            artifact=artifact,
            counts={},
        )

        assert payload["geography"]["first_excluded"] == {
            "kind": COMMUNE_AREA,
            "label": "75056 Commune 75056",
            "code_insee": "75056",
            "op_id": None,
            "users": 0,
            "sites": 1,
            "bbox": [0.0, 0.0, 1.0, 1.0],
            "rows": 1,
            "size_bytes": 99,
        }
        assert "keys" not in payload

    def test_an_emprise_area_is_published_with_its_op(self, tmp_path: Path):
        """The covered geography is the review app's map of what works: an OP
        emprise has to say which OP and how many rights put it there."""
        artifact = Artifact(path=tmp_path / "sample.dump", size_bytes=1, sha256="ab")
        plan = SamplePlan(
            closure={},
            selection=AreaSelection(
                areas=(_emprise("219400801", 10),), size_bytes=10, first_excluded=None
            ),
            cap_bytes=1024,
            rank_by=RANK_BY_OPS,
        )

        payload = coverage_payload(
            mode="source",
            keys=None,
            plan=plan,
            layout=None,
            artifact=artifact,
            counts={},
        )

        area = payload["geography"]["areas"][0]
        assert area["kind"] == EMPRISE_AREA
        assert area["op_id"] == "219400801"
        assert area["users"] == 3
        assert area["code_insee"] is None
        assert "geometry" not in area

    def test_a_geojson_area_is_published_whole_and_uncapped(self, tmp_path: Path):
        """The covered geography has to be published, and a drawn area is only
        described by its polygon: its box says where, not what."""
        artifact = Artifact(path=tmp_path / "sample.dump", size_bytes=1, sha256="ab")
        footprint = _geojson_footprint(10)
        plan = SamplePlan(
            closure={},
            selection=AreaSelection(
                areas=(footprint,), size_bytes=10, first_excluded=None
            ),
            cap_bytes=None,
            rank_by=RANK_BY_GEOJSON,
        )

        payload = coverage_payload(
            mode="source",
            keys=None,
            plan=plan,
            layout=None,
            artifact=artifact,
            counts={},
        )

        geography = payload["geography"]
        assert geography["rank_by"] == RANK_BY_GEOJSON
        assert geography["cap_bytes"] is None
        assert geography["spare_bytes"] == 10
        assert geography["first_excluded"] is None
        area = geography["areas"][0]
        assert area["kind"] == GEOJSON_AREA
        assert area["label"] == "filter.geojson"
        assert area["bbox"] == list(_geojson_rank().bbox)
        assert area["geometry"] == _geojson_rank().geometry
        assert json.loads(json.dumps(payload)) == payload


class _StubConnection:
    """Just enough of a psycopg connection to record the statements sent."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement, params=None):
        self.statements.append(str(statement))
        return self

    def commit(self) -> None:
        return None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exception) -> None:
        return None


class TestDumpThenForget:
    """A build that produces no artifact must not also lose its selection."""

    def test_a_written_dump_drops_the_work_schema(self, monkeypatch, tmp_path: Path):
        module = referentiel_sample_module
        monkeypatch.setattr(module, "dump_schema", lambda *args, **kwargs: tmp_path)
        conn = _StubConnection()

        module._dump_then_forget(
            conn, "postgresql://x/y", WORK_SCHEMA, tmp_path, None, None
        )

        assert any("DROP SCHEMA" in statement for statement in conn.statements)

    def test_a_failed_dump_keeps_the_work_schema_and_says_so(
        self, monkeypatch, tmp_path: Path
    ):
        module = referentiel_sample_module
        messages = []

        def _boom(*args, **kwargs):
            raise OSError("no space left on device")

        monkeypatch.setattr(module, "dump_schema", _boom)
        conn = _StubConnection()

        with pytest.raises(OSError, match="no space left"):
            module._dump_then_forget(
                conn, "postgresql://x/y", WORK_SCHEMA, tmp_path, None, messages.append
            )

        assert conn.statements == []
        assert any("left in place" in message for message in messages)


class TestHelpers:
    def test_human_size_speaks_binary_units_like_the_cap(self):
        """The cap of ``refresh --cap-mb`` is in MiB: the log must not say "GB"."""
        assert human_size(0) == "0 B"
        assert human_size(1536) == "1.5 KiB"
        assert human_size(1024**3) == "1.0 GiB"
        assert human_size(2 * 1024**3) == "2.0 GiB"

    def test_pg_environment_strips_the_driver_and_hides_the_password(self):
        """``pg_dump``/``pg_restore`` get a libpq URL and ``PGPASSWORD``: the
        settings expose ``postgresql+psycopg://…``, which libpq reads as a
        database *name* and silently falls back to a local socket."""
        target, environment = _libpq_environment(
            "postgresql+psycopg://user:secret@db:5432/gis"
        )

        assert target == "postgresql://user@db:5432/gis"
        assert "+psycopg" not in target
        assert environment["PGPASSWORD"] == "secret"

    def test_pg_environment_carries_no_password_when_there_is_none(self):
        target, environment = _libpq_environment("postgresql://user@db:5432/gis")

        assert target == "postgresql://user@db:5432/gis"
        assert environment.get("PGPASSWORD", "") == ""

    def test_libpq_url_strips_the_sqlalchemy_driver(self):
        assert (
            libpq_url("postgresql+psycopg://user:pass@db:5432/gis")
            == "postgresql://user:pass@db:5432/gis"
        )
        assert (
            libpq_url("postgresql://user:pass@db:5432/gis")
            == "postgresql://user:pass@db:5432/gis"
        )


#: A dataset holding one row per section, spelled like the committed file.
MINIMAL_DATASET = {
    "rnb": {
        "RNB0000000001": {
            "rnb_id": "RNB0000000001",
            "position": {"type": "Point", "coordinates": [2.0, 48.0]},
            "emprise": None,
            "cle_interop_ban": [],
            "hauteur": None,
        }
    },
    "adresses": {
        "00000_0000_00001": {
            "cle_interop_ban": "00000_0000_00001",
            "numero": 1,
            "rep": None,
            "nom_voie": "Rue du Test",
            "code_postal": "00000",
            "code_insee": "00000",
            "nom_commune": "Test",
            "position": {"type": "Point", "coordinates": [2.0, 48.0]},
        }
    },
    "parcelles": {
        "00000000AA0001": {
            "reference_cadastrale": "00000000AA0001",
            "emprise": None,
        }
    },
}


def _write_dataset(tmp_path: Path, dataset) -> Path:
    """Write *dataset* as the JSON file a refresh would read."""
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")
    return path


class TestReadDataset:
    """The committed dataset is hand-edited: its shape is refused, not guessed."""

    def test_the_committed_dataset_holds_the_three_sections(self):
        sections = read_dataset(DATASET_PATH)

        assert set(sections) == {"rnb", "adresse", "parcelle"}
        assert all(rows for rows in sections.values())
        assert sections["parcelle"]["940800000C0051"]["emprise"]["type"] == (
            "MultiPolygon"
        )

    def test_a_missing_file_names_the_path(self, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="absent.json"):
            read_dataset(tmp_path / "absent.json")

    def test_an_invalid_json_is_a_clean_error(self, tmp_path: Path):
        path = tmp_path / "dataset.json"
        path.write_text("{not json", encoding="utf-8")

        with pytest.raises(ReferentielSampleError, match="is not valid JSON"):
            read_dataset(path)

    def test_a_missing_section_is_named(self, tmp_path: Path):
        dataset = {name: {} for name in ("rnb", "adresses", "parcelles")}
        del dataset["adresses"]

        with pytest.raises(ReferentielSampleError, match="no `adresses` object"):
            read_dataset(_write_dataset(tmp_path, dataset))

    def test_a_row_keyed_by_another_identifier_is_refused(self, tmp_path: Path):
        dataset = {name: dict(rows) for name, rows in MINIMAL_DATASET.items()}
        dataset["rnb"] = {
            "RNB0000000001": {
                **MINIMAL_DATASET["rnb"]["RNB0000000001"],
                "rnb_id": "RNB0000000002",
            }
        }

        with pytest.raises(ReferentielSampleError, match="keyed by"):
            read_dataset(_write_dataset(tmp_path, dataset))

    def test_a_building_without_position_is_refused(self, tmp_path: Path):
        dataset = {name: dict(rows) for name, rows in MINIMAL_DATASET.items()}
        row = {**MINIMAL_DATASET["rnb"]["RNB0000000001"]}
        del row["position"]
        dataset["rnb"] = {"RNB0000000001": row}

        with pytest.raises(ReferentielSampleError, match="has no position"):
            read_dataset(_write_dataset(tmp_path, dataset))

    def test_a_building_carries_its_addresses_as_a_list(self, tmp_path: Path):
        dataset = {name: dict(rows) for name, rows in MINIMAL_DATASET.items()}
        dataset["rnb"] = {
            "RNB0000000001": {
                **MINIMAL_DATASET["rnb"]["RNB0000000001"],
                "cle_interop_ban": "00000_0000_00001",
            }
        }

        with pytest.raises(ReferentielSampleError, match="no `cle_interop_ban` list"):
            read_dataset(_write_dataset(tmp_path, dataset))

    def test_an_address_without_its_commune_is_refused(self, tmp_path: Path):
        dataset = {name: dict(rows) for name, rows in MINIMAL_DATASET.items()}
        row = {**MINIMAL_DATASET["adresses"]["00000_0000_00001"]}
        del row["code_insee"]
        dataset["adresses"] = {"00000_0000_00001": row}

        with pytest.raises(ReferentielSampleError, match="no code_insee"):
            read_dataset(_write_dataset(tmp_path, dataset))

    def test_an_address_number_is_an_integer(self, tmp_path: Path):
        dataset = {name: dict(rows) for name, rows in MINIMAL_DATASET.items()}
        dataset["adresses"] = {
            "00000_0000_00001": {
                **MINIMAL_DATASET["adresses"]["00000_0000_00001"],
                "numero": "35 bis",
            }
        }

        with pytest.raises(ReferentielSampleError, match="a number is an integer"):
            read_dataset(_write_dataset(tmp_path, dataset))

    def test_an_address_number_is_not_a_boolean(self, tmp_path: Path):
        """``True`` is an ``int`` for Python, and PostgreSQL would insert it as
        ``1``: a hand edit that swapped the number for a flag is a mistake."""
        dataset = {name: dict(rows) for name, rows in MINIMAL_DATASET.items()}
        dataset["adresses"] = {
            "00000_0000_00001": {
                **MINIMAL_DATASET["adresses"]["00000_0000_00001"],
                "numero": True,
            }
        }

        with pytest.raises(ReferentielSampleError, match="a number is an integer"):
            read_dataset(_write_dataset(tmp_path, dataset))

    def test_a_row_that_is_not_an_object_is_refused(self, tmp_path: Path):
        dataset = {name: dict(rows) for name, rows in MINIMAL_DATASET.items()}
        dataset["parcelles"] = {"00000000AA0001": ["not", "a", "row"]}

        with pytest.raises(ReferentielSampleError, match="is not an object"):
            read_dataset(_write_dataset(tmp_path, dataset))


class _Recorder:
    """Collect the calls a refresh makes, in order, without touching a database."""

    def __init__(self, coverage: dict):
        self.coverage = coverage
        self.calls: list[tuple[str, dict, object]] = []

    def record(self, name: str, result=None, **kwargs):
        self.calls.append((name, kwargs, result))
        return result

    def names(self) -> list[str]:
        return [name for name, _, _ in self.calls]

    def arguments(self, name: str) -> dict:
        return next(kwargs for called, kwargs, _ in self.calls if called == name)


@pytest.fixture
def recorder(monkeypatch):
    """Patch the three steps, and the key file, of ``refresh_sample``."""
    module = referentiel_sample_module
    coverage = {
        "mode": "source",
        "counts": {"rnb": 1, "adresse": 2, "parcelle": 3},
        "artifact": {"file": "sample.dump", "sha256": "ab", "size_bytes": 1},
    }
    calls = _Recorder(coverage)
    keys = _keys()

    monkeypatch.setattr(
        module,
        "export_keys",
        lambda conn, **kwargs: calls.record("export_keys", **kwargs) or keys,
    )
    monkeypatch.setattr(module, "open_connection", lambda url: _StubConnection())
    monkeypatch.setattr(
        module, "read_keys", lambda path: calls.record("read_keys") or keys
    )
    monkeypatch.setattr(
        module,
        "write_keys",
        lambda path, written: calls.record("write_keys", path=path) or path,
    )
    monkeypatch.setattr(
        module,
        "build_sample",
        lambda keys, **kwargs: (
            calls.record("build_sample", keys=keys, **kwargs) or coverage
        ),
    )
    monkeypatch.setattr(
        module,
        "build_fixtures_sample",
        lambda url, **kwargs: (
            calls.record("build_fixtures_sample", url=url, **kwargs) or coverage
        ),
    )
    monkeypatch.setattr(
        module,
        "read_dataset",
        lambda path: (
            calls.record("read_dataset", path=path)
            or {"rnb": {}, "adresse": {}, "parcelle": {}}
        ),
    )
    monkeypatch.setattr(
        module,
        "build_dataset_sample",
        lambda url, dataset, **kwargs: (
            calls.record("build_dataset_sample", url=url, dataset=dataset, **kwargs)
            or coverage
        ),
    )
    monkeypatch.setattr(
        module,
        "load_sample",
        lambda dump, **kwargs: (
            calls.record("load_sample", dump=dump, **kwargs)
            or {"rnb": 1, "adresse": 2, "parcelle": 3}
        ),
    )
    # the environment of a test run: the load guard reads it, and a unit test
    # must not depend on the .env of the machine it runs on
    monkeypatch.setattr(
        module, "get_settings", lambda: SimpleNamespace(environment="local")
    )
    return calls


class TestRefreshSample:
    """The one command: keys, then artifact, then the load if a target is given."""

    def test_a_source_build_exports_the_keys_and_stops_at_the_artifact(
        self, recorder, tmp_path: Path
    ):
        """GIVEN no --load-into
        WHEN a refresh runs on a full source
        THEN the keys are exported and saved, the artifact is built, and
        nothing is loaded."""
        output = tmp_path / "sample.dump"

        outcome = refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            output=output,
        )

        assert recorder.names() == ["export_keys", "write_keys", "build_sample"]
        assert outcome.loaded is None
        assert outcome.keys_path == output.parent / "keys.json"
        assert outcome.coverage_path == output.parent / "coverage.json"
        assert outcome.counts == {"rnb": 1, "adresse": 2, "parcelle": 3}

    def test_a_saved_key_set_skips_the_export(self, recorder, tmp_path: Path):
        """GIVEN --keys keys.json
        WHEN a refresh runs
        THEN the golden database is not read again, and the saved keys are the
        ones the build receives."""
        keys_path = tmp_path / "keys.json"

        outcome = refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            output=tmp_path / "sample.dump",
            keys_path=keys_path,
        )

        assert recorder.names() == ["read_keys", "build_sample"]
        assert recorder.arguments("build_sample")["keys"] == _keys()
        assert outcome.keys_path == keys_path

    def test_a_reused_key_set_warns_that_its_geography_wins(
        self, recorder, tmp_path: Path
    ):
        """GIVEN --keys and a ranking switch
        WHEN a refresh runs
        THEN it says the switch is ignored rather than quietly overlapping it."""
        messages = []

        refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            output=tmp_path / "sample.dump",
            keys_path=tmp_path / "keys.json",
            rank_by=RANK_BY_GEOJSON,
            on_progress=messages.append,
        )

        assert any("ranking options are ignored" in message for message in messages)

    def test_the_load_runs_last_and_verifies_the_artifact(
        self, recorder, tmp_path: Path
    ):
        """GIVEN --load-into
        WHEN a refresh runs
        THEN the load comes after the build and carries the coverage, whose
        SHA-256 it verifies before replacing the tables."""
        output = tmp_path / "sample.dump"

        outcome = refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            load_into_url="postgresql+psycopg://user:pass@db:5432/develop",
            output=output,
        )

        assert recorder.names()[-1] == "load_sample"
        load = recorder.arguments("load_sample")
        assert load["dump"] == output
        assert load["coverage"] == recorder.coverage
        assert outcome.loaded == {"rnb": 1, "adresse": 2, "parcelle": 3}

    def test_the_cap_is_given_to_the_build_in_bytes(self, recorder, tmp_path: Path):
        refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            output=tmp_path / "sample.dump",
            cap_bytes=2048,
        )

        assert recorder.arguments("build_sample")["cap_bytes"] == 2048

    def test_the_fixtures_mode_derives_from_the_application_database(
        self, recorder, tmp_path: Path
    ):
        """GIVEN --from-fixtures
        WHEN a refresh runs without a source
        THEN the rows come from the application database itself (the keys are
        neither exported nor read)."""
        outcome = refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            output=tmp_path / "sample.dump",
            from_fixtures=True,
        )

        assert recorder.names() == ["build_fixtures_sample"]
        assert (
            recorder.arguments("build_fixtures_sample")["url"]
            == "postgresql+psycopg://user:pass@db:5432/develop"
        )
        assert outcome.keys is None
        assert outcome.keys_path is None

    def test_a_source_is_required_without_the_fixtures_mode(self):
        with pytest.raises(ReferentielSampleError, match="--source-url is required"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=Path("sample.dump"),
            )

    def test_the_fixtures_mode_reads_no_key_set(self, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="reads no key set"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=tmp_path / "sample.dump",
                keys_path=tmp_path / "keys.json",
                from_fixtures=True,
            )

    def test_the_dataset_mode_reads_the_committed_file(self, recorder, tmp_path: Path):
        """GIVEN a dataset source
        WHEN a refresh runs without any other source
        THEN the rows are read from that file, and built in the application
        database like every other artifact (no keys are exported or read)."""
        outcome = refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            output=tmp_path / "sample.dump",
            from_dataset=DATASET_PATH,
        )

        assert recorder.names() == ["read_dataset", "build_dataset_sample"]
        assert recorder.arguments("read_dataset")["path"] == DATASET_PATH
        assert (
            recorder.arguments("build_dataset_sample")["url"]
            == "postgresql+psycopg://user:pass@db:5432/develop"
        )
        assert outcome.keys is None
        assert outcome.keys_path is None
        # the build reports through the coverage path of the refresh, and the
        # file it read travels with it
        assert recorder.arguments("build_dataset_sample")["path"] == DATASET_PATH
        assert recorder.arguments("build_dataset_sample")["coverage_path"] == (
            tmp_path / "coverage.json"
        )

    def test_the_two_local_sources_are_exclusive(self, recorder, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="two sources"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=tmp_path / "sample.dump",
                from_fixtures=True,
                from_dataset=DATASET_PATH,
            )

    def test_the_dataset_mode_refuses_a_source(self, recorder, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="its own source"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
                output=tmp_path / "sample.dump",
                from_dataset=DATASET_PATH,
            )

    def test_the_dataset_mode_reads_no_key_set(self, recorder, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="reads no key set"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=tmp_path / "sample.dump",
                keys_path=tmp_path / "keys.json",
                from_dataset=DATASET_PATH,
            )

    @pytest.mark.parametrize(
        "geography",
        [
            {"ops": ("219400801",)},
            {"op_emprise": False},
            {"rank_by": RANK_BY_GEOJSON},
        ],
    )
    def test_the_dataset_mode_has_no_geography_to_rank(
        self, recorder, tmp_path: Path, geography: dict
    ):
        """A dataset is its file, whole: the ranking options of a source sample
        must not be dropped in silence."""
        with pytest.raises(ReferentielSampleError, match="no geography to rank"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=tmp_path / "sample.dump",
                from_dataset=DATASET_PATH,
                **geography,
            )

    def test_the_dataset_mode_refuses_a_filter(self, recorder, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="committed as it stands"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=tmp_path / "sample.dump",
                from_dataset=DATASET_PATH,
                geojson=parse_geojson(
                    {"type": "Polygon", "coordinates": [SQUARE]}, label="test"
                ),
            )

    def test_the_dataset_mode_has_no_geography_to_cap(self, recorder, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="no geography to cap"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=tmp_path / "sample.dump",
                from_dataset=DATASET_PATH,
                cap_bytes=1024,
            )

    @pytest.mark.parametrize(
        "geography",
        [
            {"ops": ("219400801",)},
            {"op_emprise": False},
            {"rank_by": RANK_BY_GEOJSON},
        ],
    )
    def test_the_fixtures_mode_has_no_geography_to_rank(
        self, recorder, tmp_path: Path, geography: dict
    ):
        """The fixtures dataset is derived from the app rows, whole: the
        ranking options of a source sample must not be dropped in silence."""
        with pytest.raises(ReferentielSampleError, match="no geography to rank"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=tmp_path / "sample.dump",
                from_fixtures=True,
                **geography,
            )

        assert recorder.calls == []

    def test_the_fixtures_mode_has_no_geography_to_cap(self, recorder, tmp_path: Path):
        with pytest.raises(ReferentielSampleError, match="no geography to cap"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=tmp_path / "sample.dump",
                from_fixtures=True,
                cap_bytes=1024,
            )

        assert recorder.calls == []

    def test_the_geography_options_reach_the_export(self, recorder, tmp_path: Path):
        """GIVEN --rank-by ops and a list of OPs
        WHEN a refresh exports its keys
        THEN the ranking, the OP list and the emprise switch are the ones the
        export receives."""
        refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            output=tmp_path / "sample.dump",
            rank_by=RANK_BY_OPS,
            ops=("219400801",),
            op_emprise=False,
        )

        export = recorder.arguments("export_keys")
        assert export["rank_by"] == RANK_BY_OPS
        assert export["ops"] == ("219400801",)
        assert export["op_emprise"] is False

    def test_the_geojson_filter_reaches_the_export(self, recorder, tmp_path: Path):
        """GIVEN a drawn filter
        WHEN a refresh exports its keys
        THEN the polygon is what the export receives, and nothing else ranks."""
        refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            output=tmp_path / "sample.dump",
            geojson=_geojson_filter(),
        )

        export = recorder.arguments("export_keys")
        assert export["geojson"] == _geojson_filter()
        assert export["ops"] == ()

    def test_the_fixtures_mode_refuses_a_geojson_filter(self, recorder, tmp_path: Path):
        """The fixtures dataset is derived from the app rows: a drawn area has
        nothing to cut, and a switch that cannot apply is an error."""
        with pytest.raises(ReferentielSampleError, match="does not apply"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                output=tmp_path / "sample.dump",
                from_fixtures=True,
                geojson=_geojson_filter(),
            )

        assert recorder.calls == []

    def test_a_reused_key_set_says_the_filter_is_ignored(
        self, recorder, tmp_path: Path
    ):
        """GIVEN --keys and a filter
        WHEN a refresh runs
        THEN it says the geography of the key set wins, rather than quietly
        building something else than what was asked."""
        messages = []

        refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            output=tmp_path / "sample.dump",
            keys_path=tmp_path / "keys.json",
            geojson=_geojson_filter(),
            on_progress=messages.append,
        )

        assert any("ranking options are ignored" in message for message in messages)

    def test_a_reused_geojson_key_set_is_reused_without_a_warning(
        self, recorder, monkeypatch, tmp_path: Path
    ):
        """GIVEN a key set ranked by a drawn area, and no ranking option
        WHEN a refresh reuses it
        THEN nothing warns: the default ranking is not an option the user gave,
        and "drop --keys" would throw the polygon away."""
        messages = []
        drawn = replace(
            _keys(), areas=(_geojson_rank(),), rank_by=RANK_BY_GEOJSON, ops=()
        )
        monkeypatch.setattr(referentiel_sample_module, "read_keys", lambda path: drawn)

        refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            output=tmp_path / "sample.dump",
            keys_path=tmp_path / "keys.json",
            on_progress=messages.append,
        )

        assert not any("ranking options are ignored" in message for message in messages)

    def test_the_default_ranking_of_an_export_is_the_ops_one(
        self, recorder, tmp_path: Path
    ):
        """GIVEN no ranking
        WHEN the keys are exported
        THEN the export ranks by user rights: the default is resolved in the
        service, not left to the caller."""
        refresh_sample(
            keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            output=tmp_path / "sample.dump",
        )

        assert recorder.arguments("export_keys")["rank_by"] == RANK_BY_OPS

    def test_a_schema_we_do_not_own_is_refused_before_any_step(self, recorder):
        with pytest.raises(ReferentielSampleError, match=r"referentiel_\*"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
                output=Path("sample.dump"),
                schema="public",
            )

        assert recorder.calls == []

    def test_a_load_into_an_environment_serving_the_full_dataset_is_refused(
        self, recorder, monkeypatch, tmp_path: Path
    ):
        """GIVEN ENVIRONMENT does not run on a sample
        WHEN a refresh names a load target
        THEN nothing is exported, built or loaded."""
        monkeypatch.setattr(
            referentiel_sample_module,
            "get_settings",
            lambda: SimpleNamespace(environment="ademe-production"),
        )

        with pytest.raises(ReferentielSampleError, match="does not run on a sample"):
            refresh_sample(
                keys_from_url="postgresql+psycopg://user:pass@db:5432/develop",
                source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
                output=tmp_path / "sample.dump",
                load_into_url="postgresql+psycopg://user:pass@prod:5432/gis",
            )

        assert recorder.calls == []


class TestCheckSourceOptions:
    """The options a source has nothing to act on, judged in one place."""

    def test_a_source_mode_keeps_every_geography_option(self):
        check_source_options(
            source_url="postgresql+psycopg://user:pass@db:5432/referentiels",
            rank_by=RANK_BY_GEOJSON,
            ops=("219400801",),
            op_emprise=False,
            cap_bytes=1024,
        )

    @pytest.mark.parametrize(
        "options",
        [
            {"from_fixtures": True, "from_dataset": DATASET_PATH},
            {"from_dataset": DATASET_PATH, "source_url": "postgresql://db/x"},
            {"from_fixtures": True, "ops": ("219400801",)},
            {"from_fixtures": True, "op_emprise": False},
            {"from_fixtures": True, "rank_by": RANK_BY_GEOJSON},
            {"from_dataset": DATASET_PATH, "keys_path": Path("keys.json")},
            {"from_fixtures": True, "keys_path": Path("keys.json")},
        ],
    )
    def test_it_refuses_a_combination_a_local_source_cannot_use(self, options: dict):
        with pytest.raises(ReferentielSampleError):
            check_source_options(**options)

    @pytest.mark.parametrize("cap_bytes", [None, DEFAULT_SPARE_CAP_BYTES])
    def test_a_local_source_accepts_no_cap_and_the_default_one(
        self, cap_bytes: int | None
    ):
        """``None`` is "uncapped" everywhere else in the module, and a local
        source is uncapped anyway: only a real cap is a mistake."""
        check_source_options(from_fixtures=True, cap_bytes=cap_bytes)

    def test_a_local_source_refuses_a_real_cap(self):
        with pytest.raises(ReferentielSampleError, match="no geography to cap"):
            check_source_options(from_fixtures=True, cap_bytes=1024)

    def test_a_local_source_refuses_a_cap_the_caller_saw_given(self):
        """The command knows ``--cap-mb`` was typed even at the default value,
        where the bytes alone look like no option at all."""
        with pytest.raises(ReferentielSampleError, match="no geography to cap"):
            check_source_options(
                from_dataset=DATASET_PATH,
                cap_bytes=DEFAULT_SPARE_CAP_BYTES,
                cap_given=True,
            )

    def test_the_default_ranking_can_be_asked_for_by_name(self):
        """``--rank-by ops`` names the default: the mode cannot get it wrong."""
        check_source_options(from_dataset=DATASET_PATH, rank_by=RANK_BY_OPS)


class TestLoadAnnouncement:
    """A load says which database it is about to replace, before it does."""

    def test_the_target_is_named_before_anything_is_restored(
        self, monkeypatch, tmp_path: Path
    ):
        messages: list[str] = []
        steps: list[str] = []
        monkeypatch.setattr(
            referentiel_sample_module, "open_connection", lambda url: _StubConnection()
        )
        monkeypatch.setattr(
            referentiel_sample_module,
            "verify_artifact",
            lambda dump, coverage: steps.append("verify"),
        )
        monkeypatch.setattr(
            referentiel_sample_module,
            "restore_dump",
            lambda *arguments, **kwargs: steps.append("restore"),
        )
        monkeypatch.setattr(
            referentiel_sample_module,
            "_refuse_an_empty_artifact",
            lambda conn, schema: None,
        )
        monkeypatch.setattr(
            referentiel_sample_module,
            "promote_shadow",
            lambda conn, **kwargs: {"rnb": 1, "adresse": 2, "parcelle": 3},
        )

        load_sample(
            tmp_path / "sample.dump",
            database_url="postgresql+psycopg://user:secret@db:5432/gis",
            coverage={"artifact": {"sha256": "ab"}},
            on_progress=messages.append,
        )

        assert messages[0] == (
            f"Replacing public.referentiel_* of db/gis with {tmp_path / 'sample.dump'}"
        )
        assert steps == ["verify", "restore"]


class TestArtifactVerification:
    """The only guard between a wrong file and a replaced dataset."""

    def test_a_checksum_mismatch_is_refused(self, tmp_path: Path):
        artifact = tmp_path / "sample.dump"
        artifact.write_bytes(b"not that artifact")
        coverage = {
            "artifact": {"file": "sample.dump", "sha256": "0" * 64},
        }

        with pytest.raises(ReferentielSampleError, match="does not match the SHA-256"):
            verify_artifact(artifact, coverage)

    def test_a_coverage_without_checksum_cannot_vouch_for_anything(
        self, tmp_path: Path
    ):
        """A hand-edited coverage must not turn the verification off."""
        artifact = tmp_path / "sample.dump"
        artifact.write_bytes(b"anything")

        with pytest.raises(ReferentielSampleError, match="describes no SHA-256"):
            verify_artifact(artifact, {"artifact": {"file": "sample.dump"}})

    def test_read_coverage_refuses_a_file_that_describes_no_artifact(
        self, tmp_path: Path
    ):
        path = tmp_path / "coverage.json"
        path.write_text(json.dumps({"mode": "fixtures"}), encoding="utf-8")

        with pytest.raises(ReferentielSampleError, match="is not a coverage file"):
            read_coverage(path)

    def test_read_coverage_refuses_a_coverage_without_checksum(self, tmp_path: Path):
        path = tmp_path / "coverage.json"
        path.write_text(
            json.dumps({"artifact": {"file": "sample.dump"}}), encoding="utf-8"
        )

        with pytest.raises(ReferentielSampleError, match="describes no SHA-256"):
            read_coverage(path)

    def test_read_coverage_accepts_what_a_build_writes(self, tmp_path: Path):
        artifact = Artifact(path=tmp_path / "sample.dump", size_bytes=1, sha256="ab")
        coverage = coverage_payload(
            mode="fixtures",
            keys=None,
            plan=None,
            layout=None,
            artifact=artifact,
            counts={"rnb": 1},
        )
        path = tmp_path / "coverage.json"
        path.write_text(json.dumps(coverage), encoding="utf-8")

        assert read_coverage(path)["artifact"]["sha256"] == "ab"
