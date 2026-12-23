"""Schemas for RNB and parcelle referentiel APIs."""

import json
from typing import Annotated, Any

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    WithJsonSchema,
)

from app.constants.geo import GEOJSON_MEDIA_TYPE
from app.enums.adresse_suggestion_type import AdresseSuggestionTypeEnum
from app.schemas.adresse import AdresseResponse
from app.schemas.base import APIModel
from app.schemas.geojson import MultiPolygon, Point
from app.schemas.pagination import ListResponse


# --- Address suggestions -----------------------------------------------------

#: Default search radius around the query geometry, in metres.
DEFAULT_RAYON_M = 100

#: Minimum accepted ``rayonM`` (below, the suggestion set is meaningless).
MIN_RAYON_M = 10

#: Maximum accepted ``rayonM`` (larger radii are unbounded scans on
#: ``referentiel.adresse`` and go beyond the "nearby address" need).
MAX_RAYON_M = 500

#: Default number of suggestions returned in total (the ``limit`` budget).
DEFAULT_SUGGESTIONS_LIMIT = 10

#: Maximum ``limit``: it bounds the ``proximite_parcelle`` completion, and the
#: nearby query caps its own answer at what it is given, so asking for more
#: would only be a lie. ``rattachee_rnb`` addresses are *not* bounded by it:
#: they are always returned in full, even above ``limit``.
MAX_SUGGESTIONS_LIMIT = 100

#: Maximum bounding-box diagonal of the query geometry, in metres (decision 4:
#: 5 km). Note this is a *diagonal*: it bounds the scanned area to ~12 km², so
#: a square emprise may be at most ~3.5 km on a side. Beyond that,
#: ``addresses_around`` scans too wide an area to stay interactive (< 100 ms
#: measured for a 1 km² bbox).
MAX_EMPRISE_EXTENT_M = 5000

#: Maximum number of ``rnbId`` values accepted in one request.
MAX_RNB_IDS = 50

#: Maximum number of ``reference`` (cadastral) values accepted in one request.
MAX_REFERENCES = 50

#: Maximum character length of a cadastral ``reference`` (IDU).
MAX_REFERENCE_LENGTH = 50

#: Share of a RNB emprise area that must lie inside the union of the input
#: parcelles (or of the input emprise) for the RNB to be attached to it.
#: Mirror of ``MAP_CONFIG.RNB_INTERSECTION_THRESHOLD`` used by the front
#: "création de site" flow
#: (``create-site/ui/map-parcelles/map/services/feature-extract.service.ts``).
#: Passed to ``rnbs_for_emprise`` as ``p_ratio``: the single place to change.
RNB_IN_POLYGON_AREA_RATIO = 0.25

#: Upper bound of the RNB discovery scan (``rnbs_for_emprise`` limit): the
#: single cap of that query.
RNBS_FOR_EMPRISE_LIMIT = 1000


def parse_geojson_query_param(value: Any) -> Any:
    """Decode the URL-encoded GeoJSON ``emprise`` query parameter.

    A GeoJSON object cannot travel as a query parameter: the front sends it
    as a JSON string (``?emprise={"type":"MultiPolygon",…}``). Anything that
    is not a string (already-parsed dict, a ``MultiPolygon`` instance, …)
    passes through untouched so the validator stays usable in Python tests.

    Raises:
        ValueError: If the string is not valid JSON (surfaced as a 422).
    """
    if not isinstance(value, str):
        return value

    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"emprise: GeoJSON invalide ({exc.msg} à la position {exc.pos})"
        ) from exc


#: GeoJSON MultiPolygon accepted from a query parameter, URL-encoded as JSON.
GeoJSONMultiPolygon = Annotated[
    MultiPolygon, BeforeValidator(parse_geojson_query_param)
]

#: Example of the ``emprise`` parameter, exactly as a client must send it: the
#: whole GeoJSON document, JSON-encoded, in that single parameter.
EMPRISE_QUERY_EXAMPLE = (
    '{"type":"MultiPolygon","coordinates":[[[[2.4358,48.8484],'
    "[2.4364,48.8484],[2.4364,48.8488],[2.4358,48.8488],"
    "[2.4358,48.8484]]]]}"
)

#: An empty ``rnbId`` or ``reference`` (``?rnbId=``) is a malformed parameter,
#: not a provided input family: it is rejected (422) rather than looked up as a
#: blank identifier.
NonBlankQueryId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class RnbItemResponse(APIModel):
    """Response item for a single RNB building."""

    rnb_id: str = Field(..., description="ID RNB du bâtiment")
    position: Point = Field(..., description="Position GeoJSON du bâtiment")
    emprise: MultiPolygon | None = Field(
        None, description="Emprise GeoJSON du bâtiment (optionnel)"
    )
    hauteur: int | None = Field(
        None,
        description=(
            "Hauteur du bâtiment en centimètres, telle que portée par le "
            "référentiel (optionnel, null si non renseignée)"
        ),
        examples=[1200],
    )
    adresses: list[AdresseResponse] = Field(
        ..., description="Liste des adresses associées"
    )


class RnbListResponse(ListResponse[RnbItemResponse]):
    """Response schema for RNB bulk retrieval."""


class ParcelleItemResponse(APIModel):
    """Response item for a single cadastral parcelle."""

    reference_cadastrale: str = Field(..., description="Référence cadastrale")
    emprise: MultiPolygon | None = Field(
        None, description="Emprise GeoJSON de la parcelle (optionnel)"
    )


class ParcelleListResponse(ListResponse[ParcelleItemResponse]):
    """Response schema for parcelle bulk retrieval."""


class ParcelleQueryParams(APIModel):
    """Query parameters for parcelle retrieval.

    ``reference`` is optional at the schema level so a missing parameter is
    answered 400 by the service (same contract as ``/referentiel/rnbs``)
    rather than 422 by FastAPI.
    """

    reference: list[str] | None = Field(
        default=None,
        max_length=MAX_REFERENCES,
        description="Références cadastrales à récupérer (répétition du paramètre)",
    )


class ParcelleDetailResponse(APIModel):
    """Footprint of a single cadastral parcelle, for the map (zoom + highlight).

    Served by ``GET /referentiel/parcelles/{reference}`` so the front never
    has to rebuild a parcelle geometry from the vector tiles loaded in the
    browser (which clips parcelles spanning several tiles).
    """

    reference_cadastrale: str = Field(..., description="Référence cadastrale (IDU)")
    emprise: MultiPolygon = Field(
        ...,
        description="Emprise GeoJSON WGS84 de la parcelle (toujours un MultiPolygon)",
    )
    bbox: list[float] = Field(
        ...,
        min_length=4,
        max_length=4,
        description="Boîte englobante [minLon, minLat, maxLon, maxLat] en WGS84",
    )
    centroid: Point = Field(
        ...,
        description=(
            "Point GeoJSON garanti à l'intérieur de l'emprise (point-on-surface, "
            "pas le centroïde géométrique qui peut tomber hors d'une parcelle "
            "concave), à utiliser pour centrer ou étiqueter la parcelle"
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "referenceCadastrale": "33063000TY0002",
                "emprise": {
                    "type": "MultiPolygon",
                    "coordinates": [
                        [
                            [
                                [-0.5612, 44.8972],
                                [-0.5598, 44.8972],
                                [-0.5598, 44.8981],
                                [-0.5612, 44.8981],
                                [-0.5612, 44.8972],
                            ]
                        ]
                    ],
                },
                "bbox": [-0.5612, 44.8972, -0.5598, 44.8981],
                "centroid": {"type": "Point", "coordinates": [-0.5605, 44.89765]},
            }
        }
    )


class AdresseSuggestionQueryParams(APIModel):
    """Query parameters for the address suggestions endpoint.

    The three input families are mutually exclusive and at least one is
    required; the exclusivity is enforced by the service (400 with a message
    listing the misuse) rather than here, so a missing input is answered by
    the same 400 contract as :class:`SingleFamilyRequiredError`.
    """

    rnb_id: list[NonBlankQueryId] | None = Field(
        default=None,
        max_length=MAX_RNB_IDS,
        description=(
            "Famille A : IDs RNB des bâtiments concernés (répétition du "
            "paramètre, 50 maximum)"
        ),
        examples=[["QVG47MJW931N", "KBS5HCP845M7"]],
    )
    reference: list[NonBlankQueryId] | None = Field(
        default=None,
        max_length=MAX_REFERENCES,
        description=(
            "Famille B : références cadastrales des parcelles du site "
            "(répétition du paramètre, 50 maximum)"
        ),
        examples=[["940800000B0257"]],
    )
    emprise: Annotated[
        GeoJSONMultiPolygon | None,
        # Documented as a JSON *string*, which is what the server parses. Left
        # as the GeoJSON object it validates into, a spec-driven client
        # (Swagger UI, generated SDK) serialises the parameter exploded, as
        # ``?type=MultiPolygon&coordinates=…``, and the emprise is lost.
        WithJsonSchema(
            {
                "type": "string",
                "contentMediaType": GEOJSON_MEDIA_TYPE,
                "examples": [EMPRISE_QUERY_EXAMPLE],
            },
            mode="validation",
        ),
    ] = Field(
        default=None,
        description=(
            "Famille C : emprise GeoJSON (MultiPolygon, WGS84) encodée en "
            "JSON dans le paramètre"
        ),
    )
    rayon_m: int = Field(
        default=DEFAULT_RAYON_M,
        ge=MIN_RAYON_M,
        le=MAX_RAYON_M,
        description=(
            f"Rayon de recherche autour de la géométrie de requête, en mètres "
            f"({DEFAULT_RAYON_M} par défaut)"
        ),
        examples=[DEFAULT_RAYON_M],
    )
    limit: int = Field(
        default=DEFAULT_SUGGESTIONS_LIMIT,
        ge=1,
        le=MAX_SUGGESTIONS_LIMIT,
        description=(
            f"Nombre maximum de suggestions au total, toutes catégories "
            f"confondues ({DEFAULT_SUGGESTIONS_LIMIT} par défaut, "
            f"{MAX_SUGGESTIONS_LIMIT} maximum). Les adresses rattachées à un "
            f"bâtiment RNB ne sont jamais tronquées par cette limite, même "
            f"quand elles la dépassent (seules les adresses non affichables, "
            f"sans numéro ni voie, peuvent les amputer) ; les adresses à "
            f"proximité complètent ensuite jusqu'à la limite."
        ),
        examples=[DEFAULT_SUGGESTIONS_LIMIT],
    )


class AdresseSuggestionItemResponse(APIModel):
    """A single address suggestion, with its distance to the query geometry.

    ``type`` is ``rattachee_rnb`` for the addresses linked to the RNB
    buildings of the request (the building is given by ``rnb_id``), and
    ``proximite_parcelle`` for the ones inside the query geometry or within
    ``rayonM`` of it. The two types are complementary: an address is never
    suggested twice.
    """

    type: AdresseSuggestionTypeEnum = Field(
        ...,
        description=(
            "Catégorie de la suggestion : « rattachee_rnb » (adresse liée à un "
            "bâtiment RNB de la requête) ou « proximite_parcelle » (adresse "
            "dans la géométrie de requête ou à moins de rayonM)"
        ),
    )
    distance_m: float = Field(
        ...,
        description=(
            "Distance en mètres entre l'adresse et la géométrie de requête "
            "(0 = adresse à l'intérieur)"
        ),
    )
    rnb_id: str | None = Field(
        default=None,
        description="ID du RNB de rattachement (type rattachee_rnb uniquement)",
    )
    adresse: AdresseResponse = Field(..., description="Adresse suggérée")

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "type": "rattachee_rnb",
                    "distanceM": 0.0,
                    "rnbId": "QVG47MJW931N",
                    "adresse": {
                        "cleInteropBan": "94080_3565_00146",
                        "numero": 146,
                        "rep": None,
                        "nomVoie": "Rue de Fontenay",
                        "codePostal": "94300",
                        "codeInsee": "94080",
                        "nomCommune": "Vincennes",
                        "nomLieuDit": None,
                        "position": {
                            "type": "Point",
                            "coordinates": [2.435985, 48.848455],
                        },
                    },
                },
                {
                    "type": "proximite_parcelle",
                    "distanceM": 5.9,
                    "rnbId": None,
                    "adresse": {
                        "cleInteropBan": "94080_3565_00134",
                        "numero": 134,
                        "rep": None,
                        "nomVoie": "Rue de Fontenay",
                        "codePostal": "94300",
                        "codeInsee": "94080",
                        "nomCommune": "Vincennes",
                        "nomLieuDit": None,
                        "position": {
                            "type": "Point",
                            "coordinates": [2.436122, 48.848435],
                        },
                    },
                },
            ]
        }
    )


class AdresseSuggestionListResponse(ListResponse[AdresseSuggestionItemResponse]):
    """Response schema for the address suggestions endpoint.

    ``items`` is sorted by type (``rattachee_rnb`` first), then by distance,
    then by ``cleInteropBan`` (deterministic ordering). The two type totals
    are the number of suggestions returned for each type: together they add
    up to ``total``. ``rattacheeRnbTotal`` may exceed the requested ``limit``.
    """

    rattachee_rnb_total: int = Field(
        ...,
        ge=0,
        description=(
            "Nombre de suggestions « rattachee_rnb » retournées (non borné par limit)"
        ),
    )
    proximite_parcelle_total: int = Field(
        ...,
        ge=0,
        description="Nombre de suggestions « proximite_parcelle » retournées",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "items": [
                        {
                            "type": "rattachee_rnb",
                            "distanceM": 0.0,
                            "rnbId": "QVG47MJW931N",
                            "adresse": {
                                "cleInteropBan": "94080_3565_00146",
                                "numero": 146,
                                "rep": None,
                                "nomVoie": "Rue de Fontenay",
                                "codePostal": "94300",
                                "codeInsee": "94080",
                                "nomCommune": "Vincennes",
                                "nomLieuDit": None,
                                "position": {
                                    "type": "Point",
                                    "coordinates": [2.435985, 48.848455],
                                },
                            },
                        },
                        {
                            "type": "proximite_parcelle",
                            "distanceM": 5.9,
                            "rnbId": None,
                            "adresse": {
                                "cleInteropBan": "94080_3565_00134",
                                "numero": 134,
                                "rep": None,
                                "nomVoie": "Rue de Fontenay",
                                "codePostal": "94300",
                                "codeInsee": "94080",
                                "nomCommune": "Vincennes",
                                "nomLieuDit": None,
                                "position": {
                                    "type": "Point",
                                    "coordinates": [2.436122, 48.848435],
                                },
                            },
                        },
                    ],
                    "total": 2,
                    "rattacheeRnbTotal": 1,
                    "proximiteParcelleTotal": 1,
                }
            ]
        }
    )


# --- Admin address referentiel sync ------------------------------------------


class ReferentielAdresseSyncQueryParams(APIModel):
    """Query parameters of the admin trigger of the address referentiel sync.

    The flags are the keyword arguments of ``sync_referentiel_adresse``, which
    the endpoint forwards to the service untouched.
    """

    dry_run: bool = Field(
        default=False,
        description=(
            "Compare and count without writing; the run records no watermark, "
            "the last merged one stays in place."
        ),
    )
    force: bool = Field(
        default=False,
        description="Merge even when the sources are the ones the last run merged.",
    )
    allow_mass_delete: bool = Field(
        default=False,
        description="Lift the mass-deletion circuit breaker.",
    )


class ReferentielAdresseBdnbSyncQueryParams(APIModel):
    """Query parameters of the admin trigger of the BDNB address reload."""

    force: bool = Field(
        default=False,
        description="Reload the archive even when its ETag is unchanged.",
    )
