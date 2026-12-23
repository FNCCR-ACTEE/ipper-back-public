"""Unit tests for the periodic demande d'accès recap email task."""

from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.constants.email import BREVO_TEMPLATE_DEMANDE_ACCES_RECAP
from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.worker.tasks.demande_acces_recap import send_demande_acces_recap


PARIS_TZ = ZoneInfo("Europe/Paris")

# 13:00 Paris in winter (UTC+1) and in summer (UTC+2): both must match the
# default "13,19" slots even though their UTC hour differs (12:00 vs 11:00).
WINTER_13H_PARIS = int(datetime(2026, 1, 15, 13, 0, tzinfo=PARIS_TZ).timestamp())
SUMMER_13H_PARIS = int(datetime(2026, 7, 15, 13, 0, tzinfo=PARIS_TZ).timestamp())
WINTER_14H_PARIS = int(datetime(2026, 1, 15, 14, 0, tzinfo=PARIS_TZ).timestamp())


def _email_settings(api_key: str = "test-key", hours: str = "13,19"):
    return SimpleNamespace(brevo_api_key=api_key, demande_acces_recap_hours=hours)


def _app_settings():
    return SimpleNamespace(front_url="https://ipper.test")


def _session_factory_returning(demandes):
    """Build a session-factory mock whose query resolves to ``demandes``."""
    result = MagicMock()
    result.scalars.return_value.all.return_value = demandes

    session = AsyncMock()
    session.execute.return_value = result

    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory(), session


def _demande(user, status, *, role=None, motif=None, op_nom="OP Test"):
    return SimpleNamespace(
        user_id=user.id,
        user=user,
        organisme_public=SimpleNamespace(nom=op_nom),
        status=status,
        assigned_role=role,
        refusal_reason=motif,
        notified_at=None,
    )


class TestSendDemandeAccesRecap:
    async def test_off_schedule_hour_skips(self):
        """GIVEN an hourly fire outside the configured Paris slots
        WHEN send_demande_acces_recap runs
        THEN it skips without touching settings, DB or Brevo."""
        with patch(
            "app.worker.tasks.demande_acces_recap.get_email_settings",
            return_value=_email_settings(),
        ):
            result = await send_demande_acces_recap(timestamp=WINTER_14H_PARIS)

        assert result == {"skipped": "off_schedule", "local_hour": 14}

    async def test_brevo_disabled_skips(self):
        """GIVEN an empty BREVO_API_KEY
        WHEN the task fires on a configured slot
        THEN it no-ops and leaves the decisions unnotified."""
        with (
            patch(
                "app.worker.tasks.demande_acces_recap.get_email_settings",
                return_value=_email_settings(api_key=""),
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.require_session_factory"
            ) as mock_factory,
        ):
            result = await send_demande_acces_recap(timestamp=WINTER_13H_PARIS)

        assert result == {"skipped": "brevo_disabled"}
        mock_factory.assert_not_called()

    async def test_sends_one_recap_per_user_and_marks_notified(self):
        """GIVEN 3 unnotified decisions belonging to 2 users
        WHEN the task fires on a configured slot
        THEN one digest email is sent per user, with role label for
        acceptances and reason for refusals, and decisions are marked."""
        user_a = SimpleNamespace(id=uuid4(), prenom="Alice", email="alice@test.fr")
        user_b = SimpleNamespace(id=uuid4(), prenom="Bob", email="bob@test.fr")
        demandes = [
            _demande(
                user_a,
                DemandeAccesStatusEnum.accepted,
                role="editor",
                op_nom="Ville A",
            ),
            _demande(
                user_a,
                DemandeAccesStatusEnum.refused,
                motif="Hors perimetre",
                op_nom="Ville B",
            ),
            _demande(
                user_b,
                DemandeAccesStatusEnum.accepted,
                role="admin",
                op_nom="Ville C",
            ),
        ]
        factory, session = _session_factory_returning(demandes)
        service = MagicMock()
        service.send_template = AsyncMock(return_value=True)

        with (
            patch(
                "app.worker.tasks.demande_acces_recap.get_email_settings",
                return_value=_email_settings(),
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.get_settings",
                return_value=_app_settings(),
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.require_session_factory",
                return_value=factory,
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.get_brevo_email_service",
                return_value=service,
            ),
        ):
            result = await send_demande_acces_recap(timestamp=WINTER_13H_PARIS)

        assert result == {"users_notified": 2, "demandes_marked": 3}
        assert service.send_template.await_count == 2

        first_call = service.send_template.await_args_list[0].kwargs
        assert first_call["to_email"] == "alice@test.fr"
        assert first_call["template_id"] == BREVO_TEMPLATE_DEMANDE_ACCES_RECAP
        assert first_call["params"]["prenom"] == "Alice"
        assert first_call["params"]["login_url"] == "https://ipper.test/login"
        assert first_call["params"]["reponses"] == [
            {
                "op_nom": "Ville A",
                "decision": "acceptee",
                "role": "Éditeur",
                "motif": "",
            },
            {
                "op_nom": "Ville B",
                "decision": "refusee",
                "role": "",
                "motif": "Hors perimetre",
            },
        ]

        second_call = service.send_template.await_args_list[1].kwargs
        assert second_call["to_email"] == "bob@test.fr"
        assert second_call["params"]["reponses"] == [
            {
                "op_nom": "Ville C",
                "decision": "acceptee",
                "role": "Administrateur",
                "motif": "",
            },
        ]

        assert all(d.notified_at is not None for d in demandes)
        assert session.commit.await_count == 2

    async def test_failed_send_keeps_demandes_unnotified(self):
        """GIVEN 2 users where the first Brevo send fails
        WHEN the task fires
        THEN the failed user's decisions stay unnotified (retried at the
        next slot) while the second user is marked."""
        user_a = SimpleNamespace(id=uuid4(), prenom="Alice", email="alice@test.fr")
        user_b = SimpleNamespace(id=uuid4(), prenom="Bob", email="bob@test.fr")
        demande_a = _demande(user_a, DemandeAccesStatusEnum.accepted, role="editor")
        demande_b = _demande(
            user_b, DemandeAccesStatusEnum.refused, motif="Hors perimetre"
        )
        factory, session = _session_factory_returning([demande_a, demande_b])
        service = MagicMock()
        service.send_template = AsyncMock(side_effect=[False, True])

        with (
            patch(
                "app.worker.tasks.demande_acces_recap.get_email_settings",
                return_value=_email_settings(),
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.get_settings",
                return_value=_app_settings(),
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.require_session_factory",
                return_value=factory,
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.get_brevo_email_service",
                return_value=service,
            ),
        ):
            result = await send_demande_acces_recap(timestamp=WINTER_13H_PARIS)

        assert result == {"users_notified": 1, "demandes_marked": 1}
        assert demande_a.notified_at is None
        assert demande_b.notified_at is not None
        assert session.commit.await_count == 1

    async def test_no_pending_decisions_sends_nothing(self):
        """GIVEN no unnotified processed decision
        WHEN the task fires on a summer slot (DST: 13h Paris = 11h UTC)
        THEN it sends nothing and returns zero counters."""
        factory, _session = _session_factory_returning([])
        service = MagicMock()
        service.send_template = AsyncMock()

        with (
            patch(
                "app.worker.tasks.demande_acces_recap.get_email_settings",
                return_value=_email_settings(),
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.get_settings",
                return_value=_app_settings(),
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.require_session_factory",
                return_value=factory,
            ),
            patch(
                "app.worker.tasks.demande_acces_recap.get_brevo_email_service",
                return_value=service,
            ),
        ):
            result = await send_demande_acces_recap(timestamp=SUMMER_13H_PARIS)

        assert result == {"users_notified": 0, "demandes_marked": 0}
        service.send_template.assert_not_awaited()
