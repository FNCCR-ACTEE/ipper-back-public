"""Integration tests for the ``send_demande_acces_recap`` Procrastinate task.

Runs the real task body against a real ``AsyncSession``: the query,
per-user grouping and ``notified_at`` marking are exercised end-to-end.
Only the Brevo service (and the settings lookups, for determinism in
keyless CI environments) are mocked.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.worker.tasks.demande_acces_recap import send_demande_acces_recap

from tests.factory.demande_acces import DemandeAccesFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory


_MODULE = "app.worker.tasks.demande_acces_recap"

# 13:00 Paris on a winter day (a configured default slot).
_SLOT_TIMESTAMP = int(
    datetime(2026, 1, 15, 13, 0, tzinfo=ZoneInfo("Europe/Paris")).timestamp()
)


def _session_factory(session: AsyncSession):
    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


async def _run_task(session: AsyncSession, service):
    with (
        patch(
            f"{_MODULE}.require_session_factory",
            return_value=_session_factory(session),
        ),
        patch(
            f"{_MODULE}.get_email_settings",
            return_value=SimpleNamespace(
                brevo_api_key="test-key", demande_acces_recap_hours="13,19"
            ),
        ),
        patch(
            f"{_MODULE}.get_settings",
            return_value=SimpleNamespace(front_url="https://ipper.test"),
        ),
        patch(f"{_MODULE}.get_brevo_email_service", return_value=service),
    ):
        return await send_demande_acces_recap(timestamp=_SLOT_TIMESTAMP)


class TestSendDemandeAccesRecapTask:
    async def test_groups_decisions_per_user_and_marks_notified(
        self, integration_db_session
    ):
        """GIVEN two processed unnotified demandes for one user, one for
        another, plus a pending and an already-notified demande
        WHEN the recap task runs on a configured slot
        THEN one email is sent per user with only their unnotified
        decisions, which are then marked as notified in DB."""
        now = datetime.now(UTC)
        user_multi = await UserFactory.create(
            session=integration_db_session, prenom="Alice"
        )
        user_single = await UserFactory.create(
            session=integration_db_session, prenom="Bob"
        )
        ops = [
            await OrganismePublicFactory.create(session=integration_db_session)
            for _ in range(5)
        ]

        accepted = await DemandeAccesFactory.create(
            session=integration_db_session,
            user=user_multi,
            organisme_public=ops[0],
            status=DemandeAccesStatusEnum.accepted,
            assigned_role="editor",
            processed_at=now,
        )
        refused = await DemandeAccesFactory.create(
            session=integration_db_session,
            user=user_multi,
            organisme_public=ops[1],
            status=DemandeAccesStatusEnum.refused,
            refusal_reason="Hors perimetre",
            processed_at=now,
        )
        single = await DemandeAccesFactory.create(
            session=integration_db_session,
            user=user_single,
            organisme_public=ops[2],
            status=DemandeAccesStatusEnum.accepted,
            assigned_role="admin",
            processed_at=now,
        )
        pending = await DemandeAccesFactory.create(
            session=integration_db_session,
            user=user_multi,
            organisme_public=ops[3],
            status=DemandeAccesStatusEnum.pending,
        )
        await DemandeAccesFactory.create(
            session=integration_db_session,
            user=user_single,
            organisme_public=ops[4],
            status=DemandeAccesStatusEnum.refused,
            refusal_reason="Deja notifie",
            processed_at=now,
            notified_at=now,
        )
        await integration_db_session.commit()

        service = MagicMock()
        service.send_template = AsyncMock(return_value=True)

        result = await _run_task(integration_db_session, service)

        assert result == {"users_notified": 2, "demandes_marked": 3}
        assert service.send_template.await_count == 2

        calls_by_email = {
            call.kwargs["to_email"]: call.kwargs["params"]
            for call in service.send_template.await_args_list
        }
        multi_params = calls_by_email[user_multi.email]
        assert multi_params["prenom"] == "Alice"
        assert multi_params["login_url"] == "https://ipper.test/login"
        assert {r["decision"] for r in multi_params["reponses"]} == {
            "acceptee",
            "refusee",
        }
        single_params = calls_by_email[user_single.email]
        # The already-notified refusal must not reappear in the digest
        assert single_params["reponses"] == [
            {
                "op_nom": single.organisme_public.nom,
                "decision": "acceptee",
                "role": "Administrateur",
                "motif": "",
            },
        ]

        for demande in (accepted, refused, single):
            await integration_db_session.refresh(demande)
            assert demande.notified_at is not None
        await integration_db_session.refresh(pending)
        assert pending.notified_at is None

    async def test_second_run_sends_nothing(self, integration_db_session):
        """GIVEN a decision already marked by a previous recap run
        WHEN the task runs again
        THEN no email is sent (empty batch)."""
        user = await UserFactory.create(session=integration_db_session)
        op = await OrganismePublicFactory.create(session=integration_db_session)
        await DemandeAccesFactory.create(
            session=integration_db_session,
            user=user,
            organisme_public=op,
            status=DemandeAccesStatusEnum.accepted,
            assigned_role="editor",
            processed_at=datetime.now(UTC),
            notified_at=datetime.now(UTC),
        )
        await integration_db_session.commit()

        service = MagicMock()
        service.send_template = AsyncMock(return_value=True)

        result = await _run_task(integration_db_session, service)

        assert result == {"users_notified": 0, "demandes_marked": 0}
        service.send_template.assert_not_awaited()
