"""Toolbox route about vehicle consumptions: entry without overwriting.

The other vehicle tools are the API router included as-is (``toolbox.py``).
The API's POST is excluded because it replaces the whole year (an energy left
out falls back to zero) and its PATCH needs an existing row: this route
creates or completes the year, writing only the energies it is given.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.consommation_vehicule import (
    ConsommationVehiculeSaisie,
    ConsommationVehiculeSaisieResponse,
)
from app.services import consommation_vehicule as consommation_vehicule_service
from app.services.authorization import authorize


router = APIRouter(prefix="/consommations-vehicules", tags=["consommations-vehicules"])


@router.post(
    "/saisie",
    operation_id="saisir_consommation_vehicules",
    response_model=ConsommationVehiculeSaisieResponse,
    summary="Saisir les consommations véhicules d'une année, énergie par énergie",
    description=(
        "Écrit une ou plusieurs énergies (essence, diesel, gaz, electrique) de la "
        "flotte d'un organisme pour une année. Chaque énergie fournie est écrite en "
        "entier (valeur, unité, nombre de véhicules : un champ omis prend sa valeur "
        "par défaut, 0 véhicule) ; les énergies non fournies gardent leur valeur "
        "enregistrée, ou 0 si l'année n'avait pas encore de ligne. Pour ajouter à "
        "une valeur existante, lire d'abord consommations_vehicules et envoyer le "
        "total. Unités : litre pour essence, diesel et gaz, kwh obligatoire pour "
        "l'électrique. `action` indique si la ligne a été créée ou complétée."
    ),
)
async def saisir_consommation_vehicules(
    data: ConsommationVehiculeSaisie,
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.flotte_vehicules,
        op_from="body:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ConsommationVehiculeSaisieResponse:
    consumption, action = await consommation_vehicule_service.create_or_merge(db, data)
    return ConsommationVehiculeSaisieResponse.from_saisie(consumption, action)
