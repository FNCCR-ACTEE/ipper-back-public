from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from geoalchemy2 import WKBElement, WKTElement
from geoalchemy2.shape import to_shape
from pydantic.alias_generators import to_camel
from shapely import wkt as shapely_wkt
from shapely.geometry.base import BaseGeometry
from sqlalchemy import delete, select
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, joinedload, selectinload

from app.constants.audit import (
    ACTION_LINK,
    ACTION_UNLINK,
    ENTITY_BATIMENT,
    ENTITY_PDL,
    ENTITY_SITE,
)
from app.enums.batiment_pdl_effet import BatimentPdlEffetEnum
from app.enums.source_donnee import SourceDonneeEnum
from app.enums.usage_batiment import (
    USAGE_BATIMENT_COLORS,
    USAGE_BATIMENT_ICONS,
    USAGE_BATIMENT_LABELS,
)
from app.exceptions.base import BaseError, Loc
from app.exceptions.batiment import (
    BatimentDeletionPDLConflictError,
    SurfaceChamp,
    SurfaceChauffeeValidationError,
    SurfacePlancherValidationError,
    SurfaceRefroidieValidationError,
)
from app.models import Site
from app.models.batiment import Batiment, BatimentRNB
from app.models.pdl import PDL, DistributionPDL
from app.schemas.batiment import (
    BatimentDeleteResponse,
    BatimentImpactPdlResponse,
    BatimentImpactResponse,
    BatimentPdlBasculeResponse,
    BatimentPdlBasculeSiteResponse,
    BatimentUpdate,
    UsageBatimentResponse,
)
from app.schemas.pagination import ListResponse
import app.services.adresse as adresse_service
from app.services.audit.helper import (
    capture_changes,
    extract_values,
    log_batiment_rnb_link_audit,
    log_delete_audit,
    log_pdl_link_audit,
    log_update_audit,
)
from app.services.distribution_pdl import (
    DistributionRowSnapshot,
    PdlDissociationPlan,
    apply_dissociation_plan,
    compute_dissociation_plan,
    emit_dissociation_audits,
    get_pdl_ids_attached_to_batiments,
    load_distribution_rows,
    load_pdl_identifiers,
    load_site_names,
    plan_site_ids,
    snapshot_pdls_for_deletion,
)
from app.services.organisme_public import (
    get_op_name_by_id,
    validate_siren_exists_or_raise,
)
import app.services.site as site_service


@dataclass
class BatimentFilterCriteria:
    site_id: UUID | None = None
    include_emprises: bool = True  # When False, defer the emprise column(s)


async def get_batiment_by_id(db: AsyncSession, bat_id: UUID) -> Batiment | None:
    stmt = (
        select(Batiment)
        .options(
            joinedload(Batiment.adresse_principale),
            selectinload(Batiment.batiment_rnbs),
        )
        .where(Batiment.id == bat_id)
    )
    result = await db.execute(stmt)
    return result.scalars().first()


async def list_batiments(
    db: AsyncSession, filters: BatimentFilterCriteria
) -> list[Batiment]:
    stmt = (
        select(Batiment)
        .options(
            joinedload(Batiment.adresse_principale),
            selectinload(Batiment.batiment_rnbs),
        )
        .order_by(Batiment.nom.asc(), Batiment.id.asc())
    )

    if not filters.include_emprises:
        stmt = stmt.options(defer(Batiment.emprise))

    if filters.site_id:
        stmt = stmt.where(Batiment.site_id == filters.site_id)

    result = await db.execute(stmt)
    return list(result.scalars().all())


SIREN_FIELDS = ("siren_occupant", "siren_proprietaire")
"""SIREN fields of a batiment payload, in validation order."""

SURFACE_ABOVE_PLANCHER_ERRORS: dict[SurfaceChamp, Callable[..., BaseError]] = {
    "surface_chauffee": SurfaceChauffeeValidationError,
    "surface_refroidie": SurfaceRefroidieValidationError,
}
"""Exception raised when a surface of the payload exceeds the floor surface."""


def _surface_loc(loc_prefix: Loc, champ: str) -> Loc:
    """Payload location of a surface field, in the API's camelCase."""
    return (*loc_prefix, to_camel(champ))


def check_payload_surfaces_within_plancher(
    *,
    surface_plancher: float | None,
    surface_chauffee: float | None,
    surface_refroidie: float | None,
    loc_prefix: Loc = ("body",),
) -> None:
    """A payload's heated and cooled surfaces must fit in its floor surface.

    Creation-time rule: everything is in the payload, there is no persisted
    value to compare against.
    """
    surfaces: tuple[tuple[SurfaceChamp, float | None], ...] = (
        ("surface_chauffee", surface_chauffee),
        ("surface_refroidie", surface_refroidie),
    )
    for champ, surface in surfaces:
        if (
            surface is not None
            and surface_plancher is not None
            and surface > surface_plancher
        ):
            raise SURFACE_ABOVE_PLANCHER_ERRORS[champ](
                loc=_surface_loc(loc_prefix, champ), value=surface
            )


def check_surface_chauffee_consistency(
    batiment: Batiment, data: dict, *, loc_prefix: Loc = ("body",)
) -> None:
    """``surface_chauffee`` and ``surface_refroidie`` must not exceed
    ``surface_plancher``.

    A partial update may carry only one of the two surfaces: the rule is then
    checked against the value persisted on the batiment. Pure: callable
    up-front for every item of a site reconfiguration before any write. The
    raised error names the field to correct: the surface itself when it is too
    large, ``surface_plancher`` when it was lowered below a recorded surface.
    """
    new_surface_plancher = data.get("surface_plancher", None)

    for champ, error_class in SURFACE_ABOVE_PLANCHER_ERRORS.items():
        new_surface = data.get(champ, None)
        if new_surface is not None:
            effective_plancher = (
                new_surface_plancher
                if new_surface_plancher is not None
                else batiment.surface_plancher
            )
            if effective_plancher is not None and new_surface > effective_plancher:
                raise error_class(
                    loc=_surface_loc(loc_prefix, champ), value=new_surface
                )

        if new_surface_plancher is not None and new_surface is None:
            existing = getattr(batiment, champ)
            if existing is not None and existing > new_surface_plancher:
                raise SurfacePlancherValidationError(
                    champ=champ,
                    loc=(*loc_prefix, "surfacePlancher"),
                    value=new_surface_plancher,
                )


def _as_shape(value: WKBElement | WKTElement | str | None) -> BaseGeometry | None:
    """Shapely geometry of a persisted emprise.

    A row loaded from the DB carries a ``WKBElement``; an instance built in
    the current session may still hold the WKT string it was assigned.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return shapely_wkt.loads(value)
    return to_shape(value)


def _emprise_changed(
    current: WKBElement | WKTElement | str | None, new: WKBElement | None
) -> bool:
    """Geometric comparison (vertex order / WKB bytes may differ for equal shapes)."""
    if current is None or new is None:
        return (current is None) != (new is None)
    return not _as_shape(current).equals(_as_shape(new))


@dataclass
class BatimentUpdateOutcome:
    """What ``apply_batiment_update`` changed, for the post-commit audits."""

    batiment: Batiment
    old_values: dict
    new_values: dict
    rnbs_ajoutes: list[str] = field(default_factory=list)
    rnbs_retires: list[str] = field(default_factory=list)
    emprise_modifiee: bool = False

    @property
    def invalide_verification(self) -> bool:
        """An effective change of the RNB set or of the emprise invalidates
        the site verification (same rule as the parcelles of a site)."""
        return bool(self.rnbs_ajoutes or self.rnbs_retires or self.emprise_modifiee)

    @property
    def modifie(self) -> bool:
        return bool(self.old_values) or self.invalide_verification


async def apply_batiment_update(
    db: AsyncSession,
    batiment: Batiment,
    payload: BatimentUpdate,
    *,
    validate_sirens: bool = True,
    loc_prefix: Loc = ("body",),
) -> BatimentUpdateOutcome:
    """Apply a partial update to a batiment in the current transaction.

    No recompute, no commit, no audit: the caller (``update_batiment`` or the
    site reconfiguration) owns the transaction and emits the audits after its
    commit with ``emit_batiment_update_audits``. ``batiment.batiment_rnbs``
    must be loaded (RNB diff). ``validate_sirens=False`` skips the SIREN
    lookup when the caller already batch-validated them. ``loc_prefix`` is the
    payload location of the fields being updated: ``("body",)`` for the
    batiment route, ``("body", "batiments", <index>)`` for a site
    reconfiguration item.
    """
    # ``exclude={"id"}``: a site reconfiguration item carries the batiment id
    data = payload.model_dump(exclude_unset=True, exclude={"id"})

    check_surface_chauffee_consistency(batiment, data, loc_prefix=loc_prefix)

    # Validate SIREN existence for any siren field set in the payload.
    # Format validation is already enforced by Pydantic validators upstream.
    if validate_sirens:
        for siren_field in SIREN_FIELDS:
            siren = data.get(siren_field)
            if siren:
                await validate_siren_exists_or_raise(
                    db, siren, loc=(*loc_prefix, to_camel(siren_field))
                )

    # Setting or updating surface_plancher is a user action: reflect it on the
    # data origin. Resubmitting the same value keeps the current source so
    # full-object form submissions don't rewrite it. Clearing the surface
    # clears the source too: it would otherwise describe a value that no
    # longer exists.
    if (
        "surface_plancher" in data
        and data["surface_plancher"] != batiment.surface_plancher
    ):
        data["source_surface_plancher"] = (
            SourceDonneeEnum.utilisateur.value
            if data["surface_plancher"] is not None
            else None
        )

    # Resolve address before capture_changes to avoid lazy-load of relationship
    if "adresse_principale" in data:
        if payload.adresse_principale is not None:
            adresse = await adresse_service.get_or_create_adresse(
                db,
                payload.adresse_principale,
                loc=(*loc_prefix, "adressePrincipale"),
            )
            data["adresse_principale_id"] = adresse.cle_interop_ban
        else:
            data["adresse_principale_id"] = None
        data.pop("adresse_principale")

    # A single address type is active at a time: saving one clears the other
    adresse_service.apply_single_adresse_type(data)

    # Handle emprise conversion to WKB; compare before the column is overwritten
    emprise_modifiee = False
    if "emprise" in data:
        if data["emprise"] is not None:
            data["emprise"] = data["emprise"].as_wkb()
        emprise_modifiee = _emprise_changed(batiment.emprise, data["emprise"])

    # Dedupe: batiment_rnb has a composite PK (batiment_id, rnb_id), and a
    # duplicated identifier must not read as a change.
    if "rnbs" in data:
        data["rnbs"] = list(dict.fromkeys(data["rnbs"] or []))

    # Capture changes BEFORE modifying anything
    # Many-to-many fields (rnbs) are handled by capture_changes via model properties
    old_values, new_values = capture_changes(batiment, data)

    # Handle RNB updates: replace the association rows, then expire the loaded
    # collection so later reads in this transaction (est_incomplet recompute,
    # response) see the new rows rather than the stale identity-map copy.
    rnbs_ajoutes: list[str] = []
    rnbs_retires: list[str] = []
    if "rnbs" in data:
        target_rnbs = data.pop("rnbs")
        current_rnbs = set(batiment.rnbs)
        rnbs_ajoutes = [rnb for rnb in target_rnbs if rnb not in current_rnbs]
        rnbs_retires = sorted(current_rnbs - set(target_rnbs))
        if rnbs_ajoutes or rnbs_retires:
            await db.execute(
                delete(BatimentRNB).where(BatimentRNB.batiment_id == batiment.id)
            )
            for rnb_id in target_rnbs:
                db.add(BatimentRNB(batiment_id=batiment.id, rnb_id=rnb_id))
            await db.flush()
            db.expire(batiment, ["batiment_rnbs"])

    # Apply updates so side effects see the new values
    for k, v in data.items():
        setattr(batiment, k, v)

    return BatimentUpdateOutcome(
        batiment=batiment,
        old_values=old_values,
        new_values=new_values,
        rnbs_ajoutes=rnbs_ajoutes,
        rnbs_retires=rnbs_retires,
        emprise_modifiee=emprise_modifiee,
    )


async def emit_batiment_update_audits(
    outcome: BatimentUpdateOutcome,
    *,
    site_nom: str | None,
    op_id: str | None,
    op_name: str | None,
) -> None:
    """Audit trail of an applied update; call after commit (never blocks).

    One UPDATE batiment (skipped by the helper when nothing changed) plus one
    LINK / UNLINK per RNB identifier added / removed.
    """
    batiment = outcome.batiment
    batiment_name = batiment.nom or str(batiment.id)
    await log_update_audit(
        entity_type=ENTITY_BATIMENT,
        entity_id=batiment.id,
        entity_name=batiment_name,
        old_values=outcome.old_values,
        new_values=outcome.new_values,
        op_id=op_id,
        op_name=op_name,
        parent_entity_type=ENTITY_SITE,
        parent_entity_id=batiment.site_id,
        parent_entity_name=site_nom,
    )
    for action, rnb_ids in (
        (ACTION_LINK, outcome.rnbs_ajoutes),
        (ACTION_UNLINK, outcome.rnbs_retires),
    ):
        for rnb_id in rnb_ids:
            await log_batiment_rnb_link_audit(
                action=action,
                batiment_id=batiment.id,
                rnb_id=rnb_id,
                batiment_name=batiment_name,
                site_id=batiment.site_id,
                site_name=site_nom,
                op_id=op_id,
                op_name=op_name,
            )


async def update_batiment(
    db: AsyncSession, batiment: Batiment, payload: BatimentUpdate
):
    """
    Update a building and handle side effects in a single transaction.

    Side effects:
    - Recompute site surface_totale if surface_plancher changed
    - Reset the site verification if the RNB set or the emprise changed
    - Deactivate site verification if required fields are missing
    - Audit: UPDATE batiment + LINK/UNLINK per RNB (after commit)

    The returned batiment (and any serialization of it) must have been re-read
    after the flush: the derived ``raison_sociale_*`` fields are invalidated by
    it, and a plain attribute read in an async session would fail.
    """
    outcome = await apply_batiment_update(db, batiment, payload)

    if outcome.invalide_verification:
        await site_service.reset_site_verification(db, batiment.site_id)

    # Recompute all computed fields and enforce verification consistency
    await site_service.recompute_site_computed_fields(db, batiment.site_id)

    # Single commit for all changes
    await db.commit()
    await db.refresh(batiment)

    # Log audit with denormalized parent site context
    site_nom, op_id, op_name = await _load_parent_site_context(db, batiment.site_id)
    await emit_batiment_update_audits(
        outcome, site_nom=site_nom, op_id=op_id, op_name=op_name
    )

    return batiment


async def get_batiment_deletion_impact(
    db: AsyncSession, batiment: Batiment
) -> BatimentImpactResponse:
    """Pre-deletion recap: what deleting the batiment does to each attached PDL.

    Read-only: computes the same plan ``delete_batiment`` applies, without
    mutating anything. Only PDLs with a distribution row on the batiment are
    listed (a sites-mode PDL is never attached to a batiment).
    """
    attached = await get_pdl_ids_attached_to_batiments(db, {batiment.id})
    if not attached:
        return BatimentImpactResponse(pdls=[])

    rows = await load_distribution_rows(db, attached)
    plans = compute_dissociation_plan(rows, {batiment.id})
    meta_result = await db.execute(
        select(PDL.id, PDL.pdl_identifier, PDL.type_energie)
        .where(PDL.id.in_(attached))
        .order_by(PDL.type_energie, PDL.pdl_identifier, PDL.id)
    )

    items = []
    for pdl_id, pdl_identifier, type_energie in meta_result.all():
        plan = plans[pdl_id]
        items.append(
            BatimentImpactPdlResponse(
                id=pdl_id,
                pdl_identifier=pdl_identifier,
                type_energie=type_energie,
                percentage=plan.percentage_on_batiments,
                multi_site=plan.multi_site,
                mode=plan.mode,
                effet=plan.effet,
                devient_orphelin=plan.devient_orphelin,
            )
        )
    return BatimentImpactResponse(pdls=items)


async def _check_pdl_deletion_conflict(
    db: AsyncSession, batiment_id: UUID, pdl_ids_to_delete: set[UUID]
) -> None:
    """A PDL is only deleted with the batiment if that batiment carried its
    only distribution row: any row on another batiment or site (or a
    sites-mode row, hence ``IS DISTINCT FROM`` rather than ``!=``) blocks."""
    if not pdl_ids_to_delete:
        return
    result = await db.execute(
        select(DistributionPDL.pdl_id)
        .where(
            DistributionPDL.pdl_id.in_(pdl_ids_to_delete),
            DistributionPDL.batiment_id.is_distinct_from(batiment_id),
        )
        .distinct()
    )
    conflicting_pdl_ids = set(result.scalars().all())
    if conflicting_pdl_ids:
        conflicting_pdl_id = next(iter(conflicting_pdl_ids))
        pdl_identifier = await db.scalar(
            select(PDL.pdl_identifier).where(PDL.id == conflicting_pdl_id)
        )
        raise BatimentDeletionPDLConflictError(
            pdl_identifier or str(conflicting_pdl_id)
        )


async def _snapshot_batiments(
    db: AsyncSession,
    batiments: list[Batiment],
    rows: list[DistributionRowSnapshot],
    pdl_identifiers: dict[UUID, str | None],
) -> dict[UUID, dict]:
    """Audit copy of each batiment about to be deleted (IS-1278): every
    column plus the denormalized links the DB cascade drops silently (RNB
    identifiers and the distribution rows of the batiment). Built before the
    DELETE runs."""
    batiment_ids = {b.id for b in batiments}
    rnb_result = await db.execute(
        select(BatimentRNB.batiment_id, BatimentRNB.rnb_id).where(
            BatimentRNB.batiment_id.in_(batiment_ids)
        )
    )
    rnbs_by_batiment: dict[UUID, list[str]] = {}
    for batiment_id, rnb_id in rnb_result.all():
        rnbs_by_batiment.setdefault(batiment_id, []).append(rnb_id)

    snapshots = {}
    for batiment in batiments:
        old_values = extract_values(batiment)
        old_values["rnbs"] = sorted(rnbs_by_batiment.get(batiment.id, []))
        old_values["distribution_pdls"] = [
            {
                "pdl_id": str(r.pdl_id),
                "pdl_identifier": pdl_identifiers.get(r.pdl_id),
                "percentage": r.percentage,
            }
            for r in rows
            if r.batiment_id == batiment.id
        ]
        snapshots[batiment.id] = old_values
    return snapshots


@dataclass
class BatimentsDeletionPlan:
    """Everything needed to delete a set of batiments of one site and audit it.

    Built read-only by ``prepare_batiments_deletion`` while every row still
    exists, applied by ``apply_batiments_deletion`` and audited after commit
    by ``emit_batiments_deletion_audits``.
    """

    site_id: UUID
    batiments: dict[UUID, str]
    batiment_snapshots: dict[UUID, dict]
    pdl_ids_to_delete: set[UUID]
    plans: dict[UUID, PdlDissociationPlan]
    site_names: dict[UUID, str | None]
    pdl_identifiers: dict[UUID, str | None]
    deleted_snapshots: list[dict]

    @property
    def batiment_ids(self) -> set[UUID]:
        return set(self.batiments)


async def prepare_batiments_deletion(
    db: AsyncSession,
    batiments: list[Batiment],
    *,
    delete_pdl_ids: set[UUID] | frozenset[UUID] = frozenset(),
) -> BatimentsDeletionPlan:
    """Plan the deletion of batiments of the same site (read-only).

    One dissociation plan is computed for the whole set (a PDL attached to
    two removed batiments must be handled once). ``delete_pdl_ids`` is only
    meaningful for a single batiment (``DELETE /batiments/{id}``): a site
    reconfiguration never deletes a PDL.
    """
    batiment_ids = {b.id for b in batiments}
    site_id = batiments[0].site_id

    attached = await get_pdl_ids_attached_to_batiments(db, batiment_ids)
    # IDs not attached to these batiments are ignored (same as delete_site)
    pdl_ids_to_delete = set(delete_pdl_ids) & attached
    for batiment_id in sorted(batiment_ids):
        await _check_pdl_deletion_conflict(db, batiment_id, pdl_ids_to_delete)

    kept_pdl_ids = attached - pdl_ids_to_delete
    all_rows = await load_distribution_rows(db, attached)
    rows = [r for r in all_rows if r.pdl_id in kept_pdl_ids]
    plans = compute_dissociation_plan(rows, batiment_ids)

    # Denormalized names for audit, resolved while everything still exists
    site_names = await load_site_names(db, plan_site_ids(plans) | {site_id})
    pdl_identifiers = await load_pdl_identifiers(db, attached)
    deleted_snapshots = await snapshot_pdls_for_deletion(
        db, pdl_ids_to_delete, site_names, all_rows
    )
    batiment_snapshots = await _snapshot_batiments(
        db, batiments, all_rows, pdl_identifiers
    )

    return BatimentsDeletionPlan(
        site_id=site_id,
        batiments={b.id: b.nom or str(b.id) for b in batiments},
        batiment_snapshots=batiment_snapshots,
        pdl_ids_to_delete=pdl_ids_to_delete,
        plans=plans,
        site_names=site_names,
        pdl_identifiers=pdl_identifiers,
        deleted_snapshots=deleted_snapshots,
    )


async def apply_batiments_deletion(
    db: AsyncSession, plan: BatimentsDeletionPlan
) -> int:
    """Apply a deletion plan in the current transaction (no recompute, no commit).

    Distribution rows are rewritten before the batiment DELETE so the DB
    cascade never silently drops them. Returns the number of deleted rows.
    """
    await apply_dissociation_plan(db, plan.plans)
    if plan.pdl_ids_to_delete:
        await db.execute(delete(PDL).where(PDL.id.in_(plan.pdl_ids_to_delete)))

    result = await db.execute(
        delete(Batiment).where(Batiment.id.in_(plan.batiment_ids))
    )
    return result.rowcount


async def emit_batiments_deletion_audits(
    plan: BatimentsDeletionPlan,
    *,
    site_nom: str | None,
    op_id: str | None,
    op_name: str | None,
) -> None:
    """Audit trail of an applied deletion plan; call after commit."""
    for batiment_id, batiment_nom in plan.batiments.items():
        await log_delete_audit(
            entity_type=ENTITY_BATIMENT,
            entity_id=batiment_id,
            entity_name=batiment_nom,
            old_values=plan.batiment_snapshots[batiment_id],
            op_id=op_id,
            op_name=op_name,
            parent_entity_type=ENTITY_SITE,
            parent_entity_id=plan.site_id,
            parent_entity_name=site_nom,
        )
    for snapshot in plan.deleted_snapshots:
        await log_delete_audit(
            entity_type=ENTITY_PDL,
            entity_id=snapshot["pdl_id"],
            entity_name=snapshot["pdl_name"],
            old_values=snapshot["old_values"],
            op_id=op_id,
            op_name=op_name,
        )
        for row in snapshot["rows"]:
            await log_pdl_link_audit(
                action=ACTION_UNLINK,
                site_id=row.site_id,
                pdl_id=snapshot["pdl_id"],
                pdl_identifier=snapshot["pdl_name"],
                batiment_id=row.batiment_id,
                op_id=op_id,
                op_name=op_name,
                site_name=plan.site_names.get(row.site_id),
            )
    await emit_dissociation_audits(
        plan.plans, plan.pdl_identifiers, plan.site_names, op_id, op_name
    )


def build_pdl_dissociation_outcome(
    plans: dict[UUID, PdlDissociationPlan], batiment_id: UUID | None = None
) -> tuple[list[UUID], list[BatimentPdlBasculeResponse], list[UUID]]:
    """``(pdls_dissocies, pdls_bascules_mode_site, pdls_orphelins)`` of a plan.

    With ``batiment_id``, only the PDLs that had a row on that batiment are
    kept (a PDL attached to two removed batiments is reported under both).
    """

    def _concerns(plan: PdlDissociationPlan) -> bool:
        return batiment_id is None or any(
            row.batiment_id == batiment_id for row in plan.rows_to_unlink
        )

    dissociated = [
        p
        for p in plans.values()
        if p.effet == BatimentPdlEffetEnum.ligne_supprimee and _concerns(p)
    ]
    switched = [
        p
        for p in plans.values()
        if p.effet == BatimentPdlEffetEnum.bascule_mode_site and _concerns(p)
    ]
    return (
        [p.pdl_id for p in dissociated],
        [
            BatimentPdlBasculeResponse(
                id=p.pdl_id,
                distribution=[
                    BatimentPdlBasculeSiteResponse(
                        site_id=r.site_id, percentage=r.percentage
                    )
                    for r in p.rows_to_link
                ],
            )
            for p in switched
        ],
        [p.pdl_id for p in dissociated if p.devient_orphelin],
    )


async def delete_batiment(
    db: AsyncSession,
    batiment: Batiment,
    delete_pdl_ids: list[UUID] | None = None,
) -> BatimentDeleteResponse | None:
    """Delete a batiment and dissociate its PDLs explicitly (IS-1846).

    PDLs listed in ``delete_pdl_ids`` are deleted (409 if attached elsewhere).
    Every other attached PDL follows the rule in
    ``app.services.distribution_pdl.compute_dissociation_plan``. Distribution
    rows are read and rewritten in the same transaction, before the batiment
    DELETE, so the DB cascade never silently drops them.

    Returns ``None`` when the batiment no longer exists.
    """
    # Capture the parent context before the row is deleted
    site_id = batiment.site_id
    site_nom, op_id, op_name = await _load_parent_site_context(db, site_id)

    plan = await prepare_batiments_deletion(
        db, [batiment], delete_pdl_ids=set(delete_pdl_ids or [])
    )
    rowcount = await apply_batiments_deletion(db, plan)

    # Recompute all computed fields and enforce verification consistency
    await site_service.recompute_site_computed_fields(db, site_id)

    await db.commit()

    if rowcount != 1:
        return None

    # Log audit (after commit, never blocks the deletion)
    await emit_batiments_deletion_audits(
        plan, site_nom=site_nom, op_id=op_id, op_name=op_name
    )

    dissocies, bascules, orphelins = build_pdl_dissociation_outcome(plan.plans)
    return BatimentDeleteResponse(
        pdls_supprimes=sorted(plan.pdl_ids_to_delete),
        pdls_dissocies=dissocies,
        pdls_bascules_mode_site=bascules,
        pdls_orphelins=orphelins,
    )


async def _load_parent_site_context(
    db: AsyncSession, site_id: UUID
) -> tuple[str | None, str | None, str | None]:
    """Load (site_nom, op_id, op_name) for a batiment's parent site.

    Used to denormalize the parent site context onto batiment audit logs.
    """
    result = await db.execute(select(Site.nom, Site.op_id).where(Site.id == site_id))
    row = result.first()
    if row is None:
        return None, None, None
    site_nom, op_id = row
    op_name = await get_op_name_by_id(db, op_id)
    return site_nom, op_id, op_name


async def get_batiment_and_op_id(
    db: AsyncSession, batiment_id: UUID
) -> tuple[Batiment, str] | None:
    stmt = (
        select(Batiment, Site.op_id)
        .select_from(Batiment)
        .join(Site, Batiment.site_id == Site.id)
        .options(selectinload(Batiment.batiment_rnbs))
        .where(Batiment.id == batiment_id)
    )

    result = await db.execute(stmt)
    try:
        batiment, op_id = result.tuples().one()
    except NoResultFound:
        return None

    return batiment, op_id


def list_usages() -> ListResponse[UsageBatimentResponse]:
    """Referentiel of the building usages: id, label and display tokens.

    Static list derived from ``UsageBatimentEnum``: no database access, the
    same payload serves the application and the partner API. Icon and colour
    come with it so a client gets everything in one call.
    """
    items = [
        UsageBatimentResponse(
            id=usage,
            libelle=libelle,
            icone=USAGE_BATIMENT_ICONS[usage],
            couleur=USAGE_BATIMENT_COLORS[usage],
        )
        for usage, libelle in USAGE_BATIMENT_LABELS.items()
    ]
    return ListResponse(items=items, total=len(items))
