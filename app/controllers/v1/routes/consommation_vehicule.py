"""Vehicle consumption API endpoints.

CRUD operations for vehicle consumption with automatic kWh calculation.
All 4 energy types (essence, diesel, gaz, electric) in one request/response.

All endpoints require authentication validation.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.openapi.models import Example
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.energie import LITERS_TO_KWH_RATE
from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.energie_vehicule import EnergieVehiculeEnum
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.consommation_vehicule import ConsommationVehiculeNotFoundByIdError
from app.models import ConsommationVehicule
from app.schemas.consommation_vehicule import (
    ConsommationVehiculeCreate,
    ConsommationVehiculeListParams,
    ConsommationVehiculeResponse,
    ConsommationVehiculeUpdate,
)
from app.schemas.pagination import ListResponse
from app.schemas.user import UserResponse
from app.services.authorization import (
    authorize,
    authorize_authenticated,
    load_and_authorize,
)
from app.services.consommation_vehicule import (
    create_or_replace,
    delete_one,
    list_by_op,
    patch,
)


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/consommations-vehicules",
    dependencies=[Depends(current_user_dependency)],
)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# ENERGY CONVERSION RATES - MASQUÉ POUR D2E (sera réactivé plus tard)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━


class EnergieConversionRate(BaseModel):
    """Energy conversion rate for one energy type."""

    energie: str = Field(
        description="Type d'énergie (essence, diesel, gaz, électrique)"
    )
    facteur_kwh_par_litre: float = Field(
        description="Facteur de conversion L → kWh (kWh/L)"
    )
    source: str = Field(description="Source du facteur de conversion")


class ConversionRatesResponse(BaseModel):
    """Response containing all energy conversion rates."""

    taux_conversion: list[EnergieConversionRate] = Field(
        description="Taux de conversion par type d'énergie"
    )
    description: str = Field(description="Description de l'utilisation des taux")
    source_url: str = Field(description="URL de la source de référence ADEME")


@router.get(
    "/conversion-rates",
    response_model=ConversionRatesResponse,
    summary="Get energy conversion rates",
    include_in_schema=False,  # MASQUÉ du Swagger pour D2E (sera réactivé plus tard)
    description="""
Récupère les taux de conversion énergétique utilisés par l'application.

Ces taux permettent de convertir les consommations en litres vers des kilowattheures (kWh).

**Énergies supportées**:
- **essence**: Essence/gazole SP95/SP98
- **diesel**: Gazole/Diesel
- **gaz**: GPL (Gaz de Pétrole Liquéfié) ou GNR (Gaz Non-Routier)
- **électrique**: Électrique (pas de conversion, facteur = 1.0)

Tous les facteurs sont basés sur les données officielles ADEME (Agence de la transition écologique).

**Utilisation frontend**:
- Affichage dans des tooltips lors de la saisie
- Explication des calculs dans l'aide
- Transparence sur la méthodologie
    """,
    responses={
        200: {
            "description": "Taux de conversion récupérés avec succès",
            "content": {
                "application/json": {
                    "example": {
                        "tauxConversion": [
                            {
                                "energie": "essence",
                                "facteurKwhParLitre": 9.1,
                                "source": "ADEME Base Carbone (44.0 GJ/T × 0.747 kg/L)",
                            },
                            {
                                "energie": "diesel",
                                "facteurKwhParLitre": 9.7,
                                "source": "ADEME Base Carbone (42.6 GJ/T × 0.832 kg/L)",
                            },
                            {
                                "energie": "gaz",
                                "facteurKwhParLitre": 9.3,
                                "source": "ADEME Base Carbone (GPL/GNR)",
                            },
                            {
                                "energie": "electrique",
                                "facteurKwhParLitre": 1.0,
                                "source": "Direct kWh (pas de conversion)",
                            },
                        ],
                        "description": "Facteurs de conversion basés sur le Pouvoir Calorifique Inférieur (PCI) de chaque carburant",
                        "sourceUrl": "https://prod-basecarbonesolo.ademe-dri.fr/documentation/UPLOAD_DOC_FR/index.htm?pci_et_masse_volumique.htm",
                    }
                }
            },
        }
    },
)
async def list_conversion_rates() -> ConversionRatesResponse:
    """Get energy conversion rates used by the application.

    Returns conversion factors for liters → kWh for all supported energy types.
    Useful for displaying in frontend tooltips and providing transparency.
    """
    taux = [
        EnergieConversionRate(
            energie="essence",
            facteur_kwh_par_litre=LITERS_TO_KWH_RATE[EnergieVehiculeEnum.essence],
            source="ADEME Base Carbone (44.0 GJ/T × 0.747 kg/L)",
        ),
        EnergieConversionRate(
            energie="diesel",
            facteur_kwh_par_litre=LITERS_TO_KWH_RATE[EnergieVehiculeEnum.diesel],
            source="ADEME Base Carbone (42.6 GJ/T × 0.832 kg/L)",
        ),
        EnergieConversionRate(
            energie="gaz",
            facteur_kwh_par_litre=LITERS_TO_KWH_RATE[EnergieVehiculeEnum.gaz],
            source="ADEME Base Carbone (GPL/GNR)",
        ),
        EnergieConversionRate(
            energie="electrique",
            facteur_kwh_par_litre=LITERS_TO_KWH_RATE[EnergieVehiculeEnum.electrique],
            source="Direct kWh (pas de conversion)",
        ),
    ]

    return ConversionRatesResponse(
        taux_conversion=taux,
        description=(
            "Facteurs de conversion basés sur le Pouvoir Calorifique Inférieur (PCI) de chaque carburant. "
            "Utilisés pour convertir les litres de carburant en kilowattheures (kWh) équivalents."
        ),
        source_url="https://prod-basecarbonesolo.ademe-dri.fr/documentation/UPLOAD_DOC_FR/index.htm?pci_et_masse_volumique.htm",
    )


# OpenAPI examples for vehicle consumption creation
create_consommation_examples: dict[str, Example] = {
    "all_energies": {
        "summary": "All 4 energies with values",
        "description": "Create consumption with all 4 energy types (essence, diesel, gaz, électrique)",
        "value": {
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
    },
    "defaults_applied": {
        "summary": "Minimal input (defaults applied)",
        "description": "Only provide non-zero energies, others default to 0",
        "value": {
            "opId": "219400801",
            "annee": 2025,
            "diesel": {"valeur": 2000.0, "unit": "litre", "nombreVehicules": 15},
            "electrique": {"valeur": 8000.0},  # unit defaults to kwh
        },
    },
    "electric_only": {
        "summary": "Electric vehicles only",
        "description": "Only électrique energy type, others default to 0",
        "value": {
            "opId": "219400801",
            "annee": 2025,
            "electrique": {
                "valeur": 15000.0,
                "unit": "kwh",
                "nombreVehicules": 20,
            },
        },
    },
    "fossil_fuels": {
        "summary": "Fossil fuels only (essence + diesel)",
        "description": "Traditional fuel vehicles without electric",
        "value": {
            "opId": "219400801",
            "annee": 2024,
            "essence": {"valeur": 800.0, "unit": "litre", "nombreVehicules": 8},
            "diesel": {"valeur": 1200.0, "unit": "litre", "nombreVehicules": 10},
        },
    },
}

# OpenAPI examples for PATCH partial updates
patch_consommation_examples: dict[str, Example] = {
    "update_essence_only": {
        "summary": "Update essence only",
        "description": "Partial update - only essence modified, others unchanged",
        "value": {
            "essence": {"valeur": 1200.0, "unit": "litre", "nombreVehicules": 11},
        },
    },
    "update_diesel_electric": {
        "summary": "Update diesel and electric",
        "description": "Partial update - diesel and électrique modified, essence and gaz unchanged",
        "value": {
            "diesel": {"valeur": 2500.0, "unit": "litre", "nombreVehicules": 18},
            "electrique": {"valeur": 6000.0, "unit": "kwh"},
        },
    },
}


@router.get(
    "",
    response_model=ListResponse[ConsommationVehiculeResponse],
    summary="List vehicle consumptions",
    description="""
List all vehicle consumption records for an organization.

- Results sorted by year descending (most recent first)
- Always returns all 4 energy types for each record
- Includes calculated kWh for each energy and total
- **Optional year filter**: Add `annee` query param to get a specific year

💡 **Examples**:
- All years: /consommations-vehicules?opId=219400801
- Specific year: /consommations-vehicules?opId=219400801&annee=2024
    """,
    responses={
        200: {"description": "List of consumptions"},
        404: {"description": "Organization not found"},
    },
)
async def list_vehicle_consumptions(
    params: Annotated[ConsommationVehiculeListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.flotte_vehicules,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[ConsommationVehiculeResponse]:
    """List all vehicle consumptions for an organization (with optional year filter)."""
    consumptions = await list_by_op(db, params.op_id, params.annee)
    return ListResponse(
        items=[ConsommationVehiculeResponse.model_validate(c) for c in consumptions],
        total=len(consumptions),
    )


@router.get(
    "/{consumption_id}",
    response_model=ConsommationVehiculeResponse,
    summary="Get vehicle consumption by UUID",
    description="""
Retrieve vehicle consumption data by UUID.

- Returns consumption with all 4 energy types
- Includes calculated kWh for each energy and total

**Example**: /consommations-vehicules/d5f7e8a9-1b2c-3d4e-5f6a-7b8c9d0e1f2a
    """,
    responses={
        200: {"description": "Consumption data"},
        404: {"description": "Consumption not found"},
    },
)
async def get_vehicle_consumption(
    consumption: Annotated[
        ConsommationVehicule,
        Depends(
            load_and_authorize(
                "consumption_id",
                ConsommationVehicule,
                PermissionEnum.read,
                ModuleEnum.flotte_vehicules,
            )
        ),
    ],
) -> ConsommationVehicule:
    """Get consumption by UUID."""
    return consumption


@router.post(
    "",
    response_model=ConsommationVehiculeResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create or replace vehicle consumption",
    description="""
Create or replace a vehicle consumption record for all 4 energy types.

- **CREATE OR REPLACE pattern**: If consumption exists for (op_id, annee), it will be deleted and replaced
- **All 4 energies in one request**: essence, diesel, gaz, électrique
- **Default to zero**: Energies not provided default to 0 (guaranteed chart data)
- **Automatic kWh calculation**: Litre → kWh using ADEME factors, kWh → direct
- **Total kWh**: Automatically calculated as sum of all 4 energies

**Units**:
- `litre`: Liters of fuel (essence, diesel, gaz) → converted to kWh via ADEME factors
- `kwh`: Direct kWh (électrique only)

**Example**: POST /consommations-vehicules with opId in request body
    """,
    responses={
        201: {"description": "Consumption created successfully"},
        404: {"description": "Organization not found"},
        422: {"description": "Validation error"},
    },
)
async def create_vehicle_consumption(
    data: Annotated[
        ConsommationVehiculeCreate,
        Body(openapi_examples=create_consommation_examples),
    ],
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.flotte_vehicules,
        op_from="body:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationVehiculeResponse:
    """Create or replace a vehicle consumption record."""
    consumption = await create_or_replace(db=db, op_id=data.op_id, data=data)

    logger.info(
        f"Created vehicle consumption for OP {data.op_id}, year {data.annee} "
        f"(total: {consumption.consommation_kwh_totale} kWh) by user {current_user.email}"
    )

    return ConsommationVehiculeResponse.model_validate(consumption)


@router.patch(
    "/{consumption_id}",
    response_model=ConsommationVehiculeResponse,
    summary="Partially update vehicle consumption",
    description="""
Partially update a vehicle consumption record.

- **Only provided energies are updated**, others remain unchanged
- **kWh recalculated** for modified energies only
- **Total kWh recalculated** from all 4 energies (including unchanged ones)
- At least one energy must be provided

**Example**: Update only essence and diesel, leave gaz and électrique unchanged
    """,
    responses={
        200: {"description": "Consumption updated successfully"},
        404: {"description": "Consumption not found"},
        422: {"description": "Validation error (no energies provided)"},
    },
)
async def update_vehicle_consumption(
    consumption: Annotated[
        ConsommationVehicule,
        Depends(
            load_and_authorize(
                "consumption_id",
                ConsommationVehicule,
                PermissionEnum.write,
                ModuleEnum.flotte_vehicules,
            )
        ),
    ],
    data: Annotated[
        ConsommationVehiculeUpdate,
        Body(openapi_examples=patch_consommation_examples),
    ],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationVehiculeResponse:
    """Partially update a vehicle consumption record."""
    # Apply partial update (consumption already validated by load_and_authorize)
    updated_consumption = await patch(db=db, consumption_id=consumption.id, data=data)

    logger.info(
        f"Updated vehicle consumption {consumption.id} (OP {updated_consumption.op_id}, year {updated_consumption.annee}) "
        f"- new total: {updated_consumption.consommation_kwh_totale} kWh by user {current_user.email}"
    )

    return ConsommationVehiculeResponse.model_validate(updated_consumption)


@router.delete(
    "/{consumption_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete vehicle consumption",
    description="""
Delete vehicle consumption record by UUID.

- Deletes entire consumption row (all 4 energies)
- Returns 204 No Content on success
- Returns 404 if consumption does not exist

**Example**: DELETE /consommations-vehicules/d5f7e8a9-1b2c-3d4e-5f6a-7b8c9d0e1f2a
    """,
    responses={
        204: {"description": "Consumption deleted successfully"},
        404: {"description": "Consumption not found"},
    },
)
async def delete_vehicle_consumption(
    consumption: Annotated[
        ConsommationVehicule,
        Depends(
            load_and_authorize(
                "consumption_id",
                ConsommationVehicule,
                PermissionEnum.write,
                ModuleEnum.flotte_vehicules,
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> None:
    """Delete consumption by UUID."""
    deleted = await delete_one(db=db, consumption=consumption)

    if not deleted:
        raise ConsommationVehiculeNotFoundByIdError(consumption.id)

    logger.info(
        f"Deleted vehicle consumption {consumption.id} (OP {consumption.op_id}, year {consumption.annee}) "
        f"by user {current_user.email}"
    )
