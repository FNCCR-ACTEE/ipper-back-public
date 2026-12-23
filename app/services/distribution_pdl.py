"""Shared helpers for the site-level PDL views.

The site views (monthly / annual consumptions of network PDLs, deliveries of
off-network PDLs) all start from the same question: which PDLs of a given
class are attached to the site through a distribution row, and at which
allocation rate. This module holds that selection and the rate rounding rule
so every view exposes and applies the same ``tauxAffectation``.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from sqlalchemy import Row, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectin_polymorphic

from app.constants.audit import ACTION_LINK, ACTION_UNLINK, ENTITY_PDL
from app.enums.batiment_pdl_effet import BatimentPdlEffetEnum
from app.enums.distribution_mode import DistributionModeEnum
from app.enums.pdl_class import PDLClassEnum
from app.models.consommation_eau import ConsommationEau
from app.models.consommation_pdl import ConsommationPDL
from app.models.livraison_pdl import LivraisonPDL
from app.models.pdl import (
    PDL,
    PDLRCURFU,
    DistributionPDL,
    PDLEau,
    PDLElectricite,
    PDLGazNaturel,
    PDLOffNetwork,
)
from app.models.site import Site
from app.services.audit.helper import (
    extract_values,
    log_pdl_link_audit,
    log_update_audit,
)


async def get_pdls_of_site(
    db: AsyncSession,
    site_id: UUID,
    energy_classes: Iterable[PDLClassEnum],
) -> list[Row]:
    """Return the PDLs of the given classes attached to a site with their rate.

    One row per PDL: ``(id, pdl_identifier, type_energie, energy_class, unit,
    source, taux)`` where ``source`` is the origin of the PDL (an Operat
    import is already in kWh of final energy) and ``taux`` is the raw sum of the PDL's distribution
    percentages on the site (one row in sites mode, one per building in
    batiments mode; see ``taux_affectation`` for the exposed value). Sorted by
    energy type then identifier; empty when no matching PDL is attached.

    Args:
        db: Async database session
        site_id: UUID of the site
        energy_classes: PDL classes to keep (network classes for
            consumptions, ``hors_reseau`` for deliveries)

    Returns:
        Rows sorted by energy type, identifier then id.
    """
    stmt = (
        select(
            PDL.id,
            PDL.pdl_identifier,
            PDL.type_energie,
            PDL.energy_class,
            PDL.unit,
            PDL.source,
            func.sum(DistributionPDL.percentage).label("taux"),
        )
        .join(DistributionPDL, DistributionPDL.pdl_id == PDL.id)
        .where(
            DistributionPDL.site_id == site_id,
            PDL.energy_class.in_(list(energy_classes)),
        )
        .group_by(
            PDL.id,
            PDL.pdl_identifier,
            PDL.type_energie,
            PDL.energy_class,
            PDL.unit,
            PDL.source,
        )
        .order_by(PDL.type_energie, PDL.pdl_identifier, PDL.id)
    )
    return list((await db.execute(stmt)).all())


def taux_affectation(taux_brut: float) -> float:
    """Round a summed distribution rate to the value exposed AND applied.

    Float sums (33.33 + 33.33) need rounding; using the rounded rate for the
    proration lets the front reproduce every quantity from the exposed rate.
    """
    return round(float(taux_brut), 2)


# ---------------------------------------------------------------------------
# Batiment dissociation (IS-1846)
#
# When a batiment (or a whole site) is deleted, its ``distribution_pdl`` rows
# would otherwise vanish through the DB cascade. The helpers below read the
# rows first, decide what happens to each attached PDL and apply it explicitly
# so the change is audited and the PDL's distribution stays consistent.
# Rule per PDL attached to a removed batiment (rows of a PDL share one mode):
#   1. mono-site, batiments mode  -> drop the batiment's row(s) only; orphan if
#      nothing remains (never deleted, never reassigned)
#   2. sites mode                 -> not attached to any batiment, nothing to do
#   3. multi-site, batiments mode -> switch to sites mode: one row per site with
#      the sum of its batiments (removed batiments included), total unchanged
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DistributionRowSnapshot:
    """Plain copy of a ``distribution_pdl`` row (survives the ORM cascade)."""

    id: UUID
    pdl_id: UUID
    site_id: UUID
    batiment_id: UUID | None
    percentage: float


@dataclass
class PdlDissociationPlan:
    """What a batiment removal does to one PDL (see module comment)."""

    pdl_id: UUID
    mode: DistributionModeEnum
    multi_site: bool
    effet: BatimentPdlEffetEnum
    percentage_on_batiments: float
    rows_to_unlink: list[DistributionRowSnapshot] = field(default_factory=list)
    rows_to_link: list[DistributionRowSnapshot] = field(default_factory=list)
    old_distribution: list[dict] = field(default_factory=list)
    new_distribution: list[dict] = field(default_factory=list)
    devient_orphelin: bool = False


def _row_as_dict(row: DistributionRowSnapshot) -> dict:
    return {
        "site_id": str(row.site_id),
        "batiment_id": str(row.batiment_id) if row.batiment_id else None,
        "percentage": row.percentage,
    }


def compute_dissociation_plan(
    rows: Iterable[DistributionRowSnapshot],
    batiment_ids: set[UUID],
    removed_site_id: UUID | None = None,
) -> dict[UUID, PdlDissociationPlan]:
    """Pure decision step: one plan per PDL present in ``rows``.

    ``rows`` must contain **all** rows (every site) of each candidate PDL.
    ``batiment_ids`` are the batiments being removed. ``removed_site_id`` is
    set by site deletion: no sites-mode row is created for that site (its
    share disappears with the site).

    Percentages are summed as-is (no rounding) so the PDL total is preserved.
    """
    rows_by_pdl: dict[UUID, list[DistributionRowSnapshot]] = {}
    for row in rows:
        rows_by_pdl.setdefault(row.pdl_id, []).append(row)

    plans: dict[UUID, PdlDissociationPlan] = {}
    for pdl_id, pdl_rows in rows_by_pdl.items():
        mode = (
            DistributionModeEnum.batiments
            if any(r.batiment_id is not None for r in pdl_rows)
            else DistributionModeEnum.sites
        )
        multi_site = len({r.site_id for r in pdl_rows}) > 1
        removed_rows = [r for r in pdl_rows if r.batiment_id in batiment_ids]
        percentage_on_batiments = sum(r.percentage for r in removed_rows)

        if not removed_rows:
            # Case 2 (sites mode) or a batiments-mode PDL on other batiments only
            plans[pdl_id] = PdlDissociationPlan(
                pdl_id=pdl_id,
                mode=mode,
                multi_site=multi_site,
                effet=BatimentPdlEffetEnum.aucun,
                percentage_on_batiments=0,
            )
            continue

        if not multi_site:
            # Case 1: drop only the removed batiments' rows, keep the others as-is
            plans[pdl_id] = PdlDissociationPlan(
                pdl_id=pdl_id,
                mode=mode,
                multi_site=False,
                effet=BatimentPdlEffetEnum.ligne_supprimee,
                percentage_on_batiments=percentage_on_batiments,
                rows_to_unlink=removed_rows,
                devient_orphelin=len(removed_rows) == len(pdl_rows),
            )
            continue

        # Case 3: switch to sites mode, one row per site = sum of its batiments
        totals_by_site: dict[UUID, float] = {}
        for r in pdl_rows:
            totals_by_site[r.site_id] = totals_by_site.get(r.site_id, 0) + r.percentage
        rows_to_link = [
            DistributionRowSnapshot(
                id=uuid4(),
                pdl_id=pdl_id,
                site_id=site_id,
                batiment_id=None,
                percentage=total,
            )
            for site_id, total in totals_by_site.items()
            if site_id != removed_site_id
        ]
        plans[pdl_id] = PdlDissociationPlan(
            pdl_id=pdl_id,
            mode=mode,
            multi_site=True,
            effet=BatimentPdlEffetEnum.bascule_mode_site,
            percentage_on_batiments=percentage_on_batiments,
            rows_to_unlink=list(pdl_rows),
            rows_to_link=rows_to_link,
            old_distribution=[_row_as_dict(r) for r in pdl_rows],
            new_distribution=[_row_as_dict(r) for r in rows_to_link],
            devient_orphelin=not rows_to_link,
        )

    return plans


async def get_pdl_ids_attached_to_batiments(
    db: AsyncSession, batiment_ids: set[UUID]
) -> set[UUID]:
    """PDLs having at least one distribution row on one of the batiments."""
    if not batiment_ids:
        return set()
    result = await db.execute(
        select(DistributionPDL.pdl_id)
        .where(DistributionPDL.batiment_id.in_(batiment_ids))
        .distinct()
    )
    return set(result.scalars().all())


async def load_distribution_rows(
    db: AsyncSession, pdl_ids: set[UUID]
) -> list[DistributionRowSnapshot]:
    """Snapshot every distribution row (all sites) of the given PDLs."""
    if not pdl_ids:
        return []
    result = await db.execute(
        select(
            DistributionPDL.id,
            DistributionPDL.pdl_id,
            DistributionPDL.site_id,
            DistributionPDL.batiment_id,
            DistributionPDL.percentage,
        )
        .where(DistributionPDL.pdl_id.in_(pdl_ids))
        .order_by(DistributionPDL.created_at, DistributionPDL.id)
    )
    return [
        DistributionRowSnapshot(
            id=row.id,
            pdl_id=row.pdl_id,
            site_id=row.site_id,
            batiment_id=row.batiment_id,
            percentage=row.percentage,
        )
        for row in result.all()
    ]


async def load_site_names(
    db: AsyncSession, site_ids: set[UUID]
) -> dict[UUID, str | None]:
    if not site_ids:
        return {}
    result = await db.execute(select(Site.id, Site.nom).where(Site.id.in_(site_ids)))
    return dict(result.all())


async def load_pdl_identifiers(
    db: AsyncSession, pdl_ids: set[UUID]
) -> dict[UUID, str | None]:
    if not pdl_ids:
        return {}
    result = await db.execute(
        select(PDL.id, PDL.pdl_identifier).where(PDL.id.in_(pdl_ids))
    )
    return dict(result.all())


async def count_consommations_by_pdl(
    db: AsyncSession, pdl_ids: set[UUID]
) -> dict[UUID, int]:
    if not pdl_ids:
        return {}
    result = await db.execute(
        select(ConsommationPDL.pdl_id, func.count())
        .where(ConsommationPDL.pdl_id.in_(pdl_ids))
        .group_by(ConsommationPDL.pdl_id)
    )
    return dict(result.all())


async def count_livraisons_by_pdl(
    db: AsyncSession, pdl_ids: set[UUID]
) -> dict[UUID, int]:
    if not pdl_ids:
        return {}
    result = await db.execute(
        select(LivraisonPDL.pdl_id, func.count())
        .where(LivraisonPDL.pdl_id.in_(pdl_ids))
        .group_by(LivraisonPDL.pdl_id)
    )
    return dict(result.all())


async def count_consommations_eau_by_pdl(
    db: AsyncSession, pdl_ids: set[UUID]
) -> dict[UUID, int]:
    """Entered years of each water meter, keyed by PDL."""
    if not pdl_ids:
        return {}
    result = await db.execute(
        select(ConsommationEau.pdl_id, func.count())
        .where(ConsommationEau.pdl_id.in_(pdl_ids))
        .group_by(ConsommationEau.pdl_id)
    )
    return dict(result.all())


async def snapshot_pdls_for_deletion(
    db: AsyncSession,
    pdl_ids: set[UUID],
    site_names: dict[UUID, str | None],
    rows: list[DistributionRowSnapshot] | None = None,
) -> list[dict]:
    """Audit snapshots of PDLs about to be deleted along with their parent
    (batiment or site), in the same shape as ``pdl.delete_pdl``.

    Each item holds ``pdl_id``, ``pdl_name``, ``old_values`` (every column of
    the polymorphic PDL plus ``distribution_pdls`` with the site names and the
    ``consommations_count`` / ``livraisons_count`` / ``consommations_eau_count``
    data counts) and ``rows`` (the distribution rows to UNLINK). Must run
    BEFORE the DELETE: the cascade drops the rows and the data these snapshots
    describe.

    ``rows``: distribution rows already loaded by the caller (any superset of
    the PDLs' rows); when omitted they are loaded here.
    """
    if not pdl_ids:
        return []
    pdls_result = await db.execute(
        select(PDL)
        .options(
            selectin_polymorphic(
                PDL,
                [PDLElectricite, PDLGazNaturel, PDLRCURFU, PDLOffNetwork, PDLEau],
            )
        )
        .where(PDL.id.in_(pdl_ids))
    )
    if rows is None:
        rows = await load_distribution_rows(db, pdl_ids)
    else:
        rows = [r for r in rows if r.pdl_id in pdl_ids]
    consommations = await count_consommations_by_pdl(db, pdl_ids)
    livraisons = await count_livraisons_by_pdl(db, pdl_ids)
    consommations_eau = await count_consommations_eau_by_pdl(db, pdl_ids)

    snapshots = []
    for pdl in pdls_result.scalars().all():
        pdl_rows = [r for r in rows if r.pdl_id == pdl.id]
        old_values = extract_values(pdl)
        old_values["distribution_pdls"] = [
            {
                "site_id": str(r.site_id),
                "site_name": site_names.get(r.site_id),
                "batiment_id": str(r.batiment_id) if r.batiment_id else None,
                "percentage": r.percentage,
            }
            for r in pdl_rows
        ]
        old_values["consommations_count"] = consommations.get(pdl.id, 0)
        old_values["livraisons_count"] = livraisons.get(pdl.id, 0)
        old_values["consommations_eau_count"] = consommations_eau.get(pdl.id, 0)
        snapshots.append(
            {
                "pdl_id": pdl.id,
                "pdl_name": pdl.pdl_identifier or str(pdl.id),
                "old_values": old_values,
                "rows": pdl_rows,
            }
        )
    return snapshots


def plan_site_ids(plans: dict[UUID, PdlDissociationPlan]) -> set[UUID]:
    """Every site touched by the plans (for audit name denormalization)."""
    return {
        row.site_id
        for plan in plans.values()
        for row in (*plan.rows_to_unlink, *plan.rows_to_link)
    }


async def apply_dissociation_plan(
    db: AsyncSession, plans: dict[UUID, PdlDissociationPlan]
) -> None:
    """Apply the plans in the current transaction (no commit).

    Rows to unlink are deleted explicitly by id and the sites-mode rows are
    flushed right away, so they exist before the batiment/site DELETE runs
    and its cascade finds nothing left for these PDLs.
    """
    unlink_ids = [row.id for plan in plans.values() for row in plan.rows_to_unlink]
    if unlink_ids:
        await db.execute(
            delete(DistributionPDL).where(DistributionPDL.id.in_(unlink_ids))
        )
    for plan in plans.values():
        for row in plan.rows_to_link:
            db.add(
                DistributionPDL(
                    id=row.id,
                    pdl_id=row.pdl_id,
                    site_id=row.site_id,
                    batiment_id=None,
                    percentage=row.percentage,
                )
            )
    await db.flush()


async def emit_dissociation_audits(
    plans: dict[UUID, PdlDissociationPlan],
    pdl_identifiers: dict[UUID, str | None],
    site_names: dict[UUID, str | None],
    op_id: str | None,
    op_name: str | None,
) -> None:
    """Audit trail of an applied plan; call after commit (never blocks).

    Case 1: one UNLINK per removed row. Case 3: one UNLINK per batiment row,
    one LINK per created site row and one PDL UPDATE carrying the full
    before/after distribution (same shape as ``apply_distribution_pdl``).
    """
    for plan in plans.values():
        pdl_identifier = pdl_identifiers.get(plan.pdl_id)
        for row in plan.rows_to_unlink:
            await log_pdl_link_audit(
                action=ACTION_UNLINK,
                site_id=row.site_id,
                pdl_id=plan.pdl_id,
                pdl_identifier=pdl_identifier,
                batiment_id=row.batiment_id,
                op_id=op_id,
                op_name=op_name,
                site_name=site_names.get(row.site_id),
            )
        for row in plan.rows_to_link:
            await log_pdl_link_audit(
                action=ACTION_LINK,
                site_id=row.site_id,
                pdl_id=plan.pdl_id,
                pdl_identifier=pdl_identifier,
                batiment_id=None,
                op_id=op_id,
                op_name=op_name,
                site_name=site_names.get(row.site_id),
            )
        if plan.effet == BatimentPdlEffetEnum.bascule_mode_site:
            await log_update_audit(
                entity_type=ENTITY_PDL,
                entity_id=plan.pdl_id,
                entity_name=pdl_identifier or str(plan.pdl_id),
                old_values={"distribution_pdls": plan.old_distribution},
                new_values={"distribution_pdls": plan.new_distribution},
                op_id=op_id,
                op_name=op_name,
            )
