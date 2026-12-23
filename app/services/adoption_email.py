"""Adoption emails: first action (J+5), inventory (J+14) and inactivity reminder.

Three Brevo templates nudge the site editors (OP administrators included) who
do not act or no longer log in. Each one goes once per user in the life of the account; the send history
(``user_email_envoi``) is what prevents a second send.

Rules shared by the three emails:

- recipients are active accounts (``is_active``, not pending) holding one of
  ``SITE_EDITOR_ROLES`` on at least one OP, the role being read at send time;
- everything is computed per user, from the actions of the account itself:
  the rows of ``audit_activity`` carried by the user, whatever the channel,
  whose action is one of ``USER_ACTIONS`` on a site, a building or a PDL. A
  login is not an action;
- delays are counted in Europe/Paris calendar days (J0 = the day the account
  was created);
- the sweep runs on a weekday morning slot only (``is_send_slot``), so nothing
  leaves on a Friday afternoon or during the weekend and the Monday run
  catches up, the conditions being evaluated at send time.

No email is retroactive. Each one has a due day (account creation + 5 or 14
days, last front login + 60 days) and is only sent during the ``CATCHUP_DAYS``
following it: long enough to absorb a weekend or an outage of the worker,
short enough that a "J+14" email cannot leave months later, and that the
accounts already inactive for long when the feature goes live (reminded by a
manual campaign) are left alone. An account past the window of the inactivity
email only becomes eligible again by logging in, then staying away 60 days.

Every email has a second bound, the go-live day
(``ADOPTION_EMAIL_START_DATE``). An account created before it never receives
the first-action and inventory emails: the window alone would serve the
accounts created in the two or three weeks before the go-live. The inactivity
email only leaves when its due day is the go-live day or after: an account
that was already inactive for 60 days at go-live never receives it, the window
alone would serve those that crossed the threshold in the week before, already
reminded by the manual campaign. Without a go-live day no email is sent.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import logging
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Select, and_, distinct, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ENTITY_SITE, INVENTORY_ENTITIES, USER_ACTIONS
from app.constants.email import (
    BREVO_TEMPLATE_INVENTAIRE_J14,
    BREVO_TEMPLATE_PREMIERE_ACTION_J5,
    BREVO_TEMPLATE_RELANCE_INACTIVITE,
)
from app.core.settings import (
    AdoptionEmailSettings,
    get_adoption_email_settings,
    get_email_settings,
    get_settings,
)
from app.enums.role import SITE_EDITOR_ROLES
from app.models.audit.activity import AuditActivity
from app.models.session import SessionUser
from app.models.site import Site
from app.models.user import User
from app.models.user_email_envoi import UserEmailEnvoi
from app.models.user_role import UserRole
from app.utils.brevo_email import BrevoEmailService, get_brevo_email_service


logger = logging.getLogger(__name__)

PARIS_TZ = ZoneInfo("Europe/Paris")

# Procrastinate lock shared by the daily sweep and the admin on-demand run:
# two sweeps never overlap, so a user cannot be served twice.
ADOPTION_EMAIL_LOCK = "adoption-emails"

# Days after its due day during which an email can still leave (see the module
# docstring).
CATCHUP_DAYS = 7

# Strict thresholds of the inventory email: under half of the sites of an OP
# verified, or under a tenth of the sites of the perimeter touched by the user.
SEUIL_SITES_VERIFIES_DIVISEUR = 2
SEUIL_SITES_MODIFIES_DIVISEUR = 10

# Reported instead of the counters for the emails that need a go-live day.
SKIPPED_NO_START_DATE = "no_start_date"

_FRIDAY = 4
_EDITOR_ROLE_VALUES = [role.value for role in SITE_EDITOR_ROLES]


def is_send_slot(now: datetime, send_hour: int) -> bool:
    """Whether ``now`` falls in the daily slot: Monday to Friday, at the
    configured Europe/Paris hour."""
    local = now.astimezone(PARIS_TZ)
    return local.weekday() <= _FRIDAY and local.hour == send_hour


def _paris_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=PARIS_TZ)


def _due_before(now: datetime, days: int) -> datetime:
    """Upper bound (exclusive) of the instants that are at least ``days``
    Europe/Paris calendar days old."""
    today = now.astimezone(PARIS_TZ).date()
    return _paris_midnight(today - timedelta(days=days - 1))


def _editor_op_ids(user_id):
    """OPs on which ``user_id`` holds a site editor role (inherited included)."""
    return select(UserRole.op_id).where(
        UserRole.user_id == user_id, UserRole.role.in_(_EDITOR_ROLE_VALUES)
    )


def _user_action():
    """An inventory action carried by the outer ``User`` row."""
    return and_(
        AuditActivity.user_id == User.id,
        AuditActivity.action.in_(USER_ACTIONS),
        AuditActivity.entity_type.in_(INVENTORY_ENTITIES),
    )


def _recipients(template_id: int) -> Select:
    """Active site editors who never received ``template_id``."""
    return (
        select(User)
        .where(
            User.is_active.is_(True),
            User.is_pending.is_(False),
            exists(_editor_op_ids(User.id)),
            ~exists().where(
                UserEmailEnvoi.user_id == User.id,
                UserEmailEnvoi.template_id == template_id,
            ),
        )
        .order_by(User.created_at, User.id)
    )


def _due_in_window(reference, now: datetime, days: int) -> tuple[object, ...]:
    """``reference`` (an instant: account creation, last login) is at least
    ``days`` days old and still inside the catch-up window."""
    return (
        reference < _due_before(now, days),
        reference >= _due_before(now, days + CATCHUP_DAYS),
    )


def _created_since_go_live(start_date: date):
    """The account was created on the go-live day or after."""
    return User.created_at >= _paris_midnight(start_date)


def _due_since_go_live(reference, start_date: date, days: int):
    """The due day of ``reference`` (``days`` days after it) is the go-live day
    or after."""
    return reference >= _paris_midnight(start_date - timedelta(days=days))


def select_premiere_action(
    now: datetime, settings: AdoptionEmailSettings, start_date: date
) -> Select:
    """Recipients of the first-action email: no action at all since the account
    exists."""
    return _recipients(BREVO_TEMPLATE_PREMIERE_ACTION_J5).where(
        _created_since_go_live(start_date),
        *_due_in_window(
            User.created_at, now, settings.adoption_email_premiere_action_days
        ),
        ~exists().where(_user_action()),
    )


def select_inventaire(
    now: datetime, settings: AdoptionEmailSettings, start_date: date
) -> Select:
    """Recipients of the inventory email.

    Sent when one of the editor OPs of the user has under half of its sites
    verified (whoever verified them), or when the user touched under a tenth
    of the sites of the perimeter (all the editor OPs together). A site is
    touched when an action of the user targets it or one of its buildings or
    PDL links (the audit row is parented to the site); a site touched ten
    times counts once. An empty perimeter is an inventory to build: the email
    is sent.
    """
    sites_op = select(func.count(Site.id)).where(Site.op_id == UserRole.op_id)
    op_sous_le_seuil = exists().where(
        UserRole.user_id == User.id,
        UserRole.role.in_(_EDITOR_ROLE_VALUES),
        sites_op.where(Site.est_verifie.is_(True)).scalar_subquery()
        * SEUIL_SITES_VERIFIES_DIVISEUR
        < sites_op.scalar_subquery(),
    )

    dans_le_perimetre = Site.op_id.in_(_editor_op_ids(User.id))
    sites_perimetre = (
        select(func.count(Site.id)).where(dans_le_perimetre).scalar_subquery()
    )
    touche_le_site = or_(
        and_(
            AuditActivity.entity_type == ENTITY_SITE,
            AuditActivity.entity_id == Site.id,
        ),
        and_(
            AuditActivity.parent_entity_type == ENTITY_SITE,
            AuditActivity.parent_entity_id == Site.id,
        ),
    )
    sites_modifies = (
        select(func.count(distinct(Site.id)))
        .where(dans_le_perimetre, exists().where(_user_action(), touche_le_site))
        .scalar_subquery()
    )

    return _recipients(BREVO_TEMPLATE_INVENTAIRE_J14).where(
        _created_since_go_live(start_date),
        *_due_in_window(User.created_at, now, settings.adoption_email_inventaire_days),
        or_(
            op_sous_le_seuil,
            sites_modifies * SEUIL_SITES_MODIFIES_DIVISEUR < sites_perimetre,
            sites_perimetre == 0,
        ),
    )


def select_inactivite(
    now: datetime, settings: AdoptionEmailSettings, start_date: date
) -> Select:
    """Recipients of the inactivity email: last front login 60 days old, the
    threshold being crossed within the catch-up window and not before the
    go-live day (not retroactive).

    The last login is the latest session, the value the back-office shows:
    a session is only created by a ProConnect or magic link login, never by a
    token refresh, a partner key or an MCP access. An account that never
    logged in counts from its creation. Accounts that have not accepted the
    terms of use are left out.
    """
    derniere_connexion = (
        select(func.max(SessionUser.issued_at))
        .where(SessionUser.user_id == User.id)
        .scalar_subquery()
    )
    reference = func.coalesce(derniere_connexion, User.created_at)
    return _recipients(BREVO_TEMPLATE_RELANCE_INACTIVITE).where(
        User.cgu_accepted_at.is_not(None),
        _due_since_go_live(
            reference, start_date, settings.adoption_email_inactivite_days
        ),
        *_due_in_window(reference, now, settings.adoption_email_inactivite_days),
    )


@dataclass(frozen=True)
class _Recipient:
    user_id: UUID
    email: str
    prenom: str


async def _send_template_once(
    db: AsyncSession,
    service: BrevoEmailService,
    *,
    template_id: int,
    stmt: Select,
    login_url: str,
) -> dict[str, int]:
    """Send ``template_id`` to every user of ``stmt`` and record each send."""
    # Plain values are read before the loop: every send commits the session.
    recipients = [
        _Recipient(user_id=user.id, email=user.email, prenom=user.prenom or "")
        for user in (await db.scalars(stmt)).all()
    ]
    sent = 0
    failed = 0
    for recipient in recipients:
        accepted = await service.send_template(
            to_email=recipient.email,
            template_id=template_id,
            params={"prenom": recipient.prenom, "login_url": login_url},
        )
        if not accepted:
            # No history row: the next run retries this user.
            logger.warning(
                "Adoption email (template %s) send failed for user %s",
                template_id,
                recipient.user_id,
            )
            failed += 1
            continue
        await db.execute(
            pg_insert(UserEmailEnvoi)
            .values(
                user_id=recipient.user_id,
                template_id=template_id,
                sent_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(
                index_elements=[UserEmailEnvoi.user_id, UserEmailEnvoi.template_id]
            )
        )
        await db.commit()
        sent += 1
    return {"sent": sent, "failed": failed}


async def send_adoption_emails(
    db: AsyncSession,
    service: BrevoEmailService,
    *,
    now: datetime,
    settings: AdoptionEmailSettings,
    login_url: str,
) -> dict[str, dict]:
    """Run the three eligibility queries and send what is due.

    Returns the number of emails sent and failed per email. A failed send is
    not recorded, so the user stays eligible for the next run. Without a
    go-live day, the three emails are skipped and reported as such.
    """
    start_date = settings.adoption_email_start_date
    if start_date is None:
        logger.warning(
            "Adoption emails: ADOPTION_EMAIL_START_DATE is not set, no email is sent"
        )
    emails: tuple[tuple[str, int, Select | None], ...] = (
        (
            "premiere_action",
            BREVO_TEMPLATE_PREMIERE_ACTION_J5,
            select_premiere_action(now, settings, start_date) if start_date else None,
        ),
        (
            "inventaire",
            BREVO_TEMPLATE_INVENTAIRE_J14,
            select_inventaire(now, settings, start_date) if start_date else None,
        ),
        (
            "inactivite",
            BREVO_TEMPLATE_RELANCE_INACTIVITE,
            select_inactivite(now, settings, start_date) if start_date else None,
        ),
    )
    result: dict[str, dict] = {}
    for key, template_id, stmt in emails:
        if stmt is None:
            result[key] = {"skipped": SKIPPED_NO_START_DATE}
            continue
        result[key] = await _send_template_once(
            db, service, template_id=template_id, stmt=stmt, login_url=login_url
        )
    return result


async def run_adoption_emails(db: AsyncSession, *, now: datetime | None = None) -> dict:
    """Run one sweep with the configuration of the environment.

    Entry point shared by the daily task, which calls it on its send slot, and
    by the admin on-demand run, which has no slot: every other rule applies
    the same way. ``now`` defaults to the current instant.

    A disabled Brevo service (empty ``BREVO_API_KEY``) is a benign no-op:
    nothing is recorded, the emails leave once the key is configured.
    """
    if not get_email_settings().brevo_api_key:
        logger.info("Skipping adoption emails: Brevo disabled (no BREVO_API_KEY)")
        return {"skipped": "brevo_disabled"}

    result = await send_adoption_emails(
        db,
        get_brevo_email_service(),
        now=now or datetime.now(UTC),
        settings=get_adoption_email_settings(),
        login_url=f"{get_settings().front_url}/login",
    )
    logger.info("Adoption emails finished: %s", result)
    return result
