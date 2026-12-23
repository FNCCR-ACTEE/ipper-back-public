"""GRDF ADICT access rights: declaration, revocation and daily sync.

A GRDF consent declares one access right per PCE of the OP
(``PUT /pce/{pce}/droit_acces``). GRDF then mails the holder: a legal entity
is only informed, and without a refusal within 2 days the right turns
``Active`` on its own; a refusal turns it ``Révoquée`` (ADICT workshop v1.10
p. 20, contract art. 5.1.1). Revoking the consent in IPPER revokes every
live right (``PATCH /droit_acces/{id}``), and a daily sync mirrors the
state GRDF holds (``GET /droits_acces``).

This module must not import ``app.services.consentement`` (which defers to
it) and imports the worker tasks lazily inside the ``defer_*`` helpers: a
module-level import would only surface as a cycle on the worker's cold
import.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
import logging
import re
from uuid import UUID

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.constants.grdf import (
    GRDF_ADICT_HISTORY_YEARS_INFORMATIVES,
    GRDF_CODE_DROIT_EXISTANT,
    GRDF_DECLARATION_CONFLIT_MAX_TENTATIVES,
    GRDF_DROIT_ECHU_GRACE_DAYS,
    GRDF_PREUVES_CHECK_LOCK,
)
from app.constants.pattern import GRDF_PCE_PATTERN
from app.core.settings import get_grdf_adict_settings
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.grdf_droit_acces_etat import ETATS_NON_TERMINAUX, GrdfDroitAccesEtatEnum
from app.enums.grdf_statut_controle_preuve import GrdfStatutControlePreuveEnum
from app.enums.pdl_class import PDLClassEnum
from app.exceptions.grdf import (
    GrdfConsentementRequiredError,
    GrdfDroitAccesAbsentError,
    GrdfDroitAccesConflictError,
    GrdfDroitAccesNotFoundError,
    GrdfInvalidRequestError,
    GrdfPceNotFoundError,
    GrdfSyncDisabledError,
    PDLGrdfUniteNonKwhError,
    PDLNotGazNaturelError,
)
from app.integrations.grdf.client import GrdfAdictClient
from app.integrations.grdf.model import DemandeDroitAcces, DroitAcces, RoleTiers
from app.models.adresse import Adresse
from app.models.consentement_collecte import ConsentementCollecte
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.models.pdl import PDL, DistributionPDL
from app.models.site import Site
from app.schemas.grdf_droit_acces import (
    GrdfDroitAccesRelanceResponse,
    GrdfDroitAccesResponse,
    GrdfDroitAccesSummary,
)
from app.utils.date import add_years


logger = logging.getLogger(__name__)

#: The OP holds the supply contract; IPPER is the third party it authorizes.
ROLE_TIERS = RoleTiers.AUTORISE_CONTRAT_FOURNITURE
#: ``source_revocation`` stored when IPPER revokes the right itself (the
#: daily sync replaces it with GRDF's own value when GRDF provides one).
SOURCE_REVOCATION_TIERS = "Tiers"
#: ``source_obsolescence`` stored when GRDF answers 404 to the revocation of
#: a right: GRDF no longer knows it, so it can no longer be live.
SOURCE_OBSOLESCENCE_INCONNU_GRDF = "Inconnu GRDF à la révocation"
#: ``source_obsolescence`` stored when the daily sync closes a right whose end
#: date has passed and that GRDF no longer lists.
SOURCE_OBSOLESCENCE_ECHU_ABSENT_GRDF = "Échu, absent de la liste GRDF"
#: ``source_obsolescence`` stored when the daily sync closes a right whose end
#: date passed more than ``GRDF_DROIT_ECHU_GRACE_DAYS`` ago although GRDF
#: still lists it as live.
SOURCE_OBSOLESCENCE_ECHU_LISTE_GRDF = "Échu, encore listé actif par GRDF"
#: ``par_etat`` key counting the declarations that did not go through.
CLE_NON_DECLARE = "non_declare"
MESSAGE_CODE_POSTAL_INTROUVABLE = (
    "Code postal du PCE introuvable : aucun site rattaché au PDL n'a d'adresse."
)

_CODE_POSTAL_RE = re.compile(r"^\d{5}$")
_PCE_RE = re.compile(GRDF_PCE_PATTERN)


def parse_etat(value: str | None) -> GrdfDroitAccesEtatEnum | None:
    """Map GRDF's ``etat_droit_acces`` to the enum, tolerating case and
    accent variations; ``None`` for an empty or unknown value."""
    return GrdfDroitAccesEtatEnum.from_grdf(value)


def parse_stored_etat(value: str | None) -> GrdfDroitAccesEtatEnum | None:
    """Enum member of a stored ``etat``; ``None`` for an empty or unknown one."""
    try:
        return GrdfDroitAccesEtatEnum(value) if value else None
    except ValueError:
        return None


def _now() -> datetime:
    return datetime.now(UTC)


# -- queries -----------------------------------------------------------------


async def get_active_grdf_consentement(
    db: AsyncSession, op_id: str
) -> ConsentementCollecte | None:
    """The active GRDF consent of the OP, if any."""
    return (
        await db.execute(
            select(ConsentementCollecte).where(
                ConsentementCollecte.op_id == op_id,
                ConsentementCollecte.provider == ConsentementProviderEnum.grdf.value,
                ConsentementCollecte.status
                == ConsentementCollecteStatutEnum.active.value,
            )
        )
    ).scalar_one_or_none()


def _pdl_collectable_conditions() -> tuple:
    """SQL conditions of a PDL GRDF can collect: natural gas, identified by a
    GRDF PCE and counted in kWh (GRDF readings are kWh, stored as is)."""
    return (
        PDL.energy_class == PDLClassEnum.gaz_naturel.value,
        PDL.pdl_identifier.regexp_match(GRDF_PCE_PATTERN),
        PDL.unit == EnergyStorageUnitEnum.kwh.value,
    )


async def list_grdf_pces(db: AsyncSession, op_id: str) -> list[tuple[UUID, str]]:
    """``(pdl id, PCE)`` of the OP's natural gas PDLs GRDF can collect."""
    rows = await db.execute(
        select(PDL.id, PDL.pdl_identifier)
        .where(PDL.op_id == op_id, *_pdl_collectable_conditions())
        .order_by(PDL.created_at, PDL.id)
    )
    return [(pdl_id, pce) for pdl_id, pce in rows.all()]


async def list_grdf_pdl_ids(db: AsyncSession, op_id: str) -> list[UUID]:
    """Ids of the OP's natural gas PDLs GRDF can collect (GRDF PCE, kWh)."""
    return [pdl_id for pdl_id, _ in await list_grdf_pces(db, op_id)]


async def resolve_codes_postaux(
    db: AsyncSession, pdl_ids: Sequence[UUID]
) -> dict[UUID, str | None]:
    """Postal code of each PCE, taken from the sites the PDL is split on.

    The BAN address of the site wins over its imported postal code; sites
    are tried by decreasing share, the first valid 5-digit code is kept.
    Every requested PDL is in the result, with ``None`` when no site gives
    a valid code. One query whatever the number of PDLs.
    """
    codes: dict[UUID, str | None] = dict.fromkeys(pdl_ids)
    if not codes:
        return codes
    rows = await db.execute(
        select(DistributionPDL.pdl_id, Adresse.code_postal, Site.code_postal_import)
        .select_from(DistributionPDL)
        .join(Site, Site.id == DistributionPDL.site_id)
        .outerjoin(Adresse, Adresse.cle_interop_ban == Site.adresse_principale_id)
        .where(DistributionPDL.pdl_id.in_(codes))
        .order_by(DistributionPDL.percentage.desc(), DistributionPDL.created_at)
    )
    for pdl_id, code_ban, code_import in rows.all():
        if codes[pdl_id] is not None:
            continue
        for code in (code_ban, code_import):
            if code and _CODE_POSTAL_RE.match(code.strip()):
                codes[pdl_id] = code.strip()
                break
    return codes


async def resolve_code_postal(db: AsyncSession, pdl_id: UUID) -> str | None:
    """Postal code of one PCE, see :func:`resolve_codes_postaux`."""
    return (await resolve_codes_postaux(db, [pdl_id]))[pdl_id]


async def get_non_terminal_droit(
    db: AsyncSession, pdl_id: UUID
) -> GrdfDroitAcces | None:
    """The live access right of the PDL (at most one, unique index)."""
    return (
        await db.execute(
            select(GrdfDroitAcces).where(
                GrdfDroitAcces.pdl_id == pdl_id,
                GrdfDroitAcces.etat.in_([etat.value for etat in ETATS_NON_TERMINAUX]),
            )
        )
    ).scalar_one_or_none()


def active_droit_conditions() -> tuple:
    """SQL conditions of a usable access right: ``active`` at GRDF **and**
    declared under a consent that is still active.

    A revoked consent is effective at once in IPPER while the revocation of
    its rights at GRDF is asynchronous (queued job, retries, kill switch):
    until it lands the right still reads ``active`` and must serve nothing.
    """
    return (
        GrdfDroitAcces.etat == GrdfDroitAccesEtatEnum.active.value,
        exists()
        .where(
            ConsentementCollecte.id == GrdfDroitAcces.consentement_id,
            ConsentementCollecte.status == ConsentementCollecteStatutEnum.active.value,
        )
        .correlate(GrdfDroitAcces),
    )


async def get_active_droit(db: AsyncSession, pdl_id: UUID) -> GrdfDroitAcces | None:
    """The usable access right of the PDL (``active``, under an active
    consent): the only state in which GRDF data are collected."""
    return (
        await db.execute(
            select(GrdfDroitAcces).where(
                GrdfDroitAcces.pdl_id == pdl_id, *active_droit_conditions()
            )
        )
    ).scalar_one_or_none()


async def get_active_droit_by_pce(
    db: AsyncSession, op_id: str, pce: str
) -> GrdfDroitAcces | None:
    """The ``active`` access right of the OP's gas PDL holding this PCE."""
    return (
        await db.execute(
            select(GrdfDroitAcces)
            .join(PDL, PDL.id == GrdfDroitAcces.pdl_id)
            .where(
                PDL.op_id == op_id,
                PDL.energy_class == PDLClassEnum.gaz_naturel.value,
                PDL.pdl_identifier == pce,
                *active_droit_conditions(),
            )
        )
    ).scalar_one_or_none()


async def list_active_droit_pdl_ids(db: AsyncSession) -> list[UUID]:
    """Ids of the PDLs holding a usable (``active``, under an active
    consent) access right, every OP."""
    rows = await db.execute(
        select(GrdfDroitAcces.pdl_id)
        .where(*active_droit_conditions())
        .order_by(GrdfDroitAcces.pdl_id)
    )
    return list(rows.scalars())


async def get_latest_droit(db: AsyncSession, pdl_id: UUID) -> GrdfDroitAcces | None:
    """The live access right of the PDL, else its most recent attempt."""
    live = await get_non_terminal_droit(db, pdl_id)
    if live is not None:
        return live
    return (
        await db.execute(
            select(GrdfDroitAcces)
            .where(GrdfDroitAcces.pdl_id == pdl_id)
            .order_by(GrdfDroitAcces.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def get_droits_resume(
    db: AsyncSession, consentement_ids: list[UUID]
) -> dict[UUID, GrdfDroitAccesSummary]:
    """Access rights of each consent counted by state (consents without any
    right are absent from the result)."""
    if not consentement_ids:
        return {}
    rows = await db.execute(
        select(
            GrdfDroitAcces.consentement_id,
            GrdfDroitAcces.etat,
            GrdfDroitAcces.statut_controle_preuve,
            func.count(),
        )
        .where(GrdfDroitAcces.consentement_id.in_(consentement_ids))
        .group_by(
            GrdfDroitAcces.consentement_id,
            GrdfDroitAcces.etat,
            GrdfDroitAcces.statut_controle_preuve,
        )
    )
    par_etat: dict[UUID, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    preuves: dict[UUID, int] = defaultdict(int)
    for consentement_id, etat, statut_preuve, count in rows.all():
        par_etat[consentement_id][etat or CLE_NON_DECLARE] += count
        if statut_preuve == GrdfStatutControlePreuveEnum.en_attente.value:
            preuves[consentement_id] += count
    return {
        consentement_id: GrdfDroitAccesSummary(
            par_etat=dict(counts), preuves_en_attente=preuves[consentement_id]
        )
        for consentement_id, counts in par_etat.items()
    }


# -- declaration -------------------------------------------------------------


def perimetre_demande(date_fin: date | None, today: date) -> dict[str, date | bool]:
    """Data perimeter asked for every access right of a consent: every data
    type (published and informative consumptions for IS-2053), consumptions
    from the deepest history GRDF serves up to the end of the consent. Also
    recorded in the frozen proof of the consent."""
    return {
        "perim_donnees_conso_debut": add_years(
            today, -GRDF_ADICT_HISTORY_YEARS_INFORMATIVES
        ),
        "perim_donnees_conso_fin": date_fin,
        "perim_donnees_contractuelles": True,
        "perim_donnees_techniques": True,
        "perim_donnees_informatives": True,
        "perim_donnees_publiees": True,
    }


def _build_demande(
    consentement: ConsentementCollecte, code_postal: str, today: date
) -> DemandeDroitAcces:
    """Body of the PUT: the holder and period of the consent, with the data
    perimeter of :func:`perimetre_demande`."""
    return DemandeDroitAcces(
        role_tiers=ROLE_TIERS,
        raison_sociale=consentement.titulaire_raison_sociale,
        code_postal=code_postal,
        courriel_titulaire=consentement.titulaire_courriel,
        numero_telephone_mobile_titulaire=consentement.titulaire_telephone,
        date_debut_droit_acces=max(today, consentement.date_debut or today),
        date_fin_droit_acces=consentement.date_fin,
        **perimetre_demande(consentement.date_fin, today),
    )


async def declarer_droit_pdl(
    db: AsyncSession, client: GrdfAdictClient, pdl_id: UUID
) -> dict:
    """Declare the access right of one gas PDL under the OP's GRDF consent.

    Every precondition is re-checked at execution time (the job may run long
    after it was deferred); a failed precondition is a silent no-op. A
    definitive GRDF refusal (409 already existing or revoked, unknown PCE,
    400) and a missing postal code are stored on a row without state and
    not retried, except the 409 « already existing » of a renewed consent
    (:func:`rattraper_declarations`); transient errors propagate so the
    worker retries.

    A live right is left alone: ``skipped_already_declared`` when it belongs
    to the active consent, ``skipped_other_consent`` when it belongs to a
    previous one still waiting for its revocation, or expired and not yet
    closed by the daily sync.
    """
    pdl = await db.get(PDL, pdl_id)
    if pdl is None:
        return {"status": "skipped_pdl_not_found"}
    if pdl.energy_class != PDLClassEnum.gaz_naturel.value or not _PCE_RE.match(
        pdl.pdl_identifier or ""
    ):
        return {"status": "skipped_not_grdf_pce"}
    # GRDF readings are kWh, stored as is: no right, so no collection, for a
    # PDL counted in m3 (the unit is fixed at creation).
    if pdl.unit != EnergyStorageUnitEnum.kwh.value:
        return {"status": "skipped_unit_not_kwh"}

    consentement = await get_active_grdf_consentement(db, pdl.op_id)
    if consentement is None:
        return {"status": "skipped_no_consent"}
    if not (
        consentement.titulaire_raison_sociale
        and consentement.titulaire_courriel
        and consentement.date_fin
    ):
        logger.warning(
            "GRDF access right not declared for PDL %s: consent %s has no holder",
            pdl_id,
            consentement.id,
        )
        return {"status": "skipped_no_titulaire"}
    today = date.today()
    if consentement.date_fin <= today:
        return {"status": "skipped_consent_expired"}
    live = await get_non_terminal_droit(db, pdl_id)
    if live is not None:
        if live.consentement_id == consentement.id:
            return {"status": "skipped_already_declared"}
        # Live right of a previous consent. Revoked: its revocation has not
        # run yet, ``revoquer_droits_consentement`` closes it. Expired: GRDF
        # ends it by itself, ``sync_droits_acces`` closes it here. Both then
        # ask again for the declaration under the new consent.
        logger.info(
            "GRDF access right not declared for PDL %s: right %s of consent %s "
            "is still live",
            pdl_id,
            live.id_droit_acces,
            live.consentement_id,
        )
        return {"status": "skipped_other_consent"}

    droit = GrdfDroitAcces(
        pdl_id=pdl_id, consentement_id=consentement.id, role_tiers=ROLE_TIERS.value
    )
    db.add(droit)

    code_postal = await resolve_code_postal(db, pdl_id)
    if code_postal is None:
        logger.warning(
            "GRDF access right not declared for PDL %s: no postal code", pdl_id
        )
        droit.last_message = MESSAGE_CODE_POSTAL_INTROUVABLE
        await db.commit()
        return {"status": "failed_no_code_postal"}

    demande = _build_demande(consentement, code_postal, today)
    droit.code_postal = code_postal
    droit.date_debut = demande.date_debut_droit_acces
    droit.date_fin = demande.date_fin_droit_acces
    droit.date_debut_perimetre_conso = demande.perim_donnees_conso_debut
    droit.date_fin_perimetre_conso = demande.perim_donnees_conso_fin
    droit.a_perimetre_contractuelles = demande.perim_donnees_contractuelles
    droit.a_perimetre_techniques = demande.perim_donnees_techniques
    droit.a_perimetre_informatives = demande.perim_donnees_informatives
    droit.a_perimetre_publiees = demande.perim_donnees_publiees

    try:
        result = await client.demander_droit_acces(pdl.pdl_identifier, demande)
    except (
        GrdfDroitAccesConflictError,
        GrdfPceNotFoundError,
        GrdfInvalidRequestError,
    ) as exc:
        logger.warning(
            "GRDF refused the access right of PDL %s (%s): %s",
            pdl_id,
            exc.code,
            exc.detail or exc.message,
        )
        droit.last_code_statut = exc.code
        droit.last_message = exc.detail or exc.message
        droit.declared_at = _now()
        await db.commit()
        return {"status": "failed_refused", "code": exc.code}
    except Exception:
        # Transient (retried by the worker) or operator error: drop the
        # pending row so a retry starts from a clean session.
        await db.rollback()
        raise

    droit.declared_at = _now()
    droit.id_droit_acces = result.id_droit_acces
    droit.last_code_statut = result.code_statut_traitement
    droit.last_message = result.message_retour_traitement
    if result.id_droit_acces:
        droit.etat = (
            parse_etat(result.etat_droit_acces) or GrdfDroitAccesEtatEnum.a_valider
        ).value
    droit.date_debut = result.date_debut_droit_acces or droit.date_debut
    droit.date_fin = result.date_fin_droit_acces or droit.date_fin
    await db.commit()
    logger.info(
        "GRDF access right %s declared for PDL %s (%s)",
        droit.id_droit_acces,
        pdl_id,
        droit.etat,
    )
    return {"status": "declared", "etat": droit.etat}


async def declarer_droits_op(db: AsyncSession, op_id: str) -> dict:
    """Defer the declaration of every GRDF PCE of the OP, staggered by
    ``sync_defer_spacing_seconds`` (ADICT allows one call per second)."""
    spacing = get_grdf_adict_settings().sync_defer_spacing_seconds
    pdl_ids = await list_grdf_pdl_ids(db, op_id)
    deferred = 0
    for index, pdl_id in enumerate(pdl_ids):
        if await defer_declarer_droit_pdl(pdl_id, schedule_in_seconds=index * spacing):
            deferred += 1
    logger.info(
        "GRDF declaration fanned out for OP %s: %s/%s PDL jobs deferred",
        op_id,
        deferred,
        len(pdl_ids),
    )
    return {"status": "fanned_out", "total_pdls": len(pdl_ids), "deferred": deferred}


# -- revocation --------------------------------------------------------------


async def revoquer_droits_consentement(
    db: AsyncSession, client: GrdfAdictClient, consentement_id: UUID
) -> dict:
    """Revoke at GRDF every live access right declared under a consent.

    Each right is committed as soon as GRDF answers, so a retry after a
    transient failure only revokes what is left. A right GRDF no longer knows
    (404) is closed locally as ``obsolete``: the daily sync only walks the
    rights GRDF lists, so it would never catch it up and the right would
    block every new declaration of its PDL.

    When the OP already holds a new active GRDF consent (revoked then granted
    again), the declarations of that consent may have run first and skipped
    the PDLs whose previous right was still live
    (``skipped_other_consent``): each PDL is deferred again as soon as its
    right is closed (revoked or unknown at GRDF), so a retry of this job
    never loses one.
    """
    consentement = await db.get(ConsentementCollecte, consentement_id)
    op_id = consentement.op_id if consentement is not None else None
    spacing = get_grdf_adict_settings().sync_defer_spacing_seconds
    droits = (
        (
            await db.execute(
                select(GrdfDroitAcces).where(
                    GrdfDroitAcces.consentement_id == consentement_id,
                    GrdfDroitAcces.id_droit_acces.is_not(None),
                    GrdfDroitAcces.etat.in_(
                        [etat.value for etat in ETATS_NON_TERMINAUX]
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    revoked = not_found = redeclared = 0
    for droit in droits:
        pdl_id = droit.pdl_id
        try:
            statut = await client.revoquer_droit_acces(droit.id_droit_acces)
        except GrdfDroitAccesNotFoundError as exc:
            logger.warning(
                "GRDF access right %s unknown at revocation: %s",
                droit.id_droit_acces,
                exc.detail or exc.message,
            )
            droit.etat = GrdfDroitAccesEtatEnum.obsolete.value
            droit.source_obsolescence = SOURCE_OBSOLESCENCE_INCONNU_GRDF
            droit.last_code_statut = exc.code
            droit.last_message = exc.detail or exc.message
            not_found += 1
        else:
            droit.etat = GrdfDroitAccesEtatEnum.revoquee.value
            droit.source_revocation = SOURCE_REVOCATION_TIERS
            droit.last_code_statut = statut.code_statut_traitement
            droit.last_message = statut.message_retour_traitement
            revoked += 1
        await db.commit()
        if op_id is not None and await _redeclarer_sous_nouveau_consentement(
            db, op_id, consentement_id, pdl_id, redeclared * spacing
        ):
            redeclared += 1
    logger.info(
        "GRDF rights of consent %s revoked: %s/%s (%s unknown at GRDF, "
        "%s declarations deferred under a new consent)",
        consentement_id,
        revoked,
        len(droits),
        not_found,
        redeclared,
    )
    return {
        "status": "revoked",
        "total": len(droits),
        "revoked": revoked,
        "not_found": not_found,
        "redeclared": redeclared,
    }


async def _redeclarer_sous_nouveau_consentement(
    db: AsyncSession,
    op_id: str,
    consentement_revoque_id: UUID,
    pdl_id: UUID,
    schedule_in_seconds: int,
) -> bool:
    """Defer the declaration of a PDL whose right was just revoked, when the
    OP holds another active GRDF consent, without waiting for the catch-up of
    the daily sync. The consent is read again for each right: it may be
    granted while the revocation is running. A declaration still queued for
    the PDL is enough (it will find the right closed)."""
    nouveau = await get_active_grdf_consentement(db, op_id)
    if nouveau is None or nouveau.id == consentement_revoque_id:
        return False
    return await defer_declarer_droit_pdl(
        pdl_id, schedule_in_seconds=schedule_in_seconds
    )


async def list_pdl_ids_a_declarer(db: AsyncSession) -> list[UUID]:
    """PDLs GRDF can collect that miss a declaration under the active GRDF
    consent of their OP, every OP.

    None of them holds a live right, and under the active consent either:

    - nothing was tried: the former right was still live, or the job was lost
      (failed defer, worker stopped, sync disabled when the consent was
      granted);
    - GRDF only ever answered that a right already exists (409), while IPPER
      closed the right of a previous consent: GRDF may not have ended it yet.
      Tried ``GRDF_DECLARATION_CONFLIT_MAX_TENTATIVES`` times at most.

    Any other outcome under the active consent (refusal or revocation by the
    holder, missing postal code, unknown PCE...) waits for a user to ask again.
    """
    tentative = aliased(GrdfDroitAcces)
    sous_consentement = (
        tentative.pdl_id == PDL.id,
        tentative.consentement_id == ConsentementCollecte.id,
    )
    conflit = and_(
        tentative.etat.is_(None),
        tentative.last_code_statut.is_not_distinct_from(GRDF_CODE_DROIT_EXISTANT),
    )
    vivants = [etat.value for etat in ETATS_NON_TERMINAUX]
    nb_tentatives = (
        select(func.count())
        .select_from(tentative)
        .where(*sous_consentement)
        .correlate(PDL, ConsentementCollecte)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(PDL.id)
        .join(ConsentementCollecte, ConsentementCollecte.op_id == PDL.op_id)
        .where(
            *_pdl_collectable_conditions(),
            ConsentementCollecte.provider == ConsentementProviderEnum.grdf.value,
            ConsentementCollecte.status == ConsentementCollecteStatutEnum.active.value,
            ConsentementCollecte.date_fin > date.today(),
            ~exists().where(tentative.pdl_id == PDL.id, tentative.etat.in_(vivants)),
            or_(
                ~exists().where(*sous_consentement),
                and_(
                    ~exists().where(*sous_consentement, ~conflit),
                    nb_tentatives < GRDF_DECLARATION_CONFLIT_MAX_TENTATIVES,
                    exists().where(
                        tentative.pdl_id == PDL.id,
                        tentative.consentement_id != ConsentementCollecte.id,
                        tentative.etat.is_not(None),
                    ),
                ),
            ),
        )
        .order_by(PDL.created_at, PDL.id)
    )
    return list(rows.scalars())


async def rattraper_declarations(db: AsyncSession) -> int:
    """Defer the declarations :func:`list_pdl_ids_a_declarer` finds missing;
    number of jobs deferred. Run by every sync, so a declaration that did not
    reach the queue is asked again the next day."""
    spacing = get_grdf_adict_settings().sync_defer_spacing_seconds
    deferred = 0
    for pdl_id in await list_pdl_ids_a_declarer(db):
        if await defer_declarer_droit_pdl(
            pdl_id, schedule_in_seconds=deferred * spacing
        ):
            deferred += 1
    return deferred


# -- daily sync --------------------------------------------------------------


def _apply_grdf_state(droit: GrdfDroitAcces, grdf: DroitAcces) -> bool:
    """Copy GRDF's view of the right onto the row; True if the state changed.

    A right refused or revoked by the holder stays so until a user asks
    again. A closed right is never brought back
    to life: a terminal state is final, and reviving the row would collide
    with the right declared since on the same PDL.
    """
    changed = False
    etat = parse_etat(grdf.etat_droit_acces)
    stored = parse_stored_etat(droit.etat)
    if etat is None:
        if grdf.etat_droit_acces:
            logger.warning(
                "Unknown GRDF state %r on access right %s, state kept",
                grdf.etat_droit_acces,
                droit.id_droit_acces,
            )
    elif stored is not None and stored.is_terminal and not etat.is_terminal:
        logger.warning(
            "GRDF access right %s is %s at GRDF but closed (%s) in IPPER, state kept",
            droit.id_droit_acces,
            etat.value,
            droit.etat,
        )
        # What GRDF describes is another right (the one declared since):
        # its dates and proof status must not overwrite the closed row.
        return False
    elif droit.etat != etat.value:
        logger.info(
            "GRDF access right %s: %s -> %s",
            droit.id_droit_acces,
            droit.etat,
            etat.value,
        )
        droit.etat = etat.value
        changed = True
    statut_preuve = GrdfStatutControlePreuveEnum.from_grdf(grdf.statut_controle_preuve)
    if statut_preuve is None and grdf.statut_controle_preuve:
        logger.warning(
            "Unknown GRDF proof status %r on access right %s",
            grdf.statut_controle_preuve,
            droit.id_droit_acces,
        )
    droit.statut_controle_preuve = statut_preuve.value if statut_preuve else None
    if statut_preuve != GrdfStatutControlePreuveEnum.en_attente:
        # The control closed: a later one alerts again from scratch.
        droit.preuve_alertes = None
    droit.date_limite_transmission_preuve = grdf.date_limite_transmission_preuve
    droit.source_revocation = grdf.source_revocation or droit.source_revocation
    droit.source_obsolescence = (
        grdf.source_passage_a_obsolete or droit.source_obsolescence
    )
    droit.source_refus = grdf.source_passage_a_refuse or droit.source_refus
    for attr, value in (
        ("date_debut", grdf.date_debut_droit_acces),
        ("date_fin", grdf.date_fin_droit_acces),
        ("date_debut_perimetre_conso", grdf.perim_donnees_conso_debut),
        ("date_fin_perimetre_conso", grdf.perim_donnees_conso_fin),
        ("a_perimetre_contractuelles", grdf.perim_donnees_contractuelles),
        ("a_perimetre_techniques", grdf.perim_donnees_techniques),
        ("a_perimetre_informatives", grdf.perim_donnees_informatives),
        ("a_perimetre_publiees", grdf.perim_donnees_publiees),
    ):
        if value is not None:
            setattr(droit, attr, value)
    droit.synced_at = _now()
    return changed


async def _fermer_droits_echus(
    db: AsyncSession, ids_grdf: set[str]
) -> list[GrdfDroitAcces]:
    """Close as ``obsolete`` the live rights whose end date has passed (not
    committed): at once when GRDF does not list them, after
    ``GRDF_DROIT_ECHU_GRACE_DAYS`` when it still lists them as live. Only
    rights already over by their own date are touched, so a listing GRDF
    would answer empty by mistake closes nothing that is still valid."""
    today = date.today()
    hors_delai = GrdfDroitAcces.date_fin < today - timedelta(
        days=GRDF_DROIT_ECHU_GRACE_DAYS
    )
    conditions = [
        GrdfDroitAcces.id_droit_acces.is_not(None),
        GrdfDroitAcces.etat.in_([etat.value for etat in ETATS_NON_TERMINAUX]),
        GrdfDroitAcces.date_fin < today,
    ]
    if ids_grdf:
        conditions.append(
            or_(GrdfDroitAcces.id_droit_acces.not_in(list(ids_grdf)), hors_delai)
        )
    droits = (await db.execute(select(GrdfDroitAcces).where(*conditions))).scalars()
    fermes = list(droits.all())
    for droit in fermes:
        source = (
            SOURCE_OBSOLESCENCE_ECHU_LISTE_GRDF
            if droit.id_droit_acces in ids_grdf
            else SOURCE_OBSOLESCENCE_ECHU_ABSENT_GRDF
        )
        logger.info(
            "GRDF access right %s ended on %s: %s -> obsolete (%s)",
            droit.id_droit_acces,
            droit.date_fin,
            droit.etat,
            source,
        )
        droit.etat = GrdfDroitAccesEtatEnum.obsolete.value
        droit.source_obsolescence = source
        droit.synced_at = _now()
    return fermes


async def sync_droits_acces(db: AsyncSession, client: GrdfAdictClient) -> dict:
    """Mirror the state of every access right GRDF holds for IPPER.

    Rights are matched on ``id_droit_acces``; rights unknown to IPPER are
    ignored. Picks up the tacit activation (``A valider`` -> ``Active``), the
    holder's refusals and revocations, GRDF obsolescence and the proofs GRDF
    asks for (``Preuve en attente``, sent by IS-2054). A right that turns
    ``Active`` gets the first sync of its technical and contractual data
    deferred, without waiting for the monthly sweep, then the collection of
    its consumption history (scheduled after, so the reading frequency is
    known when it runs).

    A live right whose end date has passed is closed here as ``obsolete``
    when GRDF no longer lists it, or still lists it as live after the grace
    period: nothing else would ever close it (an expired consent cannot be
    revoked) and it would block every new declaration of its PDL.

    Once the states are saved, the PDLs still missing a declaration under the
    active consent of their OP are declared (:func:`rattraper_declarations`):
    the right of an expired consent ends at GRDF by itself, and a renewal
    granted before the sync saw it skipped the PDL
    (``skipped_other_consent``). A right closed under the current consent
    (refusal or revocation by the holder) is never declared again.

    The proofs check is deferred at the end of every run, daily or asked by
    an admin, and not only when a control opens: the deadline alert of a
    proof still not sent depends on the date.
    """
    from app.services.grdf_sync import defer_pdl_backfill

    grdf_droits = {d.id_droit_acces: d for d in await client.lister_droits_acces()}
    rows = (
        (
            await db.execute(
                select(GrdfDroitAcces).where(
                    GrdfDroitAcces.id_droit_acces.in_(list(grdf_droits))
                )
            )
        )
        .scalars()
        .all()
        if grdf_droits
        else []
    )
    transitions = preuves_en_attente = 0
    activated: list[UUID] = []
    for droit in rows:
        if _apply_grdf_state(droit, grdf_droits[droit.id_droit_acces]):
            transitions += 1
            if droit.etat == GrdfDroitAccesEtatEnum.active.value:
                activated.append(droit.pdl_id)
        if (
            droit.statut_controle_preuve
            == GrdfStatutControlePreuveEnum.en_attente.value
        ):
            preuves_en_attente += 1
    echus = await _fermer_droits_echus(db, set(grdf_droits))
    echus_encore_listes = sum(d.id_droit_acces in grdf_droits for d in echus)
    await db.commit()
    if preuves_en_attente:
        logger.warning(
            "GRDF awaits a consent proof for %s access rights", preuves_en_attente
        )
    spacing = get_grdf_adict_settings().sync_defer_spacing_seconds
    ct_deferred = 0
    for index, pdl_id in enumerate(activated):
        if await defer_sync_ct_pdl(pdl_id, schedule_in_seconds=index * spacing):
            ct_deferred += 1
    conso_deferred = 0
    for index, pdl_id in enumerate(activated, start=len(activated)):
        if await defer_pdl_backfill(pdl_id, schedule_in_seconds=index * spacing):
            conso_deferred += 1
    result = {
        "status": "synced",
        "grdf": len(grdf_droits),
        "matched": len(rows),
        "transitions": transitions,
        "preuves_en_attente": preuves_en_attente,
        "echus_absents": len(echus) - echus_encore_listes,
        "echus_encore_listes": echus_encore_listes,
        "ct_deferred": ct_deferred,
        "conso_deferred": conso_deferred,
        "redeclared": await rattraper_declarations(db),
        "preuves_check_deferred": await defer_preuves_check(),
    }
    logger.info("GRDF access rights sync: %s", result)
    return result


# -- API ---------------------------------------------------------------------


def _require_gaz(pdl: PDL) -> None:
    if pdl.energy_class != PDLClassEnum.gaz_naturel.value:
        raise PDLNotGazNaturelError(pdl.id, pdl.energy_class)


async def get_droit_acces_pdl(db: AsyncSession, pdl: PDL) -> GrdfDroitAccesResponse:
    """Current access right of a gas PDL (live one, else last attempt)."""
    _require_gaz(pdl)
    droit = await get_latest_droit(db, pdl.id)
    if droit is None:
        raise GrdfDroitAccesAbsentError(pdl.id)
    return GrdfDroitAccesResponse.model_validate(droit)


async def relancer_droit_acces_pdl(
    db: AsyncSession, pdl: PDL
) -> GrdfDroitAccesRelanceResponse:
    """Queue a new declaration of the PDL's access right (manual retry after
    a refusal or a missing postal code). A live right makes the job a no-op."""
    _require_gaz(pdl)
    if pdl.unit != EnergyStorageUnitEnum.kwh.value:
        raise PDLGrdfUniteNonKwhError(pdl.id, pdl.unit)
    if not get_grdf_adict_settings().sync_enabled:
        raise GrdfSyncDisabledError()
    if await get_active_grdf_consentement(db, pdl.op_id) is None:
        raise GrdfConsentementRequiredError(pdl.op_id)
    queued = await defer_declarer_droit_pdl(pdl.id)
    return GrdfDroitAccesRelanceResponse(pdl_id=pdl.id, queued=queued)


# -- defer helpers (never raise) --------------------------------------------


async def _defer(
    task,
    *,
    lock: str,
    label: str,
    schedule_in_seconds: int = 0,
    execution_lock: str | None = None,
    **kwargs,
) -> bool:
    """Defer a GRDF job, deduplicated while it waits by the queueing lock
    ``lock``. ``execution_lock`` additionally serialises the run with every
    job sharing it (Procrastinate ``lock``)."""
    from procrastinate.exceptions import AlreadyEnqueued

    if not get_grdf_adict_settings().sync_enabled:
        logger.info("GRDF %s not deferred: sync disabled", label)
        return False
    configure_kwargs = {
        "schedule_in": {"seconds": schedule_in_seconds},
        "queueing_lock": lock,
    }
    if execution_lock is not None:
        configure_kwargs["lock"] = execution_lock
    try:
        await task.configure(**configure_kwargs).defer_async(**kwargs)
    except AlreadyEnqueued:
        logger.info("GRDF %s already queued", label)
        return False
    except Exception:
        logger.exception("Failed to defer GRDF %s", label)
        return False
    return True


async def defer_declarer_droits_op(op_id: str) -> bool:
    """Enqueue the declaration of every GRDF PCE of an OP (consent hook)."""
    from app.worker.tasks.grdf_droit_acces import grdf_declarer_droits_op

    return await _defer(
        grdf_declarer_droits_op,
        lock=f"grdf-declare-op-{op_id}",
        label=f"declaration of OP {op_id}",
        op_id=op_id,
    )


async def defer_declarer_droit_pdl(
    pdl_id: UUID, *, schedule_in_seconds: int = 0
) -> bool:
    """Enqueue the declaration of one PDL (PDL creation hook, OP fan-out,
    manual re-declaration)."""
    from app.worker.tasks.grdf_droit_acces import grdf_declarer_droit_pdl

    return await _defer(
        grdf_declarer_droit_pdl,
        lock=f"grdf-declare-pdl-{pdl_id}",
        label=f"declaration of PDL {pdl_id}",
        schedule_in_seconds=schedule_in_seconds,
        pdl_id=str(pdl_id),
    )


async def defer_revoquer_droits_consentement(consentement_id: UUID) -> bool:
    """Enqueue the revocation at GRDF of the rights of a revoked consent."""
    from app.worker.tasks.grdf_droit_acces import grdf_revoquer_droits_consentement

    return await _defer(
        grdf_revoquer_droits_consentement,
        lock=f"grdf-revoke-consentement-{consentement_id}",
        label=f"revocation of consent {consentement_id}",
        consentement_id=str(consentement_id),
    )


async def defer_preuves_check() -> bool:
    """Enqueue the check of the proofs GRDF asks for (end of a rights sync)."""
    from app.worker.tasks.grdf_preuve import grdf_preuves_check

    return await _defer(
        grdf_preuves_check,
        lock=GRDF_PREUVES_CHECK_LOCK,
        label="proofs check",
    )


async def defer_sync_ct_pdl(pdl_id: UUID, *, schedule_in_seconds: int = 0) -> bool:
    """Enqueue the sync of the technical and contractual data of one PDL
    (right activation, monthly sweep)."""
    from app.worker.tasks.grdf_ct import grdf_sync_ct_pdl

    return await _defer(
        grdf_sync_ct_pdl,
        lock=f"grdf-sync-ct-pdl-{pdl_id}",
        label=f"technical and contractual data sync of PDL {pdl_id}",
        schedule_in_seconds=schedule_in_seconds,
        pdl_id=str(pdl_id),
    )
