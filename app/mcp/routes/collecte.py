"""Toolbox routes about the Enedis readings collection.

The collection itself needs no tool: creating a PDL on an OP with an active
Enedis consent queues its full-history backfill on the worker. These two
read-only routes (thin layers over ``services.collecte``) tell the model where things stand, before (consent of the
OP, environment flags) and after (per-PDL watermark) a PDL is created.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.models import PDL
from app.schemas.collecte import (
    ConsentementOrganismeResponse,
    StatutCollectePdlResponse,
)
from app.services import (
    collecte as collecte_service,
    organisme_public as organisme_public_service,
)
from app.services.authorization import authorize, load_and_authorize


router = APIRouter(prefix="/collecte", tags=["collecte"])


@router.get(
    "/organismes/{op_id}",
    operation_id="consentement_organisme",
    response_model=ConsentementOrganismeResponse,
    summary="Consentement Enedis d'un organisme et état de la collecte de ses consommations",
    description=(
        "À appeler avant de créer ou vérifier un PDL électricité et avant de "
        "présenter des consommations. Renvoie si l'organisme a un consentement "
        "Enedis actif (qui l'a accordé, quand), le nombre de PDL électricité "
        "éligibles et ceux dont l'historique n'est pas encore récupéré, et deux "
        "drapeaux d'environnement : `collecteEnedisActive` (collecte globalement "
        "activée) et `collecteSimulee` (mock du SGE : consommations fictives, à "
        "annoncer explicitement au membre). Sans consentement actif, les "
        "consommations ne sont pas collectées et la vérification auprès du "
        "distributeur ne renvoie pas les données techniques ; le consentement "
        "s'accorde depuis l'interface IPPER, pas depuis cet assistant. 404 si le "
        "SIREN est inconnu."
    ),
)
async def get_consentement_organisme(
    op_id: str,
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="path:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> ConsentementOrganismeResponse:
    op = await organisme_public_service.get_op_by_siren_or_raise404(db, op_id)
    return await collecte_service.get_consentement_organisme(db, op)


@router.get(
    "/pdls/{pdl_id}",
    operation_id="statut_collecte_pdl",
    response_model=StatutCollectePdlResponse,
    summary="Où en est la collecte Enedis des consommations d'un PDL",
    description=(
        "À appeler après la création d'un PDL électricité, ou quand un site "
        "n'affiche pas les consommations attendues. Renvoie une synthèse `etat` "
        "(non_applicable, sans_consentement, verification_distributeur_en_attente, "
        "en_echec, historique_en_attente, a_jour, jamais_tentee) puis le détail : dernière tentative, dernier "
        "succès, dernière erreur et code SGE, fenêtre collectée, date de la "
        "consommation la plus récente, et `collecteSimulee`. La collecte est "
        "automatique (worker) : si l'historique est en attente, proposer de "
        "revérifier dans quelques minutes plutôt que de relancer quoi que ce soit. "
        "L'identifiant du PDL vient de rechercher_pdl ou de creer_pdl."
    ),
)
async def get_statut_collecte_pdl(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> StatutCollectePdlResponse:
    return await collecte_service.get_statut_collecte_pdl(db, pdl)
