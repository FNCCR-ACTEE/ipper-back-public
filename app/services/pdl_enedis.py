"""Enedis SGE distributor service: PDL pre-fill and asynchronous verification.

Wraps the ``consulterDonneesTechniquesContractuelles`` SOAP call and parses
its response into the IPPER ``PDLEnedisDataResponse`` payload, used both to
pre-fill the front-end PDL creation form (``GET /pdl/verify-distributor``)
and by the worker verification task that stores the computed
``distributeur``/``est_communicant`` fields on the PDL
(``verify_pdl_distributor``).

The call is sent with ``autorisationClient=true`` when the OP has an active
Enedis collection consent, ``false`` otherwise. Without consent Enedis only
returns a subset of the data (no contract-side information).
"""

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
import logging
import unicodedata

from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.consentement_provider import ConsentementProviderEnum
from app.integrations.enedis.client import get_last_response_envelope
from app.integrations.enedis.sge_service import DTC_REJECTION_CODES, consulter_dtc
from app.models.pdl import PDLElectricite
from app.schemas.pdl_distributor import PDLVerifyDistributorResponse
from app.schemas.pdl_enedis import (
    PDLEnedisAdresseInstallationResponse,
    PDLEnedisDataResponse,
)
from app.services import consentement as consentement_service


logger = logging.getLogger(__name__)

_SGE_NS = "http://www.enedis.fr/sge/b2b/services/consulterdonneestechniquescontractuelles/v1.0"


@dataclass(frozen=True)
class PDLVerificationOutcome:
    """Result of ``verify_pdl_distributor`` (serialized into the job result).

    ``status``: ``verified`` (point found, ``distributeur`` set),
    ``not_found`` (SGE definitively rejected the point, ``distributeur``
    cleared), ``inconclusive`` (non-success answer that is not a rejection
    of the point — SOAP fault, unrecognized code —, nothing written) or
    ``skipped_invalid_format`` (not a PRM, no SGE call).
    ``est_communicant``: value written on the PDL, ``None`` when left untouched.
    """

    status: str
    consent_given: bool = False
    code: str | None = None
    libelle: str | None = None
    est_communicant: bool | None = None
    backfill_deferred: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


async def verify_pdl_distributor(
    db: AsyncSession, pdl: PDLElectricite
) -> PDLVerificationOutcome:
    """Verify a PDL against Enedis and store the computed connection fields.

    Only ``distributeur`` and ``est_communicant`` are written — the user-entered
    technical/contract fields (puissance souscrite, tarif, marque/modèle,
    dates) are never overwritten:

    - identifier not shaped as a PRM: no SGE call, nothing written;
    - point found (SGT200): ``distributeur = 'enedis'``; ``est_communicant`` is
      derived from the DTC (active TIC, tele-access block, or télérelevé
      modeReleve/mediaReleve — see ``_parse_communicant``) when those blocks
      are present (they are absent without consent, the declarative value is
      then kept);
    - point rejected (``DTC_REJECTION_CODES``: point inexistant, critères
      insuffisants, trop de résultats): ``distributeur`` cleared so a stale
      connection never survives, ``est_communicant`` kept;
    - any other non-success answer (SOAP fault, missing or unrecognized
      code such as ``SGT4G2`` or ``SGT5xx``): inconclusive, nothing written
      and nothing stamped so the daily sweep retries;
    - transport failure: propagates untouched so the task retry strategy
      takes over, nothing written.

    Both definitive answers (point found or rejected) stamp
    ``distributeur_verifie_at``: the sweeps skip stamped PDLs unless
    explicitly forced. The one planned repetition is the Enedis consent
    creation (``verify_enedis_op``): a consent-less answer carries no meter
    block, so ``est_communicant`` only becomes authoritative once the OP's PDLs
    are re-verified with consent.

    A verified Enedis PDL whose full-history backfill is still pending
    under an active Enedis consent is then deferred for backfill, whatever
    its ``est_communicant`` flag (SGE decides per point what it can serve).
    The defer reports ``False`` (``AlreadyEnqueued``) when the backfill job
    queued by the creation hook (``app.services.pdl.create_new_pdl``) is
    still waiting: expected, that job does the sync.
    """
    # Lazy import: enedis_sync is reached through consentement at module
    # level and defers to the worker task importing this module.
    from app.services import enedis_sync as enedis_sync_service

    if not enedis_sync_service.is_prm_identifier(pdl.pdl_identifier):
        logger.info(
            "Enedis verification skipped for PDL %s: identifier %r is not a PRM",
            pdl.id,
            pdl.pdl_identifier,
        )
        return PDLVerificationOutcome(status="skipped_invalid_format")

    result = await fetch_enedis_data(db, pdl.pdl_identifier, str(pdl.op_id))

    if not result.exists:
        if result.code not in DTC_REJECTION_CODES:
            logger.warning(
                "Enedis DTC inconclusive for PDL %s (%s): %s — left unverified",
                pdl.pdl_identifier,
                result.code,
                result.libelle,
            )
            return PDLVerificationOutcome(
                status="inconclusive",
                consent_given=result.consent_given,
                code=result.code,
                libelle=result.libelle,
            )
        pdl.distributeur = None
        pdl.distributeur_verifie_at = datetime.now(UTC)
        await db.commit()
        logger.warning(
            "Enedis DTC rejected PDL %s (%s): %s",
            pdl.pdl_identifier,
            result.code,
            result.libelle,
        )
        return PDLVerificationOutcome(
            status="not_found",
            consent_given=result.consent_given,
            code=result.code,
            libelle=result.libelle,
        )

    pdl.distributeur = enedis_sync_service.DISTRIBUTEUR_ENEDIS
    pdl.distributeur_verifie_at = datetime.now(UTC)
    est_communicant = result.data.est_communicant if result.data is not None else None
    if est_communicant is not None:
        pdl.est_communicant = est_communicant
    await db.commit()

    backfill_deferred = False
    if enedis_sync_service.is_enedis_pdl(
        pdl
    ) and await enedis_sync_service.is_backfill_pending(db, pdl.id):
        backfill_deferred = await enedis_sync_service.defer_pdl_backfill(
            pdl.id, str(pdl.op_id)
        )

    return PDLVerificationOutcome(
        status="verified",
        consent_given=result.consent_given,
        code=result.code,
        libelle=result.libelle,
        est_communicant=est_communicant,
        backfill_deferred=backfill_deferred,
    )


async def fetch_enedis_data(
    db: AsyncSession, pdl_identifier: str, op_id: str
) -> PDLVerifyDistributorResponse:
    """Call Enedis SGE and return a structured pre-fill payload.

    The ``autorisationClient`` flag is derived from the OP's active Enedis
    consent: present → full data including contract; absent → partial data.

    Network/protocol failures surface as the usual ``EnedisSgeTimeoutError``
    (504) / ``EnedisSgeApiError`` (502) raised by ``consulter_dtc``.
    """
    consent = await consentement_service.get_active_consentement_by_op_id(
        db=db, op_id=op_id, provider=ConsentementProviderEnum.enedis
    )
    consent_given = consent is not None

    result = await consulter_dtc(pdl_identifier, autorisation_client=consent_given)

    if not result.exists:
        return PDLVerifyDistributorResponse(
            exists=False,
            consent_given=consent_given,
            code=result.code,
            libelle=result.libelle,
            data=None,
        )

    envelope = get_last_response_envelope()
    data = _parse_point_payload(envelope)
    return PDLVerifyDistributorResponse(
        exists=True,
        consent_given=consent_given,
        code=result.code,
        libelle=result.libelle,
        data=data,
    )


def _q(local: str) -> str:
    # Enedis returns <point> and all its children in NO namespace; only the
    # response wrapper carries ``_SGE_NS``. Use a namespace wildcard so lookups
    # match regardless of whether elements are namespaced or not.
    return f"{{*}}{local}"


def _find_point(envelope) -> object | None:
    if envelope is None:
        return None
    # The Body holds <consulterDonneesTechniquesContractuellesResponse><point ...>.
    # Walk descendants to avoid hardcoding the SOAP envelope namespace prefix.
    for elem in envelope.iter(_q("point")):
        return elem
    return None


def _findtext(parent, *path_parts: str) -> str | None:
    if parent is None:
        return None
    path = "/".join(_q(p) for p in path_parts)
    text = parent.findtext(path)
    if text is None:
        return None
    text = text.strip()
    return text or None


def _find(parent, *path_parts: str):
    if parent is None:
        return None
    path = "/".join(_q(p) for p in path_parts)
    return parent.find(path)


def _findall(parent, *path_parts: str) -> list:
    if parent is None:
        return []
    path = "/".join(_q(p) for p in path_parts)
    return parent.findall(path)


def _parse_adresse_installation(
    point,
) -> PDLEnedisAdresseInstallationResponse | None:
    """Parse the AdresseInstallation block.

    Returns ``None`` if the block itself is absent. Returns a populated
    schema even when some sub-fields are missing — the consumer needs to
    know the block existed.
    """
    adresse_el = _find(point, "donneesGenerales", "adresseInstallation")
    if adresse_el is None:
        return None
    return PDLEnedisAdresseInstallationResponse(
        escalier_etage_appartement=_findtext(
            adresse_el, "escalierEtEtageEtAppartement"
        ),
        batiment=_findtext(adresse_el, "batiment"),
        numero_et_nom_voie=_findtext(adresse_el, "numeroEtNomVoie"),
        lieu_dit=_findtext(adresse_el, "lieuDit"),
        code_postal=_findtext(adresse_el, "codePostal"),
        # Enedis nests the commune name in a <libelle> child; fall back to the
        # element's direct text for tolerance to either shape.
        commune=_findtext(adresse_el, "commune", "libelle")
        or _findtext(adresse_el, "commune"),
    )


def _build_description(
    adresse: PDLEnedisAdresseInstallationResponse | None,
) -> str | None:
    """Concatenate non-empty address parts into a single human-readable line."""
    if adresse is None:
        return None
    parts = [
        adresse.escalier_etage_appartement,
        adresse.batiment,
        adresse.numero_et_nom_voie,
    ]
    cleaned = [p for p in parts if p]
    return ", ".join(cleaned) if cleaned else None


def _parse_type_comptage(point) -> str | None:
    """Extract the type-comptage label (Enedis: typeComptage → marque/modèle)."""
    el = _find(point, "situationComptage", "dispositifComptage", "typeComptage")
    if el is None:
        return None
    libelle = _findtext(el, "libelle")
    if libelle:
        return libelle
    code = el.get("code")
    return code or None


def _parse_segment(point) -> str | None:
    """Extract the segment tarifaire code (e.g. C5, C4, C2)."""
    el = _find(point, "donneesGenerales", "segment")
    if el is None:
        return None
    code = el.get("code")
    if code:
        return code
    return _findtext(el, "libelle")


def _parse_puissance_souscrite(point) -> float | None:
    """Extract the subscribed power (kVA) as a float.

    Prefers the contractual value ``structureTarifaire.puissanceSouscriteMax``
    (only returned with consent). Without consent that block is absent, so we
    fall back to the connection power
    ``situationAlimentation.alimentationPrincipale.puissanceRaccordementSoutirage``
    which SGE returns in both cases.
    """
    valeur = _findtext(
        point,
        "situationContractuelle",
        "structureTarifaire",
        "puissanceSouscriteMax",
        "valeur",
    ) or _findtext(
        point,
        "situationAlimentation",
        "alimentationPrincipale",
        "puissanceRaccordementSoutirage",
        "valeur",
    )
    if valeur is None:
        return None
    try:
        return float(valeur)
    except ValueError:
        return None


#: ``situationComptage/modeReleve`` codes meaning télérelevé (ListeDeValeurs
#: v4.17 §2.89: TRLV; PLAC = sur place, NRLV = non relevé).
_MODE_RELEVE_TELERELEVE_CODES = frozenset({"TRLV"})
#: ``situationComptage/mediaReleve`` codes (§2.88), all remote media.
_MEDIA_RELEVE_TELERELEVE_CODES = frozenset({"CPL", "RTC", "GSM", "IP"})
#: Libellé fallback when SGE sends no code ("Télérelevé", "Télérelève"...).
_TELERELEVE_LIBELLE = "telerel"


def _normalize(text: str) -> str:
    """Lowercase ASCII fold for libellé matching ("Télérelevé" -> "telereleve")."""
    return (
        unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    )


def _is_telereleve(el, codes: frozenset[str]) -> bool:
    """True when a modeReleve/mediaReleve element denotes remote reading."""
    if el is None:
        return False
    code = (el.get("code") or "").upper()
    if code in codes:
        return True
    return _TELERELEVE_LIBELLE in _normalize(_findtext(el, "libelle") or "")


def _parse_communicant(point) -> bool | None:
    """Derive whether the meter is remotely read (« est_communicant »).

    Linky meters are not the only remotely-read ones: C1-C4 meters are read
    through tele-access phone lines or regular measurement flows (guide DTC
    0464 §4.2.3.1.1.1.1). A meter is considered communicating when any of:

    - a compteur has an *active* TIC (``ticActivee``/``ticStandard`` — not
      ``ticActivable``, which only means the TIC could be enabled);
    - a compteur carries a ``parametresTeleAcces`` block (remote access line
      configured, C1-C4);
    - ``situationComptage/modeReleve`` or ``mediaReleve`` denotes a
      télérelève (code, or libellé when SGE sends no code).

    Returns ``None`` when none of these signal sources is present (typically
    when called without consent), ``False`` when at least one source exists
    but none indicates remote reading.
    """
    compteurs = _findall(
        point, "situationComptage", "dispositifComptage", "compteurs", "compteur"
    )
    mode_releve = _find(point, "situationComptage", "modeReleve")
    media_releve = _find(point, "situationComptage", "mediaReleve")
    if not compteurs and mode_releve is None and media_releve is None:
        return None
    for compteur in compteurs:
        for tag in ("ticActivee", "ticStandard"):
            text = _findtext(compteur, tag)
            if text and text.lower() == "true":
                return True
        if _find(compteur, "parametresTeleAcces") is not None:
            return True
    return _is_telereleve(mode_releve, _MODE_RELEVE_TELERELEVE_CODES) or _is_telereleve(
        media_releve, _MEDIA_RELEVE_TELERELEVE_CODES
    )


def _parse_point_payload(envelope) -> PDLEnedisDataResponse:
    """Map an SGE ``consulter-dtc`` SOAP envelope to ``PDLEnedisDataResponse``.

    Tolerant to missing sub-blocks: every section is optional so the same
    parser handles both the consent-given full response and the partial
    response returned without consent.
    """
    point = _find_point(envelope)
    if point is None:
        return PDLEnedisDataResponse()

    adresse = _parse_adresse_installation(point)
    return PDLEnedisDataResponse(
        marque_modele=_parse_type_comptage(point),
        puissance_souscrite=_parse_puissance_souscrite(point),
        tarif=_parse_segment(point),
        description=_build_description(adresse),
        est_communicant=_parse_communicant(point),
        adresse_installation=adresse,
    )
