"""Unit tests for the user invitation service (emails queued on the worker)."""

from unittest.mock import AsyncMock, patch

from faker import Faker
import pytest

from app.constants.email import BREVO_TEMPLATE_INVITATION
from app.core.settings import Settings
from app.enums.email_queue_result import EmailQueueResultEnum
from app.schemas.user_invitation import UserInvitationCreate
from app.services.user_invitation import (
    send_invitation_email,
    send_invitation_emails_batch,
)


QUEUE = "app.services.user_invitation.queue_transactional_email"


@pytest.fixture
def faker_instance():
    """Generate localized test data."""
    return Faker("fr_FR")


@pytest.fixture
def sample_settings():
    """General app settings (front_url for the login link)."""
    return Settings(
        front_url="http://localhost:4200",
        environment="local",
    )


@pytest.fixture
def sample_referent_invite(faker_instance):
    """Invitation payload for a single invitee."""
    return UserInvitationCreate(email=faker_instance.email())


@pytest.fixture
def sample_inviter(faker_instance):
    """Data for the user sending the invitation."""
    return {
        "nom": faker_instance.last_name(),
        "prenom": faker_instance.first_name(),
    }


class TestSendInvitationEmail:
    """Tests for send_invitation_email."""

    @pytest.mark.asyncio
    async def test_send_invitation_queues_template(
        self, sample_settings, sample_referent_invite, sample_inviter
    ):
        """
        GIVEN an invitee and an inviter
        WHEN sending the invitation
        THEN the invitation template is queued with the inviter and the login URL
        """
        queue = AsyncMock(return_value=EmailQueueResultEnum.queued)

        with patch(QUEUE, queue):
            result = await send_invitation_email(
                sample_settings,
                sample_referent_invite,
                sample_inviter["nom"],
                sample_inviter["prenom"],
            )

        assert result is EmailQueueResultEnum.queued
        queue.assert_awaited_once_with(
            to_email=sample_referent_invite.email,
            template_id=BREVO_TEMPLATE_INVITATION,
            params={
                "inviter_nom": sample_inviter["nom"],
                "inviter_prenom": sample_inviter["prenom"],
                "login_url": f"{sample_settings.front_url}/login",
            },
        )

    @pytest.mark.asyncio
    async def test_send_invitation_reports_queue_failure(
        self, sample_settings, sample_referent_invite, sample_inviter
    ):
        """
        GIVEN a worker connector refusing the job
        WHEN sending the invitation
        THEN failed is returned without raising
        """
        with patch(QUEUE, AsyncMock(return_value=EmailQueueResultEnum.failed)):
            result = await send_invitation_email(
                sample_settings,
                sample_referent_invite,
                sample_inviter["nom"],
                sample_inviter["prenom"],
            )

        assert result is EmailQueueResultEnum.failed
        assert result.is_queued is False


class TestSendInvitationEmailsBatch:
    """Tests for send_invitation_emails_batch."""

    @pytest.mark.asyncio
    async def test_batch_queues_every_email(
        self, sample_settings, sample_inviter, faker_instance
    ):
        """
        GIVEN three addresses and a reachable connector
        WHEN sending the batch
        THEN three jobs are queued and the response counts them all
        """
        emails = [faker_instance.email() for _ in range(3)]
        queue = AsyncMock(return_value=EmailQueueResultEnum.queued)

        with patch(QUEUE, queue):
            result = await send_invitation_emails_batch(
                sample_settings, emails, sample_inviter["nom"], sample_inviter["prenom"]
            )

        assert result.total == 3
        assert result.queued == 3
        assert result.failed_emails == []
        assert sorted(c.kwargs["to_email"] for c in queue.await_args_list) == sorted(
            emails
        )

    @pytest.mark.asyncio
    async def test_batch_counts_only_queued_emails(
        self, sample_settings, sample_inviter, faker_instance
    ):
        """
        GIVEN a connector refusing one job, and one duplicate dropped by its lock
        WHEN sending the batch
        THEN only the refused one is uncounted and listed: already_queued still
        means sent
        """
        emails = [faker_instance.email() for _ in range(3)]
        results = [
            EmailQueueResultEnum.queued,
            EmailQueueResultEnum.failed,
            EmailQueueResultEnum.already_queued,
        ]

        with patch(QUEUE, AsyncMock(side_effect=results)):
            result = await send_invitation_emails_batch(
                sample_settings, emails, sample_inviter["nom"], sample_inviter["prenom"]
            )

        assert result.total == 3
        assert result.queued == 2
        assert result.failed_emails == [emails[1]]

    @pytest.mark.asyncio
    async def test_batch_lists_every_refused_address_in_order(
        self, sample_settings, sample_inviter, faker_instance
    ):
        """
        GIVEN five addresses of which the connector refuses the second and the last
        WHEN sending the batch
        THEN failed_emails holds exactly those two, in the order of the request,
        so the caller can retry them alone
        """
        emails = [faker_instance.email() for _ in range(5)]
        results = [
            EmailQueueResultEnum.queued,
            EmailQueueResultEnum.failed,
            EmailQueueResultEnum.queued,
            EmailQueueResultEnum.queued,
            EmailQueueResultEnum.failed,
        ]

        with patch(QUEUE, AsyncMock(side_effect=results)):
            result = await send_invitation_emails_batch(
                sample_settings, emails, sample_inviter["nom"], sample_inviter["prenom"]
            )

        assert result.total == 5
        assert result.queued == 3
        assert result.failed_emails == [emails[1], emails[4]]

    @pytest.mark.asyncio
    async def test_batch_send_empty_list(self, sample_settings, sample_inviter):
        """
        GIVEN no address
        WHEN sending the batch
        THEN nothing is queued and the counters are zero
        """
        queue = AsyncMock()

        with patch(QUEUE, queue):
            result = await send_invitation_emails_batch(
                sample_settings, [], sample_inviter["nom"], sample_inviter["prenom"]
            )

        assert result.total == 0
        assert result.queued == 0
        assert result.failed_emails == []
        queue.assert_not_awaited()
