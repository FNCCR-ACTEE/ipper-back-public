"""Climatic adjustment factors of the sites (docs/dju-ajustement-climatique.md § 7).

Two halves:

- **compute**: ``compute_site_factors`` writes one ``ajustement_climatique``
  row per month and per year of degree-days available for the site's
  station, from the frozen normal, the Operat coefficients of the site's
  usage and the heated / cooled surface shares of its buildings;
- **read**: ``facteurs_du_site`` / ``facteurs_du_pdl`` index those rows so
  the consumption views can expose ``consommationAjustee = brute × facteur``
  next to every raw value, with the reason when there is none.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Integer, delete, extract, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.operat import (
    VERSION_COEFFICIENTS,
    CoefficientsOperat,
    coefficients_for_usage,
)
from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.enums.ajustement_methode import AjustementMethodeEnum
from app.enums.periodicite_consommation import PeriodiciteConsommationEnum
from app.enums.statut_normale import StatutNormaleEnum
from app.models import (
    AjustementClimatique,
    Batiment,
    DjuMensuel,
    DjuNormale,
    Site,
    StationMeteo,
)
from app.models.consommation_pdl import ConsommationPDL
from app.models.livraison_pdl import LivraisonPDL
from app.models.pdl import DistributionPDL
from app.schemas.ajustement_climatique import AjustementSchema, SiteNonAjusteSchema
from app.schemas.site import AjustementClimatiqueSiteSchema
from app.services.site_climat_job import sites_en_recalcul
from app.services.station_meteo import is_located
from app.utils.dju import ecart_borne, facteur_ajustement, part_estimee


Periode = tuple[int, int | None]
"""``(annee, mois)``; ``mois`` is ``None`` for the whole year."""

FACTEUR_DECIMALES = 6


@dataclass(frozen=True)
class PartsSurface:
    chauffee: float
    refroidie: float
    # The shares rest on an estimate: at least one building has no floor
    # area (it counts for nothing in the shares; when none has one, the whole
    # site is taken as heated), or at least one building with a floor area
    # has no heated surface and is not declared unheated (its whole floor
    # area is counted as heated, heated flag at yes or unknown).
    est_approximative: bool = False


def _est_declare_non_chauffe(batiment: Batiment) -> bool:
    """A heated flag at no with no heated nor cooled surface behind it."""
    return (
        batiment.est_chauffe_refroidi is False
        and not batiment.surface_chauffee
        and not batiment.surface_refroidie
    )


def surface_parts(batiments: list[Batiment]) -> PartsSurface:
    """Share of the site's floor area that is heated and cooled.

    Per building: heated surface = ``surface_chauffee`` when set, else
    ``surface_plancher`` unless ``est_chauffe_refroidi`` is false (a heated or
    unknown flag without a heated surface counts the whole floor area, and
    flags the shares as approximate); cooled surface = ``surface_refroidie``
    when set, else the heated surface. Shares over the sum of the known floor
    areas, and approximate as soon as a building has no floor area (it counts
    for nothing, the shares rest on the other buildings); 1, and approximate,
    when no building has a floor area (the whole site is taken as heated). 0
    when every building is declared unheated (a flag at no with no heated nor
    cooled surface), floor area or not: the site is out of the adjustment
    whatever its surfaces are.
    """
    if batiments and all(_est_declare_non_chauffe(b) for b in batiments):
        return PartsSurface(0.0, 0.0)
    total = 0.0
    chauffee = 0.0
    refroidie = 0.0
    approximative = False
    for batiment in batiments:
        if batiment.surface_plancher is None:
            approximative = True
            continue
        total += batiment.surface_plancher
        if batiment.surface_chauffee is not None:
            surface_chauffee = batiment.surface_chauffee
        elif batiment.est_chauffe_refroidi is False:
            surface_chauffee = 0.0
        else:
            surface_chauffee = batiment.surface_plancher
            approximative = True
        surface_refroidie = (
            batiment.surface_refroidie
            if batiment.surface_refroidie is not None
            else surface_chauffee
        )
        chauffee += min(surface_chauffee, batiment.surface_plancher)
        refroidie += min(surface_refroidie, batiment.surface_plancher)
    if total <= 0:
        return PartsSurface(1.0, 1.0, est_approximative=True)
    return PartsSurface(
        round(chauffee / total, 4), round(refroidie / total, 4), approximative
    )


def _facteur_values(
    *,
    coefficients: CoefficientsOperat,
    parts: PartsSurface,
    normale_annuelle: tuple[float, float],
    normale: tuple[float, float],
    reel: tuple[float, float],
) -> dict:
    """Columns of one ``ajustement_climatique`` row from its inputs."""
    ecart_ch = ecart_borne(normale[0], reel[0])
    ecart_fr = ecart_borne(normale[1], reel[1])
    part_ch = part_estimee(coefficients.chauffage, normale_annuelle[0])
    part_fr = part_estimee(coefficients.refroidissement, normale_annuelle[1])
    facteur = facteur_ajustement(
        part_chauffage=part_ch,
        ecart_chauffage=ecart_ch,
        part_refroidissement=part_fr,
        ecart_refroidissement=ecart_fr,
        part_surface_chauffee=parts.chauffee,
        part_surface_refroidie=parts.refroidie,
    )
    return {
        "djch_reel": round(reel[0], 1),
        "djch_normale": round(normale[0], 1),
        "djfr_reel": round(reel[1], 1),
        "djfr_normale": round(normale[1], 1),
        "ecart_chauffage": round(ecart_ch, FACTEUR_DECIMALES),
        "ecart_refroidissement": round(ecart_fr, FACTEUR_DECIMALES),
        "part_chauffage": round(part_ch, FACTEUR_DECIMALES),
        "part_refroidissement": round(part_fr, FACTEUR_DECIMALES),
        "part_surface_chauffee": parts.chauffee,
        "part_surface_refroidie": parts.refroidie,
        "facteur": round(facteur, FACTEUR_DECIMALES),
    }


async def _load_site(db: AsyncSession, site_id: UUID) -> Site | None:
    stmt = (
        select(Site)
        .where(Site.id == site_id)
        .options(
            selectinload(Site.batiments),
            selectinload(Site.adresse_principale),
            selectinload(Site.station_meteo).selectinload(StationMeteo.remplacee_par),
        )
        # The site may already be in the session with a stale station
        # relationship (the caller just changed it): reload it.
        .execution_options(populate_existing=True)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _delete_computed_rows(db: AsyncSession, site_id: UUID) -> None:
    await db.execute(
        delete(AjustementClimatique).where(
            AjustementClimatique.site_id == site_id,
            AjustementClimatique.methode == AjustementMethodeEnum.calcul_dju.value,
        )
    )


async def years_with_consumption(db: AsyncSession, site_id: UUID) -> set[int]:
    """Years in which a PDL distributed on the site has a consumption row or
    a delivery (an off-network PDL's deliveries are adjusted like the months
    of a network PDL, so a site heated with fuel oil alone needs its factors
    too)."""
    consommations = (
        select(ConsommationPDL.annee)
        .join(DistributionPDL, DistributionPDL.pdl_id == ConsommationPDL.pdl_id)
        .where(DistributionPDL.site_id == site_id)
    )
    livraisons = (
        select(extract("year", LivraisonPDL.date_livraison).cast(Integer))
        .join(DistributionPDL, DistributionPDL.pdl_id == LivraisonPDL.pdl_id)
        .where(DistributionPDL.site_id == site_id)
    )
    return set((await db.execute(consommations.union(livraisons))).scalars())


async def compute_site_factors(db: AsyncSession, site_id: UUID) -> int:
    """Recompute every computed factor row of a site; returns the row count.

    Without a station, a usable normal, an Operat category or any heated or
    cooled surface, the site has no computed row at all (its imported rows
    are never touched). Only the years in which the site has a consumption
    or a delivery get rows (``years_with_consumption``): the factors exist to
    adjust them, and the refresh queued by every consumption or delivery
    write covers a new year. The normal is the one of the annexe station;
    the actual degree-days come from its replacement when it is closed.
    The site-level reason (``_motif_absence_du_site``) is cached on
    ``Site.motif_ajustement`` at the same time, whatever the outcome, so the
    site views read it without redoing this. Flushes, never commits.
    """
    site = await _load_site(db, site_id)
    if site is None:
        return 0
    motif = _motif_absence_du_site(site)
    site.motif_ajustement = motif.value if motif is not None else None
    # The monthly refresh (chunks of sites in one transaction) and the per-site
    # job rewrite the same rows with their own Procrastinate locks: a
    # transaction-scoped advisory lock serialises the delete + insert per site.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:site_id))"),
        {"site_id": str(site_id)},
    )
    await _delete_computed_rows(db, site_id)
    station = site.station_meteo
    coefficients = coefficients_for_usage(site.usage_principal)
    if (
        station is None
        or coefficients is None
        or station.statut_normale == StatutNormaleEnum.insuffisante.value
    ):
        await db.flush()
        return 0

    normales = {
        row.mois: (row.djch, row.djfr)
        for row in (
            await db.execute(
                select(DjuNormale).where(
                    DjuNormale.station_meteo_id == station.numero_poste
                )
            )
        ).scalars()
    }
    if len(normales) < 12:
        await db.flush()
        return 0
    years = await years_with_consumption(db, site_id)
    if not years:
        await db.flush()
        return 0
    normale_annuelle = (
        sum(v[0] for v in normales.values()),
        sum(v[1] for v in normales.values()),
    )
    mensuels = list(
        (
            await db.execute(
                select(DjuMensuel).where(
                    DjuMensuel.station_meteo_id == station.numero_poste_effectif,
                    DjuMensuel.annee.in_(years),
                )
            )
        ).scalars()
    )
    parts = surface_parts(site.batiments)
    if parts.chauffee == 0 and parts.refroidie == 0:
        await db.flush()
        return 0
    now = datetime.now(UTC)
    base = {
        "site_id": site_id,
        "station_meteo_id": station.numero_poste,
        "methode": AjustementMethodeEnum.calcul_dju.value,
        "version_coefficients": VERSION_COEFFICIENTS,
        "calcule_at": now,
    }
    rows: list[AjustementClimatique] = []
    by_year: dict[int, list[DjuMensuel]] = {}
    for mensuel in mensuels:
        by_year.setdefault(mensuel.annee, []).append(mensuel)
        rows.append(
            AjustementClimatique(
                **base,
                annee=mensuel.annee,
                mois=mensuel.mois,
                est_complet=mensuel.est_complet,
                **_facteur_values(
                    coefficients=coefficients,
                    parts=parts,
                    normale_annuelle=normale_annuelle,
                    normale=normales[mensuel.mois],
                    reel=(mensuel.djch, mensuel.djfr),
                ),
            )
        )
    for annee, months in by_year.items():
        rows.append(
            AjustementClimatique(
                **base,
                annee=annee,
                mois=None,
                est_complet=len(months) == 12 and all(m.est_complet for m in months),
                **_facteur_values(
                    coefficients=coefficients,
                    parts=parts,
                    normale_annuelle=normale_annuelle,
                    normale=(
                        sum(normales[m.mois][0] for m in months),
                        sum(normales[m.mois][1] for m in months),
                    ),
                    reel=(
                        sum(m.djch for m in months),
                        sum(m.djfr for m in months),
                    ),
                ),
            )
        )
    db.add_all(rows)
    await db.flush()
    return len(rows)


# ---------------------------------------------------------------------------
# Read side
# ---------------------------------------------------------------------------


def _champs_station(station: StationMeteo | None) -> dict:
    """The station fields shared by the ``ajustement`` blocks and the site
    block; empty without a station."""
    if station is None:
        return {}
    return {
        "station_meteo_id": station.numero_poste,
        "station_nom": station.nom_annexe,
        "statut_normale": station.statut_normale,
        "est_station_remplacee": station.est_remplacee,
    }


@dataclass
class FacteurIndex:
    """Factors of one site (or of the sites of one PDL) by period, with the
    reason to give when a period has none."""

    rows: dict[Periode, AjustementClimatique]
    station: StationMeteo | None
    motif_absence: AjustementAbsenceEnum | None
    # The heated shares behind the computed factors rest on an estimate (see
    # ``surface_parts``); an imported Operat factor is never flagged.
    est_approximatif: bool = False
    # A climatic refresh of the site (or of one site of the PDL) is waiting or
    # running: the rows and the reason may be stale. A known factor is still
    # served, a missing one is explained by ``recalcul_en_cours`` instead.
    recalcul_en_cours: bool = False
    # Shared PDL only (None in the site views): the share of the consumption
    # that the factor really adjusts, and the sites whose share it does not.
    part_ajustee: float | None = None
    sites_non_ajustes: list[SiteNonAjusteSchema] | None = None

    def _station_fields(self) -> dict:
        return _champs_station(self.station)

    @staticmethod
    def _dju_fields(row: AjustementClimatique) -> dict:
        return {
            "dju_chauffage_reel": row.djch_reel,
            "dju_chauffage_normale": row.djch_normale,
            "dju_refroidissement_reel": row.djfr_reel,
            "dju_refroidissement_normale": row.djfr_normale,
        }

    def _approximatif(self, row: AjustementClimatique) -> bool:
        """The flag applies to the factors IPPER computed from the surfaces,
        not to an imported Operat factor."""
        return (
            self.est_approximatif
            and row.methode == AjustementMethodeEnum.calcul_dju.value
        )

    def ajustement(self, periode: Periode) -> AjustementSchema:
        """The block exposed next to a value of ``periode``.

        Without a factor, a pending refresh replaces the reason: the reason
        was derived from a site that just changed, the job may give a factor.
        With a factor, the (possibly stale) factor is served and the flag
        alone warns."""
        champs = self._champs(periode)
        if champs.get("facteur") is None and self.recalcul_en_cours:
            champs["motif_absence"] = AjustementAbsenceEnum.recalcul_en_cours
        return AjustementSchema(
            recalcul_en_cours=self.recalcul_en_cours,
            part_ajustee=self.part_ajustee,
            sites_non_ajustes=self.sites_non_ajustes,
            **champs,
        )

    def _champs(self, periode: Periode) -> dict:
        """Factor, reason and station / degree-day fields of ``periode``."""
        if self.motif_absence is not None:
            return {"motif_absence": self.motif_absence, **self._station_fields()}
        row = self.rows.get(periode)
        if row is None:
            return {
                "motif_absence": AjustementAbsenceEnum.dju_indisponible,
                **self._station_fields(),
            }
        if not row.est_complet:
            return {
                "motif_absence": AjustementAbsenceEnum.periode_incomplete,
                "est_complet": False,
                "est_approximatif": self._approximatif(row),
                **self._station_fields(),
                **self._dju_fields(row),
            }
        return {
            "facteur": row.facteur,
            "est_complet": True,
            "est_approximatif": self._approximatif(row),
            **self._station_fields(),
            **self._dju_fields(row),
        }

    def facteur(self, periode: Periode) -> float | None:
        row = self.rows.get(periode)
        if self.motif_absence is not None or row is None or not row.est_complet:
            return None
        return row.facteur

    def appliquer(self, valeur: float | None, periode: Periode) -> float | None:
        """``valeur × facteur`` of the period, ``None`` without a factor."""
        facteur = self.facteur(periode)
        if valeur is None or facteur is None:
            return None
        return round(valeur * facteur, 2)


def periode_de(annee: int, mois: int, periodicite: str) -> Periode:
    """Period of a ``consommation_pdl`` row: the month, or the year for an
    imported yearly total."""
    if periodicite == PeriodiciteConsommationEnum.annuelle.value:
        return (annee, None)
    return (annee, mois)


def _est_approximatif(site: Site) -> bool:
    """Whether the heated shares of the site rest on no declared surface
    (no floor area at all, or a building whose heated flag is unknown)."""
    return surface_parts(site.batiments).est_approximative


def _motif_usage(site: Site) -> AjustementAbsenceEnum | None:
    """Why the usage of a site gives no Operat coefficients: not filled yet
    (the user can act), or mapped to no category (nothing to do)."""
    if site.usage_principal is None:
        return AjustementAbsenceEnum.usage_non_renseigne
    if coefficients_for_usage(site.usage_principal) is None:
        return AjustementAbsenceEnum.usage_sans_categorie
    return None


def _motif_sans_ajustement(site: Site) -> AjustementAbsenceEnum | None:
    """Why a site's factor is 1 by construction, whatever its station: an
    usage missing or with no Operat category, or no heated nor cooled
    surface. ``None`` when the site does depend on the climate."""
    motif_usage = _motif_usage(site)
    if motif_usage is not None:
        return motif_usage
    parts = surface_parts(site.batiments)
    if parts.chauffee == 0 and parts.refroidie == 0:
        return AjustementAbsenceEnum.site_sans_surface_chauffee
    return None


def _motif_absence_du_site(site: Site) -> AjustementAbsenceEnum | None:
    if site.station_meteo is None:
        if not is_located(site):
            return AjustementAbsenceEnum.site_non_localise
        return AjustementAbsenceEnum.site_sans_station
    motif_usage = _motif_usage(site)
    if motif_usage is not None:
        return motif_usage
    if site.station_meteo.statut_normale == StatutNormaleEnum.insuffisante.value:
        return AjustementAbsenceEnum.normale_insuffisante
    parts = surface_parts(site.batiments)
    if parts.chauffee == 0 and parts.refroidie == 0:
        return AjustementAbsenceEnum.site_sans_surface_chauffee
    return None


async def _rows_of_sites(
    db: AsyncSession, site_ids: list[UUID]
) -> dict[UUID, dict[Periode, AjustementClimatique]]:
    stmt = select(AjustementClimatique).where(
        AjustementClimatique.site_id.in_(site_ids)
    )
    rows: dict[UUID, dict[Periode, AjustementClimatique]] = {}
    for row in (await db.execute(stmt)).scalars():
        periodes = rows.setdefault(row.site_id, {})
        existing = periodes.get((row.annee, row.mois))
        # An imported Operat factor wins over the computed one of the period.
        if (
            existing is None
            or existing.methode != AjustementMethodeEnum.operat_import.value
        ):
            periodes[(row.annee, row.mois)] = row
    return rows


async def facteurs_du_site(db: AsyncSession, site_id: UUID) -> FacteurIndex:
    """Factors of a site for its own views."""
    return await _index_du_site(db, site_id, await _load_site(db, site_id))


async def ajustement_climatique_du_site(
    db: AsyncSession, site: Site
) -> AjustementClimatiqueSiteSchema:
    """The climatic state shown next to a site's own data: its station, its
    reason, whether the heated shares are estimated and whether a refresh is
    pending.

    The reason is computed here from the loaded site (``_motif_absence_du_site``,
    as the consumption blocks do), not read from ``Site.motif_ajustement``: that
    cached copy, written by the same function at each recompute, serves the
    site list and its filter. Both only differ for a site whose refresh has
    not run yet, which ``recalcul_en_cours`` explains, or for a site never
    recomputed, where this view is right and the list says null until the
    recompute. A pending refresh replaces the reason, as
    ``FacteurIndex.ajustement`` does for a missing factor: the job may clear
    it. ``site`` carries its station, its buildings and its address.
    """
    en_recalcul = site.id in await sites_en_recalcul(db, [site.id])
    motif = _motif_absence_du_site(site)
    if motif is not None and en_recalcul:
        motif = AjustementAbsenceEnum.recalcul_en_cours
    return AjustementClimatiqueSiteSchema(
        **_champs_station(site.station_meteo),
        motif_absence=motif,
        est_approximatif=motif is None and _est_approximatif(site),
        recalcul_en_cours=en_recalcul,
    )


async def _index_du_site(
    db: AsyncSession, site_id: UUID, site: Site | None
) -> FacteurIndex:
    en_recalcul = bool(await sites_en_recalcul(db, [site_id]))
    if site is None:
        return FacteurIndex(
            {},
            None,
            AjustementAbsenceEnum.site_sans_station,
            recalcul_en_cours=en_recalcul,
        )
    rows = (await _rows_of_sites(db, [site_id])).get(site_id, {})
    motif = _motif_absence_du_site(site)
    return FacteurIndex(
        rows,
        site.station_meteo,
        motif,
        est_approximatif=motif is None and _est_approximatif(site),
        recalcul_en_cours=en_recalcul,
    )


async def facteurs_du_pdl(db: AsyncSession, pdl_id: UUID) -> FacteurIndex:
    """Factors of a PDL for its own views: those of its site, or the
    distribution-weighted mean when it serves several sites.

    Shares at 0 % are ignored. A site whose factor is 1 by construction (no
    Operat category, no heated nor cooled surface) weighs 1 in the mean: its
    share of the consumption is not adjusted, the others are, so the PDL
    total matches the sum of its site views. A site whose factor is unknown
    (not located, no station, unusable normal) blocks the whole PDL with its
    reason, as does a PDL whose every site has a factor of 1 by construction.
    The station and the degree-days shown are those of the adjusted site
    holding the largest share. ``part_ajustee`` is the share of the weights
    carried by adjusted sites, 0 as soon as the PDL has no factor, and
    ``sites_non_ajustes`` names the sites that weigh 1 or block, with their
    normalised share and their reason.
    """
    stmt = (
        select(DistributionPDL.site_id, func.sum(DistributionPDL.percentage))
        .where(DistributionPDL.pdl_id == pdl_id)
        .group_by(DistributionPDL.site_id)
        .order_by(func.sum(DistributionPDL.percentage).desc(), DistributionPDL.site_id)
    )
    shares = [
        (site_id, float(taux))
        for site_id, taux in (await db.execute(stmt)).all()
        if taux
    ]
    if not shares:
        return FacteurIndex({}, None, AjustementAbsenceEnum.pdl_sans_site)
    if len(shares) == 1:
        site_id = shares[0][0]
        site = await _load_site(db, site_id)
        index = await _index_du_site(db, site_id, site)
        if index.motif_absence is None:
            index.part_ajustee, index.sites_non_ajustes = 1.0, []
        else:
            index.part_ajustee = 0.0
            index.sites_non_ajustes = [
                SiteNonAjusteSchema(
                    site_id=site_id,
                    nom=site.nom if site is not None else "",
                    taux=1.0,
                    motif_absence=index.motif_absence,
                )
            ]
        return index

    en_recalcul = bool(await sites_en_recalcul(db, [s for s, _ in shares]))
    sites = {
        site.id: site
        for site in (
            await db.execute(
                select(Site)
                .where(Site.id.in_([s for s, _ in shares]))
                .options(
                    selectinload(Site.batiments),
                    selectinload(Site.adresse_principale),
                    selectinload(Site.station_meteo).selectinload(
                        StationMeteo.remplacee_par
                    ),
                )
            )
        ).scalars()
    }
    total = sum(taux for _, taux in shares)
    ajustes: list[tuple[UUID, float]] = []
    non_ajustes: list[SiteNonAjusteSchema] = []
    part_non_ajustee = 0.0
    bloquant: AjustementAbsenceEnum | None = None
    for site_id, taux in shares:
        site = sites[site_id]
        motif_sans_ajustement = _motif_sans_ajustement(site)
        motif = motif_sans_ajustement or _motif_absence_du_site(site)
        if motif is None:
            ajustes.append((site_id, taux))
            continue
        non_ajustes.append(
            SiteNonAjusteSchema(
                site_id=site_id,
                nom=site.nom,
                taux=round(taux / total, FACTEUR_DECIMALES),
                motif_absence=motif,
            )
        )
        if motif_sans_ajustement is not None:
            part_non_ajustee += taux
        else:
            bloquant = bloquant or motif
    signaux = {
        "recalcul_en_cours": en_recalcul,
        "part_ajustee": (
            0.0
            if bloquant is not None
            else round(1 - part_non_ajustee / total, FACTEUR_DECIMALES)
        ),
        "sites_non_ajustes": non_ajustes,
    }
    if bloquant is not None:
        return FacteurIndex({}, sites[shares[0][0]].station_meteo, bloquant, **signaux)
    if not ajustes:
        principal = sites[shares[0][0]]
        return FacteurIndex(
            {}, principal.station_meteo, _motif_sans_ajustement(principal), **signaux
        )

    rows_by_site = await _rows_of_sites(db, [s for s, _ in ajustes])
    periodes = set.intersection(
        *(set(rows_by_site.get(site_id, {})) for site_id, _ in ajustes)
    )
    merged: dict[Periode, AjustementClimatique] = {}
    for periode in periodes:
        parts = [rows_by_site[site_id][periode] for site_id, _ in ajustes]
        reference = parts[0]
        merged[periode] = AjustementClimatique(
            site_id=reference.site_id,
            annee=reference.annee,
            mois=reference.mois,
            station_meteo_id=reference.station_meteo_id,
            djch_reel=reference.djch_reel,
            djch_normale=reference.djch_normale,
            djfr_reel=reference.djfr_reel,
            djfr_normale=reference.djfr_normale,
            facteur=round(
                (
                    sum(
                        row.facteur * taux
                        for row, (_, taux) in zip(parts, ajustes, strict=True)
                    )
                    + part_non_ajustee
                )
                / total,
                FACTEUR_DECIMALES,
            ),
            methode=reference.methode,
            est_complet=all(row.est_complet for row in parts),
            calcule_at=reference.calcule_at,
        )
    return FacteurIndex(
        merged,
        sites[ajustes[0][0]].station_meteo,
        None,
        est_approximatif=any(_est_approximatif(sites[s]) for s, _ in ajustes),
        **signaux,
    )
