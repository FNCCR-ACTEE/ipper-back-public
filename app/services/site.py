from dataclasses import dataclass, field
import logging
import uuid
from uuid import UUID

from pydantic.alias_generators import to_camel
from sqlalchemy import (
    Float,
    Numeric,
    case,
    cast,
    delete,
    exists,
    func,
    null,
    select,
    text,
    update,
)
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
from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.enums.hpe_status import HpeStatusEnum
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.site_avertissement import SiteAvertissementCodeEnum
from app.enums.site_batch_delete_statut import SiteBatchDeleteStatutEnum
from app.enums.source_donnee import SourceDonneeEnum
from app.exceptions.base import Loc
from app.exceptions.batiment import BatimentNotFoundError
from app.exceptions.organisme_public import OrganismePublicNotFoundError
from app.exceptions.site import (
    SiteDeletionPDLConflictError,
    SiteNotFoundError,
    SiteNotFoundUnderOpError,
)
from app.models.adresse import Adresse
from app.models.batiment import Batiment, BatimentRNB
from app.models.organisme_public import OrganismePublic
from app.models.pdl import PDL, DistributionPDL
from app.models.site import Site, SiteParcelle
from app.ressources.string import (
    RESSOURCE_INTROUVABLE,
    SITE_SUPPRESSION_ERREUR_INATTENDUE,
)
from app.schemas.batiment import BatimentCreate, BatimentPdlBasculeResponse
from app.schemas.site import (
    SiteBatchDeleteItemResponse,
    SiteBatchDeleteResponse,
    SiteBatimentsReconfigurationResponse,
    SiteCreate,
    SiteUpdate,
)
from app.schemas.site_parcelle import (
    SiteParcellesImpactAvertissementResponse,
    SiteParcellesImpactBatimentResponse,
    SiteParcellesImpactPdlResponse,
    SiteParcellesImpactResponse,
)
from app.schemas.user import UserResponse
from app.services.adresse import apply_single_adresse_type, get_or_create_adresse
from app.services.audit.helper import (
    capture_changes,
    extract_values,
    log_create_audit,
    log_delete_audit,
    log_pdl_link_audit,
    log_site_parcelle_link_audit,
    log_update_audit,
)
import app.services.batiment as batiment_service
from app.services.distribution_pdl import (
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
    validate_sirens_exist_or_raise,
)
from app.services.permission import is_allowed
from app.services.referentiel import compute_emprise_from_parcelles
import app.services.site_batiment as site_batiment_service
from app.services.site_climat import queue_site_climat_refresh
from app.services.site_emprise import find_batiments_outside_emprise
from app.services.site_verification import (
    check_batiment_required_fields,
    check_site_required_fields,
)


logger = logging.getLogger(__name__)


@dataclass
class SiteFilterCriteria:
    op_id: str | None = None  # SIREN (9 characters string)
    with_batiments: bool = False
    with_pdls: bool = False
    include_emprises: bool = True  # When False, defer the emprise column(s)
    # Only the sites whose cached climatic reason is this one
    motif_ajustement: AjustementAbsenceEnum | None = None


async def deactivate_verification_if_required_fields_missing(
    db: AsyncSession, site_id: UUID
) -> None:
    """
    Deactivate verification if est_incomplet is True.

    Relies on recompute_site_est_incomplet having been called first.
    Uses a single SQL UPDATE (no ORM load).
    """
    stmt = (
        update(Site)
        .where(
            Site.id == site_id,
            Site.est_verifie.is_(True),
            Site.est_incomplet.is_(True),
        )
        .values(est_verifie=False)
    )
    await db.execute(stmt)


async def reset_site_verification(db: AsyncSession, site_id: uuid.UUID) -> None:
    """Set ``est_verifie`` back to false after a change that invalidates it
    (parcelles, batiment set, batiment emprise or RNBs). Single SQL UPDATE,
    no ORM load; a no-op when the site is not verified."""
    stmt = (
        update(Site)
        .where(Site.id == site_id, Site.est_verifie.is_(True))
        .values(est_verifie=False)
    )
    await db.execute(stmt)


async def recompute_site_computed_fields(
    db: AsyncSession, site_id: uuid.UUID, *, queue_climat: bool = True
) -> None:
    """
    Recompute all computed fields on a site and enforce verification consistency.

    Must be called before commit after any mutation on site, batiment, or RNB.
    Ordering matters:
    1. surface_totale + surfaces_manquantes (SQL aggregation)
    2. niveau_hpe (SQL aggregation)
    3. est_incomplet (SQL-based, mirrors site_verification logic)
    4. est_non_localise (SQL-based)
    5. deactivate verification if est_incomplet became True
    6. queue the climatic refresh (station, altitude, adjustment factors) on
       the worker: the job is scheduled a few seconds ahead, which covers a
       request that commits right after. A long transaction (bulk import)
       passes ``queue_climat=False`` and queues its sites after its commit.
    """
    await recompute_total_site_surface(db, site_id)
    await recompute_site_niveau_hpe(db, site_id)
    await recompute_site_est_incomplet(db, site_id)
    await recompute_site_est_non_localise(db, site_id)
    await deactivate_verification_if_required_fields_missing(db, site_id)
    if queue_climat:
        await queue_site_climat_refresh(site_id)


async def recompute_all_sites_computed_fields(db: AsyncSession) -> None:
    """
    Recompute all computed fields for all sites in the database.
    """
    # 1. Bulk update surface_totale and surfaces_manquantes
    #
    #    surface_totale priority (same rules as recompute_total_site_surface):
    #    1. ≥1 batiment with a non-null surface → SUM (NULL surfaces ignored)
    #    2. site.surface_plancher fallback → used when no batiment surface
    #    3. no batiments → 0
    #    4. batiments exist, all surfaces NULL, no fallback → NULL
    #    s.surface_plancher is functionally dependent on s.id (PK), so it can
    #    be referenced under GROUP BY s.id without being listed explicitly.
    await db.execute(
        text(
            """
        UPDATE site SET
            surface_totale = sub.surface_totale,
            surfaces_manquantes = sub.surfaces_manquantes
        FROM (
            SELECT
                s.id AS site_id,
                CASE
                    WHEN COUNT(b.id) FILTER (WHERE b.surface_plancher IS NOT NULL) > 0 THEN
                        ROUND(SUM(b.surface_plancher)::numeric, 2)::float8
                    WHEN s.surface_plancher IS NOT NULL THEN
                        s.surface_plancher
                    WHEN COUNT(b.id) = 0 THEN
                        0
                    ELSE
                        NULL
                END AS surface_totale,
                CASE
                    WHEN COUNT(b.id) = 0 THEN NULL
                    ELSE COUNT(b.id) FILTER (WHERE b.surface_plancher IS NULL)
                END AS surfaces_manquantes
            FROM site s
            LEFT JOIN batiment b ON b.site_id = s.id
            GROUP BY s.id
        ) sub
        WHERE site.id = sub.site_id;
        """
        )
    )

    # 2. Bulk update niveau_hpe
    await db.execute(
        text(
            """
        UPDATE site SET niveau_hpe = sub.niveau_hpe
        FROM (
            SELECT
                s.id AS site_id,
                CASE
                    WHEN COUNT(b.id) = 0 THEN NULL
                    WHEN COUNT(b.id) FILTER (WHERE b.niveau_hpe = 'non_renseigne') > 0 THEN 'non_renseigne'
                    WHEN COUNT(b.id) FILTER (WHERE b.niveau_hpe = 'non_atteint') > 0 THEN 'non_atteint'
                    WHEN COUNT(b.id) FILTER (WHERE b.niveau_hpe = 'en_cours') > 0 THEN 'en_cours'
                    ELSE 'atteint'
                END AS niveau_hpe
            FROM site s
            LEFT JOIN batiment b ON b.site_id = s.id
            GROUP BY s.id
        ) sub
        WHERE site.id = sub.site_id;
        """
        )
    )

    # 3. Bulk update est_non_localise (only rows that actually changed)
    await db.execute(
        text(
            """
        UPDATE site
        SET est_non_localise = NOT EXISTS (
            SELECT 1 FROM site_parcelle sp WHERE sp.site_id = site.id
        )
        WHERE est_non_localise IS DISTINCT FROM NOT EXISTS (
            SELECT 1 FROM site_parcelle sp WHERE sp.site_id = site.id
        )
        """
        )
    )

    # 4. Bulk update est_incomplet — fully expressed in SQL so we avoid
    #    loading 200k sites + 700k batiments through the ORM.
    #    The logic mirrors check_site_required_fields and
    #    check_batiment_required_fields from site_verification.
    await db.execute(
        text(
            """
        UPDATE site SET est_incomplet = (
            -- Site-level required fields
            (adresse_principale_id IS NULL AND adresse_manuelle IS NULL)
            OR usage_principal IS NULL
            OR emprise IS NULL
            OR NOT EXISTS (
                SELECT 1 FROM site_parcelle sp WHERE sp.site_id = site.id
            )
        ) OR EXISTS (
            -- At least one batiment is missing required fields
            SELECT 1 FROM batiment b
            WHERE b.site_id = site.id
            AND (
                b.usage_principal IS NULL
                OR (b.adresse_principale_id IS NULL AND b.adresse_manuelle IS NULL)
                OR b.surface_plancher IS NULL
                OR b.est_chauffe_refroidi IS NULL
                OR b.emprise IS NULL
                OR NOT EXISTS (
                    SELECT 1 FROM batiment_rnb br WHERE br.batiment_id = b.id
                )
            )
        )
        """
        )
    )

    # 5. Bulk deactivate verification if est_incomplet is True
    await db.execute(
        update(Site)
        .where(Site.est_verifie.is_(True), Site.est_incomplet.is_(True))
        .values(est_verifie=False)
    )


async def validate_op_batiments_consistency(
    db: AsyncSession,
    op_id: str,
    batiment_ids: list[uuid.UUID],
) -> dict[uuid.UUID, uuid.UUID]:
    """Validates that every batiment exists and belongs to a site of ``op_id``.

    Returns the mapping ``{batiment_id: site_id}`` so callers (typically the
    PDL distribution service) can populate ``distribution_pdl.site_id`` without
    re-querying.
    """
    if not batiment_ids:
        return {}

    unique_ids = list(set(batiment_ids))
    query = (
        select(Batiment.id, Batiment.site_id, Site.op_id)
        .join(Site, Batiment.site_id == Site.id)
        .where(Batiment.id.in_(unique_ids))
    )
    result = await db.execute(query)
    rows = result.all()

    found = {row.id: (row.site_id, row.op_id) for row in rows}

    mapping: dict[uuid.UUID, uuid.UUID] = {}
    for batiment_id in unique_ids:
        match = found.get(batiment_id)
        if match is None or match[1] != op_id:
            # Same shape on either branch: don't leak cross-OP existence.
            raise BatimentNotFoundError(batiment_id)
        mapping[batiment_id] = match[0]
    return mapping


async def validate_op_sites_consistency(
    db: AsyncSession,
    op_id: str,
    site_ids: list[uuid.UUID],
) -> None:
    """Validates that every site in ``site_ids`` exists and belongs to ``op_id``."""
    if not site_ids:
        return

    unique_ids = list(set(site_ids))
    query = select(Site.id, Site.op_id).where(Site.id.in_(unique_ids))
    result = await db.execute(query)
    rows = result.all()

    found_by_id = {row.id: row.op_id for row in rows}

    for site_id in unique_ids:
        if site_id not in found_by_id:
            raise SiteNotFoundError(site_id)
        if found_by_id[site_id] != op_id:
            raise SiteNotFoundUnderOpError(op_id)


def prepare_batiment_data(
    batiment_payload: BatimentCreate, site_id: uuid.UUID, adresse_id: str | None
) -> dict:
    """
    Prepare batiment data for creation.

    Args:
        batiment_payload: Batiment creation schema
        site_id: Parent site UUID
        adresse_id: Address cle_interop_ban or None (if no address provided)

    Returns:
        Dictionary with batiment data ready for model instantiation
    """
    # The nested hpe object maps onto flat columns; niveau_hpe is NOT NULL.
    hpe = batiment_payload.hpe
    return {
        "site_id": site_id,
        "id_metier": batiment_payload.id_metier,
        "nom": batiment_payload.nom,
        "emprise": batiment_payload.emprise.as_wkb()
        if batiment_payload.emprise
        else None,
        "usage_principal": batiment_payload.usage_principal,
        "annee_construction": batiment_payload.annee_construction,
        "siren_proprietaire": batiment_payload.siren_proprietaire,
        "siren_occupant": batiment_payload.siren_occupant,
        "est_occupation_totale": batiment_payload.est_occupation_totale,
        "surface_plancher": batiment_payload.surface_plancher,
        # No surface, no source: it would describe a value that does not exist.
        "source_surface_plancher": (
            SourceDonneeEnum.utilisateur.value
            if batiment_payload.surface_plancher is not None
            else None
        ),
        "surface_chauffee": batiment_payload.surface_chauffee,
        "surface_refroidie": batiment_payload.surface_refroidie,
        "est_chauffe_refroidi": batiment_payload.est_chauffe_refroidi,
        "adresse_principale_id": adresse_id,
        "adresse_manuelle": batiment_payload.adresse_manuelle,
        "niveau_hpe": (
            hpe.niveau_hpe.value if hpe else HpeStatusEnum.non_renseigne.value
        ),
        "reference_audit": hpe.reference_audit if hpe else None,
        "date_realisation_audit": hpe.date_realisation_audit if hpe else None,
        "date_envisagee_atteinte_hpe": hpe.date_envisagee_atteinte_hpe if hpe else None,
        "date_atteinte_hpe": hpe.date_atteinte_hpe if hpe else None,
    }


async def create_batiment_in_site(
    db: AsyncSession,
    site_id: uuid.UUID,
    batiment_payload: BatimentCreate,
    *,
    loc_prefix: Loc = ("body",),
) -> Batiment:
    """Create one batiment (address, columns, RNB rows) in the current
    transaction; flushed so ``batiment.id`` is available, not committed.

    Shared by ``create_site_with_batiments`` and the site reconfiguration.
    ``loc_prefix`` is the payload location of the item, used by the field-level
    error of the address. The surface rules are checked by the callers, before
    their first write.
    """
    batiment_adresse_id = None
    if batiment_payload.adresse_principale:
        batiment_adresse = await get_or_create_adresse(
            db,
            batiment_payload.adresse_principale,
            loc=(*loc_prefix, "adressePrincipale"),
        )
        batiment_adresse_id = batiment_adresse.cle_interop_ban

    batiment = Batiment(
        **prepare_batiment_data(batiment_payload, site_id, batiment_adresse_id)
    )
    db.add(batiment)
    await db.flush()  # Get batiment.id

    # Dedupe: batiment_rnb has a composite PK (batiment_id, rnb_id)
    for rnb_id in dict.fromkeys(batiment_payload.rnbs):
        db.add(BatimentRNB(batiment_id=batiment.id, rnb_id=rnb_id))
    return batiment


async def create_site_with_batiments(db: AsyncSession, payload: SiteCreate) -> Site:
    """
    Create a site with its batiments in a single transaction.

    Steps:
    1. Validate organisme public exists
    2. Validate SIRENs in batiments (DB then external API)
    3. Compute the site emprise from its parcelles
    4. Validate/create site address (if provided)
    5. Create site in DB
    6. For each batiment:
       - Validate/create address (if provided)
       - Prepare batiment data (pure function)
       - Create batiment in DB
    7. Create SiteParcelle associations
    8. Create BatimentRNB associations
    9. Recompute surface_totale
    10. Commit transaction

    The SIREN lookup and the parcelle emprises lookup all happen before the
    first DB write, so a slow referentiel query never keeps a write
    transaction (and its locks) open.

    Args:
        db: Database session
        payload: Site creation data with nested batiments

    Returns:
        Created Site with ID assigned

    Raises:
        OrganismePublicNotFoundError: If op_id doesn't exist
        AdresseNotFoundError: If a provided cle_interop_ban doesn't exist
        ParcelleNotFoundError: If a parcelle reference is unknown to the
            referentiel (422)
        ReferentielUnavailableError: If the referentiel tables cannot be read
            (503)
        SQLAlchemyError: If any database operation fails, entire transaction is rolled back
    """
    try:
        # Step 1: Validate organisme public exists
        op_query = select(OrganismePublic).where(OrganismePublic.id == payload.op_id)
        op_result = await db.execute(op_query)
        op = op_result.scalars().first()

        if op is None:
            raise OrganismePublicNotFoundError(payload.op_id)

        # Step 1bis: Validate SIRENs in batiments (DB then external API).
        # Done before any DB write so a failure aborts cleanly. The batch
        # variant collapses every payload SIREN into one DB query and only
        # falls back to the external API for the few still missing.
        sirens_to_check: list[tuple[str | None, Loc]] = []
        for index, batiment_payload in enumerate(payload.batiments):
            loc_prefix: Loc = ("body", "batiments", index)
            for siren_field in batiment_service.SIREN_FIELDS:
                sirens_to_check.append(
                    (
                        getattr(batiment_payload, siren_field),
                        (*loc_prefix, to_camel(siren_field)),
                    )
                )
            # Payload-only rule: no persisted value to compare against.
            batiment_service.check_payload_surfaces_within_plancher(
                surface_plancher=batiment_payload.surface_plancher,
                surface_chauffee=batiment_payload.surface_chauffee,
                surface_refroidie=batiment_payload.surface_refroidie,
                loc_prefix=loc_prefix,
            )
        await validate_sirens_exist_or_raise(db, sirens_to_check)

        # Step 1ter: Compute the site emprise from its parcelles via the
        # referentiel (generalized from the bulk site import). It is a read on
        # the request's own session: run it before any DB write, like the
        # SIREN lookup above, so a slow referentiel query never keeps a write
        # transaction open.
        site_emprise = await compute_emprise_from_parcelles(
            payload.parcelles, session=db, loc=("body", "parcelles")
        )

        # Step 2: Validate/create site address (if provided)
        site_adresse_id = None
        if payload.adresse_principale:
            site_adresse = await get_or_create_adresse(
                db, payload.adresse_principale, loc=("body", "adressePrincipale")
            )
            site_adresse_id = site_adresse.cle_interop_ban

        # Step 3: Create site
        # The emprise is not an input: it is derived from the site's
        # parcelles (computed above, before writes).
        site = Site(
            op_id=payload.op_id,
            nom=payload.nom,
            est_verifie=payload.est_verifie,
            surface_totale=None,
            surfaces_manquantes=0,
            emprise=site_emprise,
            usage_principal=payload.usage_principal,
            adresse_principale_id=site_adresse_id,
            adresse_manuelle=payload.adresse_manuelle,
        )
        db.add(site)
        await db.flush()  # Get site.id without committing

        # Step 4: Create batiments (address, columns, RNB rows)
        batiments_created = []
        for index, batiment_payload in enumerate(payload.batiments):
            batiment = await create_batiment_in_site(
                db,
                site.id,
                batiment_payload,
                loc_prefix=("body", "batiments", index),
            )
            batiments_created.append((batiment, batiment_payload))

        # Step 4bis: Create SiteParcelle associations
        # ``parcelles`` is required with at least one reference in SiteCreate.
        for reference_cadastrale in payload.parcelles:
            site_parcelle = SiteParcelle(
                site_id=site.id, reference_cadastrale=reference_cadastrale
            )
            db.add(site_parcelle)

        await db.flush()  # Flush associations

        # Step 5: Recompute all computed fields
        await recompute_site_computed_fields(db, site.id)

        # Step 6: Commit transaction
        await db.commit()
        await db.refresh(site)

        # Step 7: Log audit (using helper for consistency)
        await log_create_audit(
            entity_type=ENTITY_SITE,
            entity_id=site.id,
            entity_name=site.nom,
            new_values=extract_values(
                site, manual_values={"parcelles": payload.parcelles}
            ),
            op_id=payload.op_id,
            op_name=await get_op_name_by_id(db, payload.op_id),
        )

        for batiment, batiment_payload in batiments_created:
            await log_create_audit(
                entity_type=ENTITY_BATIMENT,
                entity_id=batiment.id,
                entity_name=batiment.nom,
                new_values=extract_values(
                    batiment, manual_values={"rnbs": batiment_payload.rnbs}
                ),
                op_id=payload.op_id,
            )

        return site
    except Exception:
        await db.rollback()
        raise


async def get_site_by_id(db: AsyncSession, site_id: uuid.UUID) -> Site | None:
    """
    Retrieve a single site by ID with all related data preloaded.

    Loads:
    - Site with adresses
    - Batiments with surfaces, rnbs, and adresses
    - All in a single query with proper eager loading

    Args:
        db: Database session
        site_id: Site UUID

    Returns:
        Site with all related data preloaded, or None if not found
    """
    query = (
        select(Site)
        .options(
            joinedload(Site.adresse_principale),
            selectinload(Site.site_parcelles),
            selectinload(Site.batiments).options(
                joinedload(Batiment.adresse_principale),
                selectinload(Batiment.batiment_rnbs),
            ),
            selectinload(Site.distribution_pdls).joinedload(DistributionPDL.pdl),
            selectinload(Site.station_meteo),
        )
        .where(Site.id == site_id)
    )

    result = await db.execute(query)
    site = result.scalars().unique().first()

    return site


@dataclass
class SiteUpdateResult:
    """Outcome of ``update_site``: the site and, when the ``batiments`` target
    list was sent, the outcome of its reconfiguration."""

    site: Site
    batiments_reconfiguration: SiteBatimentsReconfigurationResponse | None = None


@dataclass
class SiteDeleteResult:
    """Outcome of ``delete_site`` (``deleted`` is False when the site no longer
    exists).

    ``plans`` covers the kept PDLs in batiments mode (explicit dissociation).
    Sites-mode PDLs are dropped by the DB cascade of ``distribution_pdl`` and
    are reported through ``pdls_mode_sites_*``.
    """

    deleted: bool
    plans: dict[UUID, PdlDissociationPlan] = field(default_factory=dict)
    pdls_supprimes: list[UUID] = field(default_factory=list)
    pdls_mode_sites_dissocies: list[UUID] = field(default_factory=list)
    pdls_mode_sites_orphelins: list[UUID] = field(default_factory=list)


async def update_site(
    db: AsyncSession, site: Site, payload: SiteUpdate
) -> SiteUpdateResult:
    """
    Update a site and handle verification status in a single transaction.

    Verification is re-checked on any update to ensure all required fields
    are still present and valid. When ``batiments`` is sent, the site's
    batiments are reconfigured to that target list in the same transaction
    (see ``app.services.site_batiment``).

    Raises:
        ParcelleNotFoundError: If a parcelle reference is unknown to the
            referentiel (422)
        ReferentielUnavailableError: If the referentiel tables cannot be read
            (503)
        BatimentNotOnSiteError: If a ``batiments`` item names a batiment that
            is not on this site (422)
        SQLAlchemyError: If any database operation fails, the transaction is
            rolled back
    """
    try:
        data = payload.model_dump(exclude_unset=True)
        # The target list is handled from the model instances, not the dump.
        reconfigure = "batiments" in payload.model_fields_set
        data.pop("batiments", None)

        # Reads and validations first: every 422 on the batiments (unknown
        # id, surface consistency) fires before any write.
        partition = None
        if reconfigure:
            existing = await site_batiment_service.load_site_batiments(db, site.id)
            partition = site_batiment_service.partition_batiment_items(
                site.id, existing, payload.batiments or []
            )

        # The site emprise is derived server-side from its parcelles
        # (generalized from the bulk site import): recompute it whenever the
        # parcelles are updated. This read runs first, before
        # get_or_create_adresse writes anything, so a slow referentiel query
        # never keeps a write transaction open.
        # It must also run before recompute_site_computed_fields, which
        # derives est_incomplet from the emprise.
        # ``parcelles`` cannot be null here: SiteUpdate rejects it, so a
        # patch can replace the parcelles but never clear them.
        parcelles_ajoutees: list[str] = []
        parcelles_retirees: list[str] = []
        if "parcelles" in data:
            # Dedupe: site_parcelle has a composite PK (site_id, reference)
            target = list(dict.fromkeys(data["parcelles"]))
            data["parcelles"] = target
            current = set(site.parcelles)
            parcelles_ajoutees = [ref for ref in target if ref not in current]
            parcelles_retirees = sorted(current - set(target))
            if parcelles_ajoutees or parcelles_retirees:
                # Any real change of the parcelle set invalidates the
                # verification.
                data["est_verifie"] = False
            data["emprise"] = await compute_emprise_from_parcelles(
                target, session=db, loc=("body", "parcelles")
            )

        # SIRENs of the created / updated batiments: one batch, DB then
        # external API, still before any write (same as site creation).
        if partition is not None:
            await validate_sirens_exist_or_raise(db, partition.sirens)

        # Resolve address: get existing or create from BAN data
        if "adresse_principale" in data:
            if payload.adresse_principale is not None:
                adresse = await get_or_create_adresse(
                    db, payload.adresse_principale, loc=("body", "adressePrincipale")
                )
                data["adresse_principale_id"] = adresse.cle_interop_ban
            else:
                data["adresse_principale_id"] = None
            data.pop("adresse_principale")

        # A single address type is active at a time: saving one clears the other
        apply_single_adresse_type(data)

        # Batiments: deletions (PDLs dissociated, never deleted), updates,
        # creations. Flushed, not committed.
        reconfiguration = None
        if partition is not None:
            reconfiguration = await site_batiment_service.reconfigure_site_batiments(
                db, site.id, partition
            )
            if reconfiguration.invalide_verification:
                # Any change of the batiment set, emprise or RNBs invalidates
                # the verification (same rule as parcelles).
                data["est_verifie"] = False

        # Capture changes BEFORE modifying anything
        # Many-to-many fields (parcelles) are handled by capture_changes via model properties
        old_values, new_values = capture_changes(site, data)

        # Handle parcelles updates (many-to-many)
        if "parcelles" in data:
            parcelles = data.pop("parcelles")
            # Replace existing associations
            await db.execute(
                delete(SiteParcelle).where(SiteParcelle.site_id == site.id)
            )
            for reference_cadastrale in parcelles:
                db.add(
                    SiteParcelle(
                        site_id=site.id, reference_cadastrale=reference_cadastrale
                    )
                )

        # Apply remaining updates to direct columns
        for k, v in data.items():
            setattr(site, k, v)

        # Recompute all computed fields and enforce verification consistency
        await recompute_site_computed_fields(db, site.id)

        # Single commit for all changes
        await db.commit()
        await db.refresh(site)

        # Log audit
        op_name = await get_op_name_by_id(db, site.op_id)
        await log_update_audit(
            entity_type=ENTITY_SITE,
            entity_id=site.id,
            entity_name=site.nom,
            old_values=old_values,
            new_values=new_values,
            op_id=site.op_id,
            op_name=op_name,
        )
        # One LINK/UNLINK per parcelle so the site history traces each
        # attachment (same pattern as PDL links).
        for reference_cadastrale in parcelles_ajoutees:
            await log_site_parcelle_link_audit(
                action=ACTION_LINK,
                site_id=site.id,
                reference_cadastrale=reference_cadastrale,
                site_name=site.nom,
                op_id=site.op_id,
                op_name=op_name,
            )
        for reference_cadastrale in parcelles_retirees:
            await log_site_parcelle_link_audit(
                action=ACTION_UNLINK,
                site_id=site.id,
                reference_cadastrale=reference_cadastrale,
                site_name=site.nom,
                op_id=site.op_id,
                op_name=op_name,
            )

        result = SiteUpdateResult(site=site)
        if reconfiguration is not None:
            await site_batiment_service.emit_site_batiments_reconfiguration_audits(
                reconfiguration,
                site_id=site.id,
                site_nom=site.nom,
                op_id=site.op_id,
                op_name=op_name,
            )
            result.batiments_reconfiguration = (
                site_batiment_service.build_site_batiments_reconfiguration_response(
                    reconfiguration
                )
            )

        return result
    except Exception:
        await db.rollback()
        raise


async def get_site_parcelles_impact(
    db: AsyncSession, site: Site, parcelles: list[str]
) -> SiteParcellesImpactResponse:
    """Dry-run of ``PATCH /sites/{id}`` with ``parcelles``: what would change.

    Read-only. Computes the previsional emprise exactly like the PATCH (same
    422/503 errors), the batiments that emprise would no longer cover with
    their attached PDLs, and the added references already carried by other
    sites of the same organisme (a warning, never blocking).
    """
    target = list(dict.fromkeys(parcelles))
    current = set(site.parcelles)
    parcelles_ajoutees = [ref for ref in target if ref not in current]
    parcelles_retirees = sorted(current - set(target))

    emprise = await compute_emprise_from_parcelles(
        target, session=db, loc=("query", "parcelles")
    )
    hors_emprise = await find_batiments_outside_emprise(db, site.id, emprise)

    # PDLs attached (batiments mode) to the batiments that would stick out
    batiment_ids = {b.batiment_id for b in hors_emprise}
    attached = await get_pdl_ids_attached_to_batiments(db, batiment_ids)
    rows = await load_distribution_rows(db, attached)
    identifiers = await load_pdl_identifiers(db, attached)
    sites_by_pdl: dict[UUID, set[UUID]] = {}
    for row in rows:
        sites_by_pdl.setdefault(row.pdl_id, set()).add(row.site_id)

    batiments = []
    for bat in hors_emprise:
        percentage_by_pdl: dict[UUID, float] = {}
        for row in rows:
            if row.batiment_id == bat.batiment_id:
                percentage_by_pdl[row.pdl_id] = (
                    percentage_by_pdl.get(row.pdl_id, 0) + row.percentage
                )
        batiments.append(
            SiteParcellesImpactBatimentResponse(
                id=bat.batiment_id,
                nom=bat.nom,
                intersection=bat.intersection,
                pdls=[
                    SiteParcellesImpactPdlResponse(
                        id=pdl_id,
                        pdl_identifier=identifiers.get(pdl_id),
                        percentage=percentage,
                        multi_site=len(sites_by_pdl.get(pdl_id, set())) > 1,
                    )
                    for pdl_id, percentage in percentage_by_pdl.items()
                ],
            )
        )

    avertissements = []
    if parcelles_ajoutees:
        result = await db.execute(
            select(SiteParcelle.reference_cadastrale, SiteParcelle.site_id)
            .join(Site, Site.id == SiteParcelle.site_id)
            .where(
                SiteParcelle.reference_cadastrale.in_(parcelles_ajoutees),
                SiteParcelle.site_id != site.id,
                Site.op_id == site.op_id,
            )
            .order_by(SiteParcelle.reference_cadastrale, SiteParcelle.site_id)
        )
        sites_by_ref: dict[str, list[UUID]] = {}
        for reference_cadastrale, site_id in result.all():
            sites_by_ref.setdefault(reference_cadastrale, []).append(site_id)
        avertissements = [
            SiteParcellesImpactAvertissementResponse(
                code=SiteAvertissementCodeEnum.parcelle_deja_rattachee,
                reference_cadastrale=reference_cadastrale,
                site_ids=site_ids,
            )
            for reference_cadastrale, site_ids in sites_by_ref.items()
        ]

    return SiteParcellesImpactResponse(
        parcelles_retirees=parcelles_retirees,
        parcelles_ajoutees=parcelles_ajoutees,
        emprise_previsionnelle=emprise,
        batiments=batiments,
        avertissements=avertissements,
    )


async def _get_pdl_ids_shared_with_other_sites(
    db: AsyncSession, pdl_ids: set[uuid.UUID], site_id: uuid.UUID
) -> set[uuid.UUID]:
    """Subset of ``pdl_ids`` having a distribution row on a site other than ``site_id``."""
    if not pdl_ids:
        return set()
    stmt = (
        select(DistributionPDL.pdl_id)
        .where(
            DistributionPDL.pdl_id.in_(pdl_ids),
            DistributionPDL.site_id != site_id,
        )
        .distinct()
    )
    result = await db.execute(stmt)
    return set(result.scalars().all())


async def delete_site(
    db: AsyncSession,
    site_id: uuid.UUID,
    delete_pdl_ids: list[uuid.UUID] | None = None,
) -> SiteDeleteResult:
    site = await get_site_by_id(db, site_id)
    if site is None:
        return SiteDeleteResult(deleted=False)

    associated_pdl_ids = {d.pdl_id for d in site.distribution_pdls}
    pdl_ids_to_delete = set(delete_pdl_ids or []) & associated_pdl_ids

    if pdl_ids_to_delete:
        multi_site_pdl_ids = await _get_pdl_ids_shared_with_other_sites(
            db, pdl_ids_to_delete, site_id
        )

        if multi_site_pdl_ids:
            conflicting_pdl = next(
                d.pdl for d in site.distribution_pdls if d.pdl_id in multi_site_pdl_ids
            )
            raise SiteDeletionPDLConflictError(conflicting_pdl.pdl_identifier)

    old_values = extract_values(
        site,
        manual_values={"parcelles": site.parcelles},
    )
    old_values["batiments"] = [extract_values(b) for b in site.batiments]
    old_values["distribution_pdls"] = [
        {
            "pdl_id": str(d.pdl_id),
            "site_id": str(d.site_id),
            "batiment_id": str(d.batiment_id) if d.batiment_id else None,
            "percentage": d.percentage,
        }
        for d in site.distribution_pdls
    ]

    site_name = site.nom
    op_id = site.op_id
    op_name = await get_op_name_by_id(db, op_id)

    # Audit copies of the PDLs deleted with the site (IS-1278), built while
    # their rows and data still exist. They are mono-site (checked above).
    deleted_pdl_snapshots = await snapshot_pdls_for_deletion(
        db, pdl_ids_to_delete, {site_id: site_name}
    )

    # Kept PDLs in batiments mode: dissociate the site's batiments explicitly
    # before the cascade (mono-site -> rows dropped, multi-site -> switched to
    # sites mode on the remaining sites). Sites-mode rows fall through the
    # cascade unchanged.
    batiment_ids = {b.id for b in site.batiments}
    kept_batiments_pdl_ids = {
        d.pdl_id for d in site.distribution_pdls if d.batiment_id is not None
    } - pdl_ids_to_delete
    dissociation_rows = await load_distribution_rows(db, kept_batiments_pdl_ids)
    plans = compute_dissociation_plan(
        dissociation_rows, batiment_ids, removed_site_id=site_id
    )
    plan_pdl_identifiers = await load_pdl_identifiers(db, set(plans))
    plan_site_names = await load_site_names(db, plan_site_ids(plans))
    await apply_dissociation_plan(db, plans)

    # Kept PDLs in sites mode: their row on this site falls through the cascade.
    # Captured before the delete so the caller can report them (orphan when no
    # row remains on another site).
    sites_mode_pdl_ids = {
        d.pdl_id for d in site.distribution_pdls if d.batiment_id is None
    } - pdl_ids_to_delete
    sites_mode_shared_pdl_ids = await _get_pdl_ids_shared_with_other_sites(
        db, sites_mode_pdl_ids, site_id
    )

    if pdl_ids_to_delete:
        await db.execute(delete(PDL).where(PDL.id.in_(pdl_ids_to_delete)))

    stmt = delete(Site).where(Site.id == site_id)
    result = await db.execute(stmt)
    await db.commit()

    if result.rowcount == 1:
        await log_delete_audit(
            entity_type=ENTITY_SITE,
            entity_id=site_id,
            entity_name=site_name,
            old_values=old_values,
            op_id=op_id,
            op_name=op_name,
        )
        for snapshot in deleted_pdl_snapshots:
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
                    site_name=site_name,
                )
        await emit_dissociation_audits(
            plans, plan_pdl_identifiers, plan_site_names, op_id, op_name
        )

    return SiteDeleteResult(
        deleted=result.rowcount == 1,
        plans=plans,
        pdls_supprimes=sorted(pdl_ids_to_delete),
        pdls_mode_sites_dissocies=sorted(sites_mode_pdl_ids),
        pdls_mode_sites_orphelins=sorted(
            sites_mode_pdl_ids - sites_mode_shared_pdl_ids
        ),
    )


def build_site_pdl_dissociation_outcome(
    result: SiteDeleteResult,
) -> tuple[list[UUID], list[BatimentPdlBasculeResponse], list[UUID]]:
    """``(pdls_dissocies, pdls_bascules_mode_site, pdls_orphelins)`` of a site
    deletion: the batiments-mode plan outcome merged with the sites-mode PDLs
    dropped by the cascade."""
    dissocies, bascules, orphelins = batiment_service.build_pdl_dissociation_outcome(
        result.plans
    )
    return (
        dissocies + result.pdls_mode_sites_dissocies,
        bascules,
        orphelins + result.pdls_mode_sites_orphelins,
    )


def _batch_delete_failure(
    site_id: uuid.UUID, raison: str
) -> SiteBatchDeleteItemResponse:
    return SiteBatchDeleteItemResponse(
        site_id=site_id, statut=SiteBatchDeleteStatutEnum.failure, raison=raison
    )


async def batch_delete_sites(
    db: AsyncSession, site_ids: list[uuid.UUID], current_user: UserResponse
) -> SiteBatchDeleteResponse:
    """Delete several sites one by one, never as a whole (IS-1911).

    Each site is authorized, deleted and committed independently through
    ``delete_site`` (same dissociation rules and audits as the unit route),
    so a failure only affects its own site. Attached PDLs are never deleted.
    Unknown or forbidden sites are reported as failures with the same message
    as the unit route (existence is not disclosed).
    """
    resultats: list[SiteBatchDeleteItemResponse] = []

    for site_id in site_ids:
        loaded = await get_site_and_op_id(db, site_id)
        if loaded is None or not is_allowed(
            current_user,
            loaded[1],
            PermissionEnum.delete,
            ModuleEnum.sites_batiments,
        ):
            resultats.append(_batch_delete_failure(site_id, RESSOURCE_INTROUVABLE))
            continue

        try:
            result = await delete_site(db, site_id, delete_pdl_ids=[])
        except Exception:
            await db.rollback()
            logger.exception(
                "Batch site deletion: unexpected failure for site %s", site_id
            )
            resultats.append(
                _batch_delete_failure(site_id, SITE_SUPPRESSION_ERREUR_INATTENDUE)
            )
            continue

        if not result.deleted:
            resultats.append(_batch_delete_failure(site_id, RESSOURCE_INTROUVABLE))
            continue

        dissocies, bascules, orphelins = build_site_pdl_dissociation_outcome(result)
        resultats.append(
            SiteBatchDeleteItemResponse(
                site_id=site_id,
                statut=SiteBatchDeleteStatutEnum.success,
                pdls_dissocies=dissocies,
                pdls_bascules_mode_site=bascules,
                pdls_orphelins=orphelins,
            )
        )

    sites_supprimes = sum(
        1 for r in resultats if r.statut == SiteBatchDeleteStatutEnum.success
    )
    return SiteBatchDeleteResponse(
        total=len(resultats),
        sites_supprimes=sites_supprimes,
        sites_en_echec=len(resultats) - sites_supprimes,
        resultats=resultats,
    )


async def list_sites(db: AsyncSession, filters: SiteFilterCriteria) -> list[Site]:
    """
    Retrieve sites for an organisme public.

    Args:
        db: Database session
        filters: Query filters

    Returns:
        List[Site] - Sites with surface and usage data
    """

    query = (
        select(Site)
        .options(
            joinedload(Site.adresse_principale),
            selectinload(Site.site_parcelles),
        )
        .order_by(Site.nom.asc(), Site.id.asc())
    )

    if not filters.include_emprises:
        query = query.options(defer(Site.emprise))

    if filters.op_id:
        query = query.where(Site.op_id == filters.op_id)

    if filters.motif_ajustement is not None:
        query = query.where(Site.motif_ajustement == filters.motif_ajustement.value)

    if filters.with_batiments:
        batiment_options = [
            joinedload(Batiment.adresse_principale),
            selectinload(Batiment.batiment_rnbs),
        ]
        if not filters.include_emprises:
            batiment_options.append(defer(Batiment.emprise))
        query = query.options(selectinload(Site.batiments).options(*batiment_options))

    if filters.with_pdls:
        query = query.options(
            selectinload(Site.distribution_pdls).joinedload(DistributionPDL.pdl)
        )

    result = await db.execute(query)
    sites = result.scalars().unique().all()

    return list(sites)


async def get_site_and_op_id(
    db: AsyncSession, site_id: UUID
) -> tuple[Site, str] | None:
    stmt = (
        select(Site, Site.op_id)
        .options(selectinload(Site.site_parcelles))
        .where(Site.id == site_id)
    )

    result = await db.execute(stmt)
    try:
        site, op_id = result.tuples().one()
    except NoResultFound:
        return None

    return site, op_id


async def recompute_total_site_surface(db: AsyncSession, site_id: uuid.UUID):
    """
    Recalculate surface_totale and surfaces_manquantes for a site.

    Business rules for surface_totale (priority order):
    1. If at least one batiment has a non-null surface_plancher → SUM of those
       surfaces (NULL batiment surfaces are ignored).
    2. Else if the site has a fallback surface_plancher → use it.
    3. Else if the site has no batiments → 0.
    4. Else (batiments exist, all surfaces NULL, no fallback) → NULL.

    The fallback (rule 2) makes surface_totale backward-compatible: when
    site.surface_plancher is NULL (the default), rules 3 and 4 reproduce the
    previous behaviour exactly.

    surfaces_manquantes rules (unchanged):
    - NULL if no batiments
    - count of batiments with NULL surface_plancher otherwise
    - DB CHECK constraint guarantees surface_plancher > 0 when not NULL
    """
    # Number of batiments with a known surface (rule 1 trigger)
    batiments_with_surface = (
        select(func.count(Batiment.id))
        .where(Batiment.site_id == site_id)
        .where(Batiment.surface_plancher.isnot(None))
        .scalar_subquery()
    )

    # Total number of batiments (distinguishes rule 3 from rule 4)
    batiment_count = (
        select(func.count(Batiment.id))
        .where(Batiment.site_id == site_id)
        .scalar_subquery()
    )

    # Sum of batiment surfaces (NULLs ignored by SUM), kept at 2 decimal
    # places: summing 2-decimal doubles can reintroduce float noise
    batiment_surface_sum = (
        select(
            cast(
                func.round(cast(func.sum(Batiment.surface_plancher), Numeric), 2),
                Float,
            )
        )
        .where(Batiment.site_id == site_id)
        .scalar_subquery()
    )

    total_surface = case(
        (batiments_with_surface > 0, batiment_surface_sum),
        (Site.surface_plancher.isnot(None), Site.surface_plancher),
        (batiment_count == 0, 0),
        else_=null(),
    )

    missing_surfaces = (
        select(
            case(
                (func.count(Batiment.id) == 0, null()),
                else_=func.count(Batiment.id).filter(
                    Batiment.surface_plancher.is_(None)
                ),
            )
        )
        .where(Batiment.site_id == site_id)
        .scalar_subquery()
    )

    stmt = (
        update(Site)
        .where(Site.id == site_id)
        .values(surface_totale=total_surface, surfaces_manquantes=missing_surfaces)
    )

    await db.execute(stmt)


def compute_site_niveau_hpe(statuts: list[str]) -> str | None:
    """
    Compute the aggregate HPE status for a site from its buildings' statuses.

    The most blocking status wins:
    non_renseigne > non_atteint > en_cours > atteint

    Returns None if no buildings (empty list).
    Raises ValueError if an unknown status is encountered.
    """
    if not statuts:
        return None
    valid = {"non_renseigne", "non_atteint", "en_cours", "atteint"}
    unknown = set(statuts) - valid
    if unknown:
        raise ValueError(f"Unknown HPE status: {unknown}")
    priority = ["non_renseigne", "non_atteint", "en_cours", "atteint"]
    for status in priority:
        if status in statuts:
            return status


async def recompute_site_niveau_hpe(db: AsyncSession, site_id: uuid.UUID) -> None:
    """
    Recompute niveau_hpe for a site based on its buildings' HPE statuses.

    Uses SQL CASE + COUNT FILTER to determine the most blocking status.
    Does NOT commit — the caller is responsible for committing.
    """
    niveau_hpe = (
        select(
            case(
                (func.count(Batiment.id) == 0, null()),
                (
                    func.count(Batiment.id).filter(
                        Batiment.niveau_hpe == "non_renseigne"
                    )
                    > 0,
                    "non_renseigne",
                ),
                (
                    func.count(Batiment.id).filter(Batiment.niveau_hpe == "non_atteint")
                    > 0,
                    "non_atteint",
                ),
                (
                    func.count(Batiment.id).filter(Batiment.niveau_hpe == "en_cours")
                    > 0,
                    "en_cours",
                ),
                else_="atteint",
            )
        )
        .where(Batiment.site_id == site_id)
        .scalar_subquery()
    )

    stmt = update(Site).where(Site.id == site_id).values(niveau_hpe=niveau_hpe)

    await db.execute(stmt)


async def recompute_site_est_incomplet(db: AsyncSession, site_id: uuid.UUID) -> None:
    """
    Recompute est_incomplet for a site based on required fields.

    Reuses check_site_required_fields and check_batiment_required_fields
    from site_verification to ensure a single source of truth for
    required field validation.

    Does NOT commit - caller commits.

    Note: If standalone RNB add/remove routes are added in the future,
    they must also call this function.
    """
    stmt = (
        select(Site)
        .options(
            selectinload(Site.site_parcelles),
            selectinload(Site.batiments).options(selectinload(Batiment.batiment_rnbs)),
        )
        .where(Site.id == site_id)
    )

    result = await db.execute(stmt)
    site = result.scalars().unique().first()

    if site is None:
        return

    has_missing = bool(check_site_required_fields(site))

    if not has_missing:
        for batiment in site.batiments:
            if check_batiment_required_fields(batiment):
                has_missing = True
                break

    site.est_incomplet = has_missing
    await db.flush()


async def recompute_site_est_non_localise(db: AsyncSession, site_id: uuid.UUID) -> None:
    """
    Recompute est_non_localise for a site based on its cadastral parcelles.

    A site is considered localized as soon as it has at least one cadastral
    parcelle. Its address and its emprise are not taken into account.
    """
    has_parcelle = exists().where(SiteParcelle.site_id == Site.id)
    stmt = update(Site).where(Site.id == site_id).values(est_non_localise=~has_parcelle)
    await db.execute(stmt)


async def get_site_adresses(db: AsyncSession, site_id: uuid.UUID) -> list[Adresse]:
    """
    Retrieve deduplicated addresses from all buildings of a site.

    Args:
        db: Database session
        site_id: Site UUID

    Returns:
        List of unique Adresse objects linked to site buildings
    """
    stmt = (
        select(Adresse)
        .join(Batiment, Batiment.adresse_principale_id == Adresse.cle_interop_ban)
        .where(Batiment.site_id == site_id)
        .distinct()
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())
