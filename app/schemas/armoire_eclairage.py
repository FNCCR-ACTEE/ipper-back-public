"""Schemas of the public lighting armoires (armoire d'éclairage public)."""

from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.schemas.adresse import AdresseResponse
from app.schemas.base import APIModel
from app.utils.csv_injection import validate_no_formula


ARMOIRE_NOM_MAX_LENGTH = 255


def _blank_to_none(value: str | None) -> str | None:
    """An empty name means no name."""
    return value or None


NomArmoireOptional = Annotated[
    Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=ARMOIRE_NOM_MAX_LENGTH),
    ]
    | None,
    AfterValidator(validate_no_formula),
    AfterValidator(_blank_to_none),
]
"""Optional usual name of an armoire: stripped, blank normalized to ``None`` and
protected against CSV/Excel formula injection."""

ARMOIRE_VIDE_MESSAGE = "Une armoire doit avoir un nom ou une adresse"


class ArmoireEclairageCreate(APIModel):
    """Armoire entered with a public lighting PDL: a name, a BAN address, or
    both. Neither is refused (no armoire is created without information)."""

    nom: NomArmoireOptional = Field(
        default=None, description="Nom usuel de l'armoire (jamais pré-rempli)"
    )
    adresse_principale: str | None = Field(
        default=None,
        description="Adresse BAN de l'armoire : cle_interop_ban (adresse avec numéro)",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "nom": "Armoire place de la Mairie",
                    "adressePrincipale": "92040_0000_00012",
                }
            ]
        }
    )

    @model_validator(mode="after")
    def _nom_ou_adresse(self) -> Self:
        if self.nom is None and self.adresse_principale is None:
            raise ValueError(ARMOIRE_VIDE_MESSAGE)
        return self


class ArmoireEclairageCreateRequest(ArmoireEclairageCreate):
    """Body of ``POST /armoires``: the armoire of a public lighting PDL
    created without one."""

    pdl_id: UUID = Field(
        description="PDL d'éclairage public auquel rattacher l'armoire"
    )


class ArmoireEclairageUpdate(APIModel):
    """Partial update of an armoire: only the sent fields change, an explicit
    ``null`` clears the field. The armoire must keep a name or an address."""

    nom: NomArmoireOptional = Field(default=None, description="Nom usuel de l'armoire")
    adresse_principale: str | None = Field(
        default=None,
        description="Adresse BAN de l'armoire : cle_interop_ban (adresse avec numéro)",
    )


class ArmoireEclairageResponse(APIModel):
    id: UUID
    nom: str | None = None
    adresse_principale: AdresseResponse | None = None
