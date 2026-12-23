"""Proof document of a GRDF consent.

GRDF may ask, for any access right, the proof that the holder consented
(ADICT contract, art. 5.1.1 and annexe 2). The document is a PDF rendered on
demand from the frozen proof of the consent
(``consentement_collecte.preuve``, see ``app.services.consentement_preuve``)
and the consent text of the version the signer accepted. The live tables
(OP, user) are never read: what they hold today is not what was signed.

The only live read is the list of meters declared to GRDF after the
signature, taken from ``grdf_droit_acces``: they are not in the frozen proof
and are shown apart, with their declaration date.

No file is stored. Two generations of the same consent have the same content
but not necessarily the same bytes (generation date, PDF library version).

When GRDF opens a control on a right (``statut_controle_preuve`` =
``en_attente``), ``verifier_preuves`` sends the proof once, on its own. The CSM
only gets a mail when that did not work, when the deadline is near, or when
GRDF asks again for a proof already sent: one mail per reason and per control.
"""

import asyncio
from datetime import UTC, date, datetime, timedelta
import io
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from xhtml2pdf import pisa

from app.constants.consentement_grdf import (
    LIBELLES_CHAMPS_CONSENTEMENT,
    TEXTES_CONSENTEMENT_GRDF,
    TIERS_AUTORISE,
)
from app.constants.email import BREVO_TEMPLATE_GRDF_PREUVE_ALERTE
from app.constants.grdf import GRDF_ADICT_MAX_PREUVE_BYTES
from app.constants.user_export import EXPORT_TIMEZONE
from app.core.settings import get_email_settings, get_grdf_adict_settings
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.email_queue_result import EmailQueueResultEnum
from app.enums.grdf_preuve_alerte_motif import GrdfPreuveAlerteMotifEnum
from app.enums.grdf_statut_controle_preuve import GrdfStatutControlePreuveEnum
from app.exceptions.consentement import (
    ConsentementPreuveGenerationError,
    ConsentementPreuveNotFoundError,
)
from app.exceptions.grdf import (
    GrdfDroitAccesIntrouvableError,
    GrdfDroitAccesNonDeclareError,
    GrdfError,
)
from app.integrations.grdf.client import GrdfAdictClient
from app.integrations.grdf.model import PreuveFichier, StatutTraitement
from app.models.consentement_collecte import ConsentementCollecte
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.models.pdl import PDL
from app.services.transactional_email import queue_transactional_email


logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
PREUVE_FILENAME = "preuve.pdf"
DATE_FORMAT = "%d/%m/%Y"
HEURE_FORMAT = "%H:%M"

#: The CSM is warned when this many working days, or fewer, are left to send
#: a proof that is still not sent.
ALERTE_ECHEANCE_JOURS_OUVRES = 5

#: ``(PCE, postal code, declaration date)`` of a meter added after signature.
PceAjoute = tuple[str, str | None, datetime]

_env = Environment(
    loader=FileSystemLoader(TEMPLATES_DIR),
    autoescape=True,
    # A key missing from the context is a bug of the mapping, not an empty
    # field: fail instead of printing a proof with a hole.
    undefined=StrictUndefined,
)


def _format_date(value: str | None) -> str | None:
    """ISO date of the frozen proof -> ``DD/MM/YYYY``."""
    return date.fromisoformat(value).strftime(DATE_FORMAT) if value else None


def _paris(value: datetime) -> datetime:
    return value.astimezone(EXPORT_TIMEZONE)


def construire_contexte(
    preuve: dict[str, Any],
    pces_ajoutes: list[PceAjoute],
    generated_at: datetime,
) -> dict[str, Any]:
    """Template variables of a proof document, from the frozen proof only."""
    perimetre = preuve["perimetre"]
    accepte_le = _paris(datetime.fromisoformat(preuve["accepte_le"]))
    return {
        "titulaire": preuve["titulaire"],
        "tiers": TIERS_AUTORISE,
        "donnees": {
            "publiees": bool(perimetre.get("perim_donnees_publiees")),
            "informatives": bool(perimetre.get("perim_donnees_informatives")),
            "contractuelles": bool(perimetre.get("perim_donnees_contractuelles")),
            "techniques": bool(perimetre.get("perim_donnees_techniques")),
        },
        "periode": {
            "debut": _format_date(perimetre.get("perim_donnees_conso_debut")),
            "fin": _format_date(perimetre.get("perim_donnees_conso_fin")),
        },
        "pces": [
            {"numero": pce["pce"], "code_postal": pce["code_postal"]}
            for pce in preuve["pce"]
        ],
        "pces_ajoutes": [
            {
                "numero": pce,
                "code_postal": code_postal,
                "declare_le": _paris(declared_at).strftime(DATE_FORMAT),
            }
            for pce, code_postal, declared_at in pces_ajoutes
        ],
        "date_debut": _format_date(preuve["date_debut"]),
        "date_fin": _format_date(preuve["date_fin"]),
        "signataire": preuve["signataire"],
        "accepte_le_date": accepte_le.strftime(DATE_FORMAT),
        "accepte_le_heure": accepte_le.strftime(HEURE_FORMAT),
        "champs": [
            {
                "libelle": LIBELLES_CHAMPS_CONSENTEMENT.get(cle, cle),
                "coche": bool(coche),
            }
            for cle, coche in preuve["champs"].items()
        ],
        "ip": preuve["ip"],
        "user_agent": preuve["user_agent"],
        "texte_version": preuve["texte_consentement_version"],
        "genere_le": _paris(generated_at).strftime(f"{DATE_FORMAT} à {HEURE_FORMAT}"),
    }


def rendre_preuve_html(
    preuve: dict[str, Any],
    pces_ajoutes: list[PceAjoute],
    generated_at: datetime,
) -> str:
    """HTML of the proof document, with the text of the accepted version."""
    version = preuve["texte_consentement_version"]
    template_name = TEXTES_CONSENTEMENT_GRDF.get(version)
    if template_name is None:
        raise ConsentementPreuveGenerationError(
            f"Unknown GRDF consent text version: {version!r}"
        )
    return _env.get_template(template_name).render(
        construire_contexte(preuve, pces_ajoutes, generated_at)
    )


def rendre_preuve_pdf(
    preuve: dict[str, Any],
    pces_ajoutes: list[PceAjoute],
    generated_at: datetime,
) -> bytes:
    """PDF of the proof document. Synchronous and CPU-bound."""
    sortie = io.BytesIO()
    resultat = pisa.CreatePDF(
        rendre_preuve_html(preuve, pces_ajoutes, generated_at),
        dest=sortie,
        encoding="utf-8",
    )
    if resultat.err:
        raise ConsentementPreuveGenerationError(
            f"xhtml2pdf reported {resultat.err} error(s)"
        )
    pdf = sortie.getvalue()
    if len(pdf) > GRDF_ADICT_MAX_PREUVE_BYTES:
        raise ConsentementPreuveGenerationError(
            f"Proof of {len(pdf)} bytes over the GRDF limit "
            f"({GRDF_ADICT_MAX_PREUVE_BYTES} bytes)"
        )
    return pdf


async def lister_pces_ajoutes(
    db: AsyncSession, consentement: ConsentementCollecte
) -> list[PceAjoute]:
    """Meters declared to GRDF under this consent that are not in its frozen
    proof, with the date of their first accepted declaration.

    The comparison is made on the current ``PDL.pdl_identifier`` against the
    PCE numbers of the frozen proof, which does not carry the ``pdl_id``: a
    signed meter whose identifier is corrected after the signature is listed
    again as added once it has a declared right.
    """
    pces_signes = {pce["pce"] for pce in (consentement.preuve or {}).get("pce", [])}
    rows = await db.execute(
        select(
            PDL.pdl_identifier, GrdfDroitAcces.code_postal, GrdfDroitAcces.declared_at
        )
        .join(PDL, PDL.id == GrdfDroitAcces.pdl_id)
        .where(
            GrdfDroitAcces.consentement_id == consentement.id,
            GrdfDroitAcces.id_droit_acces.is_not(None),
            GrdfDroitAcces.declared_at.is_not(None),
        )
        .order_by(GrdfDroitAcces.declared_at, PDL.pdl_identifier)
    )
    ajoutes: dict[str, PceAjoute] = {}
    for pce, code_postal, declared_at in rows.all():
        if pce not in pces_signes and pce not in ajoutes:
            ajoutes[pce] = (pce, code_postal, declared_at)
    return list(ajoutes.values())


async def generer_preuve(db: AsyncSession, consentement: ConsentementCollecte) -> bytes:
    """PDF proof of a GRDF consent, rendered from its frozen proof."""
    if (
        consentement.provider != ConsentementProviderEnum.grdf.value
        or not consentement.preuve
    ):
        raise ConsentementPreuveNotFoundError(consentement_id=consentement.id)
    pces_ajoutes = await lister_pces_ajoutes(db, consentement)
    return await asyncio.to_thread(
        rendre_preuve_pdf, consentement.preuve, pces_ajoutes, datetime.now(UTC)
    )


async def transmettre_preuve(
    db: AsyncSession, client: GrdfAdictClient, droit: GrdfDroitAcces
) -> StatutTraitement:
    """Send to GRDF the proof of the consent behind one access right.

    The caller decides whether the right needs it (control opened, not sent
    yet). A GRDF refusal (proof not asked, format, size, unknown right)
    propagates and leaves the right untouched.

    A proof sent clears the alerts already mailed for the control: a failure
    is settled, and GRDF asking again after this transmission is news the CSM
    must get, also when a former transmission was already reported so.
    """
    if not droit.id_droit_acces:
        raise GrdfDroitAccesNonDeclareError(droit.id)
    consentement = await db.get(ConsentementCollecte, droit.consentement_id)
    if consentement is None:
        raise ConsentementPreuveNotFoundError(consentement_id=droit.consentement_id)

    pdf = await generer_preuve(db, consentement)
    statut = await client.transmettre_preuves(
        droit.id_droit_acces, [PreuveFichier(filename=PREUVE_FILENAME, content=pdf)]
    )
    droit.preuve_transmise_at = datetime.now(UTC)
    droit.preuve_alertes = None
    droit.last_code_statut = statut.code_statut_traitement
    droit.last_message = statut.message_retour_traitement
    await db.commit()
    return statut


def _paques(annee: int) -> date:
    """Easter Sunday (Gregorian computus, Meeus/Jones/Butcher)."""
    a, b, c = annee % 19, annee // 100, annee % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (a + 11 * h) // 319
    r = (2 * e + 2 * i - h + m - k + 32) % 7
    mois = (h - m + r + 90) // 25
    jour = (h - m + r + mois + 19) % 32
    return date(annee, mois, jour)


def jours_feries(annee: int) -> frozenset[date]:
    """Public holidays of metropolitan France for one year."""
    paques = _paques(annee)
    return frozenset(
        {
            date(annee, 1, 1),
            paques + timedelta(days=1),  # Easter Monday
            date(annee, 5, 1),
            date(annee, 5, 8),
            paques + timedelta(days=39),  # Ascension
            paques + timedelta(days=50),  # Whit Monday
            date(annee, 7, 14),
            date(annee, 8, 15),
            date(annee, 11, 1),
            date(annee, 11, 11),
            date(annee, 12, 25),
        }
    )


def _est_ouvre(jour: date) -> bool:
    return jour.weekday() < 5 and jour not in jours_feries(jour.year)


def jours_ouvres_restants(date_limite: date, today: date) -> int:
    """Working days (Monday to Friday, French public holidays excluded) left
    after ``today`` up to and including ``date_limite``. Once the deadline is
    passed, minus the working days gone since: 0 while only weekends and
    public holidays went by, so the sign alone does not tell a passed
    deadline (compare the dates)."""
    debut, fin = sorted((today, date_limite))
    nombre = sum(
        _est_ouvre(debut + timedelta(days=n)) for n in range(1, (fin - debut).days + 1)
    )
    return nombre if date_limite >= today else -nombre


async def alerter_preuve(
    droit: GrdfDroitAcces, motif: GrdfPreuveAlerteMotifEnum, detail: str
) -> bool:
    """Warn the CSM once per reason and per control; True if a mail was queued.

    The reasons already sent are kept on the right (``preuve_alertes``, to be
    committed by the caller) and cleared when GRDF closes the control or a
    proof is sent. A mail that could not be queued is not recorded: the next
    run tries again. The queueing lock drops a second mail of the same reason
    while the first still waits in the queue.
    """
    deja = droit.preuve_alertes or {}
    if motif.value in deja:
        return False
    echeance = droit.date_limite_transmission_preuve
    pdl = droit.pdl
    resultat = await queue_transactional_email(
        to_email=get_email_settings().csm_email_address,
        template_id=BREVO_TEMPLATE_GRDF_PREUVE_ALERTE,
        params={
            "op": pdl.op.nom if pdl and pdl.op else "",
            "pce": pdl.pdl_identifier if pdl else "",
            "echeance": echeance.strftime(DATE_FORMAT) if echeance else "",
            "motif": detail,
        },
        queueing_lock=f"grdf-preuve-alerte-{droit.id}-{motif.value}",
    )
    if resultat == EmailQueueResultEnum.failed:
        return False
    # A new dict: an in-place change of a JSONB value is not tracked.
    droit.preuve_alertes = {**deja, motif.value: datetime.now(UTC).isoformat()}
    return True


def _detail_echeance(
    restants: int, *, depassee: bool, deja_transmise: bool = False
) -> str:
    constat = (
        "GRDF attend toujours une preuve pour ce droit"
        if deja_transmise
        else "La preuve n'est pas transmise"
    )
    if depassee:
        return f"{constat} et l'échéance est dépassée."
    return f"{constat} et il reste {restants} jour(s) ouvré(s) avant l'échéance."


async def _alerter_echeance(
    droit: GrdfDroitAcces, today: date, *, deja_transmise: bool = False
) -> bool:
    """Warn the CSM when GRDF's deadline is near or passed while the control
    is still open; True if a mail was queued. GRDF suspends or deletes a
    right left without proof at the deadline, whether or not a proof was sent
    before."""
    echeance = droit.date_limite_transmission_preuve
    if echeance is None:
        return False
    restants = jours_ouvres_restants(echeance, today)
    if restants > ALERTE_ECHEANCE_JOURS_OUVRES:
        return False
    return await alerter_preuve(
        droit,
        GrdfPreuveAlerteMotifEnum.echeance,
        _detail_echeance(
            restants, depassee=today > echeance, deja_transmise=deja_transmise
        ),
    )


async def verifier_preuves(
    db: AsyncSession, client: GrdfAdictClient, *, today: date | None = None
) -> dict:
    """Send the proof of every access right GRDF controls, and warn the CSM
    about those it could not settle.

    A proof is sent once: a right whose proof was already sent and that GRDF
    still (or again) holds in ``en_attente`` at a later sync is not sent
    again, the CSM is warned and decides. The deadline alert goes out for
    every control still open, proof sent before or not. A failure on one
    right does not stop the others; it is tried again on the next run.

    Each right is committed on its own: a mail is queued outside of this
    transaction, so the alerts recorded for a right must not be lost with a
    later one that fails, or the retry would mail them again.
    """
    today = today or datetime.now(EXPORT_TIMEZONE).date()
    droits = (
        (
            await db.execute(
                select(GrdfDroitAcces)
                .options(joinedload(GrdfDroitAcces.pdl).joinedload(PDL.op))
                .where(
                    GrdfDroitAcces.statut_controle_preuve
                    == GrdfStatutControlePreuveEnum.en_attente.value,
                    GrdfDroitAcces.id_droit_acces.is_not(None),
                )
                .order_by(GrdfDroitAcces.date_limite_transmission_preuve)
            )
        )
        .scalars()
        .all()
    )
    transmises = echecs = alertes = 0
    for droit in droits:
        if droit.preuve_transmise_at is not None:
            if not droit.synced_at or droit.synced_at <= droit.preuve_transmise_at:
                # GRDF's state was not mirrored since the proof was sent:
                # ``en_attente`` is the state from before it, not a new ask.
                continue
            alertes += await alerter_preuve(
                droit,
                GrdfPreuveAlerteMotifEnum.controle_rouvert,
                "GRDF attend toujours une preuve pour ce droit, alors qu'elle a "
                "déjà été transmise le "
                f"{_paris(droit.preuve_transmise_at).strftime(DATE_FORMAT)}. "
                "Elle n'est pas renvoyée automatiquement.",
            )
            # The deadline still runs on a control GRDF holds open.
            alertes += await _alerter_echeance(droit, today, deja_transmise=True)
            await db.commit()
            continue
        try:
            await transmettre_preuve(db, client, droit)
        except (
            GrdfError,
            ConsentementPreuveNotFoundError,
            ConsentementPreuveGenerationError,
        ) as exc:
            echecs += 1
            logger.warning(
                "GRDF proof of access right %s not sent: %s", droit.id_droit_acces, exc
            )
            alertes += await alerter_preuve(
                droit,
                GrdfPreuveAlerteMotifEnum.echec,
                f"La transmission automatique de la preuve a échoué : {exc}",
            )
        else:
            transmises += 1
            continue
        alertes += await _alerter_echeance(droit, today)
        await db.commit()
    result = {
        "status": "checked",
        "en_attente": len(droits),
        "transmises": transmises,
        "echecs": echecs,
        "alertes": alertes,
    }
    logger.info("GRDF proofs check: %s", result)
    return result


async def get_droit_transmissible(db: AsyncSession, droit_id: UUID) -> GrdfDroitAcces:
    """Access right whose proof can be sent to GRDF: it exists and GRDF knows
    it. A declaration that did not go through leaves a row without
    ``id_droit_acces``, which GRDF cannot be sent a proof for."""
    droit = await db.get(GrdfDroitAcces, droit_id)
    if droit is None:
        raise GrdfDroitAccesIntrouvableError(droit_id)
    if not droit.id_droit_acces:
        raise GrdfDroitAccesNonDeclareError(droit_id)
    return droit


async def transmettre_preuve_admin(session: AsyncSession, droit_id: str) -> dict:
    """Send now the proof of one access right (``transmettre_grdf_preuve``
    admin task), whether or not it was already sent: this is the way to send
    a proof again."""
    from app.integrations.grdf.factory import get_grdf_adict_client

    if not get_grdf_adict_settings().sync_enabled:
        logger.info("GRDF proof of access right %s not sent: sync disabled", droit_id)
        return {"status": "skipped_sync_disabled"}
    droit = await get_droit_transmissible(session, UUID(droit_id))
    async with get_grdf_adict_client() as client:
        statut = await transmettre_preuve(session, client, droit)
    return {
        "status": "transmise",
        "droit_id": droit_id,
        "code_statut": statut.code_statut_traitement,
        "message": statut.message_retour_traitement,
    }
