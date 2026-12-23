"""Schemas of the MCP site creation flow: locate parcels, prepare, create.

The flow mirrors the front's "création de site": parcels are located from an
address, the RNB buildings of the parcels are fetched and grouped into
proposed buildings, then the site is created from the chosen groups. The
model never handles a geometry: it only passes parcel references and RNB ids.
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, StringConstraints

from app.schemas.adresse import (
    AdresseResponse,
)
from app.schemas.base import (
    APIModel,
    SafeText,
)
from app.schemas.batiment import BatimentFieldsBase
from app.schemas.carto import SiteListItemResponse, SiteSearchParams
from app.schemas.site import SiteCreateBase, SiteUpdateBase


CodeInsee = Annotated[str, StringConstraints(pattern=r"^[0-9][0-9AB][0-9]{3}$")]


class LocalisationParams(APIModel):
    q: str = Field(
        min_length=3,
        description=(
            "Adresse postale (ex. « 3 rue de l'Avenir, Colombes ») ou nom d'un "
            "lieu (ex. « Mairie de Colombes »)."
        ),
    )
    citycode: CodeInsee | None = Field(
        default=None,
        description="Code INSEE de la commune pour restreindre la recherche (5 caractères).",
    )
    limit: int = Field(
        default=5, ge=1, le=10, description="Nombre maximum de lieux candidats."
    )


class ParcelleProcheResponse(APIModel):
    reference_cadastrale: str = Field(
        description="Référence cadastrale (IDU) de la parcelle, à passer à preparer_site."
    )
    distance_m: float = Field(description="Distance entre le lieu et la parcelle (m).")
    commune: str | None = None


class LocalisationCandidatResponse(APIModel):
    label: str
    type: str = Field(description="housenumber, street, locality, municipality ou poi")
    score: float
    longitude: float
    latitude: float
    citycode: str | None = None
    cle_interop_ban: str | None = Field(
        default=None,
        description=(
            "Clé BAN de l'adresse (seulement pour un numéro de voie), utilisable "
            "comme adressePrincipale du site."
        ),
    )
    categories: list[str] = Field(default_factory=list)
    parcelles: list[ParcelleProcheResponse] = Field(
        default_factory=list,
        description="Parcelles cadastrales les plus proches du lieu (la première le contient en général).",
    )


class SitePreparationParams(APIModel):
    op_id: str = Field(description="SIREN de l'organisme public du futur site.")
    parcelles: list[str] = Field(
        min_length=1,
        description="Références cadastrales (IDU) des parcelles du site.",
    )


class RnbPrepareResponse(APIModel):
    rnb_id: str
    surface_emprise_m2: float | None = Field(
        default=None, description="Surface au sol de l'emprise RNB (m²)."
    )
    adresses: list[AdresseResponse] = Field(default_factory=list)


class BatimentProposeResponse(APIModel):
    numero: int = Field(description="Numéro du bâtiment proposé (1, 2, …).")
    rnb_ids: list[str] = Field(description="RNB contigus regroupés dans ce bâtiment.")
    surface_emprise_m2: float | None = None


class SitePreparationResponse(APIModel):
    parcelles: list[str]
    surface_parcelles_m2: float | None = Field(
        default=None, description="Surface de l'union des parcelles (m²)."
    )
    rnbs: list[RnbPrepareResponse] = Field(
        description="Bâtiments RNB dont au moins 25 % de l'emprise est sur les parcelles."
    )
    batiments_proposes: list[BatimentProposeResponse] = Field(
        description=(
            "Regroupement automatique des RNB contigus (arête commune ≥ 4 m), "
            "comme le propose le formulaire de création de site. Modifiable avant creer_site."
        )
    )
    adresses_candidates: list[AdresseResponse] = Field(
        description="Adresses BAN des RNB trouvés, candidates pour l'adresse du site et des bâtiments."
    )


class BatimentMcpCreate(BatimentFieldsBase):
    """Building of a site created from the MCP: the editable fields of the
    API with ``nom`` required, and RNB ids instead of a geometry (the emprise
    is the union of the RNB emprises, computed server-side)."""

    nom: SafeText = Field(description="Nom du bâtiment (ex. « Bâtiment principal »).")
    rnb_ids: list[str] = Field(
        min_length=1,
        description="RNB du bâtiment : son emprise est l'union de leurs emprises.",
    )


class SiteMcpCreate(SiteCreateBase):
    """Site created from the MCP: the API fields (parcel references, never a
    geometry) with buildings described by their RNB ids."""

    batiments: list[BatimentMcpCreate] = Field(
        default_factory=list,
        description="Bâtiments du site, chacun décrit par ses RNB (issus de preparer_site).",
    )

    model_config = APIModel.model_config | ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "opId": "219400801",
                    "nom": "Bibliothèque municipale",
                    "usagePrincipal": "equipement_culturel",
                    "adressePrincipale": "94080_0520_00001",
                    "parcelles": ["94080000AB0123"],
                    "batiments": [
                        {
                            "nom": "Bâtiment principal",
                            "rnbIds": ["EZ47J89JZ577"],
                            "usagePrincipal": "equipement_culturel",
                            "surfacePlancher": 1200,
                        }
                    ],
                }
            ]
        }
    )


class SiteMcpUpdate(SiteUpdateBase):
    """Partial update of a site from the MCP: the ``SiteUpdate`` fields of the
    API without ``batiments``, whose target-list semantics (a building left out
    of the list is deleted) are too hazardous for a model-driven tool. The
    buildings are edited one by one with ``modifier_batiment``.
    """

    model_config = APIModel.model_config | ConfigDict(
        json_schema_extra={
            "examples": [
                {"nom": "Groupe scolaire Jean-Jacques Rousseau"},
                {"usagePrincipal": "ecole", "adressePrincipale": "92025_0520_00005"},
            ]
        }
    )


class BatimentMcpUpdate(BatimentFieldsBase):
    """Partial update of a building from the MCP: the ``BatimentUpdate`` fields
    of the API without ``emprise`` and ``rnbs`` (the model never handles
    geometry) and without the HPE block."""

    model_config = APIModel.model_config | ConfigDict(
        json_schema_extra={
            "examples": [
                {"nom": "Bâtiment principal", "anneeConstruction": 1972},
                {"surfacePlancher": 1250, "surfaceChauffee": 1100},
            ]
        }
    )


class SiteMcpRechercheParams(SiteSearchParams):
    """Parameters of ``rechercher_site``: the map search, with the text made
    optional (no text = every site of the organisation, by name) and a
    result limit the model can raise."""

    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2)] | None = (
        Field(
            default=None,
            description=(
                "Texte recherché (2 caractères minimum) : chaque mot doit commencer "
                "un mot du nom ou de l'adresse du site, ou le numéro d'un PDL "
                "rattaché. Absent : tous les sites de l'organisme, triés par nom."
            ),
        )
    )
    limit: int = Field(
        default=50, ge=1, le=500, description="Nombre maximum de sites renvoyés."
    )


class SiteMcpRechercheItemResponse(SiteListItemResponse):
    matched_field: Literal["nom", "adresse", "pdl"] | None = Field(
        default=None,
        description=(
            "Champ sur lequel le site a été trouvé (meilleure correspondance) ; "
            "absent quand les sites sont listés sans texte de recherche."
        ),
    )


class SiteSuppressionParams(APIModel):
    nom: str = Field(
        min_length=1,
        description=(
            "Nom exact du site, tel que renvoyé par detail_site ou rechercher_site "
            "(casse et espaces ignorés) : garde-fou contre un identifiant copié "
            "de travers, la suppression est refusée s'il ne correspond pas."
        ),
    )
    supprimer_pdl_ids: list[UUID] = Field(
        default_factory=list,
        description=(
            "PDL rattachés à supprimer en même temps que le site ; les autres "
            "sont seulement dissociés. Refusé (409) si l'un d'eux est partagé "
            "avec un autre site."
        ),
    )


class SiteSuppressionResponse(APIModel):
    site_id: UUID
    nom: str
    nombre_batiments_supprimes: int
    nombre_pdls_supprimes: int
    nombre_pdls_dissocies: int = Field(
        description="PDL détachés du site et conservés (encore rattachés ailleurs)."
    )
    nombre_pdls_orphelins: int = Field(
        description="PDL détachés du site et désormais rattachés à aucun site."
    )
