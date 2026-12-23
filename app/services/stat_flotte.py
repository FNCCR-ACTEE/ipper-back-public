"""Vehicle-fleet statistics for the partner sub-API
(``GET /partner/v1/stats/flottes``)."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import ANNEE_DEBUT_AGREGATIONS_ANNUELLES
from app.models import ConsommationVehicule
from app.schemas.stat_flotte import (
    PartnerStatsFlottesResponse,
    StatsFlotteAnneeSchema,
    StatsKwhVehiculesSchema,
    StatsPerimetreConstantSchema,
    StatsVehiculesSchema,
)
from app.utils.stat_periode import STATS_TIMEZONE, today_paris


MOTORISATIONS = ("essence", "diesel", "gaz", "electrique")


def _colonne(motorisation: str, suffixe: str):
    return getattr(ConsommationVehicule, f"{motorisation}_{suffixe}")


def _declaration():
    """A row counts as a declaration once it holds at least one vehicle."""
    return sum(_colonne(m, "nombre_vehicules") for m in MOTORISATIONS) > 0


async def _par_annee(db: AsyncSession, *conditions) -> list[StatsFlotteAnneeSchema]:
    # Organisms are counted over declarations (at least one vehicle), kWh over
    # every row of the year: the vehicle count defaults to 0 on input, and a
    # row filled in litres or kWh only must not lose its consumption. Rows
    # without vehicles add nothing to the vehicle sums.
    declaration = _declaration()
    rows = (
        await db.execute(
            select(
                ConsommationVehicule.annee,
                func.count(ConsommationVehicule.op_id.distinct()).filter(declaration),
                *(func.sum(_colonne(m, "nombre_vehicules")) for m in MOTORISATIONS),
                *(func.sum(_colonne(m, "kwh")) for m in MOTORISATIONS),
            )
            .where(*conditions)
            .group_by(ConsommationVehicule.annee)
            .having(func.count().filter(declaration) > 0)
            .order_by(ConsommationVehicule.annee)
        )
    ).all()
    n = len(MOTORISATIONS)
    return [
        StatsFlotteAnneeSchema(
            annee=annee,
            organismes=organismes,
            vehicules=StatsVehiculesSchema(
                **dict(zip(MOTORISATIONS, valeurs[:n], strict=True))
            ),
            kwh=StatsKwhVehiculesSchema(
                **dict(zip(MOTORISATIONS, valeurs[n:], strict=True))
            ),
        )
        for annee, organismes, *valeurs in rows
    ]


async def get_partner_stats_flottes(db: AsyncSession) -> PartnerStatsFlottesResponse:
    """Declared fleets per year, and over the OPs that declared every year."""
    annee_debut = ANNEE_DEBUT_AGREGATIONS_ANNUELLES
    annee_fin = today_paris().year - 1
    nb_annees = annee_fin - annee_debut + 1
    dans_la_plage = ConsommationVehicule.annee.between(annee_debut, annee_fin)
    constants = (
        select(ConsommationVehicule.op_id)
        .where(_declaration(), dans_la_plage)
        .group_by(ConsommationVehicule.op_id)
        .having(func.count(ConsommationVehicule.annee.distinct()) == nb_annees)
    )
    nb_constants = (
        await db.execute(select(func.count()).select_from(constants.subquery()))
    ).scalar_one()
    return PartnerStatsFlottesResponse(
        date_calcul=datetime.now(STATS_TIMEZONE),
        par_annee=await _par_annee(db),
        perimetre_constant=StatsPerimetreConstantSchema(
            annee_debut=annee_debut,
            annee_fin=annee_fin,
            organismes=nb_constants,
            par_annee=await _par_annee(
                db, dans_la_plage, ConsommationVehicule.op_id.in_(constants)
            ),
        ),
    )
