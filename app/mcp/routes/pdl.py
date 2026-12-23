"""Toolbox routes about the PDL: guarded deletions.

The other PDL tools are the API router included as-is (``toolbox.py``).
Deleting a PDL, or every manual consumption / delivery of a PDL, gets its own
route to add the safeguard the API does not have: the PDL identifier must be
repeated, after a recap shown to the member.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.pdl import PdlIdentifiantMismatchError
from app.models import PDL
from app.schemas.pdl import (
    PDLDeletionSummaryResponse,
    PDLDonneesDeletionSummaryResponse,
    PDLIdentifierConfirmationParams,
    PDLMcpDeleteParams,
)
from app.services import pdl as pdl_service
from app.services.authorization import load_and_authorize


router = APIRouter(prefix="/pdls", tags=["pdls"])


def _ensure_identifier_matches(pdl: PDL, pdl_identifier: str) -> None:
    """Refuse a deletion whose repeated identifier is not the PDL's."""
    if pdl_identifier.strip() != (pdl.pdl_identifier or "").strip():
        raise PdlIdentifiantMismatchError(pdl.id, pdl_identifier, pdl.pdl_identifier)


@router.delete(
    "/{pdl_id}/suppression",
    operation_id="supprimer_pdl",
    response_model=PDLDeletionSummaryResponse,
    summary="Supprimer un PDL et ses consommations",
    description=(
        "Suppression définitive d'un PDL : ses consommations et livraisons sont "
        "supprimées, les sites et bâtiments auxquels il était réparti sont "
        "détachés. `pdlIdentifier` doit être l'identifiant exact du PDL. "
        "Appeler d'abord recapitulatif_suppression_pdl, présenter à "
        "le membre ce qui va être supprimé (sites détachés, nombre de "
        "consommations et de livraisons) et obtenir son accord explicite avant "
        "d'appeler cet outil, qui renvoie le même récapitulatif. Irréversible."
    ),
)
async def delete_pdl(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.delete, ModuleEnum.energies_pdl
            )
        ),
    ],
    params: Annotated[PDLMcpDeleteParams, Query()],
    db: AsyncSession = Depends(get_db),
) -> PDLDeletionSummaryResponse:
    _ensure_identifier_matches(pdl, params.pdl_identifier)
    # Refetch for polymorphism, as the API route does
    pdl = await pdl_service.get_pdl(db, pdl.id)
    summary = await pdl_service.get_pdl_deletion_summary(db, pdl)
    await pdl_service.delete_pdl(db, pdl, motif=params.motif)
    return summary


@router.get(
    "/{pdl_id}/donnees/recapitulatif-suppression",
    operation_id="recapitulatif_suppression_consommations_pdl",
    response_model=PDLDonneesDeletionSummaryResponse,
    summary="Aperçu de la suppression des consommations ou livraisons d'un PDL",
    description=(
        "Aperçu, sans rien modifier, de ce que supprimerait "
        "supprimer_consommations_pdl, le PDL lui-même étant conservé. PDL réseau : "
        "nombre de consommations mensuelles saisies à la main, mois télérelevés "
        "conservés, période et total en kWh. PDL hors réseau : nombre de "
        "livraisons, période et quantité totale par unité saisie. Compteur "
        "d'eau : nombre d'années saisies, période et volume total en m³."
    ),
)
async def get_pdl_donnees_deletion_summary(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> PDLDonneesDeletionSummaryResponse:
    # Refetch for polymorphism (unit of an off-network PDL)
    pdl = await pdl_service.get_pdl(db, pdl.id)
    return await pdl_service.get_pdl_donnees_deletion_summary(db, pdl)


@router.delete(
    "/{pdl_id}/donnees",
    operation_id="supprimer_consommations_pdl",
    response_model=PDLDonneesDeletionSummaryResponse,
    summary="Supprimer toutes les consommations saisies ou livraisons d'un PDL",
    description=(
        "Suppression définitive des données d'un PDL, qui est conservé : ses "
        "consommations mensuelles saisies à la main (PDL réseau ; les mois "
        "télérelevés restent, avec leur éventuelle correction), toutes ses "
        "livraisons (PDL hors réseau) ou toutes ses années de consommation "
        "(compteur d'eau). `pdlIdentifier` doit être l'identifiant "
        "exact du PDL. Appeler d'abord recapitulatif_suppression_consommations_pdl, "
        "présenter au membre ce qui va être supprimé (nombre de lignes, période, "
        "total) et obtenir son accord explicite avant d'appeler cet outil, qui "
        "renvoie le même récapitulatif. Irréversible."
    ),
)
async def delete_pdl_donnees(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.delete, ModuleEnum.energies_pdl
            )
        ),
    ],
    params: Annotated[PDLIdentifierConfirmationParams, Query()],
    db: AsyncSession = Depends(get_db),
) -> PDLDonneesDeletionSummaryResponse:
    _ensure_identifier_matches(pdl, params.pdl_identifier)
    pdl = await pdl_service.get_pdl(db, pdl.id)
    summary = await pdl_service.get_pdl_donnees_deletion_summary(db, pdl)
    await pdl_service.delete_pdl_donnees(db, pdl)
    return summary
