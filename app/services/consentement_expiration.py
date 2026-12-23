"""End of validity of the data-collection consents (IS-2078).

A consent carrying an end date (GRDF: the holder chooses it, no maximum
duration) stops being usable once that date has passed. Once a day the worker:

- turns every ``active`` consent whose ``date_fin`` is behind today into
  ``expired`` and tells the signer and the holder, who may grant a new one
  (the expired row stays as history);
- reminds them once, ``CONSENTEMENT_EXPIRY_REMINDER_DAYS`` days before the
  end, then stamps the consent so the reminder never goes out twice.

Nothing is sent to the distributor: at GRDF an access right reaching its own
end date turns ``Obsolète`` by itself, which the daily rights sync mirrors;
the sync closes the right itself when GRDF does not, then declares it again
under a renewed consent (docs/grdf-droits-acces.md).
Collection stops at once on the IPPER side, a usable access right requiring
an ``active`` consent. Consents without end date (Enedis) are never touched.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.audit import ENTITY_CONSENTEMENT_COLLECTE, SYSTEM_ACTOR_IPPER
from app.constants.email import (
    BREVO_TEMPLATE_CONSENTEMENT_EXPIRATION_RAPPEL,
    BREVO_TEMPLATE_CONSENTEMENT_EXPIRE,
)
from app.core.constants import (
    CONSENTEMENT_EXPIRY_REMINDER_DAYS,
    FRONT_CONSENTEMENTS_PATH,
)
from app.core.settings import get_settings
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.email_queue_result import EmailQueueResultEnum
from app.models.consentement_collecte import ConsentementCollecte
from app.services.audit.helper import log_update_audit
from app.services.transactional_email import queue_transactional_email
from app.utils.date import format_date_fr


logger = logging.getLogger(__name__)

_ACTIVE = ConsentementCollecteStatutEnum.active.value
_EXPIRED = ConsentementCollecteStatutEnum.expired.value


@dataclass(frozen=True)
class _Echeance:
    """What an expiry email and its audit entry need, copied from the row
    before any commit."""

    consentement_id: UUID
    op_id: str
    op_nom: str
    provider: ConsentementProviderEnum
    date_fin: date
    destinataires: tuple[str, ...]


def _destinataires(consentement: ConsentementCollecte) -> tuple[str, ...]:
    """The signer, while their account is still active, and the contract
    holder; one address when both are the same."""
    signataire = consentement.granted_by
    candidats = [
        signataire.email if signataire is not None and signataire.is_active else None,
        consentement.titulaire_courriel,
    ]
    emails: dict[str, str] = {}
    for email in candidats:
        if email:
            emails.setdefault(email.strip().lower(), email.strip())
    return tuple(emails.values())


def _echeance(consentement: ConsentementCollecte) -> _Echeance:
    op = consentement.organisme_public
    return _Echeance(
        consentement_id=consentement.id,
        op_id=consentement.op_id,
        op_nom=op.nom if op is not None else consentement.op_id,
        provider=ConsentementProviderEnum(consentement.provider),
        date_fin=consentement.date_fin,
        destinataires=_destinataires(consentement),
    )


def _select_actifs():
    """Active consents carrying an end date, with what the emails read."""
    return (
        select(ConsentementCollecte)
        .options(
            selectinload(ConsentementCollecte.organisme_public),
            selectinload(ConsentementCollecte.granted_by),
        )
        .where(
            ConsentementCollecte.status == _ACTIVE,
            ConsentementCollecte.date_fin.is_not(None),
        )
        .order_by(ConsentementCollecte.date_fin, ConsentementCollecte.id)
    )


async def _envoyer(echeance: _Echeance, template_id: int, motif: str) -> int:
    """Queue one email per recipient; number of emails on their way."""
    params = {
        "op_nom": echeance.op_nom,
        "fournisseur": echeance.provider.label,
        "date_fin": format_date_fr(echeance.date_fin),
        "lien": (
            f"{get_settings().front_url}"
            f"{FRONT_CONSENTEMENTS_PATH.format(op_id=echeance.op_id)}"
        ),
    }
    envoyes = 0
    for to_email in echeance.destinataires:
        result = await queue_transactional_email(
            to_email=to_email,
            template_id=template_id,
            params=params,
            queueing_lock=(
                f"consentement-{motif}-{echeance.consentement_id}-{to_email.lower()}"
            ),
        )
        if result != EmailQueueResultEnum.failed:
            envoyes += 1
    return envoyes


async def expirer_consentements(db: AsyncSession, today: date | None = None) -> dict:
    """Turn the active consents whose end date has passed into ``expired``.

    The last day of validity is ``date_fin`` itself: a consent expires the
    day after. Each expiry is audited as a system action, like a revocation
    is audited for its user, and the signer and the holder are told once
    (a consent only expires once).
    """
    today = today or date.today()
    consentements = (
        (
            await db.execute(
                _select_actifs().where(ConsentementCollecte.date_fin < today)
            )
        )
        .scalars()
        .all()
    )
    echeances = [_echeance(consentement) for consentement in consentements]
    for consentement in consentements:
        consentement.status = _EXPIRED
    await db.commit()

    emails = 0
    for echeance in echeances:
        logger.info(
            "Consent %s (%s, OP %s) expired on %s",
            echeance.consentement_id,
            echeance.provider.value,
            echeance.op_id,
            echeance.date_fin,
        )
        await log_update_audit(
            entity_type=ENTITY_CONSENTEMENT_COLLECTE,
            entity_id=echeance.consentement_id,
            entity_name=f"{echeance.provider.label} — {echeance.op_nom}",
            old_values={"status": _ACTIVE},
            new_values={"status": _EXPIRED},
            op_id=echeance.op_id,
            op_name=echeance.op_nom,
            system_actor=SYSTEM_ACTOR_IPPER,
        )
        emails += await _envoyer(echeance, BREVO_TEMPLATE_CONSENTEMENT_EXPIRE, "expire")
    return {"expires": len(echeances), "emails": emails}


async def rappeler_echeances(db: AsyncSession, today: date | None = None) -> dict:
    """Remind once the consents ending within the reminder window.

    A consent is stamped as soon as one recipient accepted the email, so a
    partially failed send is not repeated to the others the next day; a
    fully failed one is left unstamped and tried again by the next run.
    """
    today = today or date.today()
    horizon = today + timedelta(days=CONSENTEMENT_EXPIRY_REMINDER_DAYS)
    consentements = (
        (
            await db.execute(
                _select_actifs().where(
                    ConsentementCollecte.date_fin >= today,
                    ConsentementCollecte.date_fin <= horizon,
                    ConsentementCollecte.expiry_reminder_sent_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    rappels = emails = 0
    for consentement in consentements:
        envoyes = await _envoyer(
            _echeance(consentement),
            BREVO_TEMPLATE_CONSENTEMENT_EXPIRATION_RAPPEL,
            "rappel",
        )
        if envoyes:
            consentement.expiry_reminder_sent_at = datetime.now(UTC)
            rappels += 1
            emails += envoyes
    await db.commit()
    return {"rappels": rappels, "emails": emails, "candidats": len(consentements)}


async def traiter_echeances(db: AsyncSession, today: date | None = None) -> dict:
    """Daily pass: expire what is over, then remind what ends soon."""
    today = today or date.today()
    expiration = await expirer_consentements(db, today)
    rappel = await rappeler_echeances(db, today)
    result = {"expiration": expiration, "rappel": rappel}
    logger.info("Consent expiry pass: %s", result)
    return result
