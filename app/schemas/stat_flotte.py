"""Schemas for the partner vehicle-fleet statistics endpoint
(``GET /partner/v1/stats/flottes``)."""

from datetime import datetime

from pydantic import Field

from app.schemas.base import APIModel


class StatsVehiculesSchema(APIModel):
    """Declared vehicles per motorisation (consommation_vehicule)."""

    essence: int
    diesel: int
    gaz: int = Field(description="Colonnes gaz_* : gaz non routier (GNR)")
    electrique: int


class StatsKwhVehiculesSchema(APIModel):
    """Declared consumption per motorisation, in kWh (*_kwh, converted by IPPER
    with the ADEME factors when entered in litres)."""

    essence: float
    diesel: float
    gaz: float
    electrique: float


class StatsFlotteAnneeSchema(APIModel):
    """Fleet declarations of one year."""

    annee: int
    organismes: int = Field(
        description="OP ayant déclaré au moins un véhicule cette année-là"
    )
    vehicules: StatsVehiculesSchema
    kwh: StatsKwhVehiculesSchema = Field(
        description=(
            "Toutes les lignes de l'année, y compris une consommation saisie sans "
            "nombre de véhicules"
        )
    )


class StatsPerimetreConstantSchema(APIModel):
    """Same declarations restricted to the OPs that declared every year of the
    range: a trend free from OPs joining or leaving."""

    annee_debut: int
    annee_fin: int = Field(description="Dernière année civile complète")
    organismes: int
    par_annee: list[StatsFlotteAnneeSchema]


class PartnerStatsFlottesResponse(APIModel):
    """Vehicle fleets declared by the organismes publics. A 0 is stored for a
    motorisation left blank: a declaration counts only when it holds at least
    one vehicle."""

    date_calcul: datetime
    par_annee: list[StatsFlotteAnneeSchema] = Field(
        description="Toutes les déclarations, par année, année en cours comprise"
    )
    perimetre_constant: StatsPerimetreConstantSchema
