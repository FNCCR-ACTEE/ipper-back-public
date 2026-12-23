"""Service layer for the grouped site view of PDL consumptions and deliveries.

Composes the four dedicated site views (monthly / annual consumptions of
network PDLs, monthly / annual deliveries of off-network PDLs) into a single
list, one item per attached PDL, so the front-end fetches a site's energy in
one call.
"""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.agregation_annuelle_statut import ConsommationAgregationStatutEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.pdl_class import PDLClassEnum
from app.schemas.pdl_agregation import AgregationAnnuelleSchema
from app.schemas.site_consommation import (
    PDLConsommationsSiteResponse,
    PDLHorsReseauConsommationsResponse,
    PDLReseauConsommationsResponse,
    SiteTotalAnnuelResponse,
    TotalAnnuelParEnergieSchema,
)
from app.services import (
    ajustement_climatique as ajustement_service,
    consommation_pdl as consommation_pdl_service,
    livraison_pdl as livraison_pdl_service,
)
from app.services.consommation_pdl import NETWORK_PDL_CLASSES
from app.services.distribution_pdl import get_pdls_of_site, taux_affectation


async def get_consommations_by_site(
    db: AsyncSession,
    site_id: UUID,
    annee: int | None = None,
    today: date | None = None,
) -> list[PDLConsommationsSiteResponse]:
    """List every PDL attached to a site with its prorated monthly and annual views.

    Network PDLs (electricity, natural gas, RCU/RFU) carry the values of
    ``GET /sites/{site_id}/consommations-pdl/mensuelles`` and ``/annuelles``;
    off-network PDLs those of ``GET /sites/{site_id}/livraisons-pdl/mensuelles``
    and ``/annuelles``. The PDL selection, allocation rate, proration and
    ordering are strictly those of the dedicated views: this function only
    composes them. ``annee`` filters the monthly view only (applied in Python
    on the rows loaded for the annual view, which always spans the whole
    window). At most three queries are issued: the attached PDLs, then the
    consumption rows of the network PDLs and the delivery rows of the
    off-network PDLs, each skipped when no PDL of that class is attached.

    Args:
        db: Async database session
        site_id: UUID of the site
        annee: Optional year filter for the monthly views
        today: Reference date (defaults to the current date; injectable for tests)

    Returns:
        PDLs sorted by energy type then identifier; empty when the site has
        no attached PDL.
    """
    today = today or date.today()

    pdl_rows = await get_pdls_of_site(
        db, site_id, [*NETWORK_PDL_CLASSES, PDLClassEnum.hors_reseau]
    )
    if not pdl_rows:
        return []

    reseau_ids = [row.id for row in pdl_rows if row.energy_class in NETWORK_PDL_CLASSES]
    hors_reseau_ids = [row.id for row in pdl_rows if row.id not in reseau_ids]

    conso_by_pdl = (
        await consommation_pdl_service.get_consommations_by_pdls(db, reseau_ids)
        if reseau_ids
        else {}
    )
    livraisons_by_pdl = (
        await livraison_pdl_service.get_livraisons_by_pdls(db, hors_reseau_ids)
        if hors_reseau_ids
        else {}
    )
    # Deliveries are adjusted like consumptions: a site heated with fuel oil
    # alone needs its factors too.
    facteurs = await ajustement_service.facteurs_du_site(db, site_id)

    result: list[PDLConsommationsSiteResponse] = []
    for pdl in pdl_rows:
        taux = taux_affectation(pdl.taux)
        header = {
            "pdl_id": pdl.id,
            "pdl_identifier": pdl.pdl_identifier,
            "type_energie": pdl.type_energie,
            "energy_class": pdl.energy_class,
            "unit": pdl.unit,
            "taux_affectation": taux,
        }
        if pdl.energy_class in NETWORK_PDL_CLASSES:
            rows = conso_by_pdl.get(pdl.id, [])
            mois_rows = [r for r in rows if annee is None or r.annee == annee]
            result.append(
                PDLReseauConsommationsResponse(
                    **header,
                    mensuelles=consommation_pdl_service.proratiser_mois(
                        mois_rows,
                        taux,
                        facteurs=facteurs,
                        type_energie=pdl.type_energie,
                        unit=pdl.unit,
                        source=pdl.source,
                    ),
                    annuelles=consommation_pdl_service.agreger_par_annee(
                        rows,
                        today,
                        taux=taux,
                        facteurs=facteurs,
                        type_energie=pdl.type_energie,
                        unit=pdl.unit,
                        source=pdl.source,
                    ),
                )
            )
        else:
            rows = livraisons_by_pdl.get(pdl.id, [])
            mois_rows = [
                r for r in rows if annee is None or r.date_livraison.year == annee
            ]
            result.append(
                PDLHorsReseauConsommationsResponse(
                    **header,
                    mensuelles=livraison_pdl_service.agreger_par_mois(
                        mois_rows,
                        taux,
                        facteurs=facteurs,
                        type_energie=pdl.type_energie,
                    ),
                    annuelles=livraison_pdl_service.agreger_par_annee(
                        rows,
                        today,
                        taux=taux,
                        facteurs=facteurs,
                        type_energie=pdl.type_energie,
                    ),
                )
            )

    return result


# Annual statuses that make a site total incomplete (delivery statuses never do:
# a year without delivery is a real zero).
_STATUTS_INCOMPLETS = {
    ConsommationAgregationStatutEnum.donnee_manquante,
    ConsommationAgregationStatutEnum.conflit,
}


@dataclass
class _CumulEnergie:
    """Running sums of the annual aggregations of one energy for one year."""

    nombre_pdl: int = 0
    kwh: float | None = None
    kwh_ajustee: float | None = None
    tous_convertibles: bool = True
    tous_ajustes: bool = True
    complet: bool = True

    def ajouter(self, agregation: AgregationAnnuelleSchema) -> None:
        self.nombre_pdl += 1
        if agregation.quantite_kwh is None:
            self.tous_convertibles = False
        else:
            self.kwh = (self.kwh or 0.0) + agregation.quantite_kwh
        if agregation.quantite_kwh_ajustee is None:
            self.tous_ajustes = False
        else:
            self.kwh_ajustee = (
                self.kwh_ajustee or 0.0
            ) + agregation.quantite_kwh_ajustee
        if agregation.statut in _STATUTS_INCOMPLETS:
            self.complet = False

    def schema(self, type_energie: EnergyTypeEnum) -> TotalAnnuelParEnergieSchema:
        return TotalAnnuelParEnergieSchema(
            type_energie=type_energie,
            nombre_pdl=self.nombre_pdl,
            quantite_kwh=(
                round(self.kwh, 2)
                if self.tous_convertibles and self.kwh is not None
                else None
            ),
            quantite_kwh_ajustee=(
                round(self.kwh_ajustee, 2)
                if self.tous_ajustes and self.kwh_ajustee is not None
                else None
            ),
        )


def totaux_annuels(
    items: list[PDLConsommationsSiteResponse],
) -> list[SiteTotalAnnuelResponse]:
    """Annual totals of a site across every energy, from its grouped view.

    Pure composition of the items of ``get_consommations_by_site``: for each
    year of the window and each energy, the prorated annual ``quantite_kwh``
    and ``quantite_kwh_ajustee`` of the PDLs are summed. The site total sums
    the energies that are convertible (null when none is) and ``complet``
    says whether every PDL is in it and has a resolved year; the adjusted
    total is null as soon as one PDL-year lacks its adjusted value. Values
    already rounded by the views are summed then rounded again to 2 decimals.

    Args:
        items: Items of the grouped site view (any order)

    Returns:
        One total per year, sorted ascending; empty without any PDL.
    """
    cumuls: dict[int, dict[EnergyTypeEnum, _CumulEnergie]] = {}
    for item in items:
        for agregation in item.annuelles:
            par_energie = cumuls.setdefault(agregation.annee, {})
            par_energie.setdefault(item.type_energie, _CumulEnergie()).ajouter(
                agregation
            )

    totaux: list[SiteTotalAnnuelResponse] = []
    for annee in sorted(cumuls):
        energies = cumuls[annee]
        kwh = [c.kwh for c in energies.values() if c.kwh is not None]
        tous_ajustes = all(
            c.tous_ajustes and c.kwh_ajustee is not None for c in energies.values()
        )
        totaux.append(
            SiteTotalAnnuelResponse(
                annee=annee,
                quantite_kwh=round(sum(kwh), 2) if kwh else None,
                quantite_kwh_ajustee=(
                    round(sum(c.kwh_ajustee for c in energies.values()), 2)
                    if tous_ajustes
                    else None
                ),
                complet=all(
                    c.complet and c.tous_convertibles for c in energies.values()
                ),
                par_energie=[c.schema(te) for te, c in energies.items()],
            )
        )
    return totaux


async def get_totaux_annuels_by_site(
    db: AsyncSession,
    site_id: UUID,
    today: date | None = None,
) -> list[SiteTotalAnnuelResponse]:
    """``totaux_annuels`` of the grouped view of a site (same queries)."""
    items = await get_consommations_by_site(db, site_id=site_id, today=today)
    return totaux_annuels(items)
