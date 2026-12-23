from typing import Annotated

from pydantic import (
    AfterValidator,
    AliasChoices,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
)
from pydantic_core import PydanticCustomError

from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.validation import error_type
from app.ressources.string import ADRESSE_PRINCIPALE_ET_MANUELLE_EXCLUSIVES
from app.schemas.base import APIModel
from app.schemas.geojson import Point
from app.utils.csv_injection import validate_no_formula


ADRESSE_MANUELLE_MAX_LENGTH = 500


def _blank_to_none(value: str | None) -> str | None:
    """An empty manual address means no manual address."""
    return value or None


AdresseManuelleOptional = Annotated[
    Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, max_length=ADRESSE_MANUELLE_MAX_LENGTH
        ),
    ]
    | None,
    AfterValidator(validate_no_formula),
    AfterValidator(_blank_to_none),
]
"""Optional free-text address typed by the user (not BAN-normalized).

Stripped, blank normalized to ``None`` and protected against CSV/Excel formula
injection (checked after stripping)."""


def reject_ban_and_manual_adresse(
    value: str | None, info: ValidationInfo
) -> str | None:
    """Reject a payload carrying both a BAN address and a manual address.

    Meant to be called from a ``@field_validator("adresse_manuelle")`` of every
    site and batiment schema: the error then points at ``adresseManuelle``
    instead of the whole body. A site or batiment has a single address type at
    a time (saving one clears the other), so sending both is ambiguous.

    Reads the already validated ``adresse_principale`` from ``info.data``, so it
    only sees it when that field is declared *before* ``adresse_manuelle`` in the
    schema (Pydantic validates fields in declaration order). A subclass
    redeclaring ``adresse_principale`` keeps its position in ``model_fields``;
    ``tests/unit/schemas/test_single_adresse_type.py`` holds that order for every
    site and batiment schema.
    """
    if value is not None and info.data.get("adresse_principale") is not None:
        raise PydanticCustomError(
            error_type(ValidationErrorCodeEnum.multiple_adresse_types),
            ADRESSE_PRINCIPALE_ET_MANUELLE_EXCLUSIVES,
        )
    return value


class AdresseCreate(APIModel):
    """Schema for creating a new address from BAN API data"""

    cle_interop_ban: str = Field(..., description="Clé d'interopérabilité BAN")
    numero: int = Field(..., description="Numéro dans la voie")
    rep: str | None = Field(
        default=None, description="Indice de répétition (bis, ter, etc.)"
    )
    nom_voie: str = Field(..., description="Nom de la voie")
    code_postal: str = Field(..., description="Code postal")
    code_insee: str = Field(..., description="Code INSEE de la commune")
    nom_commune: str = Field(..., description="Nom de la commune")
    position: Point = Field(
        ..., description="Coordonnées géographiques (Point GeoJSON)"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "cleInteropBan": "94033_6216_00009",
                    "numero": 9,
                    "rep": None,
                    "nomVoie": "Rue Michelet",
                    "codePostal": "94120",
                    "codeInsee": "94033",
                    "nomCommune": "Fontenay-sous-Bois",
                    "position": {"type": "Point", "coordinates": [2.4697, 48.8566]},
                }
            ]
        }
    )


class AdresseResponse(APIModel):
    cle_interop_ban: str
    code_insee: str
    code_postal: str
    nom_commune: str
    nom_voie: str
    numero: int
    rep: str | None = None
    # Exposed as ``nomLieuDit`` (camelCase of the field name); ``nom_ld`` is
    # the internal name of the DB column and of the referentiel payload.
    nom_lieu_dit: str | None = Field(
        default=None,
        validation_alias=AliasChoices("nom_ld", "nomLieuDit"),
        description="Nom du lieu-dit de l'adresse (optionnel)",
    )
    position: Point | None = Field(
        default=None, description="Position GeoJSON de l'adresse (optionnel)"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "cleInteropBan": "94033_6216_00009",
                    "codeInsee": "94033",
                    "codePostal": "94120",
                    "nomCommune": "Fontenay-sous-Bois",
                    "nomVoie": "Rue Michelet",
                    "numero": 9,
                    "rep": None,
                    "nomLieuDit": None,
                    "position": {
                        "type": "Point",
                        "coordinates": [2.4697, 48.8566],
                    },
                }
            ]
        }
    )


class AdresseImportResponse(APIModel):
    label: str | None = Field(default=None, description="Libellé de l'adresse importée")
    code_postal: str | None = Field(default=None, description="Code postal importé")
    nom_commune: str | None = Field(
        default=None, description="Nom de la commune importé"
    )
