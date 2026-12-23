"""Periodic recap email for processed access requests.

Accepting or refusing a demande d'accès no longer sends an immediate email:
the decision is queued (``demande_acces.notified_at IS NULL``) and this task
sends a single digest email per user, listing every decision taken since the
last recap (assigned role for acceptances, reason for refusals).

Scheduling: Procrastinate evaluates periodic crons in UTC (croniter over
``time.time()``) with no timezone support, so a fixed-UTC cron would drift by
one hour across DST changes. The cron therefore fires hourly and the task
itself checks whether the current Europe/Paris local hour is one of the
configured send slots (``EmailSettings.demande_acces_recap_hours``), which
keeps the slots stable in local time all year round.

Failure handling: a user whose Brevo send fails is simply not marked as
notified, so the next slot retries the same batch naturally (self-healing,
no Procrastinate retry needed).
"""

from collections import defaultdict
from datetime import UTC, datetime
import logging
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.constants.email import BREVO_TEMPLATE_DEMANDE_ACCES_RECAP
from app.core.settings import get_email_settings, get_settings
from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.enums.role import RoleEnum
from app.models.demande_acces import DemandeAcces
from app.utils.brevo_email import get_brevo_email_service
from app.worker.app import procrastinate_app
from app.worker.session import require_session_factory
from app.worker.tasks.email_task import EMAIL_QUEUE


logger = logging.getLogger(__name__)

DEMANDE_ACCES_RECAP_LOCK = "demande-acces-recap"

PARIS_TZ = ZoneInfo("Europe/Paris")

# Human-readable labels shown in the recap email for accepted requests
# (mirrors the role wording used by the frontend).
ROLE_LABELS: dict[str, str] = {
    RoleEnum.reader.value: "Lecteur",
    RoleEnum.editor.value: "Éditeur",
    RoleEnum.editor_sites_pdl.value: "Éditeur Sites + PDL",
    RoleEnum.editor_eclairage_pdl.value: "Éditeur Éclairage public + PDL",
    RoleEnum.editor_vehicules.value: "Éditeur Véhicules",
    RoleEnum.editor_sites_pdl_eclairage.value: "Éditeur Sites + PDL + Éclairage",
    RoleEnum.editor_sites_pdl_vehicules.value: "Éditeur Sites + PDL + Véhicules",
    RoleEnum.admin.value: "Administrateur",
    RoleEnum.ipper_editor.value: "Éditeur IPPER",
    RoleEnum.ipper_admin.value: "Administrateur IPPER",
}


def _recap_hours() -> set[int]:
    """Parse the configured Europe/Paris send-slot hours."""
    raw = get_email_settings().demande_acces_recap_hours
    return {int(part) for part in raw.split(",") if part.strip()}


def _demande_to_recap_item(demande: DemandeAcces) -> dict:
    """Build one row of the template's ``params.reponses`` list."""
    accepted = demande.status == DemandeAccesStatusEnum.accepted
    role = demande.assigned_role or ""
    return {
        "op_nom": demande.organisme_public.nom if demande.organisme_public else "",
        "decision": "acceptee" if accepted else "refusee",
        "role": ROLE_LABELS.get(role, role) if accepted else "",
        "motif": (demande.refusal_reason or "") if not accepted else "",
    }


@procrastinate_app.periodic(cron="0 * * * *", queueing_lock=DEMANDE_ACCES_RECAP_LOCK)
@procrastinate_app.task(queue=EMAIL_QUEUE)
async def send_demande_acces_recap(*, timestamp: int) -> dict:
    """Send one digest email per user with their unnotified decisions.

    ``timestamp`` is injected by the Procrastinate periodic scheduler.
    """
    local_hour = datetime.fromtimestamp(timestamp, tz=UTC).astimezone(PARIS_TZ).hour
    if local_hour not in _recap_hours():
        return {"skipped": "off_schedule", "local_hour": local_hour}

    # A disabled service (empty BREVO_API_KEY) is a benign no-op: decisions
    # stay unnotified and will be sent once the key is configured.
    if not get_email_settings().brevo_api_key:
        logger.info("Skipping demande acces recap: Brevo disabled (no BREVO_API_KEY)")
        return {"skipped": "brevo_disabled"}

    session_factory = require_session_factory()
    service = get_brevo_email_service()
    login_url = f"{get_settings().front_url}/login"
    users_notified = 0
    demandes_marked = 0

    async with session_factory() as session:
        stmt = (
            select(DemandeAcces)
            .options(
                selectinload(DemandeAcces.user),
                selectinload(DemandeAcces.organisme_public),
            )
            .where(
                DemandeAcces.status.in_(
                    [DemandeAccesStatusEnum.accepted, DemandeAccesStatusEnum.refused]
                ),
                DemandeAcces.notified_at.is_(None),
            )
            .order_by(DemandeAcces.processed_at)
        )
        demandes = (await session.execute(stmt)).scalars().all()

        by_user: dict[UUID, list[DemandeAcces]] = defaultdict(list)
        for demande in demandes:
            by_user[demande.user_id].append(demande)

        for user_id, user_demandes in by_user.items():
            user = user_demandes[0].user
            if user is None or not user.email:
                logger.warning(
                    "Skipping demande acces recap for user %s: no email address",
                    user_id,
                )
                continue

            params = {
                "prenom": user.prenom or "",
                "reponses": [_demande_to_recap_item(d) for d in user_demandes],
                "login_url": login_url,
            }
            sent = await service.send_template(
                to_email=user.email,
                template_id=BREVO_TEMPLATE_DEMANDE_ACCES_RECAP,
                params=params,
            )
            if not sent:
                # Not marked as notified: the next slot retries this batch.
                logger.warning(
                    "Demande acces recap send failed for user %s (%d decisions)",
                    user_id,
                    len(user_demandes),
                )
                continue

            now = datetime.now(UTC)
            for demande in user_demandes:
                demande.notified_at = now
            await session.commit()
            users_notified += 1
            demandes_marked += len(user_demandes)

    logger.info(
        "Demande acces recap finished: %d user(s) notified, %d decision(s) marked",
        users_notified,
        demandes_marked,
    )
    return {"users_notified": users_notified, "demandes_marked": demandes_marked}
