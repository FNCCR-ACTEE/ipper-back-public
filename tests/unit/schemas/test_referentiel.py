"""Unit tests for the referentiel schemas (address suggestions)."""

import json

from geoalchemy2.shape import from_shape
from pydantic import ValidationError
import pytest
from shapely.geometry import Point as ShapelyPoint

from app.enums.adresse_suggestion_type import AdresseSuggestionTypeEnum
from app.models.adresse import Adresse
from app.schemas.adresse import AdresseResponse
from app.schemas.geojson import MultiPolygon, Point
from app.schemas.referentiel import (
    DEFAULT_RAYON_M,
    DEFAULT_SUGGESTIONS_LIMIT,
    EMPRISE_QUERY_EXAMPLE,
    MAX_EMPRISE_EXTENT_M,
    MAX_RAYON_M,
    MAX_REFERENCE_LENGTH,
    MAX_REFERENCES,
    MAX_RNB_IDS,
    MAX_SUGGESTIONS_LIMIT,
    RNB_IN_POLYGON_AREA_RATIO,
    AdresseSuggestionItemResponse,
    AdresseSuggestionListResponse,
    AdresseSuggestionQueryParams,
    RnbItemResponse,
)


_EMPRISE = {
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


class TestSuggestionConstants:
    """The documented contract values must not drift silently."""

    def test_contract_values(self):
        assert DEFAULT_RAYON_M == 100
        assert MAX_RAYON_M == 500
        assert MAX_SUGGESTIONS_LIMIT == 100
        assert DEFAULT_SUGGESTIONS_LIMIT == 10
        assert MAX_EMPRISE_EXTENT_M == 5000
        assert MAX_RNB_IDS == 50
        assert MAX_REFERENCES == 50
        assert MAX_REFERENCE_LENGTH == 50
        # Mirror of MAP_CONFIG.RNB_INTERSECTION_THRESHOLD (front, création de site).
        assert RNB_IN_POLYGON_AREA_RATIO == 0.25

    def test_suggestion_type_declaration_order_is_the_display_order(self):
        """The suggestion service derives its sort key from the enum order:
        ``rattachee_rnb`` (the buildings' addresses) must come first."""
        assert list(AdresseSuggestionTypeEnum) == [
            AdresseSuggestionTypeEnum.rattachee_rnb,
            AdresseSuggestionTypeEnum.proximite_parcelle,
        ]


class TestAdresseSuggestionQueryParams:
    """Parsing of the query parameters, including the URL-encoded emprise."""

    def test_defaults(self):
        params = AdresseSuggestionQueryParams()

        assert params.rnb_id is None
        assert params.reference is None
        assert params.emprise is None
        assert params.rayon_m == DEFAULT_RAYON_M
        assert params.limit == DEFAULT_SUGGESTIONS_LIMIT

    def test_accepts_camel_case_query_names(self):
        params = AdresseSuggestionQueryParams(
            rnbId=["QVG47MJW931N"], rayonM=250, limit=10
        )

        assert params.rnb_id == ["QVG47MJW931N"]
        assert params.rayon_m == 250
        assert params.limit == 10

    def test_accepts_snake_case_query_names(self):
        params = AdresseSuggestionQueryParams(rnb_id=["QVG47MJW931N"])

        assert params.rnb_id == ["QVG47MJW931N"]

    def test_parses_the_json_encoded_emprise(self):
        params = AdresseSuggestionQueryParams(emprise=json.dumps(_EMPRISE))

        assert isinstance(params.emprise, MultiPolygon)
        assert params.emprise.type == "MultiPolygon"
        assert params.emprise.coordinates == _EMPRISE["coordinates"]

    def test_accepts_the_documented_example(self):
        """The value shown by Swagger for ``emprise`` must parse as-is."""
        params = AdresseSuggestionQueryParams(emprise=EMPRISE_QUERY_EXAMPLE)

        assert isinstance(params.emprise, MultiPolygon)
        assert params.emprise.type == "MultiPolygon"

    def test_accepts_an_already_decoded_emprise(self):
        params = AdresseSuggestionQueryParams(emprise=_EMPRISE)

        assert params.emprise.coordinates == _EMPRISE["coordinates"]

    def test_rejects_invalid_emprise_json(self):
        with pytest.raises(ValidationError) as exc_info:
            AdresseSuggestionQueryParams(emprise='{"type": "MultiPolygon"')

        assert "GeoJSON invalide" in str(exc_info.value)

    def test_rejects_a_non_multipolygon_emprise(self):
        with pytest.raises(ValidationError):
            AdresseSuggestionQueryParams(
                emprise=json.dumps({"type": "Point", "coordinates": [2.4, 48.8]})
            )

    @pytest.mark.parametrize("rayon_m", [9, 501])
    def test_rejects_out_of_bounds_radius(self, rayon_m):
        with pytest.raises(ValidationError):
            AdresseSuggestionQueryParams(rayon_m=rayon_m)

    @pytest.mark.parametrize("rayon_m", [10, 500])
    def test_accepts_bounds_radius(self, rayon_m):
        assert AdresseSuggestionQueryParams(rayon_m=rayon_m).rayon_m == rayon_m

    @pytest.mark.parametrize("limit", [0, 101])
    def test_rejects_out_of_bounds_limit(self, limit):
        with pytest.raises(ValidationError):
            AdresseSuggestionQueryParams(limit=limit)

    @pytest.mark.parametrize("limit", [1, MAX_SUGGESTIONS_LIMIT])
    def test_accepts_bounds_limit(self, limit):
        assert AdresseSuggestionQueryParams(limit=limit).limit == limit

    def test_rejects_more_than_50_rnb_ids(self):
        with pytest.raises(ValidationError):
            AdresseSuggestionQueryParams(
                rnbId=[f"RNB_{index}" for index in range(MAX_RNB_IDS + 1)]
            )

    def test_rejects_more_than_50_references(self):
        with pytest.raises(ValidationError):
            AdresseSuggestionQueryParams(
                reference=[f"REF_{index}" for index in range(MAX_REFERENCES + 1)]
            )

    @pytest.mark.parametrize("field", ["rnbId", "reference"])
    def test_rejects_blank_ids(self, field):
        """``?rnbId=`` is a malformed parameter, not a provided family."""
        with pytest.raises(ValidationError):
            AdresseSuggestionQueryParams(**{field: [""]})

    @pytest.mark.parametrize("field", ["rnbId", "reference"])
    def test_strips_surrounding_whitespace(self, field):
        params = AdresseSuggestionQueryParams(**{field: ["  QVG47MJW931N  "]})

        assert getattr(params, "rnb_id" if field == "rnbId" else "reference") == [
            "QVG47MJW931N"
        ]

    def test_ignores_unknown_query_parameters(self):
        """Foreign params (cache busters, front filters) must not 422."""
        params = AdresseSuggestionQueryParams(rnbId=["RNB_A"], _t="123")

        assert params.rnb_id == ["RNB_A"]


class TestRnbItemResponse:
    """``hauteur`` is an additive, optional field of the RNB proxy payload."""

    @staticmethod
    def _item(**overrides) -> RnbItemResponse:
        return RnbItemResponse(
            **(
                {
                    "rnb_id": "QVG47MJW931N",
                    "position": Point(type="Point", coordinates=[2.435985, 48.848455]),
                    "adresses": [],
                }
                | overrides
            )
        )

    def test_hauteur_is_optional(self):
        """A referentiel row without the column (older copy) still validates."""
        assert self._item().hauteur is None
        assert self._item(hauteur=None).hauteur is None

    def test_hauteur_is_serialised_under_the_same_name(self):
        payload = self._item(hauteur=1200).model_dump(mode="json", by_alias=True)

        assert payload["hauteur"] == 1200

    def test_an_unset_hauteur_stays_in_the_payload_as_null(self):
        """The field is always present: the front never has to guess."""
        payload = self._item().model_dump(mode="json", by_alias=True)

        assert payload["hauteur"] is None

    def test_hauteur_documents_its_unit(self):
        """The referentiels column stores centimetres: the OpenAPI schema must
        say so, with a plausible example (1200 cm = 12 m), so nobody reads the
        bare integer as metres."""
        field = RnbItemResponse.model_fields["hauteur"]

        assert field.description is not None
        assert "centimètres" in field.description
        assert field.examples == [1200]


class TestAdresseResponse:
    """``nomLieuDit`` and ``position`` are additive, optional fields."""

    def test_position_and_nom_lieu_dit_are_optional(self):
        adresse = AdresseResponse(
            cle_interop_ban="94080_3565_00146",
            numero=146,
            nom_voie="Rue de Fontenay",
            code_postal="94300",
            code_insee="94080",
            nom_commune="Vincennes",
        )

        assert adresse.nom_lieu_dit is None
        assert adresse.position is None

    def test_serialises_in_camel_case(self):
        adresse = AdresseResponse(
            cle_interop_ban="94080_3565_00146",
            numero=146,
            rep=None,
            nom_voie="Rue de Fontenay",
            code_postal="94300",
            code_insee="94080",
            nom_commune="Vincennes",
            nom_lieu_dit="Les Sablons",
            position=Point(type="Point", coordinates=[2.435985, 48.848455]),
        )

        payload = adresse.model_dump(mode="json", by_alias=True)

        assert payload["nomLieuDit"] == "Les Sablons"
        assert "nomLd" not in payload
        assert payload["position"] == {
            "type": "Point",
            "coordinates": [2.435985, 48.848455],
        }

    def test_lieu_dit_comes_from_the_internal_column(self):
        """``nom_ld`` stays the internal name (DB column, referentiels API
        payload): it is what feeds the response, exposed as ``nomLieuDit``."""
        adresse = AdresseResponse.model_validate(
            Adresse(
                cle_interop_ban="94080_3565_00146",
                numero=146,
                nom_voie="Rue de Fontenay",
                code_postal="94300",
                code_insee="94080",
                nom_commune="Vincennes",
                nom_ld="Les Sablons",
            )
        )

        assert adresse.nom_lieu_dit == "Les Sablons"
        assert (
            adresse.model_dump(mode="json", by_alias=True)["nomLieuDit"]
            == "Les Sablons"
        )

    @pytest.mark.parametrize("key", ["nom_ld", "nomLieuDit", "nom_lieu_dit"])
    def test_accepts_the_internal_and_the_public_name(self, key):
        base = {
            "cleInteropBan": "94080_3565_00146",
            "numero": 146,
            "nomVoie": "Rue de Fontenay",
            "codePostal": "94300",
            "codeInsee": "94080",
            "nomCommune": "Vincennes",
        }

        assert AdresseResponse.model_validate(
            {**base, key: "Les Sablons"}
        ).nom_lieu_dit == ("Les Sablons")

    def test_position_can_be_built_from_a_wkb_element(self):
        """ORM rows (site/batiment responses) carry a WKB position."""
        adresse = AdresseResponse(
            cle_interop_ban="94080_3565_00146",
            numero=146,
            nom_voie="Rue de Fontenay",
            code_postal="94300",
            code_insee="94080",
            nom_commune="Vincennes",
            position=from_shape(ShapelyPoint(2.435985, 48.848455), srid=4326),
        )

        assert tuple(adresse.position.coordinates) == (2.435985, 48.848455)


class TestAdresseSuggestionResponses:
    """Serialisation of the suggestion items and list."""

    @staticmethod
    def _item(
        suggestion_type: str, cle: str, distance: float, rnb_id: str | None
    ) -> AdresseSuggestionItemResponse:
        return AdresseSuggestionItemResponse(
            type=suggestion_type,
            distance_m=distance,
            rnb_id=rnb_id,
            adresse=AdresseResponse(
                cle_interop_ban=cle,
                numero=146,
                nom_voie="Rue de Fontenay",
                code_postal="94300",
                code_insee="94080",
                nom_commune="Vincennes",
                position=Point(type="Point", coordinates=[2.435985, 48.848455]),
            ),
        )

    def test_list_serialises_type_totals_in_camel_case(self):
        response = AdresseSuggestionListResponse(
            items=[
                self._item("rattachee_rnb", "94080_3565_00146", 0.0, "QVG47MJW931N"),
                self._item("proximite_parcelle", "94080_3565_00134", 5.9, None),
            ],
            total=2,
            rattachee_rnb_total=1,
            proximite_parcelle_total=1,
        )

        payload = response.model_dump(mode="json", by_alias=True)

        assert payload["total"] == 2
        assert payload["rattacheeRnbTotal"] == 1
        assert payload["proximiteParcelleTotal"] == 1
        assert payload["items"][0]["type"] == "rattachee_rnb"
        assert payload["items"][1]["type"] == "proximite_parcelle"
        assert payload["items"][0]["distanceM"] == 0.0
        assert payload["items"][0]["rnbId"] == "QVG47MJW931N"
        assert payload["items"][1]["rnbId"] is None
        # The former per-tier names are gone: ``tier`` is not part of the
        # contract anymore.
        assert "tier" not in payload["items"][0]
        assert "tier1Total" not in payload

    @pytest.mark.parametrize(
        "suggestion_type",
        [
            AdresseSuggestionTypeEnum.rattachee_rnb,
            AdresseSuggestionTypeEnum.proximite_parcelle,
        ],
    )
    def test_accepts_the_enum_values(self, suggestion_type):
        item = self._item(suggestion_type, "94080_3565_00146", 0.0, None)

        assert item.type is suggestion_type

    @pytest.mark.parametrize("suggestion_type", ["1", "rattachee", "tier1", "inconnu"])
    def test_rejects_an_unknown_type(self, suggestion_type):
        with pytest.raises(ValidationError):
            self._item(suggestion_type, "94080_3565_00134", 5.9, None)
