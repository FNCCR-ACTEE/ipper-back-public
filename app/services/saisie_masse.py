"""Shared mechanics of the bulk entries of PDL consumptions and deliveries.

Each domain service classifies its items (business rules stay there); this
module only turns the classification into the recap and maps the simulation
statuses to their confirmation outcome.
"""

from collections import Counter
from collections.abc import Callable
from typing import TypeVar

from app.enums.saisie_masse import SaisieMasseStatutEnum
from app.exceptions.consommation_pdl import SaisieMasseInvalideError
from app.schemas.saisie_masse import (
    SaisieMasseItemResponse,
    SaisieMasseRecapitulatifResponse,
)


ItemT = TypeVar("ItemT")


def raise_if_invalid(results: list[SaisieMasseItemResponse[ItemT]]) -> None:
    """Refuse a confirmation while an item is invalid (all or nothing).

    Raises:
        SaisieMasseInvalideError: If at least one item is ``invalide``
    """
    invalid = sum(r.statut == SaisieMasseStatutEnum.invalide for r in results)
    if invalid:
        raise SaisieMasseInvalideError(nombre=invalid)


def items_to_create(results: list[SaisieMasseItemResponse[ItemT]]) -> list[ItemT]:
    """Items classified ``a_creer``, in the order of the call."""
    return [r.item for r in results if r.statut == SaisieMasseStatutEnum.a_creer]


def confirmed(
    results: list[SaisieMasseItemResponse[ItemT]],
) -> list[SaisieMasseItemResponse[ItemT]]:
    """Final statuses once the ``a_creer`` items are written: created or ignored."""
    return [
        r.model_copy(
            update={
                "statut": (
                    SaisieMasseStatutEnum.creee
                    if r.statut == SaisieMasseStatutEnum.a_creer
                    else SaisieMasseStatutEnum.ignoree
                )
            }
        )
        for r in results
    ]


def build_recapitulatif(
    results: list[SaisieMasseItemResponse[ItemT]],
    quantite: Callable[[ItemT], float],
    ecrit: bool,
) -> SaisieMasseRecapitulatifResponse[ItemT]:
    """Recap of a bulk entry, counting the items to create or created."""
    counted = SaisieMasseStatutEnum.creee if ecrit else SaisieMasseStatutEnum.a_creer
    return SaisieMasseRecapitulatifResponse(
        ecrit=ecrit,
        items=results,
        nombre_par_statut=dict(Counter(r.statut for r in results)),
        quantite_totale=round(
            sum(quantite(r.item) for r in results if r.statut == counted), 2
        ),
    )
