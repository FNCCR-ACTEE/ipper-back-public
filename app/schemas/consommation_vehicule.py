"""Pydantic schemas for vehicle consumption - Wide table design.

Simplified API schemas with all 4 energy types in single request/response.
Replaces the old 2-schema structure (global vs detail modes).
"""

from datetime import datetime
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator

from app.enums.saisie_vehicule_action import SaisieVehiculeActionEnum
from app.enums.unite_consommation import UniteConsommationEnum
from app.models.consommation_vehicule import ConsommationVehicule
from app.schemas.base import APIModel


def _ensure_annee_not_too_far(annee: int) -> None:
    """Refuse a year beyond the current one + 1 (entry for the upcoming year)."""
    max_annee = datetime.now().year + 1
    if annee > max_annee:
        raise ValueError(
            f"L'année ne peut pas être supérieure à {max_annee} (année courante + 1)"
        )


class ConsommationVehiculeListParams(APIModel):
    """Query parameters for listing vehicle consumptions."""

    op_id: str = Field(description="SIREN de l'organisme public")
    annee: int | None = Field(
        None, ge=2021, description="Filtrer par année (optionnel)"
    )


class ConsommationVehiculeByEnergieCreate(APIModel):
    """Schema for one energy type consumption input.

    All fields optional in request (defaults applied).
    If valeur=0, represents "no consumption for this energy".
    """

    valeur: float = Field(
        default=0,
        ge=0,
        description="Valeur consommation (≥0, défaut 0)",
    )
    unit: UniteConsommationEnum = Field(
        default=UniteConsommationEnum.litre,
        description="Unité: litre (L) ou kwh (kWh) - défaut litre",
    )
    nombre_vehicules: int = Field(
        default=0,
        ge=0,
        description="Nombre véhicules (≥0, défaut 0)",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"valeur": 1000.0, "unit": "litre", "nombreVehicules": 10},
                {"valeur": 5000.0, "unit": "kwh", "nombreVehicules": 3},
            ]
        }
    )


class ConsommationVehiculeCreate(APIModel):
    """Schema for creating/replacing vehicle consumption.

    Single endpoint handles all 4 energy types.
    All energies optional (default to 0 if not provided).

    Atomic operation: All 4 energies created/updated together.
    If (op_id, annee) exists → DELETE + INSERT (replacement).
    """

    op_id: str = Field(description="SIREN organisme")
    annee: int = Field(ge=2021, description="Année consommation (≥2021)")

    # All 4 energies (optional, default to 0)
    essence: ConsommationVehiculeByEnergieCreate = Field(
        default_factory=ConsommationVehiculeByEnergieCreate,
        description="Consommation essence (défaut: 0)",
    )
    diesel: ConsommationVehiculeByEnergieCreate = Field(
        default_factory=ConsommationVehiculeByEnergieCreate,
        description="Consommation diesel (défaut: 0)",
    )
    gaz: ConsommationVehiculeByEnergieCreate = Field(
        default_factory=ConsommationVehiculeByEnergieCreate,
        description="Consommation gaz non-routier (défaut: 0)",
    )
    electrique: ConsommationVehiculeByEnergieCreate = Field(
        default_factory=lambda: ConsommationVehiculeByEnergieCreate(
            unit=UniteConsommationEnum.kwh
        ),
        description="Consommation électrique (défaut: 0, unit: kwh)",
    )

    @model_validator(mode="after")
    def validate_electrique_pas_litre(self) -> ConsommationVehiculeCreate:
        """Électrique cannot use 'litre' unit."""
        if self.electrique.unit == UniteConsommationEnum.litre:
            raise ValueError(
                "L'électrique ne peut pas utiliser l'unité 'litre' (utilisez uniquement 'kwh')"
            )
        return self

    @model_validator(mode="after")
    def validate_annee_max(self) -> ConsommationVehiculeCreate:
        """Validate that year is not in the distant future."""
        _ensure_annee_not_too_far(self.annee)
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "opId": "219400801",
                    "annee": 2024,
                    "essence": {
                        "valeur": 1000.0,
                        "unit": "litre",
                        "nombreVehicules": 10,
                    },
                    "diesel": {
                        "valeur": 1500.0,
                        "unit": "litre",
                        "nombreVehicules": 12,
                    },
                    "gaz": {"valeur": 0, "unit": "litre", "nombreVehicules": 0},
                    "electrique": {
                        "valeur": 5000.0,
                        "unit": "kwh",
                        "nombreVehicules": 3,
                    },
                },
                {
                    "opId": "219400801",
                    "annee": 2025,
                    "essence": {},  # Défauts appliqués (valeur=0)
                    "diesel": {
                        "valeur": 2000.0,
                        "unit": "litre",
                        "nombreVehicules": 15,
                    },
                    "gaz": {},
                    "electrique": {"valeur": 8000.0},  # unit=kwh par défaut
                },
            ]
        }
    )


class ConsommationVehiculeUpdate(APIModel):
    """Schema for partial update of vehicle consumption.

    Updates only provided energies, others remain unchanged.
    Recalculates kWh for modified energies only.

    Example: Update only essence and diesel, leave gaz and electrique unchanged.
    """

    essence: ConsommationVehiculeByEnergieCreate | None = Field(
        None, description="Essence à mettre à jour (optionnel)"
    )
    diesel: ConsommationVehiculeByEnergieCreate | None = Field(
        None, description="Diesel à mettre à jour (optionnel)"
    )
    gaz: ConsommationVehiculeByEnergieCreate | None = Field(
        None, description="Gaz à mettre à jour (optionnel)"
    )
    electrique: ConsommationVehiculeByEnergieCreate | None = Field(
        None, description="Électrique à mettre à jour (optionnel)"
    )

    @model_validator(mode="after")
    def validate_at_least_one_energy(self) -> ConsommationVehiculeUpdate:
        """At least one energy must be provided for PATCH."""
        if not any([self.essence, self.diesel, self.gaz, self.electrique]):
            raise ValueError(
                "Au moins une énergie doit être fournie pour une mise à jour partielle"
            )
        return self

    @model_validator(mode="after")
    def validate_electrique_pas_litre(self) -> ConsommationVehiculeUpdate:
        """Électrique cannot use 'litre' unit."""
        if self.electrique and self.electrique.unit == UniteConsommationEnum.litre:
            raise ValueError(
                "L'électrique ne peut pas utiliser l'unité 'litre' (utilisez uniquement 'kwh')"
            )
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "essence": {
                        "valeur": 1200.0,
                        "unit": "litre",
                        "nombreVehicules": 11,
                    },
                    # diesel, gaz, electrique non fournis = inchangés
                },
                {
                    "diesel": {
                        "valeur": 2500.0,
                        "unit": "litre",
                        "nombreVehicules": 18,
                    },
                    "electrique": {"valeur": 6000.0, "unit": "kwh"},
                    # essence, gaz non fournis = inchangés
                },
            ]
        }
    )


class ConsommationVehiculeByEnergieResponse(APIModel):
    """Response for one energy type."""

    valeur: float
    unit: UniteConsommationEnum
    nombre_vehicules: int

    model_config = ConfigDict(from_attributes=True)


class ConsommationVehiculeResponse(APIModel):
    """Response for complete vehicle consumption.

    Always returns all 4 energy types (even if valeur=0).
    Ensures consistent structure for frontend/charts.
    Includes consommation_kwh_totale (sum of all 4 energies).
    """

    id: UUID
    op_id: str
    annee: int

    # All 4 energies always present (never null)
    essence: ConsommationVehiculeByEnergieResponse
    diesel: ConsommationVehiculeByEnergieResponse
    gaz: ConsommationVehiculeByEnergieResponse
    electrique: ConsommationVehiculeByEnergieResponse

    created_at: datetime
    updated_at: datetime

    @model_validator(mode="before")
    @classmethod
    def build_energy_responses(cls, data):
        """Build nested energy response objects from flat model fields."""
        # Handle SQLAlchemy model objects
        if hasattr(data, "__dict__"):
            model_dict = {
                k: v for k, v in data.__dict__.items() if not k.startswith("_")
            }
        elif isinstance(data, dict):
            model_dict = data
        else:
            return data

        # Build nested structures for each energy
        result = model_dict.copy()

        result["essence"] = {
            "valeur": model_dict.get("essence_valeur", 0),
            "unit": model_dict.get("essence_unit", "litre"),
            "nombre_vehicules": model_dict.get("essence_nombre_vehicules", 0),
        }
        result["diesel"] = {
            "valeur": model_dict.get("diesel_valeur", 0),
            "unit": model_dict.get("diesel_unit", "litre"),
            "nombre_vehicules": model_dict.get("diesel_nombre_vehicules", 0),
        }
        result["gaz"] = {
            "valeur": model_dict.get("gaz_valeur", 0),
            "unit": model_dict.get("gaz_unit", "litre"),
            "nombre_vehicules": model_dict.get("gaz_nombre_vehicules", 0),
        }
        result["electrique"] = {
            "valeur": model_dict.get("electrique_valeur", 0),
            "unit": model_dict.get("electrique_unit", "kwh"),
            "nombre_vehicules": model_dict.get("electrique_nombre_vehicules", 0),
        }

        return result

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                    "opId": "219400801",
                    "annee": 2024,
                    "essence": {
                        "valeur": 1000.0,
                        "unit": "litre",
                        "nombreVehicules": 10,
                    },
                    "diesel": {
                        "valeur": 1500.0,
                        "unit": "litre",
                        "nombreVehicules": 12,
                    },
                    "gaz": {
                        "valeur": 0,
                        "unit": "litre",
                        "nombreVehicules": 0,
                    },
                    "electrique": {
                        "valeur": 5000.0,
                        "unit": "kwh",
                        "nombreVehicules": 3,
                    },
                    "createdAt": "2024-02-20T14:30:00Z",
                    "updatedAt": "2024-02-20T14:30:00Z",
                }
            ]
        },
    )


class ConsommationVehiculeSaisie(ConsommationVehiculeUpdate):
    """Entry of one or more energies for (OP, year), without overwriting.

    Body of the MCP ``saisir_consommation_vehicules`` tool: the PATCH energies
    (at least one, electricity never in litres) plus the row key. The energies
    left out keep their stored value, or zero when the year has no row yet.
    """

    op_id: str = Field(description="SIREN de l'organisme public")
    annee: int = Field(ge=2021, description="Année de consommation (≥2021)")

    @model_validator(mode="after")
    def validate_annee_max(self) -> ConsommationVehiculeSaisie:
        """Same year bound as the creation, checked before any DB access."""
        _ensure_annee_not_too_far(self.annee)
        return self


class ConsommationVehiculeSaisieResponse(ConsommationVehiculeResponse):
    """Vehicle consumption row after an entry, with what the entry did."""

    action: SaisieVehiculeActionEnum = Field(
        description=(
            "creee : l'année n'avait pas de ligne, elle a été créée (énergies non "
            "fournies à 0) ; completee : la ligne existante a été conservée et "
            "seules les énergies fournies ont été écrites"
        )
    )

    @classmethod
    def from_saisie(
        cls, consumption: ConsommationVehicule, action: SaisieVehiculeActionEnum
    ) -> ConsommationVehiculeSaisieResponse:
        """Build the response from the stored row and the entry's action."""
        flat = {k: v for k, v in consumption.__dict__.items() if not k.startswith("_")}
        return cls.model_validate({**flat, "action": action})
