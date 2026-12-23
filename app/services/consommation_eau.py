"""Annual consumptions of a water meter.

Water is entered once per calendar year, in m³, on one or several years at a
time, all or nothing. The history spans from the first entered year to the
current one: a year without a row is reported without a volume, never with a
zero.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ENTITY_CONSOMMATION_EAU
from app.enums.pdl_class import PDLClassEnum
from app.enums.saisie_masse import SaisieMasseStatutEnum
from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.base import FieldError
from app.exceptions.consommation_eau import (
    ConsommationEauAnneesInvalidesError,
    ConsommationEauYearsConflictError,
    PDLNotEauError,
)
from app.exceptions.pdl import PDLNotFoundError
from app.exceptions.validation import field_error
from app.models.consommation_eau import ConsommationEau
from app.models.pdl import PDL, DistributionPDL
from app.models.site import Site
from app.ressources.string import (
    CONSOMMATION_EAU_ANNEE_DEJA_SAISIE,
    CONSOMMATION_EAU_ANNEE_EN_DOUBLE,
    CONSOMMATION_EAU_ANNEE_FUTURE,
)
from app.schemas.consommation_eau import (
    ConsommationEauAnneeResponse,
    ConsommationEauAnnuelleProrateeSchema,
    ConsommationEauItemSchema,
    ConsommationEauKPIRepartitionSchema,
    ConsommationEauKPIResponse,
    ConsommationsEauSaisieMasseRequest,
    PDLConsommationsEauSiteResponse,
)
from app.schemas.saisie_masse import (
    SaisieMasseItemResponse,
    SaisieMasseRecapitulatifResponse,
)
from app.schemas.user import UserResponse
from app.services.audit.helper import (
    capture_changes,
    extract_values,
    log_create_audit,
    log_delete_audit,
    log_update_audit,
    pdl_parent_audit_kwargs,
)
from app.services.distribution_pdl import get_pdls_of_site, taux_affectation
from app.services.organisme_public import get_op_name_by_id
from app.services.saisie_masse import (
    build_recapitulatif,
    confirmed,
    items_to_create,
)
from app.utils.user import user_display_name


async def get_pdl_eau(db: AsyncSession, pdl_id: UUID) -> PDL:
    """Load a water meter, refusing any other kind of PDL.

    Args:
        db: Async database session
        pdl_id: UUID of the PDL

    Returns:
        The water meter model instance

    Raises:
        PDLNotFoundError: If the PDL does not exist
        PDLNotEauError: If the PDL is not a water meter
    """
    pdl = (await db.execute(select(PDL).where(PDL.id == pdl_id))).scalar_one_or_none()

    if pdl is None:
        raise PDLNotFoundError(pdl_id=pdl_id)
    if pdl.energy_class != PDLClassEnum.eau:
        raise PDLNotEauError(pdl_id=pdl_id, energy_class=pdl.energy_class)
    return pdl


async def get_consommation_eau_and_op_id(
    db: AsyncSession, consommation_eau_id: UUID
) -> tuple[ConsommationEau, str] | None:
    """One stored year and the SIREN of its organism, by identifier."""
    stmt = (
        select(ConsommationEau, PDL.op_id)
        .join(PDL, PDL.id == ConsommationEau.pdl_id)
        .where(ConsommationEau.id == consommation_eau_id)
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        return None
    consommation, op_id = row
    return consommation, op_id


async def _get_rows(db: AsyncSession, pdl_id: UUID) -> list[ConsommationEau]:
    """Every stored year of a meter, oldest first."""
    stmt = (
        select(ConsommationEau)
        .where(ConsommationEau.pdl_id == pdl_id)
        .order_by(ConsommationEau.annee)
    )
    return list((await db.execute(stmt)).scalars().all())


def build_historique(
    rows: list[ConsommationEau], today: date | None = None
) -> list[ConsommationEauAnneeResponse]:
    """Yearly history of a meter, one entry per year of the window.

    The window starts at the first entered year (empty when nothing was ever
    entered) and ends at the current year, so every year since the first entry
    is visible: a year without a row carries no identifier and no volume.
    """
    if not rows:
        return []
    today = today or date.today()
    rows_by_year = {row.annee: row for row in rows}
    premiere_annee = min(rows_by_year)
    derniere_annee = max(today.year, max(rows_by_year))

    historique: list[ConsommationEauAnneeResponse] = []
    for annee in range(premiere_annee, derniere_annee + 1):
        row = rows_by_year.get(annee)
        historique.append(
            ConsommationEauAnneeResponse(
                annee=annee,
                id=None if row is None else row.id,
                volume=None if row is None else row.volume,
                saisie_user_name=None if row is None else row.saisie_user_name,
                saisie_at=None if row is None else row.saisie_at,
            )
        )
    return historique


async def _get_rows_by_pdls(
    db: AsyncSession, pdl_ids: list[UUID]
) -> dict[UUID, list[ConsommationEau]]:
    """Stored years of several meters in one query, grouped by meter."""
    if not pdl_ids:
        return {}
    stmt = (
        select(ConsommationEau)
        .where(ConsommationEau.pdl_id.in_(pdl_ids))
        .order_by(ConsommationEau.pdl_id, ConsommationEau.annee)
    )
    grouped: dict[UUID, list[ConsommationEau]] = {}
    for row in (await db.execute(stmt)).scalars():
        grouped.setdefault(row.pdl_id, []).append(row)
    return grouped


async def get_historique(
    db: AsyncSession, pdl_id: UUID, today: date | None = None
) -> list[ConsommationEauAnneeResponse]:
    """``build_historique`` of the stored rows of one meter.

    Raises:
        PDLNotFoundError: If the meter does not exist
        PDLNotEauError: If the PDL is not a water meter
    """
    await get_pdl_eau(db, pdl_id)
    return build_historique(await _get_rows(db, pdl_id), today)


@dataclass(frozen=True)
class EntreeEau:
    """Outcome of one line of a bulk entry.

    ``index`` is the position of the line in the request, so a refusal can
    point at the very line the client sent; ``code`` is the stable validation
    code reported for a refused line.
    """

    index: int
    item: ConsommationEauItemSchema
    statut: SaisieMasseStatutEnum
    message: str | None = None
    code: ValidationErrorCodeEnum | None = None


def classer_annees(
    items: list[ConsommationEauItemSchema],
    existing: dict[int, ConsommationEau],
    today: date | None = None,
) -> list[EntreeEau]:
    """Classify every line of a bulk entry, writing nothing.

    A line with no volume is left out entirely ("année laissée vide"). The
    remaining ones are ``a_creer`` unless the year is already entered, appears
    twice in the same call, or is not over yet.
    """
    today = today or date.today()
    entrees: list[EntreeEau] = []
    seen: set[int] = set()

    for index, item in enumerate(items):
        if item.volume is None:
            continue
        if item.annee in seen:
            entrees.append(
                EntreeEau(
                    index,
                    item,
                    SaisieMasseStatutEnum.invalide,
                    CONSOMMATION_EAU_ANNEE_EN_DOUBLE.format(annee=item.annee),
                    ValidationErrorCodeEnum.annee_en_double,
                )
            )
            continue
        seen.add(item.annee)

        if item.annee > today.year:
            entrees.append(
                EntreeEau(
                    index,
                    item,
                    SaisieMasseStatutEnum.invalide,
                    CONSOMMATION_EAU_ANNEE_FUTURE.format(
                        annee=item.annee, annee_max=today.year
                    ),
                    ValidationErrorCodeEnum.annee_future,
                )
            )
        elif item.annee in existing:
            entrees.append(
                EntreeEau(
                    index,
                    item,
                    SaisieMasseStatutEnum.deja_presente,
                    CONSOMMATION_EAU_ANNEE_DEJA_SAISIE.format(annee=item.annee),
                    ValidationErrorCodeEnum.annee_deja_saisie,
                )
            )
        else:
            entrees.append(EntreeEau(index, item, SaisieMasseStatutEnum.a_creer))
    return entrees


def build_errors(
    entrees: list[EntreeEau], *, refuser_deja_saisie: bool
) -> list[FieldError]:
    """One ``detail[]`` entry per refused line, pointing at its year.

    An entry that creates years refuses a year already entered, which must go
    through the correction; the confirmation of a simulated bulk entry leaves
    such a year out instead, exactly as its recap announced.
    """
    statuts = {SaisieMasseStatutEnum.invalide}
    if refuser_deja_saisie:
        statuts.add(SaisieMasseStatutEnum.deja_presente)

    return [
        field_error(
            entree.code or ValidationErrorCodeEnum.annee_future,
            ("body", "annees", entree.index, "annee"),
            entree.message or "",
            entree.item.annee,
        )
        for entree in entrees
        if entree.statut in statuts
    ]


def _new_row(
    pdl_id: UUID, item: ConsommationEauItemSchema, current_user: UserResponse
) -> ConsommationEau:
    """Build (without adding it) one yearly row entered by the user."""
    return ConsommationEau(
        pdl_id=pdl_id,
        annee=item.annee,
        volume=item.volume,
        saisie_user_id=current_user.id,
        saisie_user_name=user_display_name(current_user),
        saisie_at=datetime.now(UTC),
    )


def _entity_name(row: ConsommationEau, pdl: PDL) -> str:
    """Human-readable name of one yearly row: the meter and its year."""
    return f"{pdl.pdl_identifier} · {row.annee}"


async def _add_all_or_conflict(db: AsyncSession, rows: list[ConsommationEau]) -> None:
    """Write the rows in one transaction, as a whole.

    The unique constraint on (pdl_id, annee) is the last line of defence
    against two concurrent entries of the same year.

    Raises:
        ConsommationEauYearsConflictError: If a year was entered concurrently
    """
    for row in rows:
        db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        # Only a lost race on the (pdl_id, annee) key is reported as such: any
        # other integrity error keeps its own meaning.
        if "uq_consommation_eau_pdl_id_annee" not in str(exc.orig):
            raise
        raise ConsommationEauYearsConflictError() from exc


async def _log_created(db: AsyncSession, pdl: PDL, rows: list[ConsommationEau]) -> None:
    """Audit one created year per row, under its meter."""
    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    op_name = await get_op_name_by_id(db, audit_kwargs.get("op_id"))
    for row in rows:
        await log_create_audit(
            entity_type=ENTITY_CONSOMMATION_EAU,
            entity_id=row.id,
            entity_name=_entity_name(row, pdl),
            new_values=extract_values(row),
            op_name=op_name,
            **audit_kwargs,
        )


async def saisir_annees(
    db: AsyncSession,
    pdl_id: UUID,
    items: list[ConsommationEauItemSchema],
    current_user: UserResponse,
    today: date | None = None,
) -> list[ConsommationEau]:
    """Create the given years of a water meter, all or nothing.

    A year already entered is never overwritten here: it is refused, and the
    correction goes through ``update_volume``. Every refused line is reported
    with its position in the request; nothing is written.

    Raises:
        PDLNotFoundError: If the meter does not exist
        PDLNotEauError: If the PDL is not a water meter
        ConsommationEauAnneesInvalidesError: If at least one line is refused
        ConsommationEauYearsConflictError: If a year was entered concurrently
    """
    pdl = await get_pdl_eau(db, pdl_id)
    existing = {row.annee: row for row in await _get_rows(db, pdl_id)}

    entrees = classer_annees(items, existing, today)
    errors = build_errors(entrees, refuser_deja_saisie=True)
    if errors:
        raise ConsommationEauAnneesInvalidesError(errors)

    created = [
        _new_row(pdl_id, entree.item, current_user)
        for entree in entrees
        if entree.statut == SaisieMasseStatutEnum.a_creer
    ]
    if not created:
        return []

    await _add_all_or_conflict(db, created)
    await _log_created(db, pdl, created)
    return created


async def recapituler_saisie(
    db: AsyncSession,
    data: ConsommationsEauSaisieMasseRequest,
    current_user: UserResponse,
    today: date | None = None,
) -> SaisieMasseRecapitulatifResponse[ConsommationEauItemSchema]:
    """Bulk entry of the annual volumes of a water meter, in two steps.

    Without ``confirmer``: classify every year (to create, already entered,
    invalid) and write nothing. With ``confirmer``: refuse the whole entry
    while a line is invalid, otherwise create the years to create in one
    transaction and leave the years already entered out.

    Raises:
        PDLNotFoundError: If the meter does not exist
        PDLNotEauError: If the PDL is not a water meter
        ConsommationEauAnneesInvalidesError: If confirmed while a line is
            refused (nothing is written)
        ConsommationEauYearsConflictError: If a year was entered concurrently
    """
    pdl = await get_pdl_eau(db, data.pdl_id)
    existing = {row.annee: row for row in await _get_rows(db, data.pdl_id)}
    entrees = classer_annees(data.annees, existing, today)

    recap = [
        SaisieMasseItemResponse[ConsommationEauItemSchema](
            item=entree.item, statut=entree.statut, message=entree.message
        )
        for entree in entrees
    ]

    if not data.confirmer:
        return build_recapitulatif(recap, _volume, ecrit=False)

    errors = build_errors(entrees, refuser_deja_saisie=False)
    if errors:
        raise ConsommationEauAnneesInvalidesError(errors)

    created = [
        _new_row(data.pdl_id, item, current_user) for item in items_to_create(recap)
    ]
    if created:
        await _add_all_or_conflict(db, created)
        await _log_created(db, pdl, created)

    return build_recapitulatif(confirmed(recap), _volume, ecrit=True)


def _volume(item: ConsommationEauItemSchema) -> float:
    """Volume of one line, counted by the bulk entry recap."""
    return item.volume or 0.0


async def update_volume(
    db: AsyncSession, row: ConsommationEau, volume: float, current_user: UserResponse
) -> ConsommationEau:
    """Correct the volume of one year, saving it immediately.

    The author and date of the entry are replaced by those of the correction,
    so the history always shows who last touched the year and when.
    """
    pdl = await get_pdl_eau(db, row.pdl_id)
    old_values, new_values = capture_changes(row, {"volume": volume})
    row.volume = volume
    row.saisie_user_id = current_user.id
    row.saisie_user_name = user_display_name(current_user)
    row.saisie_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(row)

    await log_update_audit(
        entity_type=ENTITY_CONSOMMATION_EAU,
        entity_id=row.id,
        entity_name=_entity_name(row, pdl),
        old_values=old_values,
        new_values=new_values,
        op_name=await get_op_name_by_id(db, str(pdl.op_id) if pdl.op_id else None),
        **pdl_parent_audit_kwargs(pdl),
    )
    return row


async def delete_annees(db: AsyncSession, pdl_id: UUID, annees: list[int]) -> int:
    """Delete several years of a meter in one action, returning the count.

    Unknown years are ignored: deleting an already absent year succeeds.
    """
    pdl = await get_pdl_eau(db, pdl_id)
    requested = set(annees)
    rows = [row for row in await _get_rows(db, pdl_id) if row.annee in requested]
    if not rows:
        return 0

    snapshots = [(row.id, _entity_name(row, pdl), extract_values(row)) for row in rows]
    await db.execute(
        delete(ConsommationEau).where(
            ConsommationEau.pdl_id == pdl_id,
            ConsommationEau.annee.in_([row.annee for row in rows]),
        )
    )
    await db.commit()

    audit_kwargs = pdl_parent_audit_kwargs(pdl)
    op_name = await get_op_name_by_id(db, audit_kwargs.get("op_id"))
    for row_id, entity_name, old_values in snapshots:
        await log_delete_audit(
            entity_type=ENTITY_CONSOMMATION_EAU,
            entity_id=row_id,
            entity_name=entity_name,
            old_values=old_values,
            op_name=op_name,
            **audit_kwargs,
        )
    return len(rows)


def proratiser_annees(
    historique: list[ConsommationEauAnneeResponse], taux: float
) -> list[ConsommationEauAnnuelleProrateeSchema]:
    """The yearly history of a meter, prorated by its rate on a site.

    A year without a volume stays without one: it is never read as a zero.
    """
    return [
        ConsommationEauAnnuelleProrateeSchema(
            annee=annee.annee,
            volume=(
                None if annee.volume is None else round(annee.volume * taux / 100, 2)
            ),
        )
        for annee in historique
    ]


async def get_consommations_eau_by_site(
    db: AsyncSession, site_id: UUID, today: date | None = None
) -> list[PDLConsommationsEauSiteResponse]:
    """Water meters attached to a site, with their prorated yearly volumes.

    The allocation rate is the sum of the PDL's distribution percentages on
    the site (one row in sites mode, one per building in buildings mode), as
    for every other PDL. A meter attached at 0 % is still listed, with zero
    volumes.
    """
    pdl_rows = await get_pdls_of_site(db, site_id, [PDLClassEnum.eau])
    if not pdl_rows:
        return []

    # One query for every meter of the site: the class filter above already
    # guarantees they are water meters, so no per-meter validation is needed.
    rows_by_pdl = await _get_rows_by_pdls(db, [row.id for row in pdl_rows])

    result: list[PDLConsommationsEauSiteResponse] = []
    for pdl in pdl_rows:
        taux = taux_affectation(pdl.taux)
        historique = build_historique(rows_by_pdl.get(pdl.id, []), today)
        result.append(
            PDLConsommationsEauSiteResponse(
                pdl_id=pdl.id,
                pdl_identifier=pdl.pdl_identifier,
                type_energie=pdl.type_energie,
                unit=pdl.unit,
                taux_affectation=taux,
                annees=proratiser_annees(historique, taux),
            )
        )
    return result


async def get_consommation_eau_kpi(
    db: AsyncSession, pdl: PDL
) -> ConsommationEauKPIResponse:
    """Indicators of a water meter: last year, last entry, split by site.

    The last year is the most recent entered one (not the current year): a
    water volume is known once its calendar year is over, and a year without a
    value never counts as zero. ``repartition_par_site`` spreads that volume
    over the meter's sites with the distribution percentages.
    """
    rows = await _get_rows(db, pdl.id)
    if not rows:
        return ConsommationEauKPIResponse()

    derniere = rows[-1]
    return ConsommationEauKPIResponse(
        annee_derniere_consommation={
            "annee": derniere.annee,
            "quantite": derniere.volume,
            "unite": pdl.unit,
            "du": date(derniere.annee, 1, 1),
            "au": date(derniere.annee, 12, 31),
        },
        derniere_donnee={
            "annee": derniere.annee,
            "quantite": derniere.volume,
            "saisie_user_name": derniere.saisie_user_name,
            "saisie_at": derniere.saisie_at,
        },
        repartition_par_site=await _repartition_par_site(db, pdl, derniere.volume),
    )


async def _repartition_par_site(
    db: AsyncSession, pdl: PDL, volume: float
) -> list[ConsommationEauKPIRepartitionSchema]:
    """One entry per site of the meter, with the volume split by its rate."""
    stmt = (
        select(
            Site.id,
            Site.nom,
            func.sum(DistributionPDL.percentage).label("percentage"),
        )
        .join(DistributionPDL, DistributionPDL.site_id == Site.id)
        .where(DistributionPDL.pdl_id == pdl.id)
        .group_by(Site.id, Site.nom)
        .order_by(Site.nom, Site.id)
    )
    return [
        ConsommationEauKPIRepartitionSchema(
            site_id=site_id,
            site_name=site_name,
            percentage=taux,
            volume=round(volume * taux / 100, 2),
        )
        for site_id, site_name, taux in (
            (site_id, site_name, taux_affectation(percentage))
            for site_id, site_name, percentage in (await db.execute(stmt)).all()
        )
    ]
