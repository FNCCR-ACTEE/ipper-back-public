"""GRDF ADICT technical and contractual data of a gas PDL.

``fetch_grdf_data`` is the read-only gas branch of
``GET /pdls/verify-distributor``; ``sync_donnees_contractuelles_techniques``
stores the same data on ``PDLGazNaturel`` (worker, monthly and on the
activation of an access right).

GRDF only answers for a PCE holding an ``Active`` access right: without an
active GRDF consent and such a right, no call is made.
"""

from datetime import UTC, datetime
import logging
import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.pattern import GRDF_PCE_PATTERN
from app.core.settings import get_grdf_adict_settings
from app.enums.grdf_frequence_releve import GrdfFrequenceReleveEnum
from app.exceptions.grdf import GrdfDroitAccesRequiredError, GrdfPceNotFoundError
from app.integrations.grdf.client import GrdfAdictClient
from app.integrations.grdf.factory import get_grdf_adict_client
from app.integrations.grdf.model import DonneesContractuelles, DonneesTechniques
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.models.pdl import PDLGazNaturel
from app.schemas.pdl_distributor import PDLVerifyDistributorResponse
from app.schemas.pdl_grdf import (
    PDLGrdfAdresseInstallationResponse,
    PDLGrdfDataResponse,
)
from app.services import grdf_droit_acces as grdf_droit_acces_service


logger = logging.getLogger(__name__)

DISTRIBUTEUR_GRDF = "grdf"
CODE_DROIT_ACCES_REQUIS = "GRDF_DROIT_ACCES_REQUIS"
LIBELLE_DROIT_ACCES_REQUIS = (
    "Les données GRDF de ce PCE ne sont accessibles qu'avec un consentement "
    "GRDF actif et un droit d'accès actif sur le PCE."
)

#: ``PDLGrdfDataResponse`` fields stored as is on ``PDLGazNaturel``.
_SYNCED_FIELDS = (
    "consommation_annuelle_reference",
    "profil_consommation",
    "option_tarifaire",
    "date_mes",
    "frequence_releve",
    "matricule_compteur",
    "est_communicant",
)


def is_pce_identifier(pdl_identifier: str) -> bool:
    """True when the identifier is a GRDF PCE (14 digits, or GI + 6 digits).

    Stricter than ``pdl_service.check_pdl_format``, whose gas pattern stays
    loose on purpose: a gas PDL may be created with any identifier (invoice
    based entries), only a PCE can be asked to GRDF.
    """
    return re.fullmatch(GRDF_PCE_PATTERN, pdl_identifier) is not None


def _parse_contractuelles(donnees: DonneesContractuelles | None) -> dict:
    """``PDLGrdfDataResponse`` fields carried by the contractual data."""
    if donnees is None:
        return {}
    return {
        "consommation_annuelle_reference": (
            donnees.car.car_actuelle if donnees.car else None
        ),
        "profil_consommation": (
            donnees.profil.profil_type_actuel if donnees.profil else None
        ),
        "option_tarifaire": donnees.tarif_acheminement,
        "date_mes": donnees.date_mes,
    }


def _parse_techniques(donnees: DonneesTechniques | None) -> dict:
    """``PDLGrdfDataResponse`` fields carried by the technical data."""
    if donnees is None:
        return {}
    fields: dict = {}
    compteur = donnees.caracteristiques_compteur
    if compteur is not None:
        frequence = GrdfFrequenceReleveEnum.from_grdf(compteur.frequence)
        if frequence is None and compteur.frequence:
            logger.warning("Unknown GRDF reading frequency %r", compteur.frequence)
        fields["frequence_releve"] = frequence.code_grdf if frequence else None
        fields["est_communicant"] = frequence.est_communicant if frequence else None
        fields["matricule_compteur"] = compteur.matricule_compteur
    situation = donnees.situation_compteur
    if situation is not None:
        fields["adresse_installation"] = PDLGrdfAdresseInstallationResponse(
            numero_rue=situation.numero_rue,
            nom_rue=situation.nom_rue,
            complement_adresse=situation.complement_adresse,
            code_postal=situation.code_postal,
            commune=situation.commune,
        )
    return fields


async def _fetch_data(
    client: GrdfAdictClient, pce: str, droit: GrdfDroitAcces
) -> tuple[PDLGrdfDataResponse, bool]:
    """Technical and contractual data of a PCE and whether GRDF served at
    least one of the two families.

    A family outside the perimeter of the right (flag of the right, or GRDF
    codes ``1000020`` / ``1000021``) leaves its fields to ``None``.
    """
    fields: dict = {}
    answered = False
    if droit.a_perimetre_contractuelles is not False:
        try:
            contractuelles = await client.donnees_contractuelles(pce)
        except GrdfDroitAccesRequiredError as exc:
            logger.info("GRDF contractual data of PCE %s not served: %s", pce, exc.code)
        else:
            answered = True
            fields.update(_parse_contractuelles(contractuelles.donnees_contractuelles))
    if droit.a_perimetre_techniques is not False:
        try:
            techniques = await client.donnees_techniques(pce)
        except GrdfDroitAccesRequiredError as exc:
            logger.info("GRDF technical data of PCE %s not served: %s", pce, exc.code)
        else:
            answered = True
            fields.update(_parse_techniques(techniques.donnees_techniques))
    return PDLGrdfDataResponse(**fields), answered


def _droit_acces_requis() -> PDLVerifyDistributorResponse:
    return PDLVerifyDistributorResponse(
        exists=None,
        consent_given=False,
        code=CODE_DROIT_ACCES_REQUIS,
        libelle=LIBELLE_DROIT_ACCES_REQUIS,
        distributeur=DISTRIBUTEUR_GRDF,
        data=None,
    )


async def fetch_grdf_data(
    db: AsyncSession, pce: str, op_id: str
) -> PDLVerifyDistributorResponse:
    """Read-only GRDF verification of a PCE of the OP; nothing is persisted.

    Without an active GRDF consent of the OP and an ``active`` access right
    on the PCE (so for any PCE not yet created as a PDL), GRDF is not called:
    ``exists`` is ``None`` and ``consent_given`` false. Timeouts and other
    ADICT failures are raised as ``GrdfError`` for the route to map.
    """
    consent = await grdf_droit_acces_service.get_active_grdf_consentement(db, op_id)
    if consent is None:
        return _droit_acces_requis()
    droit = await grdf_droit_acces_service.get_active_droit_by_pce(db, op_id, pce)
    if droit is None:
        return _droit_acces_requis()

    try:
        async with get_grdf_adict_client() as client:
            data, answered = await _fetch_data(client, pce, droit)
    except GrdfPceNotFoundError as exc:
        return PDLVerifyDistributorResponse(
            exists=False,
            consent_given=True,
            code=exc.code,
            libelle=exc.message,
            distributeur=DISTRIBUTEUR_GRDF,
            data=None,
        )
    if not answered:
        return _droit_acces_requis()
    return PDLVerifyDistributorResponse(
        exists=True,
        consent_given=True,
        distributeur=DISTRIBUTEUR_GRDF,
        data=data,
    )


async def sync_donnees_contractuelles_techniques(
    db: AsyncSession, client: GrdfAdictClient, pdl: PDLGazNaturel
) -> dict:
    """Store GRDF's technical and contractual data on a gas PDL and commit.

    Requires an ``active`` access right. Only the values GRDF provides are
    written: a missing value never erases the stored one. Transient ADICT
    failures are raised for the worker to retry.
    """
    droit = await grdf_droit_acces_service.get_active_droit(db, pdl.id)
    if droit is None:
        return {"status": "skipped_no_active_right"}

    try:
        data, answered = await _fetch_data(client, pdl.pdl_identifier, droit)
    except GrdfPceNotFoundError as exc:
        logger.warning("GRDF does not know PCE %s: %s", pdl.pdl_identifier, exc.code)
        return {"status": "not_found", "code": exc.code}
    if not answered:
        return {"status": "hors_perimetre"}

    updated: list[str] = []
    for field in _SYNCED_FIELDS:
        value = getattr(data, field)
        if value is not None and getattr(pdl, field) != value:
            setattr(pdl, field, value)
            updated.append(field)
    now = datetime.now(UTC)
    pdl.distributeur = DISTRIBUTEUR_GRDF
    pdl.distributeur_verifie_at = now
    pdl.donnees_ct_synced_at = now
    await db.commit()
    return {"status": "synced", "updated": sorted(updated)}


async def sync_ct_all(db: AsyncSession) -> dict:
    """Defer the sync of every PDL holding an ``active`` access right, one
    job per PDL, spaced to smooth the ADICT calls."""
    pdl_ids = await grdf_droit_acces_service.list_active_droit_pdl_ids(db)
    spacing = get_grdf_adict_settings().sync_defer_spacing_seconds
    deferred = 0
    for index, pdl_id in enumerate(pdl_ids):
        if await grdf_droit_acces_service.defer_sync_ct_pdl(
            pdl_id, schedule_in_seconds=index * spacing
        ):
            deferred += 1
    return {"status": "fanned_out", "total": len(pdl_ids), "deferred": deferred}
