"""Shared recap of a bulk entry, for PDL consumptions and deliveries alike.

A bulk entry runs twice: a simulation that writes nothing and classifies
every item, then a confirmation that creates the items to create and
returns the same recap with their final status.
"""

from typing import Generic, TypeVar

from pydantic import Field

from app.enums.saisie_masse import SaisieMasseStatutEnum
from app.schemas.base import APIModel


ItemT = TypeVar("ItemT")

# Upper bound of the items of one bulk entry: five years of monthly entries.
SAISIE_MASSE_MAX_ITEMS = 60


class SaisieMasseItemResponse(APIModel, Generic[ItemT]):
    """One item of the bulk entry, as received, with its outcome."""

    item: ItemT
    statut: SaisieMasseStatutEnum
    message: str | None = Field(
        default=None,
        description="Raison du statut quand l'item n'est pas créé",
    )


class SaisieMasseRecapitulatifResponse(APIModel, Generic[ItemT]):
    """Recap of a bulk entry: per-item status, counts and total quantity."""

    ecrit: bool = Field(description="Vrai si la saisie a été confirmée et enregistrée")
    items: list[SaisieMasseItemResponse[ItemT]]
    nombre_par_statut: dict[SaisieMasseStatutEnum, int] = Field(
        description="Nombre d'items par statut (seuls les statuts présents)"
    )
    quantite_totale: float = Field(
        description=(
            "Somme des quantités à créer (simulation) ou créées (confirmation), "
            "dans l'unité du PDL"
        )
    )
