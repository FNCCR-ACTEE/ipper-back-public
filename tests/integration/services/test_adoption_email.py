"""Integration tests for the adoption emails (IS-2226).

Runs the real eligibility queries and the send loop against a real
``AsyncSession``; only the Brevo service is mocked. The scenario numbers are
those of the ticket ("Cas de tests automatisés").

Other tests leave accounts in the shared database, so every assertion reads
the recipients among the accounts the test created, never a global count.
"""

from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock, MagicMock
import uuid

import pytest
from sqlalchemy import insert, select

from app.constants.audit import (
    ACTION_CREATE,
    ACTION_DELETE,
    ACTION_LINK,
    ACTION_LOGIN,
    ACTION_STATUS_CHANGE,
    ACTION_UNLINK,
    ACTION_UPDATE,
    ENTITY_BATIMENT,
    ENTITY_PDL,
    ENTITY_SITE,
    ENTITY_USER,
)
from app.constants.email import (
    BREVO_TEMPLATE_INVENTAIRE_J14,
    BREVO_TEMPLATE_PREMIERE_ACTION_J5,
    BREVO_TEMPLATE_RELANCE_INACTIVITE,
)
from app.core.settings import AdoptionEmailSettings
from app.enums.audit_source import AuditSourceEnum
from app.enums.role import RoleEnum
from app.models.audit.activity import AuditActivity
from app.models.session import SessionUser
from app.models.site import Site
from app.models.user_email_envoi import UserEmailEnvoi
from app.services.adoption_email import (
    CATCHUP_DAYS,
    PARIS_TZ,
    SKIPPED_NO_START_DATE,
    send_adoption_emails,
)

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory
from tests.factory.user_role import UserRoleFactory


NOW = datetime.now(UTC)
TODAY = NOW.astimezone(PARIS_TZ).date()
LOGIN_URL = "https://ipper.test/login"
# Go-live day of the default settings: old enough for every account a test
# creates inside the catch-up windows.
START_DATE = TODAY - timedelta(days=30)


def _days_ago(days: int) -> datetime:
    """Noon (Europe/Paris) of the day ``days`` calendar days before today."""
    return datetime.combine(
        TODAY - timedelta(days=days), time(12), tzinfo=PARIS_TZ
    ).astimezone(UTC)


def _settings(**overrides) -> AdoptionEmailSettings:
    values = {
        "adoption_email_start_date": START_DATE,
        "adoption_email_send_hour": 9,
        "adoption_email_premiere_action_days": 5,
        "adoption_email_inventaire_days": 14,
        "adoption_email_inactivite_days": 60,
    }
    values.update(overrides)
    return AdoptionEmailSettings(**values)


def _service(accept: bool = True):
    service = MagicMock()
    service.send_template = AsyncMock(return_value=accept)
    return service


async def _run(session, service=None, **overrides):
    service = service or _service()
    result = await send_adoption_emails(
        session,
        service,
        now=NOW,
        settings=_settings(**overrides),
        login_url=LOGIN_URL,
    )
    return service, result


def _recipients(service, template_id: int) -> set[str]:
    return {
        call.kwargs["to_email"]
        for call in service.send_template.await_args_list
        if call.kwargs["template_id"] == template_id
    }


async def _user(
    session,
    *,
    age_days: int,
    op=None,
    role: RoleEnum = RoleEnum.editor,
    active: bool = True,
    cgu: bool = True,
    last_login_days: int | None = None,
):
    """An account created ``age_days`` days ago with ``role`` on ``op``."""
    created_at = _days_ago(age_days)
    user = await UserFactory.create(
        session,
        prenom="Alice",
        is_active=active,
        is_pending=False,
        cgu_accepted_at=created_at if cgu else None,
        created_at=created_at,
    )
    if op is None:
        op = await OrganismePublicFactory.create(session)
    await UserRoleFactory.create(session, user=user, organisme_public=op, role=role)
    if last_login_days is not None:
        await _login(session, user, last_login_days)
    return user


async def _login(session, user, days_ago: int) -> None:
    issued_at = _days_ago(days_ago)
    session.add(
        SessionUser(
            user_id=user.id,
            app_token="token",
            issued_at=issued_at,
            expires_at=issued_at + timedelta(hours=1),
            is_active=False,
        )
    )
    await session.commit()


async def _sites(session, op, total: int, verified: int = 0) -> list[uuid.UUID]:
    """``total`` sites on ``op``, the first ``verified`` ones verified."""
    if total == 0:
        return []
    rows = await session.execute(
        insert(Site).returning(Site.id),
        [
            {"op_id": op.id, "nom": f"Site {index}", "est_verifie": index < verified}
            for index in range(total)
        ],
    )
    site_ids = list(rows.scalars().all())
    await session.commit()
    return site_ids


async def _action(
    session,
    user,
    *,
    action: str = ACTION_UPDATE,
    entity_type: str = ENTITY_SITE,
    site_id: uuid.UUID | None = None,
    source: AuditSourceEnum = AuditSourceEnum.ui,
) -> None:
    """One audit row carried by ``user``: on the site itself, or on a building
    or a PDL parented to it."""
    on_site = entity_type == ENTITY_SITE
    session.add(
        AuditActivity(
            user_id=user.id,
            source=source.value,
            action=action,
            entity_type=entity_type,
            entity_id=(site_id if on_site and site_id else uuid.uuid4()),
            description="test",
            parent_entity_type=None if on_site or site_id is None else ENTITY_SITE,
            parent_entity_id=None if on_site else site_id,
        )
    )
    await session.commit()


async def _already_sent(session, user, template_id: int) -> None:
    session.add(UserEmailEnvoi(user_id=user.id, template_id=template_id))
    await session.commit()


async def _history(session, user) -> set[int]:
    rows = await session.execute(
        select(UserEmailEnvoi.template_id).where(UserEmailEnvoi.user_id == user.id)
    )
    return set(rows.scalars().all())


class TestPremiereAction:
    """Mail 1 — template 36."""

    @pytest.mark.parametrize(
        "role",
        [
            RoleEnum.editor,  # 1.1
            RoleEnum.editor_sites_pdl,  # 1.2
            RoleEnum.admin,
            RoleEnum.editor_sites_pdl_eclairage,
            RoleEnum.editor_sites_pdl_vehicules,
        ],
    )
    async def test_site_editor_without_action_receives_it_at_j5(
        self, integration_db_session, role
    ):
        """GIVEN a site editor whose account is 5 days old, with no action
        WHEN the sweep runs
        THEN the email leaves with the first name and the login link, and the
             send is recorded
        """
        session = integration_db_session
        user = await _user(session, age_days=5, role=role)

        service, _ = await _run(session)

        assert user.email in _recipients(service, BREVO_TEMPLATE_PREMIERE_ACTION_J5)
        call = next(
            call
            for call in service.send_template.await_args_list
            if call.kwargs["to_email"] == user.email
            and call.kwargs["template_id"] == BREVO_TEMPLATE_PREMIERE_ACTION_J5
        )
        assert call.kwargs["params"] == {"prenom": "Alice", "login_url": LOGIN_URL}
        assert BREVO_TEMPLATE_PREMIERE_ACTION_J5 in await _history(session, user)

    @pytest.mark.parametrize(
        "role",
        [
            RoleEnum.reader,  # 1.3
            RoleEnum.editor_eclairage_pdl,
            RoleEnum.editor_vehicules,
        ],
    )
    async def test_other_roles_receive_nothing(self, integration_db_session, role):
        """GIVEN an account without site editor role, 5 days old, no action
        WHEN the sweep runs
        THEN no adoption email is sent to it
        """
        session = integration_db_session
        user = await _user(session, age_days=5, role=role, last_login_days=None)

        service, _ = await _run(session)

        assert all(
            call.kwargs["to_email"] != user.email
            for call in service.send_template.await_args_list
        )

    @pytest.mark.parametrize(
        ("action", "entity_type"),
        [
            (ACTION_STATUS_CHANGE, ENTITY_SITE),
            (ACTION_UPDATE, ENTITY_BATIMENT),
            (ACTION_CREATE, ENTITY_SITE),
            (ACTION_DELETE, ENTITY_BATIMENT),
            (ACTION_CREATE, ENTITY_PDL),
            (ACTION_LINK, ENTITY_PDL),
            (ACTION_UNLINK, ENTITY_PDL),
        ],
    )
    async def test_a_single_action_is_enough_not_to_receive_it(
        self, integration_db_session, action, entity_type
    ):
        """1.4 — GIVEN an editor who did one action, whatever it is
        WHEN the sweep runs at J+5
        THEN the first-action email is not sent
        """
        session = integration_db_session
        user = await _user(session, age_days=5)
        await _action(session, user, action=action, entity_type=entity_type)

        service, _ = await _run(session)

        assert user.email not in _recipients(service, BREVO_TEMPLATE_PREMIERE_ACTION_J5)

    async def test_colleagues_actions_do_not_count(self, integration_db_session):
        """1.5, 1.6 — GIVEN an editor without action whose colleagues verified
             every site of the OP
        WHEN the sweep runs
        THEN the editor still receives the email (reasoning is per user)
        """
        session = integration_db_session
        op = await OrganismePublicFactory.create(session)
        site_ids = await _sites(session, op, total=4, verified=4)
        user = await _user(session, age_days=5, op=op)
        for site_id in site_ids:
            colleague = await _user(session, age_days=5, op=op)
            await _action(
                session, colleague, action=ACTION_STATUS_CHANGE, site_id=site_id
            )

        service, _ = await _run(session)

        assert user.email in _recipients(service, BREVO_TEMPLATE_PREMIERE_ACTION_J5)

    async def test_not_before_j5(self, integration_db_session):
        """1.7 — GIVEN an editor without action whose account is 4 days old
        WHEN the sweep runs
        THEN nothing is sent yet
        """
        session = integration_db_session
        user = await _user(session, age_days=4)

        service, _ = await _run(session)

        assert user.email not in _recipients(service, BREVO_TEMPLATE_PREMIERE_ACTION_J5)

    async def test_never_sent_twice(self, integration_db_session):
        """1.8, CT2 — GIVEN an editor who just received the email
        WHEN the sweep runs again the same day
        THEN the second run sends nothing to that user
        """
        session = integration_db_session
        user = await _user(session, age_days=5)
        first, _ = await _run(session)
        assert user.email in _recipients(first, BREVO_TEMPLATE_PREMIERE_ACTION_J5)

        second, _ = await _run(session)

        assert user.email not in _recipients(second, BREVO_TEMPLATE_PREMIERE_ACTION_J5)

    async def test_deactivated_account_receives_nothing(self, integration_db_session):
        """1.9 — GIVEN an editor without action whose account is deactivated
        WHEN the sweep runs
        THEN no email is sent
        """
        session = integration_db_session
        user = await _user(session, age_days=5, active=False)

        service, _ = await _run(session)

        assert all(
            call.kwargs["to_email"] != user.email
            for call in service.send_template.await_args_list
        )

    async def test_logging_in_is_not_an_action(self, integration_db_session):
        """1.10 — GIVEN an editor who only logged in several times
        WHEN the sweep runs at J+5
        THEN the first-action email is sent
        """
        session = integration_db_session
        user = await _user(session, age_days=5, last_login_days=1)
        await _action(session, user, action=ACTION_LOGIN, entity_type=ENTITY_USER)

        service, _ = await _run(session)

        assert user.email in _recipients(service, BREVO_TEMPLATE_PREMIERE_ACTION_J5)

    async def test_missed_runs_are_caught_up_within_the_window(
        self, integration_db_session
    ):
        """CT3 — GIVEN two editors without action, one due 3 days ago (weekend
             or outage), one due before the catch-up window
        WHEN the sweep runs
        THEN only the first one receives the email
        """
        session = integration_db_session
        late = await _user(session, age_days=5 + 3)
        too_late = await _user(session, age_days=5 + CATCHUP_DAYS)

        service, _ = await _run(session)

        recipients = _recipients(service, BREVO_TEMPLATE_PREMIERE_ACTION_J5)
        assert late.email in recipients
        assert too_late.email not in recipients

    async def test_old_accounts_receive_nothing_when_the_feature_goes_live(
        self, integration_db_session
    ):
        """GIVEN editors without action whose accounts are months old when the
             sweep runs for the first time
        WHEN the sweep runs
        THEN no email is sent to them: nothing is retroactive
        """
        session = integration_db_session
        old = await _user(session, age_days=100)
        older = await _user(session, age_days=400, last_login_days=300)

        service, _ = await _run(session)

        sent = {
            call.kwargs["to_email"] for call in service.send_template.await_args_list
        }
        assert old.email not in sent
        assert older.email not in sent

    async def test_accounts_created_before_the_go_live_day_receive_nothing(
        self, integration_db_session
    ):
        """GIVEN editors without action, due for the J+5 and the J+14 emails,
             created the day before the go-live day and on the go-live day
        WHEN the sweep runs
        THEN only the accounts created from the go-live day on receive them
        """
        session = integration_db_session
        before_j5 = await _user(session, age_days=6)
        since_j5 = await _user(session, age_days=5)
        before_j14 = await _user(session, age_days=15)
        since_j14 = await _user(session, age_days=14)

        service_j5, _ = await _run(
            session, adoption_email_start_date=TODAY - timedelta(days=5)
        )
        service_j14, _ = await _run(
            session, adoption_email_start_date=TODAY - timedelta(days=14)
        )

        j5 = _recipients(service_j5, BREVO_TEMPLATE_PREMIERE_ACTION_J5)
        assert since_j5.email in j5
        assert before_j5.email not in j5
        j14 = _recipients(service_j14, BREVO_TEMPLATE_INVENTAIRE_J14)
        assert since_j14.email in j14
        assert before_j14.email not in j14

    async def test_without_go_live_day_nothing_leaves(self, integration_db_session):
        """GIVEN no go-live day, an editor due for the J+5 and J+14 emails and
             an editor whose last login is 60 days old
        WHEN the sweep runs
        THEN the three emails are skipped and reported
        """
        session = integration_db_session
        await _user(session, age_days=5)
        await _user(session, age_days=14)
        await _user(session, age_days=200, last_login_days=60)

        service, result = await _run(session, adoption_email_start_date=None)

        service.send_template.assert_not_awaited()
        assert result == {
            "premiere_action": {"skipped": SKIPPED_NO_START_DATE},
            "inventaire": {"skipped": SKIPPED_NO_START_DATE},
            "inactivite": {"skipped": SKIPPED_NO_START_DATE},
        }

    async def test_failed_send_is_retried_by_the_next_run(self, integration_db_session):
        """CT3 — GIVEN an eligible editor and a Brevo service refusing the send
        WHEN the sweep runs, then runs again with a working service
        THEN nothing is recorded the first time and the email leaves the second
        """
        session = integration_db_session
        user = await _user(session, age_days=5)

        _, result = await _run(session, _service(accept=False))

        assert result["premiere_action"]["failed"] >= 1
        assert await _history(session, user) == set()

        service, _ = await _run(session)
        assert user.email in _recipients(service, BREVO_TEMPLATE_PREMIERE_ACTION_J5)


class TestInventaire:
    """Mail 2 — template 37."""

    async def _editor_on_op(
        self, session, *, total, verified, age_days=14, role=RoleEnum.editor
    ):
        op = await OrganismePublicFactory.create(session)
        site_ids = await _sites(session, op, total=total, verified=verified)
        user = await _user(session, age_days=age_days, op=op, role=role)
        return user, site_ids

    async def _sent(self, session, user) -> bool:
        service, _ = await _run(session)
        return user.email in _recipients(service, BREVO_TEMPLATE_INVENTAIRE_J14)

    @pytest.mark.parametrize(
        ("total", "verified", "touched", "expected"),
        [
            (10, 2, 0, True),  # 2.1: 20 % verified, nothing modified
            (10, 6, 6, False),  # 2.2: 60 % verified by the user
            (10, 5, 5, False),  # 2.3: 50 % sharp, strict threshold
            (10, 8, 0, True),  # 2.4: verified by a colleague, user modified < 10 %
            (10, 8, 1, False),  # 2.5: 10 % sharp modified, strict threshold
            (3, 1, 1, True),  # 2.6: 33 % verified
            (3, 2, 2, False),  # 2.7: 67 % verified
            (1500, 30, 30, True),  # 2.8: 2 % verified
        ],
    )
    async def test_thresholds(
        self, integration_db_session, total, verified, touched, expected
    ):
        """GIVEN an editor at J+14 on an OP of ``total`` sites, ``verified`` of
             them verified, the user having verified ``touched`` of them
        WHEN the sweep runs
        THEN the inventory email is sent under 50 % verified or under 10 %
             touched, both thresholds being strict
        """
        session = integration_db_session
        user, site_ids = await self._editor_on_op(
            session, total=total, verified=verified
        )
        for site_id in site_ids[:touched]:
            await _action(session, user, action=ACTION_STATUS_CHANGE, site_id=site_id)

        assert await self._sent(session, user) is expected

    async def test_building_changes_count_for_their_site(self, integration_db_session):
        """2.9 — GIVEN 20 sites, 12 verified, and an editor who only modified
             buildings of 3 different sites (15 %)
        WHEN the sweep runs
        THEN the inventory email is not sent
        """
        session = integration_db_session
        user, site_ids = await self._editor_on_op(session, total=20, verified=12)
        for site_id in site_ids[:3]:
            await _action(session, user, entity_type=ENTITY_BATIMENT, site_id=site_id)

        assert await self._sent(session, user) is False

    async def test_a_site_modified_many_times_counts_once(self, integration_db_session):
        """2.10 — GIVEN 20 sites, 12 verified, and an editor who modified the
             same site 15 times (5 %)
        WHEN the sweep runs
        THEN the inventory email is sent
        """
        session = integration_db_session
        user, site_ids = await self._editor_on_op(session, total=20, verified=12)
        for _ in range(15):
            await _action(session, user, site_id=site_ids[0])

        assert await self._sent(session, user) is True

    async def test_reader_receives_nothing(self, integration_db_session):
        """2.11 — GIVEN a reader at J+14 on an OP with no verified site
        WHEN the sweep runs
        THEN the inventory email is not sent
        """
        session = integration_db_session
        user, _ = await self._editor_on_op(
            session, total=10, verified=0, role=RoleEnum.reader
        )

        assert await self._sent(session, user) is False

    async def test_independent_from_the_first_action_email(
        self, integration_db_session
    ):
        """2.12 — GIVEN an editor who received the first-action email at J+5
        WHEN the sweep runs at J+14 with the conditions met
        THEN the inventory email is sent as well
        """
        session = integration_db_session
        user, _ = await self._editor_on_op(session, total=10, verified=0)
        await _already_sent(session, user, BREVO_TEMPLATE_PREMIERE_ACTION_J5)

        assert await self._sent(session, user) is True
        assert await _history(session, user) == {
            BREVO_TEMPLATE_PREMIERE_ACTION_J5,
            BREVO_TEMPLATE_INVENTAIRE_J14,
        }

    async def test_not_before_j14(self, integration_db_session):
        """2.13 — GIVEN an editor at J+13 with the conditions met
        WHEN the sweep runs
        THEN nothing is sent yet
        """
        session = integration_db_session
        user, _ = await self._editor_on_op(session, total=10, verified=0, age_days=13)

        assert await self._sent(session, user) is False

    async def test_never_sent_twice(self, integration_db_session):
        """2.14 — GIVEN an editor who already received the inventory email
        WHEN the sweep runs again with the conditions still met
        THEN it is not sent a second time
        """
        session = integration_db_session
        user, _ = await self._editor_on_op(session, total=10, verified=0)
        assert await self._sent(session, user) is True

        assert await self._sent(session, user) is False

    async def test_one_op_under_the_threshold_is_enough(self, integration_db_session):
        """GIVEN an editor on two OPs, one fully verified where the user
             touched every site, one with no verified site
        WHEN the sweep runs
        THEN the inventory email is sent (at least one OP under 50 %)
        """
        session = integration_db_session
        user, site_ids = await self._editor_on_op(session, total=10, verified=10)
        for site_id in site_ids:
            await _action(session, user, site_id=site_id)
        second_op = await OrganismePublicFactory.create(session)
        await _sites(session, second_op, total=2, verified=0)
        await UserRoleFactory.create(
            session, user=user, organisme_public=second_op, role=RoleEnum.editor
        )

        assert await self._sent(session, user) is True

    async def test_empty_perimeter_receives_it(self, integration_db_session):
        """GIVEN an editor at J+14 on an OP without any site
        WHEN the sweep runs
        THEN the inventory email is sent (the inventory is to be built)
        """
        session = integration_db_session
        user, _ = await self._editor_on_op(session, total=0, verified=0)

        assert await self._sent(session, user) is True


class TestInactivite:
    """Mail 3 — template 40."""

    async def _sent(self, session, user) -> bool:
        service, _ = await _run(session)
        return user.email in _recipients(service, BREVO_TEMPLATE_RELANCE_INACTIVITE)

    @pytest.mark.parametrize(
        ("last_login_days", "expected"),
        [
            (60, True),  # 3.1
            (59, False),  # 3.2
            (60 + CATCHUP_DAYS - 1, True),  # missed runs caught up
            (60 + CATCHUP_DAYS, False),  # past the catch-up window
            (90, False),  # 3.3 revised: not retroactive
        ],
    )
    async def test_sixty_days_without_login(
        self, integration_db_session, last_login_days, expected
    ):
        """GIVEN an old account whose last front login is ``last_login_days``
             days old
        WHEN the sweep runs
        THEN the inactivity email is sent when the 60 days were reached within
             the catch-up window, and never for an older inactivity
        """
        session = integration_db_session
        user = await _user(session, age_days=200, last_login_days=last_login_days)

        assert await self._sent(session, user) is expected
        assert (
            BREVO_TEMPLATE_RELANCE_INACTIVITE in await _history(session, user)
        ) is expected

    @pytest.mark.parametrize(
        ("last_login_days", "expected"),
        [
            (60, True),  # the 60 days are reached on the go-live day
            (61, False),  # reached the day before: already inactive at go-live
            (60 + CATCHUP_DAYS - 1, False),
        ],
    )
    async def test_accounts_already_inactive_at_go_live_receive_nothing(
        self, integration_db_session, last_login_days, expected
    ):
        """GIVEN a go-live day set to today and an editor whose last front
             login is ``last_login_days`` days old
        WHEN the sweep runs
        THEN the inactivity email only leaves when the 60 days are reached on
             the go-live day or after: the accounts that were already inactive,
             reminded by the manual campaign, never receive it
        """
        session = integration_db_session
        user = await _user(session, age_days=200, last_login_days=last_login_days)

        service, _ = await _run(session, adoption_email_start_date=TODAY)

        assert (
            user.email in _recipients(service, BREVO_TEMPLATE_RELANCE_INACTIVITE)
        ) is expected

    async def test_api_or_mcp_activity_does_not_reset_the_counter(
        self, integration_db_session
    ):
        """3.4 — GIVEN an editor without front login for 60 days whose account
             acts through MCP every day
        WHEN the sweep runs
        THEN the inactivity email is sent
        """
        session = integration_db_session
        user = await _user(session, age_days=200, last_login_days=60)
        await _action(session, user, source=AuditSourceEnum.mcp)

        assert await self._sent(session, user) is True

    @pytest.mark.parametrize("last_login_days", [60, 0])  # 3.5/3.6, back since
    async def test_never_sent_twice(self, integration_db_session, last_login_days):
        """GIVEN an editor who already received the inactivity email, inactive
             for 60 days again or back since
        WHEN the sweep runs
        THEN it is not sent a second time
        """
        session = integration_db_session
        user = await _user(session, age_days=300, last_login_days=last_login_days)
        await _already_sent(session, user, BREVO_TEMPLATE_RELANCE_INACTIVITE)
        await _login(session, user, 250)

        assert await self._sent(session, user) is False

    async def test_a_new_login_resets_the_counter(self, integration_db_session):
        """3.7 — GIVEN an editor with an old login and a recent one
        WHEN the sweep runs
        THEN the latest login counts and nothing is sent
        """
        session = integration_db_session
        user = await _user(session, age_days=200, last_login_days=118)
        await _login(session, user, 59)

        assert await self._sent(session, user) is False

    @pytest.mark.parametrize(
        ("role", "active"),
        [
            (RoleEnum.editor, False),  # 3.8
            (RoleEnum.reader, True),  # 3.9
        ],
    )
    async def test_deactivated_accounts_and_readers_receive_nothing(
        self, integration_db_session, role, active
    ):
        """GIVEN an account inactive for 60 days, deactivated or reader
        WHEN the sweep runs
        THEN the inactivity email is not sent
        """
        session = integration_db_session
        user = await _user(
            session, age_days=200, role=role, active=active, last_login_days=60
        )

        assert await self._sent(session, user) is False

    @pytest.mark.parametrize(
        ("age_days", "cgu", "expected"),
        [
            (60, True, True),
            (59, True, False),
            (60, False, False),
        ],
    )
    async def test_account_that_never_logged_in_counts_from_its_creation(
        self, integration_db_session, age_days, cgu, expected
    ):
        """GIVEN an editor who never logged in
        WHEN the sweep runs
        THEN the email is sent once the account is 60 days old, provided the
             terms of use were accepted
        """
        session = integration_db_session
        user = await _user(session, age_days=age_days, cgu=cgu)

        assert await self._sent(session, user) is expected

    async def test_terms_of_use_are_required_even_with_a_login(
        self, integration_db_session
    ):
        """GIVEN an editor inactive for 60 days who never accepted the terms
        WHEN the sweep runs
        THEN the inactivity email is not sent
        """
        session = integration_db_session
        user = await _user(session, age_days=200, cgu=False, last_login_days=60)

        assert await self._sent(session, user) is False
