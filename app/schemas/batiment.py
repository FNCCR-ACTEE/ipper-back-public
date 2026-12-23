from datetime import date
from typing import Annotated, Any, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    ValidationInfo,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic_core import PydanticCustomError

from app.enums.batiment_pdl_effet import BatimentPdlEffetEnum
from app.enums.distribution_mode import DistributionModeEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.hpe_status import HpeStatusEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.validation import error_type
from app.ressources.string import (
    EMPRISE_ET_RNB_INSEPARABLES,
    EMPRISE_NON_NULL,
    NOM_NON_NULL,
    RNBS_NON_NULL,
)
from app.schemas.adresse import (
    AdresseCreate,
    AdresseImportResponse,
    AdresseManuelleOptional,
    AdresseResponse,
    reject_ban_and_manual_adresse,
)
from app.schemas.base import (
    APIModel,
    SafeText,
    SafeTextOptional,
    TwoDecimalsFloatOptional,
    none_forbidden,
)
from app.schemas.geojson import MultiPolygon
from app.schemas.organisme_public import OptionalSiren


def _normalize_zero_surface(value: float | None) -> float | None:
    """Business rule: surface_plancher=0 means not filled in (same as NULL).

    Runs after the 2-decimal rounding so a surface rounding to 0.00 also
    becomes NULL (the DB CHECK requires surface_plancher > 0).
    """
    if value == 0:
        return None
    return value


SurfacePlancherOptional = Annotated[
    TwoDecimalsFloatOptional, AfterValidator(_normalize_zero_surface)
]
"""Optional surface_plancher: rounded to 2 decimals, 0 normalized to NULL."""


class BatimentHpeDataBase(APIModel):
    """Données HPE d'un bâtiment : seul le statut est requis, les détails
    (référence d'audit, dates) sont libres quel que soit le statut."""

    niveau_hpe: HpeStatusEnum = Field(..., description="Statut HPE du bâtiment")
    reference_audit: str | None = Field(
        default=None,
        max_length=20,
        description="Référence de l'audit (pour le statut 'en_cours')",
    )
    date_realisation_audit: date | None = Field(
        default=None,
        description="Date de réalisation de l'audit (pour le statut 'en_cours')",
    )
    date_envisagee_atteinte_hpe: date | None = Field(
        default=None,
        description="Date prévue d'atteinte HPE (pour le statut 'en_cours')",
    )
    date_atteinte_hpe: date | None = Field(
        default=None,
        description="Date d'atteinte HPE (pour le statut 'atteint')",
    )


class BatimentHpeDataUpdate(BatimentHpeDataBase):
    """Données HPE saisies à la création ou à la modification d'un bâtiment."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "niveauHpe": "en_cours",
                    "referenceAudit": "AUDIT-2024-001",
                    "dateRealisationAudit": "2024-01-15",
                    "dateEnvisageeAtteinteHpe": "2025-06-30",
                    "dateAtteinteHpe": None,
                },
                {"niveauHpe": "atteint"},
            ]
        }
    )


class BatimentHpeDataResponse(BatimentHpeDataBase):
    pass


class BatimentListParams(APIModel):
    site_id: UUID = Field(..., description="Filter by site id")
    include_emprises: bool = Field(
        default=True,
        description="Include batiment emprises (GeoJSON). Set false to omit them.",
    )


class BatimentRNBResponse(APIModel):
    rnb_id: str = Field(..., description="ID RNB")


class BatimentResponseBase(APIModel):
    """Shared batiment response fields, without the heavy ``emprise`` geometry.

    ``BatimentResponse`` adds ``emprise``; ``BatimentSimpleResponse`` omits it so
    the geometry column can be deferred at the DB layer and never read.
    """

    id: UUID = Field(..., description="ID du batiment")
    site_id: UUID = Field(..., description="ID du site parent")

    nom: str = Field(..., description="Nom du site")
    usage_principal: UsageBatimentEnum | None = Field(
        default=None, description="Usage principal"
    )
    annee_construction: int | None = Field(
        default=None, description="Année de construction"
    )
    siren_proprietaire: str | None = Field(
        default=None, description="Numero SIREN du propriétaire du batiment"
    )
    siren_occupant: str | None = Field(
        default=None, description="Numero SIREN de l'occupant principal du batiment"
    )
    raison_sociale_proprietaire: str | None = Field(
        default=None,
        description=(
            "Raison sociale du propriétaire, dérivée du SIREN propriétaire via "
            "le référentiel des organismes publics. NULL si aucun SIREN ou si "
            "le SIREN est inconnu du référentiel. Champ en lecture seule."
        ),
    )
    raison_sociale_occupant: str | None = Field(
        default=None,
        description=(
            "Raison sociale de l'occupant principal, dérivée du SIREN occupant "
            "via le référentiel des organismes publics. NULL si aucun SIREN ou "
            "si le SIREN est inconnu du référentiel. Champ en lecture seule."
        ),
    )
    est_occupation_totale: bool | None = Field(
        ..., description="True si le bâtiment est occupé à 100% par le propriétaire"
    )
    surface_plancher: float | None = Field(
        default=None,
        ge=0.0,
        description="Surface plancher totale du bâtiment (m²). NULL ou 0 = surface non renseignée",
    )
    surface_chauffee: float | None = Field(
        default=None,
        ge=0.0,
        description="Surface chauffée du bâtiment (m²). NULL = surface non renseignée",
    )
    surface_refroidie: float | None = Field(
        default=None,
        ge=0.0,
        description=(
            "Surface refroidie du bâtiment (m²). NULL = surface non renseignée "
            "(l'ajustement climatique prend alors la surface chauffée)"
        ),
    )
    est_chauffe_refroidi: bool | None = Field(
        ...,
        description=(
            "Chauffé et/ou refroidi : true = oui, false = non, null = non "
            "renseigné (valeur par défaut). L'ajustement climatique compte un "
            "bâtiment non renseigné comme chauffé sur toute sa surface plancher"
        ),
    )
    adresse_principale: AdresseResponse | None = Field(
        default=None, description="Adresse principale du batiment"
    )

    adresse_manuelle: str | None = Field(
        default=None,
        description=(
            "Adresse saisie librement par l'utilisateur (non normalisée BAN). "
            "Exclusive de adressePrincipale"
        ),
    )

    adresse_import: AdresseImportResponse | None = Field(
        default=None,
        description="Adresse principale du batiment (importée)",
    )
    rnbs_import: str | None = Field(
        default=None, description="Identifiant RNB des bâtiments (importé)"
    )

    # Read batiment_rnbs from the input Batiment, but expose it as rnb_ids
    rnbs: list[BatimentRNBResponse] = Field(
        default_factory=list, validation_alias="batiment_rnbs"
    )

    hpe: BatimentHpeDataResponse | None = Field(
        default=None, description="Données HPE du bâtiment"
    )

    @model_validator(mode="wrap")
    @classmethod
    def _build_nested_hpe_fields(
        cls,
        value: Any,
        handler: ModelWrapValidatorHandler[Self],
        info: ValidationInfo,
    ) -> Self:
        if info.mode != "python":
            return handler(value)

        if isinstance(value, cls):
            return value

        r = handler(value)

        def read_attr(name: str) -> Any:
            if isinstance(value, dict):
                return value.get(name)
            return getattr(value, name, None)

        r.hpe = BatimentHpeDataResponse(
            niveau_hpe=read_attr("niveau_hpe"),
            reference_audit=read_attr("reference_audit"),
            date_realisation_audit=read_attr("date_realisation_audit"),
            date_envisagee_atteinte_hpe=read_attr("date_envisagee_atteinte_hpe"),
            date_atteinte_hpe=read_attr("date_atteinte_hpe"),
        )
        return r


class BatimentResponse(BatimentResponseBase):
    """Full batiment response, including the ``emprise`` geometry (GeoJSON)."""

    emprise: MultiPolygon | None = Field(
        default=None, description="Emprise au sol du batiment"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "309e9473-5365-40a4-8234-01b19cd46a08",
                    "siteId": "309e9473-40a4-40a4-40a4-01b19cd46a08",
                    "nom": "Bâtiment A",
                    "usagePrincipal": "ecole",
                    "anneeConstruction": 1980,
                    "sirenProprietaire": "123456789",
                    "sirenOccupant": "123456789",
                    "raisonSocialeProprietaire": "Commune de Vincennes",
                    "raisonSocialeOccupant": "Commune de Vincennes",
                    "estOccupationTotale": True,
                    "surfacePlancher": 100,
                    "estChauffeRefroidi": True,
                    "rnbs": [
                        {"rnbId": "ADSFX0001"},
                        {"rnbId": "ASDFX0002"},
                    ],
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [
                                [
                                    [-1.176199573286626, 45.7599782371272],
                                    [-1.176344131964271, 45.75996476480744],
                                    [-1.176323509201114, 45.75981132982842],
                                    [-1.17617475679635, 45.759820448783486],
                                    [-1.176199573286626, 45.7599782371272],
                                ]
                            ]
                        ],
                    },
                    "adressePrincipale": AdresseResponse.model_config[
                        "json_schema_extra"
                    ]["examples"][0],
                }
            ]
        }
    )


class BatimentSimpleResponse(BatimentResponseBase):
    """Batiment response without ``emprise``.

    Used by ``GET /batiments?includeEmprises=false`` (internal and partner APIs)
    when emprises are stripped: the geometry column is deferred at the DB layer,
    so the field must be absent here to avoid a lazy load of the unloaded
    attribute during ORM validation.
    """


class BatimentFieldsBase(APIModel):
    """Editable fields of a building and their rules (name never null, one
    address kind at a time).

    Base of the creation and update schemas of the API (``BatimentCreate``,
    ``BatimentUpdate``: geometry, RNB ids, HPE block) and of the MCP
    (``BatimentMcpCreate``, ``BatimentMcpUpdate``: no geometry). Every field
    is optional here; the creation schemas make ``nom`` required.

    The cross-field surface rule (heated and cooled surfaces within the floor
    surface) is not validated here: it needs the persisted values, so the
    service layer enforces it with the ``loc`` of the offending field.
    """

    nom: Annotated[SafeTextOptional, none_forbidden(NOM_NON_NULL)] = Field(
        default=None,
        description="Nom du bâtiment. Champ omis = pas de modification, null explicite = rejeté",
    )
    usage_principal: UsageBatimentEnum | None = Field(
        default=None, description="Usage principal"
    )
    annee_construction: int | None = Field(
        default=None, description="Année de construction"
    )
    siren_proprietaire: OptionalSiren = Field(
        default=None, description="Numero SIREN du propriétaire du batiment"
    )
    siren_occupant: OptionalSiren = Field(
        default=None, description="Numero SIREN de l'occupant principal du batiment"
    )
    est_occupation_totale: bool | None = Field(
        default=None,
        description="True si le bâtiment est occupé à 100% par le propriétaire",
    )
    surface_plancher: SurfacePlancherOptional = Field(
        default=None,
        ge=0.0,
        description="Surface plancher totale du bâtiment (m²). NULL ou 0 = surface non renseignée",
    )
    surface_chauffee: TwoDecimalsFloatOptional = Field(
        default=None,
        ge=0.0,
        description="Surface chauffée du bâtiment (m²). NULL = surface non renseignée",
    )
    surface_refroidie: TwoDecimalsFloatOptional = Field(
        default=None,
        ge=0.0,
        description=(
            "Surface refroidie du bâtiment (m²). NULL = surface non renseignée "
            "(l'ajustement climatique prend alors la surface chauffée)"
        ),
    )
    est_chauffe_refroidi: bool | None = Field(
        default=None,
        description=(
            "Chauffé et/ou refroidi : true = oui, false = non, null ou absent = "
            "non renseigné (valeur par défaut)"
        ),
    )

    adresse_principale: str | None = Field(
        default=None,
        description="Adresse principale: cle_interop_ban (string)",
        validation_alias="adressePrincipale",
    )
    # Declared after adresse_principale on purpose: the single-address-type
    # validator reads it from the values already validated (info.data).
    adresse_manuelle: AdresseManuelleOptional = Field(
        default=None,
        description=(
            "Adresse saisie librement (non normalisée BAN), quand aucune adresse "
            "BAN ne convient. Exclusive de adressePrincipale : l'enregistrer "
            "vide l'adresse BAN, et inversement"
        ),
    )

    @field_validator("adresse_manuelle")
    @classmethod
    def validate_single_adresse_type(cls, value, info: ValidationInfo):
        """Reject a BAN address and a manual address sent together."""
        return reject_ban_and_manual_adresse(value, info)


class BatimentCreate(BatimentFieldsBase):
    """Creation of a building through the API: the editable fields with
    ``nom`` required, plus the geometry, its RNB ids, the business id and
    the HPE block."""

    nom: SafeText = Field(..., description="Nom du bâtiment")
    emprise: MultiPolygon = Field(
        ..., description="Emprise au sol du bâtiment (géométrie)"
    )
    adresse_principale: str | AdresseCreate | None = Field(
        default=None,
        description="Adresse principale: soit cle_interop_ban (string), soit objet adresse complet",
        validation_alias="adressePrincipale",
    )
    id_metier: SafeTextOptional = Field(
        default=None,
        description="Identifiant métier du bâtiment",
    )
    rnbs: list[str] = Field(
        ...,
        min_length=1,
        description="Liste des IDs RNB associés au bâtiment",
    )
    hpe: BatimentHpeDataUpdate | None = Field(
        default=None, description="Données HPE du bâtiment"
    )

    @model_serializer(mode="wrap")
    def flatten_model(self, handler) -> dict[str, object]:
        """
        Flattens the submodels into fields on the main object
        """
        data = handler(self)

        fields_to_rename = {
            "hpe": {
                "niveau_hpe": "niveau_hpe",
                "reference_audit": "reference_audit",
                "date_realisation_audit": "date_realisation_audit",
                "date_envisagee_atteinte_hpe": "date_envisagee_atteinte_hpe",
                "date_atteinte_hpe": "date_atteinte_hpe",
            },
        }

        for field, rename_map in fields_to_rename.items():
            nested = data.get(field)

            if nested is None:
                data.pop(field, None)
                continue

            for subfield, value in data[field].items():
                data[rename_map.get(subfield, subfield)] = value
            data.pop(field, None)

        return data

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "nom": "Bâtiment A",
                    "usagePrincipal": "ecole",
                    "anneeConstruction": 1980,
                    "sirenProprietaire": "123456789",
                    "sirenOccupant": "123456789",
                    "estOccupationTotale": True,
                    "surfacePlancher": 500.0,
                    "estChauffeRefroidi": True,
                    "adressePrincipale": "94033_6216_00009",
                    "rnbs": ["RNB003", "RNB004"],
                }
            ]
        }
    )


class BatimentUpdate(BatimentFieldsBase):
    """Partial update of a building through the API: the editable fields plus
    the HPE block, and the geometry with its RNB ids (both or none).

    The geometry and the RNB set are replaced together: omitting both leaves
    them untouched, and an explicit ``null`` on either is refused (it would
    otherwise clear the RNB rows of the building).
    """

    hpe: BatimentHpeDataUpdate | None = Field(
        default=None, description="Données HPE du bâtiment"
    )

    emprise: Annotated[MultiPolygon | None, none_forbidden(EMPRISE_NON_NULL)] = Field(
        default=None, description="Emprise au sol du bâtiment (géométrie)"
    )
    rnbs: Annotated[list[str] | None, none_forbidden(RNBS_NON_NULL)] = Field(
        default=None,
        min_length=1,
        description="Liste des IDs RNB associés au bâtiment",
    )

    @model_validator(mode="after")
    def check_emprise_rnbs_consistency(self) -> BatimentUpdate:
        """The geometry and the RNB set are sent together, or not at all."""
        has_emprise = "emprise" in self.model_fields_set
        has_rnbs = "rnbs" in self.model_fields_set
        if has_emprise != has_rnbs:
            raise PydanticCustomError(
                error_type(ValidationErrorCodeEnum.emprise_rnbs_mismatch),
                EMPRISE_ET_RNB_INSEPARABLES,
            )
        return self

    @model_serializer(mode="wrap")
    def flatten_model(self, handler) -> dict[str, object]:
        """
        Flattens the submodels into fields on the main object
        """
        data = handler(self)

        fields_to_rename = {
            "hpe": {
                "niveau_hpe": "niveau_hpe",
                "reference_audit": "reference_audit",
                "date_realisation_audit": "date_realisation_audit",
                "date_envisagee_atteinte_hpe": "date_envisagee_atteinte_hpe",
                "date_atteinte_hpe": "date_atteinte_hpe",
            },
        }

        for field, rename_map in fields_to_rename.items():
            nested = data.get(field)

            if nested is None:
                data.pop(field, None)
                continue

            for subfield, value in data[field].items():
                data[rename_map.get(subfield, subfield)] = value
            data.pop(field, None)

        return data

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "nom": "Bâtiment A",
                    "usagePrincipal": "ecole",
                    "anneeConstruction": 1980,
                    "sirenProprietaire": "123456789",
                    "sirenOccupant": "123456789",
                    "estOccupationTotale": True,
                    "surfacePlancher": 100,
                    "estChauffeRefroidi": True,
                    "adressePrincipale": "94033_6216_00009",
                }
            ]
        }
    )


class BatimentDeleteParams(APIModel):
    """Query parameters for batiment deletion endpoint"""

    delete_pdl_ids: list[UUID] = Field(
        default=[],
        description=(
            "IDs des PDLs à supprimer avec le bâtiment (uniquement s'ils n'étaient "
            "affectés qu'à ce bâtiment) ; les autres PDLs sont dissociés selon "
            "leur cas (ligne supprimée ou bascule en mode sites)"
        ),
    )


class BatimentImpactPdlResponse(APIModel):
    """Effect of the batiment deletion on one attached PDL."""

    id: UUID
    pdl_identifier: str | None = None
    type_energie: EnergyTypeEnum
    percentage: float = Field(
        description="Part du PDL portée par ce bâtiment (somme de ses lignes)"
    )
    multi_site: bool
    mode: DistributionModeEnum = Field(description="Mode actuel de la distribution")
    effet: BatimentPdlEffetEnum = Field(
        description="Règle appliquée à la suppression du bâtiment"
    )
    devient_orphelin: bool = Field(
        description="Le PDL n'aura plus aucune ligne de distribution après suppression"
    )


class BatimentImpactResponse(APIModel):
    """Pre-deletion recap: PDLs attached to the batiment and what happens to them."""

    pdls: list[BatimentImpactPdlResponse]


class BatimentPdlBasculeSiteResponse(APIModel):
    site_id: UUID
    percentage: float


class BatimentPdlBasculeResponse(APIModel):
    """PDL switched to sites mode with its resulting distribution."""

    id: UUID
    distribution: list[BatimentPdlBasculeSiteResponse]


class BatimentPdlDissociationResponse(APIModel):
    """Effect of a batiment removal on its attached PDLs (never deleted).

    Shared by ``DELETE /batiments/{id}`` and the batiments removed through
    ``PATCH /sites/{id}``.
    """

    pdls_dissocies: list[UUID] = Field(
        description="PDLs mono-site dont la ligne du bâtiment a été retirée"
    )
    pdls_bascules_mode_site: list[BatimentPdlBasculeResponse] = Field(
        description="PDLs multi-site basculés en mode sites"
    )
    pdls_orphelins: list[UUID] = Field(
        description=(
            "Sous-ensemble de pdlsDissocies : PDLs sans plus aucune ligne de "
            "distribution (à redistribuer via PATCH /pdls/{id})"
        )
    )


class BatimentDeleteResponse(BatimentPdlDissociationResponse):
    """Outcome of a batiment deletion on its attached PDLs."""

    pdls_supprimes: list[UUID] = Field(
        description="PDLs supprimés (listés dans deletePdlIds)"
    )


class UsageBatimentResponse(APIModel):
    """One building usage: its stored id, its label and its display tokens."""

    id: UsageBatimentEnum = Field(
        description="Valeur stockée en base et attendue par l'API sur usagePrincipal"
    )
    libelle: str = Field(
        description="Libellé officiel affiché (colonne « Typologie » du modèle d'import)"
    )
    icone: str = Field(description="Nom de l'icône du design system")
    couleur: str = Field(
        description="Token de couleur du design system, sans l'enveloppe var(--…)"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "administratif",
                    "libelle": "Administratif et bureaux",
                    "icone": "admin_office",
                    "couleur": "other-light-wood",
                }
            ]
        }
    )
