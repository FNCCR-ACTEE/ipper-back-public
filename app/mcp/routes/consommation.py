"""Toolbox routes about the consumptions and deliveries of a PDL: the
correction of a month and the bulk entries.

The unit consumption and delivery tools are the API routers included as-is
(``toolbox.py``). These routes compose them for two common uses: correcting a
month whatever the state of its row (creation, update or arbitration), and
entering many months, years or deliveries at once, simulated first then
confirmed.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.schemas.consommation_eau import (
    ConsommationEauItemSchema,
    ConsommationsEauSaisieMasseRequest,
)
from app.schemas.consommation_pdl import (
    ConsommationPDLCorrectionRequest,
    ConsommationPDLCorrectionResponse,
    ConsommationPDLManualInput,
    ConsommationPDLResponse,
    ConsommationsPDLSaisieMasseRequest,
)
from app.schemas.livraison_pdl import (
    LivraisonSaisieMasseItem,
    LivraisonsSaisieMasseRequest,
)
from app.schemas.saisie_masse import SaisieMasseRecapitulatifResponse
from app.schemas.user import UserResponse
from app.services import (
    consommation_eau as consommation_eau_service,
    consommation_pdl as consommation_pdl_service,
    livraison_pdl as livraison_pdl_service,
)
from app.services.authorization import authorize, authorize_authenticated


router = APIRouter(tags=["consommations-pdl"])


@router.post(
    "/consommations-pdl/correction",
    operation_id="corriger_consommation_pdl",
    response_model=ConsommationPDLCorrectionResponse,
    summary="Corriger ou saisir la consommation d'un mois d'un PDL réseau",
    description=(
        "Fixe la consommation manuelle d'un mois (`pdlId`, `annee`, `mois`, "
        "`consommation` dans l'unité du PDL, `cout` optionnel) quel que soit "
        "l'état du mois, en un appel : à préférer à saisir_consommation_pdl, "
        "modifier_consommation_pdl et arbitrer_consommation_pdl pour « mets X en "
        "mars ». Mois vide : saisie créée. Mois saisi ou déjà corrigé : valeur "
        "mise à jour. Mois télérelevé non arbitré : la valeur saisie est "
        "retenue face au télérelevé, ce qui exige un `motif` (`motifPrecision` si "
        "`autre`) : le demander au membre si consommations_pdl montre un "
        "télérelevé. La valeur télérelevée n'est jamais modifiée. `action` dit "
        "ce qui a été fait (`creee`, `corrigee`, `arbitree`). Le mois le plus "
        "récent saisissable est le mois précédent. Récapituler (PDL, mois, "
        "ancienne et nouvelle valeur) et obtenir l'accord du membre avant "
        "d'appeler cet outil."
    ),
)
async def corriger_consommation_pdl(
    payload: ConsommationPDLCorrectionRequest,
    _auth=authorize(
        PermissionEnum.write, ModuleEnum.energies_pdl, op_from="body:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> ConsommationPDLCorrectionResponse:
    row, action = await consommation_pdl_service.corriger_consommation_pdl(
        db, payload, current_user
    )
    response = await consommation_pdl_service.build_response(db, row)
    return ConsommationPDLCorrectionResponse(
        **response.model_dump(
            exclude=set(ConsommationPDLResponse.model_computed_fields)
        ),
        action=action,
    )


@router.post(
    "/consommations-pdl/saisie-masse",
    operation_id="saisir_consommations_pdl",
    response_model=SaisieMasseRecapitulatifResponse[ConsommationPDLManualInput],
    summary="Saisir plusieurs mois de consommation d'un PDL réseau",
    description=(
        "Saisie de plusieurs mois d'un PDL réseau en une fois (`pdlId`, `items` : "
        "`annee`, `mois`, `consommation` dans l'unité du PDL, `cout` optionnel), "
        "par exemple les douze factures d'une année. Toujours en deux temps. "
        "D'abord `confirmer=false` : rien n'est écrit, chaque mois reçoit un "
        "`statut` (`a_creer`, `deja_presente`, `telereleve_en_conflit`, "
        "`invalide` avec `message`) et le récapitulatif donne les comptes et la "
        "quantité totale à créer. Présenter ce récapitulatif au membre et "
        "obtenir son accord, puis rappeler avec les mêmes `items` et "
        "`confirmer=true` : les mois `a_creer` sont créés en une transaction, les "
        "autres sont ignorés (`creee`, `ignoree`). La confirmation est refusée "
        "sans rien écrire tant qu'un mois est `invalide` : le corriger ou le "
        "retirer. Pour modifier un mois déjà présent ou télérelevé, "
        "corriger_consommation_pdl. PDL hors réseau : saisir_livraisons."
    ),
)
async def saisir_consommations_pdl(
    payload: ConsommationsPDLSaisieMasseRequest,
    _auth=authorize(
        PermissionEnum.write, ModuleEnum.energies_pdl, op_from="body:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> SaisieMasseRecapitulatifResponse[ConsommationPDLManualInput]:
    return await consommation_pdl_service.saisir_consommations_pdl(
        db, payload, current_user
    )


@router.post(
    "/livraisons-pdl/saisie-masse",
    operation_id="saisir_livraisons",
    response_model=SaisieMasseRecapitulatifResponse[LivraisonSaisieMasseItem],
    summary="Saisir plusieurs livraisons d'un PDL hors réseau",
    description=(
        "Saisie de plusieurs livraisons d'un PDL hors réseau (fioul, bois, GPL, "
        "granulés…) en une fois (`pdlId`, `items` : `dateLivraison`, "
        "`quantiteLivree`, `unit` optionnelle (unité du PDL par défaut, voir "
        "detail_pdl), `cout` et `stockAvantLivraison` optionnels). Toujours en "
        "deux temps. D'abord `confirmer=false` : rien n'est écrit, chaque "
        "livraison reçoit un `statut` (`a_creer`, `doublon_possible` quand une "
        "livraison de même date et même quantité existe déjà ou figure deux fois "
        "dans l'appel, `invalide` avec `message`) et le récapitulatif donne les "
        "comptes et la quantité totale à créer. Présenter ce récapitulatif au "
        "membre, lui faire dire si les doublons possibles sont de vraies "
        "livraisons distinctes, et obtenir son accord. Puis rappeler avec les "
        "mêmes `items` et `confirmer=true` : les livraisons `a_creer` sont créées "
        "en une transaction, les doublons possibles sont ignorés, sauf avec "
        "`creerDoublons=true`, à ne passer que si le membre l'a confirmé. "
        "Refusé sans rien écrire tant qu'une livraison est `invalide`. PDL "
        "réseau : saisir_consommations_pdl."
    ),
)
async def saisir_livraisons(
    payload: LivraisonsSaisieMasseRequest,
    _auth=authorize(
        PermissionEnum.write, ModuleEnum.energies_pdl, op_from="body:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> SaisieMasseRecapitulatifResponse[LivraisonSaisieMasseItem]:
    return await livraison_pdl_service.saisir_livraisons(db, payload, current_user)


@router.post(
    "/consommations-eau/saisie-masse",
    operation_id="saisir_consommations_eau",
    response_model=SaisieMasseRecapitulatifResponse[ConsommationEauItemSchema],
    summary="Saisir la consommation d'une ou plusieurs années d'un compteur d'eau",
    description=(
        "Saisie de plusieurs années d'un compteur d'eau en une fois (`pdlId`, "
        "`annees` : `annee`, `volume` en m³), par exemple les cinq dernières "
        "années d'un compteur repris dans IPPER. Toujours en deux temps. "
        "D'abord `confirmer=false` : rien n'est écrit, chaque année reçoit un "
        "`statut` (`a_creer`, `deja_presente`, `invalide` avec `message`) et le "
        "récapitulatif donne les comptes et le volume total à créer. Présenter "
        "ce récapitulatif au membre et obtenir son accord, puis rappeler avec "
        "les mêmes `annees` et `confirmer=true` : les années `a_creer` sont "
        "créées en une transaction, les autres sont ignorées (`creee`, "
        "`ignoree`). La confirmation est refusée sans rien écrire tant qu'une "
        "année est `invalide` : présente deux fois dans l'appel, ou postérieure "
        "à l'année en cours ; la corriger ou la retirer. Une année déjà saisie "
        "est ignorée (`ignoree`) : pour en modifier le volume, "
        "modifier_consommation_eau. Une année sans volume (`volume: null`) est "
        "ignorée et n'apparaît pas dans le récapitulatif ; un volume à 0, lui, "
        "est enregistré. L'eau se saisit uniquement à "
        "l'année : pour les mois d'un PDL réseau, saisir_consommations_pdl ; "
        "pour un PDL hors réseau, saisir_livraisons."
    ),
)
async def saisir_consommations_eau(
    payload: ConsommationsEauSaisieMasseRequest,
    _auth=authorize(
        PermissionEnum.write, ModuleEnum.energies_pdl, op_from="body:pdl_id:PDL"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: UserResponse = authorize_authenticated(),
) -> SaisieMasseRecapitulatifResponse[ConsommationEauItemSchema]:
    return await consommation_eau_service.recapituler_saisie(db, payload, current_user)
