"""Schemas of the annual water consumptions of a water meter.

Water is entered once per calendar year, in m³, on one or several years at a
time. A year without a value is absent from the history, never a zero.
"""

from datetime import date, datetime
from uuid import UUID

from pydantic import ConfigDict, Field

from app.enums.energy_type import EnergyTypeEnum
from app.schemas.base import APIModel, TwoDecimalsFloat, TwoDecimalsFloatOptional


ANNEE_MIN_CONSOMMATION_EAU = 2020
"""Earliest year a water volume can be entered, as for the monthly
consumptions of the network PDLs."""

CONSOMMATION_EAU_MAX_ANNEES = 50
"""Maximum number of years accepted in one entry: more than a meter's life."""


class ConsommationEauItemSchema(APIModel):
    """One year of the bulk entry, as sent by the client.

    Water has no monthly entry: an unknown field (a ``mois`` carried over from
    the network PDL payload) is refused rather than silently dropped, so a
    month can never be stored as the volume of the whole year.
    """

    model_config = ConfigDict(extra="forbid")

    annee: int = Field(
        ge=ANNEE_MIN_CONSOMMATION_EAU,
        description="Année civile du volume",
    )
    volume: TwoDecimalsFloatOptional = Field(
        default=None,
        ge=0,
        description=(
            "Volume consommé en m³, 0 compris ; `null` laisse l'année vide et l'ignore"
        ),
    )


class ConsommationsEauSaisieRequest(APIModel):
    """Bulk entry of the annual volumes of one water meter."""

    pdl_id: UUID = Field(description="ID du compteur d'eau")
    annees: list[ConsommationEauItemSchema] = Field(
        min_length=1,
        max_length=CONSOMMATION_EAU_MAX_ANNEES,
        description=(
            "Couples année / volume à enregistrer en une action ; une année "
            "sans `volume` (`null`) est ignorée, un volume à `0` est enregistré"
        ),
    )


class ConsommationsEauSaisieMasseRequest(ConsommationsEauSaisieRequest):
    """Same entry, simulated first then confirmed (MCP tool)."""

    confirmer: bool = Field(
        default=False,
        description=(
            "Faux : simulation, rien n'est écrit. Vrai : enregistre les années "
            "à créer en une transaction, refusé si une année est invalide"
        ),
    )


class ConsommationEauUpdate(APIModel):
    """Correction of the volume of one year."""

    volume: TwoDecimalsFloat = Field(
        ge=0,
        description="Nouveau volume consommé en m³, 0 compris",
    )


class ConsommationEauListParams(APIModel):
    """Query parameters of the annual history of a water meter."""

    pdl_id: UUID = Field(description="ID du compteur d'eau")


class ConsommationsEauDeleteParams(APIModel):
    """Query parameters of the deletion of several years at once."""

    pdl_id: UUID = Field(description="ID du compteur d'eau")
    annees: list[int] = Field(
        min_length=1,
        max_length=CONSOMMATION_EAU_MAX_ANNEES,
        description="Années à supprimer (doublons ignorés)",
    )


class ConsommationEauAnneeResponse(APIModel):
    """One year of the history of a water meter.

    ``volume`` is null when the year holds no value: the year is then shown
    as "aucune consommation enregistrée", distinct from a zero volume.
    """

    annee: int = Field(description="Année civile")
    id: UUID | None = Field(
        default=None,
        description="Identifiant de la ligne, null si l'année n'a pas de valeur",
    )
    volume: float | None = Field(
        default=None,
        description="Volume consommé en m³, null si l'année n'a pas de valeur",
    )
    saisie_user_name: str | None = Field(
        default=None,
        description="Auteur de la saisie ou de la dernière modification",
    )
    saisie_at: datetime | None = Field(
        default=None,
        description="Date de la saisie ou de la dernière modification",
    )


class ConsommationEauAnnuelleProrateeSchema(APIModel):
    """One year of a water meter's share of a site, prorated by its rate."""

    annee: int = Field(description="Année civile")
    volume: float | None = Field(
        default=None,
        description=(
            "Volume de l'année réparti sur le site (m³), null si l'année n'a "
            "pas de valeur"
        ),
    )


class PDLConsommationsEauSiteResponse(APIModel):
    """A water meter attached to a site, with its prorated annual volumes."""

    pdl_id: UUID = Field(description="ID du compteur d'eau")
    pdl_identifier: str = Field(description="Numéro du compteur")
    type_energie: EnergyTypeEnum = Field(description="Toujours 'eau'")
    unit: str = Field(description="Toujours 'm3'")
    taux_affectation: float = Field(
        description="Taux d'affectation du compteur au site, en %"
    )
    annees: list[ConsommationEauAnnuelleProrateeSchema] = Field(
        description="Années de la première saisie à l'année en cours"
    )


class ConsommationEauKPIAnneeSchema(APIModel):
    """Volume of the last entered year, over its whole calendar year."""

    annee: int = Field(description="Année de la consommation")
    quantite: float = Field(description="Volume consommé sur l'année, en m³")
    unite: str = Field(description="Toujours 'm3'")
    du: date = Field(description="Début de la période (01/01 de l'année)")
    au: date = Field(description="Fin de la période (31/12 de l'année)")


class ConsommationEauKPIDerniereDonneeSchema(APIModel):
    """Last entered year, with who entered or corrected it and when."""

    annee: int = Field(description="Année de la dernière donnée")
    quantite: float = Field(description="Volume consommé sur l'année, en m³")
    saisie_user_name: str | None = Field(
        default=None,
        description="Auteur de la saisie ou de la dernière modification",
    )
    saisie_at: datetime | None = Field(
        default=None,
        description="Date de la saisie ou de la dernière modification",
    )


class ConsommationEauKPIRepartitionSchema(APIModel):
    """Volume of the last entered year spread over the meter's sites."""

    site_id: UUID = Field(description="ID du site")
    site_name: str | None = Field(default=None, description="Nom du site")
    percentage: float = Field(description="Part du site en %")
    volume: float = Field(description="Volume de l'année réparti sur le site, en m³")


class ConsommationEauKPIResponse(APIModel):
    """Indicators of a water meter: last year, last entry and split by site.

    Every field is null or empty when the meter has no volume at all.
    """

    annee_derniere_consommation: ConsommationEauKPIAnneeSchema | None = Field(
        default=None,
        description="Consommation de la dernière année saisie (01/01 → 31/12)",
    )
    derniere_donnee: ConsommationEauKPIDerniereDonneeSchema | None = Field(
        default=None,
        description="Dernière donnée : année, auteur et date de saisie",
    )
    repartition_par_site: list[ConsommationEauKPIRepartitionSchema] = Field(
        default_factory=list,
        description=(
            "Volume de la dernière année saisie réparti sur les sites du "
            "compteur, vide sans répartition"
        ),
    )
