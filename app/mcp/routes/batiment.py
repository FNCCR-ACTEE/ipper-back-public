"""Toolbox route about the buildings: partial update of one building.

Buildings are created with ``creer_site`` and never deleted from the MCP;
this module only exposes the per-building edit of ``PATCH /batiments/{id}``.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.models import Batiment
from app.schemas.batiment import BatimentSimpleResponse, BatimentUpdate
from app.schemas.site_preparation import BatimentMcpUpdate
from app.services import batiment as batiment_service
from app.services.authorization import load_and_authorize


router = APIRouter(prefix="/batiments", tags=["batiments"])


@router.patch(
    "/{batiment_id}",
    operation_id="modifier_batiment",
    response_model=BatimentSimpleResponse,
    summary="Modifier un bâtiment existant : nom, usage, année, surfaces, SIREN, adresse",
    description=(
        "Modification partielle d'un bâtiment d'un site : seuls les champs "
        "fournis changent (nom, usage principal, année de construction, SIREN "
        "propriétaire et occupant, occupation totale, surfaces plancher et "
        "chauffée, chauffage/refroidissement, adresse BAN ou manuelle). Mêmes "
        "validations, recalculs et historique que la modification depuis "
        "l'interface ; l'emprise, les RNB et les données HPE ne sont pas "
        "modifiables ici. "
        "L'identifiant du bâtiment vient de detail_site. Récapituler les "
        "changements (ancienne et nouvelle valeur) et obtenir l'accord de "
        "le membre avant d'appeler cet outil. Renvoie le bâtiment mis à jour."
    ),
)
async def update_batiment(
    batiment: Annotated[
        Batiment,
        Depends(
            load_and_authorize(
                "batiment_id",
                Batiment,
                PermissionEnum.write,
                ModuleEnum.sites_batiments,
            )
        ),
    ],
    payload: BatimentMcpUpdate,
    db: AsyncSession = Depends(get_db),
) -> Batiment:
    update = BatimentUpdate.model_validate(payload.model_dump(exclude_unset=True))
    await batiment_service.update_batiment(db, batiment, update)
    return await batiment_service.get_batiment_by_id(db, batiment.id)
