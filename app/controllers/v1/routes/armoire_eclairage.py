from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.models import ArmoireEclairage
from app.schemas.armoire_eclairage import (
    ArmoireEclairageCreateRequest,
    ArmoireEclairageResponse,
    ArmoireEclairageUpdate,
)
from app.services import armoire_eclairage as armoire_service
from app.services.authorization import authorize, load_and_authorize


router = APIRouter(prefix="/armoires", dependencies=[Depends(current_user_dependency)])


@router.post(
    "",
    summary="Create the armoire of a public lighting PDL",
    description=(
        "Crée l'armoire d'un compteur d'éclairage public qui n'en a pas encore "
        "(créé sans nom ni adresse). L'armoire doit avoir un nom ou une adresse "
        "BAN (avec numéro), ou les deux."
    ),
    responses={
        201: {"description": "Armoire créée"},
        409: {"description": "Le PDL a déjà une armoire"},
        422: {"description": "PDL non rattaché à l'éclairage public, ou armoire vide"},
    },
    status_code=201,
)
async def create_armoire(
    payload: ArmoireEclairageCreateRequest,
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.energies_pdl,
        op_from="body:pdl_id:PDL",
    ),
    db: AsyncSession = Depends(get_db),
) -> ArmoireEclairageResponse:
    armoire = await armoire_service.create_armoire_for_pdl(db, payload.pdl_id, payload)
    armoire = await armoire_service.get_armoire(db, armoire.id)
    return armoire_service.build_armoire_response(armoire)


@router.patch(
    "/{armoire_id}",
    summary="Update the armoire of a public lighting PDL",
    description=(
        "Modifie le nom et/ou l'adresse BAN d'une armoire. Seuls les champs "
        "envoyés changent, `null` efface le champ ; l'armoire doit garder un "
        "nom ou une adresse."
    ),
    responses={
        200: {"description": "Armoire modifiée"},
        404: {"description": "Armoire introuvable"},
        422: {"description": "L'armoire n'aurait plus ni nom ni adresse"},
    },
    status_code=200,
)
async def update_armoire(
    armoire: Annotated[
        ArmoireEclairage,
        Depends(
            load_and_authorize(
                "armoire_id",
                ArmoireEclairage,
                PermissionEnum.write,
                ModuleEnum.energies_pdl,
            )
        ),
    ],
    payload: ArmoireEclairageUpdate,
    db: AsyncSession = Depends(get_db),
) -> ArmoireEclairageResponse:
    armoire = await armoire_service.update_armoire(db, armoire, payload)
    armoire = await armoire_service.get_armoire(db, armoire.id)
    return armoire_service.build_armoire_response(armoire)
