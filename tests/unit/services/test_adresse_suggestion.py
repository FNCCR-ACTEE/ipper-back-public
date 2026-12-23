"""Unit tests for the address suggestions service."""

import logging
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from geoalchemy2.shape import from_shape
import pytest
from shapely.geometry import (
    Point as ShapelyPoint,
    shape as shapely_shape,
)
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from app.exceptions.referentiel import (
    AdresseSuggestionEmpriseTooLargeError,
    AdresseSuggestionInvalidEmpriseError,
    AdresseSuggestionNoGeometryError,
    AdresseSuggestionParcelleNoGeometryError,
    AdresseSuggestionParcelleNotFoundError,
    AdresseSuggestionRnbNotFoundError,
    MultipleFamiliesError,
    ReferentielUnavailableError,
    SingleFamilyRequiredError,
)
from app.schemas.referentiel import (
    DEFAULT_SUGGESTIONS_LIMIT,
    RNB_IN_POLYGON_AREA_RATIO,
    AdresseSuggestionQueryParams,
)
from app.services import adresse_suggestion as adresse_suggestion_service
from app.services.adresse_suggestion import suggest_adresses
from app.services.referentiel import ParcelleEmprisesResult


# --- Geometry helpers ---------------------------------------------------------

#: Small 0.0005° square (~50 m) used as a building footprint.
_SQUARE = {
    "type": "MultiPolygon",
    "coordinates": [
        [
            [
                [2.4359, 48.8484],
                [2.4364, 48.8484],
                [2.4364, 48.8488],
                [2.4359, 48.8488],
                [2.4359, 48.8484],
            ]
        ]
    ],
}

#: A ~15 km wide box: above the 5 km extent guard.
_HUGE_SQUARE = {
    "type": "MultiPolygon",
    "coordinates": [
        [
            [
                [2.3, 48.8],
                [2.5, 48.8],
                [2.5, 48.95],
                [2.3, 48.95],
                [2.3, 48.8],
            ]
        ]
    ],
}


#: A self-intersecting ring ("bow tie"): shapely builds it, PostGIS refuses it.
_BOW_TIE = {
    "type": "MultiPolygon",
    "coordinates": [
        [
            [
                [2.4359, 48.8484],
                [2.4364, 48.8488],
                [2.4364, 48.8484],
                [2.4359, 48.8488],
                [2.4359, 48.8484],
            ]
        ]
    ],
}

#: A ring with only two points: shapely refuses to build a linearring.
_TWO_POINT_RING = {
    "type": "MultiPolygon",
    "coordinates": [[[[2.4359, 48.8484], [2.4364, 48.8488]]]],
}

#: A valid polygon part mixed with an empty one: shapely raises IndexError.
_EMPTY_PART = {
    "type": "MultiPolygon",
    "coordinates": [
        [],
        [
            [
                [2.4359, 48.8484],
                [2.4364, 48.8484],
                [2.4364, 48.8488],
                [2.4359, 48.8484],
            ]
        ],
    ],
}


def _square_of_side(size_km: float) -> dict:
    """A square emprise of *size_km* per side, near Vincennes (WGS84)."""
    latitude = 48.8485
    half_lat = (size_km * 1000 / 2) / 110574
    half_lon = (size_km * 1000 / 2) / (111320 * math.cos(math.radians(latitude)))
    west, east = 2.436 - half_lon, 2.436 + half_lon
    south, north = latitude - half_lat, latitude + half_lat
    return {
        "type": "MultiPolygon",
        "coordinates": [
            [
                [
                    [west, south],
                    [east, south],
                    [east, north],
                    [west, north],
                    [west, south],
                ]
            ]
        ],
    }


def _shape(geojson: dict) -> BaseGeometry:
    return shapely_shape(
        {"type": geojson["type"], "coordinates": geojson["coordinates"]}
    )


def _adresse_row(**overrides) -> dict:
    """One ``linked_addresses`` / ``addresses_around`` row."""
    row = {
        "cle_interop_ban": "94080_3565_00146",
        "numero": 146,
        "rep": None,
        "nom_voie": "Rue de Fontenay",
        "code_postal": "94300",
        "code_insee": "94080",
        "nom_commune": "Vincennes",
        "nom_ld": None,
        "lon": 2.435985,
        "lat": 48.848455,
        "distance_m": 1.59,
    }
    row.update(overrides)
    return row


def _rnb_row(rnb_id: str, **overrides) -> dict:
    """One ``/rnb`` table row."""
    row = {
        "rnb_id": rnb_id,
        "position": {"type": "Point", "coordinates": [2.4361, 48.8487]},
        "emprise": _SQUARE,
        "cle_interop_ban": ["94080_3565_00146"],
    }
    row.update(overrides)
    return row


def _rnb_for_emprise_row(rnb_id: str) -> dict:
    """One ``rnbs_for_emprise`` row."""
    return {
        "rnb_id": rnb_id,
        "cle_interop_ban": ["94080_3565_00146"],
        "lon": 2.4361,
        "lat": 48.8487,
    }


# --- Fixtures -----------------------------------------------------------------


@pytest.fixture
def gateway(monkeypatch):
    """Patch every referentiels gateway call of the service."""
    mocks = SimpleNamespace(
        rnb_data=AsyncMock(return_value=[]),
        linked_addresses=AsyncMock(return_value=[]),
        addresses_around=AsyncMock(return_value=[]),
        rnbs_for_emprise=AsyncMock(return_value=[]),
        parcelles=AsyncMock(return_value=ParcelleEmprisesResult({}, set(), set())),
    )
    monkeypatch.setattr(adresse_suggestion_service, "fetch_rnb_data", mocks.rnb_data)
    monkeypatch.setattr(
        adresse_suggestion_service, "fetch_linked_addresses", mocks.linked_addresses
    )
    monkeypatch.setattr(
        adresse_suggestion_service, "fetch_addresses_around", mocks.addresses_around
    )
    monkeypatch.setattr(
        adresse_suggestion_service, "fetch_rnbs_for_emprise", mocks.rnbs_for_emprise
    )
    monkeypatch.setattr(
        adresse_suggestion_service, "fetch_parcelles_emprises_batch", mocks.parcelles
    )
    return mocks


# --- Input families -----------------------------------------------------------


class TestInputFamilies:
    """At least one family, and exactly one, is required."""

    async def test_no_input_is_rejected_before_any_call(self, gateway):
        with pytest.raises(SingleFamilyRequiredError) as exc_info:
            await suggest_adresses(AdresseSuggestionQueryParams())

        assert exc_info.value.families == ["rnbId", "reference", "emprise"]
        assert "rnbId, reference, emprise" in str(exc_info.value)
        gateway.rnb_data.assert_not_awaited()
        gateway.linked_addresses.assert_not_awaited()

    async def test_several_families_are_rejected_before_any_call(self, gateway):
        params = AdresseSuggestionQueryParams(
            rnb_id=["RNB_A"], reference=["940800000B0257"]
        )

        with pytest.raises(MultipleFamiliesError) as exc_info:
            await suggest_adresses(params)

        assert exc_info.value.families == ["rnbId", "reference"]
        assert "rnbId" in str(exc_info.value)
        assert "reference" in str(exc_info.value)
        gateway.rnb_data.assert_not_awaited()
        gateway.parcelles.assert_not_awaited()


# --- Family A: rnbId ----------------------------------------------------------


class TestSuggestFromRnbIds:
    """The ``rnbId`` family uses the provided buildings as query geometry."""

    async def test_builds_the_union_of_emprises_and_positions(self, gateway):
        gateway.rnb_data.return_value = [
            _rnb_row("RNB_A"),
            # No emprise: the position is the fallback geometry.
            _rnb_row(
                "RNB_B",
                emprise=None,
                position={"type": "Point", "coordinates": [2.45, 48.86]},
            ),
        ]

        await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A", "RNB_B"]))

        expected = unary_union([_shape(_SQUARE), ShapelyPoint(2.45, 48.86)])
        called_geom = gateway.linked_addresses.await_args.kwargs["geom"]
        assert called_geom.equals(expected)
        assert gateway.linked_addresses.await_args.kwargs["rnb_ids"] == [
            "RNB_A",
            "RNB_B",
        ]
        assert gateway.addresses_around.await_args.kwargs["geom"].equals(expected)
        # No RNB discovery for this family.
        gateway.rnbs_for_emprise.assert_not_awaited()

    async def test_returns_both_types_sorted_and_counted(self, gateway):
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(
                rnb_id="RNB_A", cle_interop_ban="94080_3565_00150", distance_m=4.8
            ),
            _adresse_row(
                rnb_id="RNB_A", cle_interop_ban="94080_3565_00146", distance_m=1.59
            ),
        ]
        gateway.addresses_around.return_value = [
            _adresse_row(cle_interop_ban="94080_3565_00134", distance_m=3.9),
            _adresse_row(cle_interop_ban="94080_3565_00152", distance_m=13.8),
        ]

        result = await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A"]))

        assert result.total == 4
        assert result.rattachee_rnb_total == 2
        assert result.proximite_parcelle_total == 2
        assert [
            (item.type, item.adresse.cle_interop_ban, item.rnb_id)
            for item in result.items
        ] == [
            ("rattachee_rnb", "94080_3565_00146", "RNB_A"),
            ("rattachee_rnb", "94080_3565_00150", "RNB_A"),
            ("proximite_parcelle", "94080_3565_00134", None),
            ("proximite_parcelle", "94080_3565_00152", None),
        ]

    async def test_rattachee_rnb_comes_first_whatever_the_distance(self, gateway):
        """The type ordering wins over the distance: the buildings' addresses
        are the ones the user declared, they must lead the list."""
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_RNB", distance_m=40.0),
        ]
        gateway.addresses_around.return_value = [
            _adresse_row(cle_interop_ban="BAN_NEAR", distance_m=0.0),
        ]

        result = await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A"]))

        assert [item.adresse.cle_interop_ban for item in result.items] == [
            "BAN_RNB",
            "BAN_NEAR",
        ]

    async def test_nearby_rows_never_carry_an_rnb_id(self, gateway):
        """A ``proximite_parcelle`` address is not attached to a building, even
        if the RPC row happens to expose a ``rnb_id`` column."""
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]
        gateway.addresses_around.return_value = [
            _adresse_row(cle_interop_ban="BAN_NEAR", rnb_id="RNB_A"),
        ]

        result = await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A"]))

        assert [item.rnb_id for item in result.items] == [None]

    async def test_an_excluded_key_returned_upstream_is_not_duplicated(self, gateway):
        """The types stay complementary even if the nearby RPC ignores
        ``p_exclude_keys``: the address is suggested once, as attached to the
        RNB building (the informative one)."""
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_SAME"),
        ]
        gateway.addresses_around.return_value = [
            _adresse_row(cle_interop_ban="BAN_SAME", distance_m=0.5),
            _adresse_row(cle_interop_ban="BAN_OTHER", distance_m=1.5),
        ]

        result = await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A"]))

        assert [
            (item.type, item.adresse.cle_interop_ban, item.rnb_id)
            for item in result.items
        ] == [
            ("rattachee_rnb", "BAN_SAME", "RNB_A"),
            ("proximite_parcelle", "BAN_OTHER", None),
        ]
        assert (result.total, result.rattachee_rnb_total) == (2, 1)
        assert result.proximite_parcelle_total == 1

    async def test_a_filtered_duplicate_does_not_waste_the_nearby_budget(self, gateway):
        """The duplicate dropped by the filter must not cost a slot: the
        closest usable nearby address still fills the remaining budget."""
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_SAME"),
        ]
        gateway.addresses_around.return_value = [
            _adresse_row(cle_interop_ban="BAN_SAME", distance_m=0.5),
            _adresse_row(cle_interop_ban="BAN_CLOSE", distance_m=1.0),
            _adresse_row(cle_interop_ban="BAN_FAR", distance_m=9.0),
        ]

        result = await suggest_adresses(
            AdresseSuggestionQueryParams(rnb_id=["RNB_A"], limit=2)
        )

        assert [item.adresse.cle_interop_ban for item in result.items] == [
            "BAN_SAME",
            "BAN_CLOSE",
        ]
        assert (result.total, result.proximite_parcelle_total) == (2, 1)

    async def test_nearby_search_excludes_every_rattachee_rnb_key(self, gateway):
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="94080_3565_00146"),
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="94080_3565_00150"),
        ]

        await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A"]))

        assert gateway.addresses_around.await_args.kwargs["exclude_keys"] == [
            "94080_3565_00146",
            "94080_3565_00150",
        ]

    async def test_nearby_search_fills_the_remaining_budget(self, gateway):
        """``limit`` is global: the nearby call only asks for what is left."""
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_RNB_1"),
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_RNB_2"),
        ]

        await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A"], limit=5))

        assert gateway.addresses_around.await_args.kwargs["limit"] == 3

    async def test_rattachee_rnb_addresses_are_never_dropped_by_the_limit(
        self, gateway
    ):
        """All the building addresses are returned, even beyond ``limit``; the
        nearby search is then not worth a call."""
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_1", distance_m=1.0),
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_2", distance_m=2.0),
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_3", distance_m=3.0),
        ]

        result = await suggest_adresses(
            AdresseSuggestionQueryParams(rnb_id=["RNB_A"], limit=1)
        )

        assert [item.adresse.cle_interop_ban for item in result.items] == [
            "BAN_1",
            "BAN_2",
            "BAN_3",
        ]
        assert result.rattachee_rnb_total == 3
        assert result.proximite_parcelle_total == 0
        gateway.addresses_around.assert_not_awaited()

    async def test_limit_reached_exactly_by_the_rattachee_rnb_addresses(self, gateway):
        """``limit`` reached: no nearby address at all, and no upstream call."""
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_1", distance_m=1.0),
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_2", distance_m=2.0),
        ]

        result = await suggest_adresses(
            AdresseSuggestionQueryParams(rnb_id=["RNB_A"], limit=2)
        )

        assert result.total == 2
        assert result.proximite_parcelle_total == 0
        gateway.addresses_around.assert_not_awaited()

    async def test_unknown_rnb_id_is_rejected(self, gateway):
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]

        with pytest.raises(AdresseSuggestionRnbNotFoundError) as exc_info:
            await suggest_adresses(
                AdresseSuggestionQueryParams(rnb_id=["RNB_A", "RNB_UNKNOWN"])
            )

        assert "RNB_UNKNOWN" in str(exc_info.value)
        gateway.linked_addresses.assert_not_awaited()
        gateway.addresses_around.assert_not_awaited()

    async def test_unknown_rnb_ids_are_all_listed(self, gateway):
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]

        with pytest.raises(AdresseSuggestionRnbNotFoundError) as exc_info:
            await suggest_adresses(
                AdresseSuggestionQueryParams(
                    rnb_id=["RNB_Z", "RNB_A", "RNB_Z", "RNB_Y"]
                )
            )

        assert "RNB_Y, RNB_Z" in exc_info.value.message

    async def test_duplicate_ids_are_queried_once_and_ordered(self, gateway):
        gateway.rnb_data.return_value = [_rnb_row("RNB_B"), _rnb_row("RNB_A")]

        await suggest_adresses(
            AdresseSuggestionQueryParams(rnb_id=["RNB_B", "RNB_A", "RNB_B"])
        )

        assert gateway.rnb_data.await_args.kwargs["rnb_ids"] == ["RNB_B", "RNB_A"]
        assert gateway.linked_addresses.await_args.kwargs["rnb_ids"] == [
            "RNB_A",
            "RNB_B",
        ]

    async def test_a_rnb_without_address_yields_no_suggestion(self, gateway):
        """A RNB known but without address: no suggestion, no geometry issue."""
        gateway.rnb_data.return_value = [_rnb_row("RNB_A")]

        result = await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A"]))

        assert result.items == []
        assert result.total == 0

    async def test_rnb_without_geometry_is_skipped(self, gateway):
        gateway.rnb_data.return_value = [
            _rnb_row("RNB_A"),
            _rnb_row("RNB_B", emprise=None, position=None),
        ]

        await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A", "RNB_B"]))

        assert gateway.linked_addresses.await_args.kwargs["geom"].equals(
            _shape(_SQUARE)
        )

    async def test_extent_guard_applies_to_the_rnb_union(self, gateway):
        gateway.rnb_data.return_value = [_rnb_row("RNB_A", emprise=_HUGE_SQUARE)]

        with pytest.raises(AdresseSuggestionEmpriseTooLargeError):
            await suggest_adresses(AdresseSuggestionQueryParams(rnb_id=["RNB_A"]))

        gateway.linked_addresses.assert_not_awaited()
        gateway.addresses_around.assert_not_awaited()


# --- Family B: reference (parcelles) ------------------------------------------


class TestSuggestFromReferences:
    """The ``reference`` family discovers the RNB inside the parcelle union."""

    @staticmethod
    def _parcelle_result(*references: str) -> ParcelleEmprisesResult:
        emprises = {reference: from_shape(_shape(_SQUARE)) for reference in references}
        return ParcelleEmprisesResult(emprises, set(references), set())

    async def test_uses_the_union_of_parcelles_everywhere(self, gateway):
        gateway.parcelles.return_value = self._parcelle_result(
            "940800000B0257", "940800000B0258"
        )
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]

        await suggest_adresses(
            AdresseSuggestionQueryParams(reference=["940800000B0257", "940800000B0258"])
        )

        expected = _shape(_SQUARE)
        assert gateway.rnbs_for_emprise.await_args.kwargs["geom"].equals(expected)
        assert (
            gateway.rnbs_for_emprise.await_args.kwargs["ratio"]
            == RNB_IN_POLYGON_AREA_RATIO
        )
        assert gateway.linked_addresses.await_args.kwargs["rnb_ids"] == ["RNB_A"]
        assert gateway.linked_addresses.await_args.kwargs["geom"].equals(expected)
        assert gateway.addresses_around.await_args.kwargs["geom"].equals(expected)

    async def test_unknown_reference_is_rejected(self, gateway):
        gateway.parcelles.return_value = self._parcelle_result("940800000B0257")

        with pytest.raises(AdresseSuggestionParcelleNotFoundError) as exc_info:
            await suggest_adresses(
                AdresseSuggestionQueryParams(
                    reference=["940800000B0257", "940800000B9999"]
                )
            )

        assert "940800000B9999" in str(exc_info.value)
        gateway.rnbs_for_emprise.assert_not_awaited()

    async def test_known_parcelles_without_emprise_raise_a_dedicated_400(self, gateway):
        gateway.parcelles.return_value = ParcelleEmprisesResult(
            {}, {"940800000B0257"}, set()
        )

        with pytest.raises(AdresseSuggestionParcelleNoGeometryError) as exc_info:
            await suggest_adresses(
                AdresseSuggestionQueryParams(reference=["940800000B0257"])
            )

        assert "940800000B0257" in exc_info.value.message
        gateway.rnbs_for_emprise.assert_not_awaited()

    async def test_no_rnb_inside_the_union_returns_no_rattachee_rnb(self, gateway):
        """``fetch_linked_addresses`` short-circuits on an empty id list."""
        gateway.parcelles.return_value = self._parcelle_result("940800000B0257")
        gateway.rnbs_for_emprise.return_value = []
        gateway.addresses_around.return_value = [
            _adresse_row(cle_interop_ban="94080_3565_00134", distance_m=3.9)
        ]

        result = await suggest_adresses(
            AdresseSuggestionQueryParams(reference=["940800000B0257"])
        )

        assert gateway.linked_addresses.await_args.kwargs["rnb_ids"] == []
        assert result.rattachee_rnb_total == 0
        assert result.proximite_parcelle_total == 1

    async def test_known_parcelle_without_emprise_is_skipped_with_a_log(
        self, gateway, caplog
    ):
        gateway.parcelles.return_value = ParcelleEmprisesResult(
            {"940800000B0257": from_shape(_shape(_SQUARE))},
            {"940800000B0257", "940800000B0258"},
            set(),
        )
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]

        await suggest_adresses(
            AdresseSuggestionQueryParams(reference=["940800000B0257", "940800000B0258"])
        )

        assert "940800000B0258" in caplog.text
        assert gateway.linked_addresses.await_args.kwargs["geom"].equals(
            _shape(_SQUARE)
        )

    async def test_extent_guard_runs_before_the_rpc_calls(self, gateway):
        gateway.parcelles.return_value = ParcelleEmprisesResult(
            {"940800000B0257": from_shape(_shape(_HUGE_SQUARE))},
            {"940800000B0257"},
            set(),
        )

        with pytest.raises(AdresseSuggestionEmpriseTooLargeError):
            await suggest_adresses(
                AdresseSuggestionQueryParams(reference=["940800000B0257"])
            )

        gateway.rnbs_for_emprise.assert_not_awaited()


# --- Family C: emprise --------------------------------------------------------


class TestSuggestFromEmprise:
    """The ``emprise`` family queries exactly the provided MultiPolygon."""

    async def test_uses_the_provided_emprise(self, gateway):
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]
        gateway.linked_addresses.return_value = [_adresse_row()]
        gateway.addresses_around.return_value = [
            _adresse_row(cle_interop_ban="94080_3565_00134", distance_m=3.9)
        ]

        result = await suggest_adresses(
            AdresseSuggestionQueryParams(emprise=_SQUARE, rayon_m=200, limit=10)
        )

        assert gateway.rnbs_for_emprise.await_args.kwargs["geom"].equals(
            _shape(_SQUARE)
        )
        assert gateway.addresses_around.await_args.kwargs["rayon_m"] == 200
        # Global budget of 10 minus the one address attached to the RNB.
        assert gateway.addresses_around.await_args.kwargs["limit"] == 9
        assert result.rattachee_rnb_total == 1
        assert result.proximite_parcelle_total == 1

    async def test_default_limit_is_a_global_budget(self, gateway):
        """Without an explicit ``limit``, the nearby search gets the default
        budget minus the RNB-attached addresses."""
        gateway.linked_addresses.return_value = [_adresse_row()]

        await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        assert (
            gateway.addresses_around.await_args.kwargs["limit"]
            == DEFAULT_SUGGESTIONS_LIMIT - 1
        )

    @pytest.mark.parametrize(
        "emprise",
        [
            _TWO_POINT_RING,
            _BOW_TIE,
            _EMPTY_PART,
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [
                        [
                            [2.4359, 48.8484],
                            [float("nan"), 48.8484],
                            [2.4364, 48.8488],
                            [2.4359, 48.8484],
                        ]
                    ]
                ],
            },
            {
                "type": "MultiPolygon",
                "coordinates": [
                    [
                        [
                            [2.4359, 48.8484],
                            [2.4364, 48.8484],
                            [2.4364, 100.0],
                            [2.4359, 48.8484],
                        ]
                    ]
                ],
            },
        ],
    )
    async def test_malformed_emprise_is_a_400(self, gateway, emprise):
        """A degenerate/invalid emprise is a client error, never a 500/502."""
        with pytest.raises(AdresseSuggestionInvalidEmpriseError) as exc_info:
            await suggest_adresses(AdresseSuggestionQueryParams(emprise=emprise))

        assert exc_info.value.status_code == 400
        gateway.rnbs_for_emprise.assert_not_awaited()
        gateway.addresses_around.assert_not_awaited()

    async def test_emprise_with_distant_parts_exceeds_the_extent_budget(self, gateway):
        distant = {
            "type": "MultiPolygon",
            "coordinates": [
                _square_of_side(1)["coordinates"][0],
                _square_of_side(1)["coordinates"][0],
            ],
        }
        # Second part ~6 km east of the first.
        shift = 6000 / (111320 * math.cos(math.radians(48.8485)))
        for point in distant["coordinates"][1][0]:
            point[0] += shift

        with pytest.raises(AdresseSuggestionEmpriseTooLargeError):
            await suggest_adresses(AdresseSuggestionQueryParams(emprise=distant))

        gateway.rnbs_for_emprise.assert_not_awaited()

    async def test_emprise_just_below_the_extent_budget_is_accepted(self, gateway):
        await suggest_adresses(
            AdresseSuggestionQueryParams(emprise=_square_of_side(3.4))
        )

        gateway.rnbs_for_emprise.assert_awaited_once()

    async def test_emprise_just_above_the_extent_budget_is_rejected(self, gateway):
        """The budget is a bbox *diagonal*: ~3.5 km per side, not 5 km."""
        with pytest.raises(AdresseSuggestionEmpriseTooLargeError) as exc_info:
            await suggest_adresses(
                AdresseSuggestionQueryParams(emprise=_square_of_side(3.6))
            )

        assert "5000" in str(exc_info.value)
        gateway.rnbs_for_emprise.assert_not_awaited()
        gateway.linked_addresses.assert_not_awaited()

    async def test_too_large_emprise_is_rejected(self, gateway):
        with pytest.raises(AdresseSuggestionEmpriseTooLargeError) as exc_info:
            await suggest_adresses(AdresseSuggestionQueryParams(emprise=_HUGE_SQUARE))

        assert "5000" in str(exc_info.value)
        gateway.rnbs_for_emprise.assert_not_awaited()
        gateway.linked_addresses.assert_not_awaited()

    async def test_empty_emprise_is_rejected(self, gateway):
        empty = {"type": "MultiPolygon", "coordinates": []}

        with pytest.raises(AdresseSuggestionNoGeometryError):
            await suggest_adresses(AdresseSuggestionQueryParams(emprise=empty))

        gateway.rnbs_for_emprise.assert_not_awaited()

    async def test_multi_part_emprise_is_accepted(self, gateway):
        multi = {
            "type": "MultiPolygon",
            "coordinates": [
                _SQUARE["coordinates"][0],
                [
                    [
                        [2.4380, 48.8484],
                        [2.4384, 48.8484],
                        [2.4384, 48.8488],
                        [2.4380, 48.8488],
                        [2.4380, 48.8484],
                    ]
                ],
            ],
        }

        await suggest_adresses(AdresseSuggestionQueryParams(emprise=multi))

        assert gateway.rnbs_for_emprise.await_args.kwargs["geom"].equals(_shape(multi))


# --- Row mapping --------------------------------------------------------------


class TestRowMapping:
    """Rows are mapped to suggestions, unusable ones are dropped."""

    async def test_maps_every_address_field(self, gateway):
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(
                cle_interop_ban="94080_3565_00146_d",
                numero=146,
                rep="A",
                nom_ld="Les Sablons",
                distance_m=0.0,
            )
        ]

        result = await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        adresse = result.items[0].adresse
        assert adresse.cle_interop_ban == "94080_3565_00146_d"
        assert adresse.numero == 146
        assert adresse.rep == "A"
        assert adresse.nom_lieu_dit == "Les Sablons"
        assert adresse.nom_voie == "Rue de Fontenay"
        assert adresse.code_postal == "94300"
        assert adresse.code_insee == "94080"
        assert adresse.nom_commune == "Vincennes"
        assert adresse.position.coordinates == [2.435985, 48.848455]
        assert result.items[0].distance_m == 0.0

    @pytest.mark.parametrize(
        "overrides",
        [
            {"numero": None},
            {"nom_voie": None},
            {"lon": None},
            {"lat": None},
            {"distance_m": None},
        ],
    )
    async def test_skips_rows_that_cannot_be_displayed(
        self, gateway, overrides, caplog
    ):
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(cle_interop_ban="BAN_BROKEN", **overrides),
            _adresse_row(cle_interop_ban="BAN_OK"),
        ]

        result = await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        assert [item.adresse.cle_interop_ban for item in result.items] == ["BAN_OK"]
        assert "Suggestion ignorée" in caplog.text

    async def test_deduplicates_addresses_shared_by_several_rnbs(self, gateway):
        gateway.rnbs_for_emprise.return_value = [
            _rnb_for_emprise_row("RNB_Z"),
            _rnb_for_emprise_row("RNB_A"),
        ]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_Z", distance_m=0.4),
            _adresse_row(rnb_id="RNB_A", distance_m=0.4),
            _adresse_row(rnb_id="RNB_Z", cle_interop_ban="BAN_OTHER", distance_m=2.0),
        ]

        result = await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        # Same distance: the smallest rnbId wins.
        assert [
            (item.adresse.cle_interop_ban, item.rnb_id) for item in result.items
        ] == [
            ("94080_3565_00146", "RNB_A"),
            ("BAN_OTHER", "RNB_Z"),
        ]
        assert result.rattachee_rnb_total == 2

    async def test_deduplication_prefers_the_closest_rnb(self, gateway):
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_Z", distance_m=10.0),
            _adresse_row(rnb_id="RNB_A", distance_m=0.5),
        ]

        result = await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        assert [(item.rnb_id, item.distance_m) for item in result.items] == [
            ("RNB_A", 0.5)
        ]

    async def test_limit_bounds_the_whole_response(self, gateway):
        """The nearby addresses only complete up to the global ``limit``."""
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(cle_interop_ban="BAN_RNB_1", distance_m=1.0),
            _adresse_row(cle_interop_ban="BAN_RNB_2", distance_m=2.0),
        ]
        gateway.addresses_around.return_value = [
            _adresse_row(cle_interop_ban="BAN_NEAR_1", distance_m=3.0),
            _adresse_row(cle_interop_ban="BAN_NEAR_2", distance_m=4.0),
        ]

        result = await suggest_adresses(
            AdresseSuggestionQueryParams(emprise=_SQUARE, limit=3)
        )

        assert [item.adresse.cle_interop_ban for item in result.items] == [
            "BAN_RNB_1",
            "BAN_RNB_2",
            "BAN_NEAR_1",
        ]
        assert gateway.addresses_around.await_args.kwargs["limit"] == 1
        assert (
            result.total,
            result.rattachee_rnb_total,
            result.proximite_parcelle_total,
        ) == (3, 2, 1)

    async def test_nearby_ties_are_broken_by_ban_key(self, gateway):
        gateway.addresses_around.return_value = [
            _adresse_row(cle_interop_ban="BAN_B", distance_m=5.0),
            _adresse_row(cle_interop_ban="BAN_A", distance_m=5.0),
            _adresse_row(cle_interop_ban="BAN_C", distance_m=1.0),
        ]

        result = await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        assert [item.adresse.cle_interop_ban for item in result.items] == [
            "BAN_C",
            "BAN_A",
            "BAN_B",
        ]

    async def test_unknown_extra_row_fields_are_ignored(self, gateway):
        """Extra columns (an added referentiel column) must not break it."""
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]
        gateway.linked_addresses.return_value = [_adresse_row(extra_column=uuid4())]

        result = await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        assert result.rattachee_rnb_total == 1


# --- Nearby search resilience -------------------------------------------------


class TestNearbySearchFailureIsTolerated:
    """A failing nearby search shortens the answer, it does not fail it.

    The addresses linked to the RNB buildings come from another query
    (``linked_addresses``) and are already known when the nearby search runs:
    losing them to a 503 from the referentiel tables is not an option.
    """

    async def test_nearby_failure_keeps_the_rattachee_rnb_addresses(
        self, gateway, caplog
    ):
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_RNB", distance_m=0.0)
        ]
        gateway.addresses_around.side_effect = ReferentielUnavailableError(
            "addresses_around"
        )

        result = await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        assert [item.adresse.cle_interop_ban for item in result.items] == ["BAN_RNB"]
        assert (result.total, result.rattachee_rnb_total) == (1, 1)
        assert result.proximite_parcelle_total == 0

    async def test_nearby_failure_is_logged_with_its_cause(self, gateway, caplog):
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]
        gateway.linked_addresses.return_value = [
            _adresse_row(rnb_id="RNB_A", cle_interop_ban="BAN_RNB", distance_m=0.0)
        ]
        gateway.addresses_around.side_effect = ReferentielUnavailableError(
            "addresses_around"
        )

        with caplog.at_level(logging.WARNING):
            await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        assert "proximité indisponible" in caplog.text
        # The cause is kept (``exc_info``): the query is the heavy one.
        assert any(record.exc_info for record in caplog.records)

    async def test_nearby_failure_without_rattachee_rnb_returns_an_empty_answer(
        self, gateway
    ):
        """No building address to fall back on: an empty 200, never a 503."""
        gateway.addresses_around.side_effect = ReferentielUnavailableError(
            "addresses_around"
        )

        result = await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        assert result.items == []
        assert (
            result.total,
            result.rattachee_rnb_total,
            result.proximite_parcelle_total,
        ) == (0, 0, 0)

    async def test_a_failure_of_the_rattachee_rnb_query_still_raises(self, gateway):
        """Only the nearby search is tolerated: the query that carries the
        building addresses is the answer itself."""
        gateway.rnbs_for_emprise.return_value = [_rnb_for_emprise_row("RNB_A")]
        gateway.linked_addresses.side_effect = ReferentielUnavailableError(
            "linked_addresses"
        )

        with pytest.raises(ReferentielUnavailableError):
            await suggest_adresses(AdresseSuggestionQueryParams(emprise=_SQUARE))

        gateway.addresses_around.assert_not_awaited()
