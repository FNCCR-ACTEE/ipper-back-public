"""Integration tests for the ``send_partner_key_expiry_reminders`` task.

Runs the real task body against a real ``AsyncSession``: eligibility query,
recipient resolution and ``expiry_reminder_sent_at`` stamping are exercised
end-to-end. Only the Brevo service and the settings lookups are mocked.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.email import BREVO_TEMPLATE_CLE_API_EXPIRATION_J30
from app.enums.role import RoleEnum
from app.models.partner import Partner, PartnerScope
from app.utils.api_key import generate_api_key
from app.utils.date import format_date_fr
from app.worker.tasks.partner_key_expiry import (
    PARIS_TZ,
    send_partner_key_expiry_reminders,
)

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory
from tests.factory.user_role import UserRoleFactory


_MODULE = "app.worker.tasks.partner_key_expiry"
FRONT_URL = "https://ipper.test"
FALLBACK = "fallback@ipper.test"


def _session_factory(session: AsyncSession):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


def _service(accept: bool = True):
    service = MagicMock()
    service.send_template = AsyncMock(return_value=accept)
    return service


async def _run_task(session: AsyncSession, service, *, brevo_key="test-key"):
    with (
        patch(
            f"{_MODULE}.require_session_factory", return_value=_session_factory(session)
        ),
        patch(
            f"{_MODULE}.get_email_settings",
            return_value=SimpleNamespace(brevo_api_key=brevo_key),
        ),
        patch(
            f"{_MODULE}.get_settings", return_value=SimpleNamespace(front_url=FRONT_URL)
        ),
        patch(
            f"{_MODULE}.get_partner_key_settings",
            return_value=SimpleNamespace(expiry_reminder_fallback_email=FALLBACK),
        ),
        patch(f"{_MODULE}.get_brevo_email_service", return_value=service),
    ):
        return await send_partner_key_expiry_reminders(timestamp=0)


async def _key(
    session,
    *,
    name,
    expires_in_days=None,
    owner_op=None,
    created_by=None,
    revoked=False,
    reminded=False,
) -> Partner:
    _, key_prefix, key_hash = generate_api_key("ipper")
    now = datetime.now(UTC)
    partner = Partner(
        name=name,
        owner_op_id=owner_op.id if owner_op is not None else None,
        key_prefix=key_prefix,
        key_hash=key_hash,
        created_by_user_id=created_by.id if created_by is not None else None,
        expires_at=now + timedelta(days=expires_in_days)
        if expires_in_days is not None
        else None,
        revoked_at=now if revoked else None,
        expiry_reminder_sent_at=now if reminded else None,
    )
    op_id = owner_op.id if owner_op is not None else None
    partner.op_scopes = [PartnerScope(op_id=op_id, scope="sites_batiments:read")]
    session.add(partner)
    await session.commit()
    await session.refresh(partner)
    return partner


def _sent_to(service) -> dict[str, dict]:
    """Map recipient → params of every accepted call."""
    return {
        call.kwargs["to_email"]: call.kwargs["params"]
        for call in service.send_template.await_args_list
    }


class TestSendPartnerKeyExpiryReminders:
    async def test_reminds_each_eligible_key_once_to_the_right_recipients(
        self, integration_db_session
    ):
        """GIVEN an OP key expiring in 10 days (two active admins, one inactive,
             one editor), an internal key expiring in 29 days with an active
             creator, an internal key expiring in 15 days without creator, and
             keys that must be ignored (40 days away, revoked, already
             reminded, never expiring, already expired)
        WHEN the task runs twice
        THEN the first run emails the two admins, the creator and the fallback
             mailbox with the right link and date, stamps the three keys, and
             the second run sends nothing
        """
        session = integration_db_session
        op = await OrganismePublicFactory.create(session)
        admin1 = await UserFactory.create(session, email="a1@op.test", is_active=True)
        admin2 = await UserFactory.create(session, email="a2@op.test", is_active=True)
        inactive = await UserFactory.create(
            session, email="gone@op.test", is_active=False
        )
        editor = await UserFactory.create(session, email="ed@op.test", is_active=True)
        for user, role in (
            (admin1, RoleEnum.admin),
            (admin2, RoleEnum.admin),
            (inactive, RoleEnum.admin),
            (editor, RoleEnum.editor),
        ):
            await UserRoleFactory.create(
                session, user=user, organisme_public=op, role=role
            )
        creator = await UserFactory.create(
            session, email="creator@ipper.test", is_active=True
        )

        op_key = await _key(session, name="Outil SIG", expires_in_days=10, owner_op=op)
        internal = await _key(
            session, name="Lauréat", expires_in_days=29, created_by=creator
        )
        orphan = await _key(session, name="Reporting", expires_in_days=15)
        ignored = [
            await _key(session, name="Loin", expires_in_days=40),
            await _key(session, name="Révoquée", expires_in_days=5, revoked=True),
            await _key(session, name="Déjà rappelée", expires_in_days=3, reminded=True),
            await _key(session, name="Sans expiration"),
            await _key(session, name="Expirée", expires_in_days=-1),
        ]
        service = _service()

        result = await _run_task(session, service)

        assert result == {"reminded": 3, "failed": 0}
        sent = _sent_to(service)
        assert set(sent) == {"a1@op.test", "a2@op.test", "creator@ipper.test", FALLBACK}
        assert sent["a1@op.test"] == {
            "cle_nom": "Outil SIG",
            "date_expiration": format_date_fr(
                op_key.expires_at.astimezone(PARIS_TZ).date()
            ),
            "lien": f"{FRONT_URL}/app/{op.id}/acces-distants",
        }
        assert sent["creator@ipper.test"]["lien"] == f"{FRONT_URL}/admin/cles-api"
        assert sent[FALLBACK]["cle_nom"] == "Reporting"
        assert all(
            call.kwargs["template_id"] == BREVO_TEMPLATE_CLE_API_EXPIRATION_J30
            for call in service.send_template.await_args_list
        )
        for key in (op_key, internal, orphan):
            await session.refresh(key)
            assert key.expiry_reminder_sent_at is not None
        for key in ignored[:4]:
            await session.refresh(key)
        assert ignored[0].expiry_reminder_sent_at is None
        assert ignored[1].expiry_reminder_sent_at is None
        assert ignored[3].expiry_reminder_sent_at is None

        service.send_template.reset_mock()
        assert await _run_task(session, service) == {"reminded": 0, "failed": 0}
        service.send_template.assert_not_awaited()

    async def test_failed_send_leaves_the_key_for_the_next_run(
        self, integration_db_session
    ):
        """GIVEN an eligible key and a Brevo service refusing the send
        WHEN the task runs
        THEN the key is not stamped and counted as failed
        """
        session = integration_db_session
        key = await _key(session, name="Lauréat", expires_in_days=10)

        result = await _run_task(session, _service(accept=False))

        assert result == {"reminded": 0, "failed": 1}
        await session.refresh(key)
        assert key.expiry_reminder_sent_at is None

    async def test_skipped_without_brevo_key(self, integration_db_session):
        service = _service()

        result = await _run_task(integration_db_session, service, brevo_key="")

        assert result == {"skipped": "brevo_disabled"}
        service.send_template.assert_not_awaited()
