"""Service for site verification logic."""

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.exceptions.site import SiteNotFoundError
from app.models.batiment import Batiment
from app.models.site import Site
from app.schemas.site_verification import (
    BatimentVerificationErrorSchema,
    ChampManquantSchema,
    SiteVerificationErrorDetailSchema,
)
from app.services.audit.helper import log_site_verification_audit
from app.services.organisme_public import get_op_name_by_id
from app.services.site_emprise import (
    BatimentHorsEmprise,
    find_batiments_outside_emprise,
)


# Codes et libellés des champs manquants
SITE_CHAMPS = {
    "adresse_principale_id": ChampManquantSchema(
        code="adressePrincipaleId", libelle="Adresse principale du site"
    ),
    "usage_principal": ChampManquantSchema(
        code="usagePrincipal", libelle="Usage principal du site"
    ),
    "emprise": ChampManquantSchema(
        code="emprise", libelle="Emprise géométrique du site"
    ),
    "parcelles": ChampManquantSchema(
        code="parcelles", libelle="Référence(s) cadastrale(s) du site"
    ),
}

BATIMENT_CHAMPS = {
    "usage_principal": ChampManquantSchema(
        code="usagePrincipal", libelle="Usage principal du bâtiment"
    ),
    "adresse_principale_id": ChampManquantSchema(
        code="adressePrincipaleId", libelle="Adresse principale du bâtiment"
    ),
    "batiment_rnbs": ChampManquantSchema(
        code="batimentRnbs", libelle="Identifiant(s) RNB du bâtiment"
    ),
    "surface_plancher": ChampManquantSchema(
        code="surfacePlancher", libelle="Surface plancher du bâtiment"
    ),
    "est_chauffe_refroidi": ChampManquantSchema(
        code="estChauffeRefroidi", libelle="Bâtiment chauffé ou refroidi"
    ),
    "emprise": ChampManquantSchema(
        code="emprise", libelle="Emprise géométrique du bâtiment"
    ),
}


@dataclass
class VerificationResult:
    """Internal result of verification check."""

    is_valid: bool
    site_champs_manquants: list[ChampManquantSchema]
    batiments_errors: list[BatimentVerificationErrorSchema]
    # Non-blocking: batiments the site emprise does not cover (only computed
    # when the verification succeeds; never affects ``is_valid``)
    avertissements: list[BatimentHorsEmprise] = field(default_factory=list)


def check_site_required_fields(site: Site) -> list[ChampManquantSchema]:
    """
    Check if all required site fields are present.

    Required fields:
    - adresse_principale_id != None or adresse_manuelle != None
    - usage_principal != None
    - emprise != None
    - site_parcelles count >= 1

    Args:
        site: Site object to check

    Returns:
        List of missing field codes
    """
    missing = []

    if site.adresse_principale_id is None and site.adresse_manuelle is None:
        missing.append(SITE_CHAMPS["adresse_principale_id"])

    if site.usage_principal is None:
        missing.append(SITE_CHAMPS["usage_principal"])

    if site.emprise is None:
        missing.append(SITE_CHAMPS["emprise"])

    if not site.site_parcelles or len(site.site_parcelles) == 0:
        missing.append(SITE_CHAMPS["parcelles"])

    return missing


def check_batiment_required_fields(batiment: Batiment) -> list[ChampManquantSchema]:
    """
    Check if all required building fields are present.

    Required fields:
    - usage_principal != None
    - adresse_principale_id != None or adresse_manuelle != None
    - batiment_rnbs count >= 1
    - surface_plancher != None
    - est_chauffe_refroidi != None
    - emprise != None

    Args:
        batiment: Batiment object to check

    Returns:
        List of missing field codes
    """
    missing = []

    # usage_principal
    if batiment.usage_principal is None:
        missing.append(BATIMENT_CHAMPS["usage_principal"])

    # adresse_principale_id (BAN) or adresse_manuelle (free text)
    if batiment.adresse_principale_id is None and batiment.adresse_manuelle is None:
        missing.append(BATIMENT_CHAMPS["adresse_principale_id"])

    # batiment_rnbs: at least one RNB
    if not batiment.batiment_rnbs or len(batiment.batiment_rnbs) == 0:
        missing.append(BATIMENT_CHAMPS["batiment_rnbs"])

    # surface_plancher
    if batiment.surface_plancher is None:
        missing.append(BATIMENT_CHAMPS["surface_plancher"])

    # est_chauffe_refroidi: NULL means not filled in (the default), hence
    # missing; yes and no are both answers
    if batiment.est_chauffe_refroidi is None:
        missing.append(BATIMENT_CHAMPS["est_chauffe_refroidi"])

    # emprise
    if batiment.emprise is None:
        missing.append(BATIMENT_CHAMPS["emprise"])

    return missing


async def verifier_site(db: AsyncSession, site_id: UUID) -> VerificationResult:
    """
    Verify a site and check if all required fields are present.

    This function:
    1. Retrieves the site with all buildings and their RNBs
    2. Checks required fields on the site (adresse, usage)
    3. Checks required fields on each building
    4. Returns the list of missing fields (without modifying the site)

    Args:
        db: Async database session
        site_id: UUID of the site to verify

    Returns:
        VerificationResult with validation status and missing fields

    Raises:
        SiteNotFoundError: If the site doesn't exist
    """
    # Retrieve site with all buildings and RNBs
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
        raise SiteNotFoundError(site_id)

    # Check site required fields
    site_missing = check_site_required_fields(site)

    # Check each building required fields
    batiments_errors = []
    for batiment in site.batiments:
        batiment_missing = check_batiment_required_fields(batiment)
        if batiment_missing:
            batiments_errors.append(
                BatimentVerificationErrorSchema(
                    batiment_id=str(batiment.id),
                    batiment_nom=batiment.nom,
                    champs_manquants=batiment_missing,
                )
            )

    is_valid = len(site_missing) == 0 and len(batiments_errors) == 0

    avertissements: list[BatimentHorsEmprise] = []
    if is_valid:
        # site.emprise is non-NULL here (required field checked above)
        avertissements = await find_batiments_outside_emprise(db, site.id, site.emprise)

    return VerificationResult(
        is_valid=is_valid,
        site_champs_manquants=site_missing,
        batiments_errors=batiments_errors,
        avertissements=avertissements,
    )


async def activate_site_verification(db: AsyncSession, site_id: UUID) -> Site:
    """
    Activate verification status for a site (set est_verifie = true).

    This function should only be called after verifier_site() confirms
    all required fields are present. The Brouillon -> Vérifié transition is
    audited as a STATUS_CHANGE event; re-verifying an already verified site
    writes no audit entry.

    Args:
        db: Async database session
        site_id: UUID of the site to activate

    Returns:
        Updated site with est_verifie = True

    Raises:
        SiteNotFoundError: If the site doesn't exist
    """
    stmt = select(Site).where(Site.id == site_id)
    result = await db.execute(stmt)
    site = result.scalars().first()

    if site is None:
        raise SiteNotFoundError(site_id)

    was_verified = site.est_verifie
    site.est_verifie = True
    await db.commit()
    await db.refresh(site)

    if not was_verified:
        op_name = await get_op_name_by_id(db, site.op_id)
        await log_site_verification_audit(
            site_id=site.id,
            site_name=site.nom,
            op_id=site.op_id,
            op_name=op_name,
        )

    return site


def build_verification_error_response(
    verification_result: VerificationResult,
) -> SiteVerificationErrorDetailSchema:
    """
    Build the error response for a failed verification.

    Args:
        verification_result: Result from verifier_site()

    Returns:
        SiteVerificationErrorDetailSchema for the API response
    """
    return SiteVerificationErrorDetailSchema(
        site_champs_manquants=verification_result.site_champs_manquants,
        batiments=verification_result.batiments_errors,
    )
