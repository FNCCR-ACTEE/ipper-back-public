"""Batiments reconfiguration of a site through ``PATCH /sites/{id}`` (IS-1847).

The ``batiments`` field of ``SiteUpdate`` is the full target list of the
site's batiments: an item with an ``id`` updates an existing batiment, an item
without one creates a batiment, and every batiment of the site absent from
the list is deleted (its PDLs are dissociated with the rules of IS-1846,
never deleted). Everything runs in the transaction of ``update_site``; this
module only prepares, applies and audits, it never commits.
"""

from dataclasses import dataclass, field
from uuid import UUID

from pydantic.alias_generators import to_camel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.audit import ENTITY_BATIMENT, ENTITY_SITE
from app.exceptions.base import Loc
from app.exceptions.batiment import BatimentNotOnSiteError, DuplicateBatimentIdError
from app.models.batiment import Batiment
from app.schemas.site import (
    SiteBatimentCreateItem,
    SiteBatimentsReconfigurationResponse,
    SiteBatimentSupprimeResponse,
    SiteBatimentUpdateItem,
)
from app.services.audit.helper import extract_values, log_create_audit
import app.services.batiment as batiment_service
import app.services.site as site_service


@dataclass
class PlannedBatimentCreate:
    """One creation item of the target list, with its index in the payload."""

    index: int
    item: SiteBatimentCreateItem

    @property
    def loc_prefix(self) -> Loc:
        return ("body", "batiments", self.index)


@dataclass
class PlannedBatimentUpdate:
    """One update item of the target list, with its index in the payload."""

    index: int
    batiment: Batiment
    item: SiteBatimentUpdateItem

    @property
    def loc_prefix(self) -> Loc:
        return ("body", "batiments", self.index)


@dataclass
class SiteBatimentsPartition:
    """The target list split against the current batiments of the site."""

    to_update: list[PlannedBatimentUpdate] = field(default_factory=list)
    to_create: list[PlannedBatimentCreate] = field(default_factory=list)
    to_delete: list[Batiment] = field(default_factory=list)

    @property
    def planned_items(self) -> list[PlannedBatimentCreate | PlannedBatimentUpdate]:
        """Every planned item, in payload order."""
        return sorted(
            [*self.to_update, *self.to_create], key=lambda planned: planned.index
        )

    @property
    def sirens(self) -> list[tuple[str | None, Loc]]:
        """SIRENs to validate in one batch before any write, with their field."""
        sirens: list[tuple[str | None, Loc]] = []
        for planned in self.planned_items:
            for siren_field in batiment_service.SIREN_FIELDS:
                sirens.append(
                    (
                        getattr(planned.item, siren_field),
                        (*planned.loc_prefix, to_camel(siren_field)),
                    )
                )
        return sirens


@dataclass
class SiteBatimentsReconfigurationOutcome:
    """What the reconfiguration did, for the response and post-commit audits."""

    crees: list[tuple[Batiment, SiteBatimentCreateItem]] = field(default_factory=list)
    modifies: list[batiment_service.BatimentUpdateOutcome] = field(default_factory=list)
    suppression: batiment_service.BatimentsDeletionPlan | None = None

    @property
    def invalide_verification(self) -> bool:
        """Any change of the batiment set, or of a batiment's emprise / RNB
        set, invalidates the site verification (same rule as parcelles)."""
        return (
            bool(self.crees)
            or self.suppression is not None
            or any(m.invalide_verification for m in self.modifies)
        )


async def load_site_batiments(db: AsyncSession, site_id: UUID) -> list[Batiment]:
    """Batiments of the site with their RNB rows (needed for the RNB diff).

    The ``Site`` injected by ``load_and_authorize`` does not load
    ``site.batiments``; reading it would lazy-load on an async session.
    """
    result = await db.execute(
        select(Batiment)
        .options(selectinload(Batiment.batiment_rnbs))
        .where(Batiment.site_id == site_id)
        .order_by(Batiment.nom, Batiment.id)
    )
    return list(result.scalars().all())


def partition_batiment_items(
    site_id: UUID,
    existing: list[Batiment],
    items: list[SiteBatimentCreateItem | SiteBatimentUpdateItem],
) -> SiteBatimentsPartition:
    """Split the target list; raises 422 on an id that is not on the site, or
    that appears twice.

    Also runs the cross-field surface check of every item — created ones
    included — so no 422 can fire once the writes have started. The errors
    carry the index of the item in the payload, which is how a client knows
    which building to fix.
    """
    by_id = {b.id: b for b in existing}
    partition = SiteBatimentsPartition()
    kept_ids: set[UUID] = set()
    seen_ids: set[UUID] = set()
    for index, item in enumerate(items):
        loc_prefix: Loc = ("body", "batiments", index)
        if isinstance(item, SiteBatimentUpdateItem):
            if item.id in seen_ids:
                raise DuplicateBatimentIdError(item.id, loc=(*loc_prefix, "id"))
            seen_ids.add(item.id)
            batiment = by_id.get(item.id)
            if batiment is None:
                raise BatimentNotOnSiteError(item.id, site_id, loc=(*loc_prefix, "id"))
            batiment_service.check_surface_chauffee_consistency(
                batiment,
                item.model_dump(exclude_unset=True, exclude={"id"}),
                loc_prefix=loc_prefix,
            )
            partition.to_update.append(
                PlannedBatimentUpdate(index=index, batiment=batiment, item=item)
            )
            kept_ids.add(item.id)
        else:
            batiment_service.check_payload_surfaces_within_plancher(
                surface_plancher=item.surface_plancher,
                surface_chauffee=item.surface_chauffee,
                surface_refroidie=item.surface_refroidie,
                loc_prefix=loc_prefix,
            )
            partition.to_create.append(PlannedBatimentCreate(index=index, item=item))
    partition.to_delete = [b for b in existing if b.id not in kept_ids]
    return partition


async def reconfigure_site_batiments(
    db: AsyncSession, site_id: UUID, partition: SiteBatimentsPartition
) -> SiteBatimentsReconfigurationOutcome:
    """Apply the partition in the current transaction: deletions (one
    dissociation plan for the whole removed set), then updates, then
    creations. No recompute, no commit, no audit."""
    outcome = SiteBatimentsReconfigurationOutcome()

    if partition.to_delete:
        plan = await batiment_service.prepare_batiments_deletion(
            db, partition.to_delete
        )
        await batiment_service.apply_batiments_deletion(db, plan)
        outcome.suppression = plan

    for planned in partition.to_update:
        outcome.modifies.append(
            await batiment_service.apply_batiment_update(
                db,
                planned.batiment,
                planned.item,
                validate_sirens=False,
                loc_prefix=planned.loc_prefix,
            )
        )

    for planned in partition.to_create:
        batiment = await site_service.create_batiment_in_site(
            db, site_id, planned.item, loc_prefix=planned.loc_prefix
        )
        outcome.crees.append((batiment, planned.item))

    await db.flush()
    return outcome


async def emit_site_batiments_reconfiguration_audits(
    outcome: SiteBatimentsReconfigurationOutcome,
    *,
    site_id: UUID,
    site_nom: str | None,
    op_id: str | None,
    op_name: str | None,
) -> None:
    """Audit trail of an applied reconfiguration; call after commit."""
    for batiment, item in outcome.crees:
        await log_create_audit(
            entity_type=ENTITY_BATIMENT,
            entity_id=batiment.id,
            entity_name=batiment.nom,
            new_values=extract_values(
                batiment, manual_values={"rnbs": list(dict.fromkeys(item.rnbs))}
            ),
            op_id=op_id,
            op_name=op_name,
            parent_entity_type=ENTITY_SITE,
            parent_entity_id=site_id,
            parent_entity_name=site_nom,
        )
    for update_outcome in outcome.modifies:
        await batiment_service.emit_batiment_update_audits(
            update_outcome, site_nom=site_nom, op_id=op_id, op_name=op_name
        )
    if outcome.suppression is not None:
        await batiment_service.emit_batiments_deletion_audits(
            outcome.suppression, site_nom=site_nom, op_id=op_id, op_name=op_name
        )


def build_site_batiments_reconfiguration_response(
    outcome: SiteBatimentsReconfigurationOutcome,
) -> SiteBatimentsReconfigurationResponse:
    supprimes: list[SiteBatimentSupprimeResponse] = []
    if outcome.suppression is not None:
        plan = outcome.suppression
        for batiment_id, nom in plan.batiments.items():
            dissocies, bascules, orphelins = (
                batiment_service.build_pdl_dissociation_outcome(plan.plans, batiment_id)
            )
            supprimes.append(
                SiteBatimentSupprimeResponse(
                    id=batiment_id,
                    nom=nom,
                    pdls_dissocies=dissocies,
                    pdls_bascules_mode_site=bascules,
                    pdls_orphelins=orphelins,
                )
            )
    return SiteBatimentsReconfigurationResponse(
        batiments_crees=[b.id for b, _ in outcome.crees],
        batiments_modifies=[m.batiment.id for m in outcome.modifies if m.modifie],
        batiments_supprimes=supprimes,
    )
