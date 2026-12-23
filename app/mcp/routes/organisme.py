"""Toolbox routes about the organismes publics (OP)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.schemas.base import APIModel
from app.schemas.organisme_public import (
    OrganismePublicResponse,
    OrganismePublicSimple,
)
from app.schemas.pagination import ListResponse
from app.services import organisme_public as organisme_public_service
from app.services.authorization import authorize_authenticated


router = APIRouter(prefix="/organismes", tags=["organismes"])


class OrganismeRechercheParams(APIModel):
    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2)] = Field(
        description="Fragment du nom (ex. « Colombes ») ou début du SIREN (9 chiffres).",
    )
    limit: int = Field(
        default=20, ge=1, le=100, description="Nombre maximum de résultats."
    )


@router.get(
    "",
    operation_id="rechercher_organisme",
    response_model=ListResponse[OrganismePublicSimple],
    summary="Rechercher un organisme public (commune, EPCI, syndicat…) par nom ou SIREN",
    description=(
        "Renvoie les organismes publics dont le nom contient le texte, ou dont le "
        "SIREN commence par les chiffres saisis (le SIREN exact arrive en premier). "
        "L'identifiant renvoyé (`id`, = SIREN) est l'`op_id` attendu par les autres "
        "outils. En cas d'homonymes (ex. plusieurs « Saint-Martin »), demander à "
        "le membre de préciser avant de choisir."
    ),
)
async def search_organismes(
    params: Annotated[OrganismeRechercheParams, Query()],
    _auth=authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[OrganismePublicSimple]:
    items = await organisme_public_service.search_ops(db, params.q, params.limit)
    return ListResponse[OrganismePublicSimple](items=items, total=len(items))


@router.get(
    "/{op_id}",
    operation_id="detail_organisme",
    response_model=OrganismePublicResponse,
    summary="Fiche d'un organisme public à partir de son SIREN",
    description=(
        "Renvoie le nom, le type (commune, epci, syndicat…) et l'origine de la "
        "création d'un organisme public. 404 si le SIREN n'est pas référencé dans IPPER."
    ),
)
async def get_organisme(
    op_id: str,
    _auth=authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> OrganismePublicResponse:
    return await organisme_public_service.get_op_by_siren_or_raise404(db, op_id)
