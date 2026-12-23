"""Integration tests for POST /users/invite and /users/invite/batch.

Invitations are not persisted: the routes only queue one ``send_email`` job
per address on the worker and answer 202 with the number of queued jobs. A
queue that accepted nothing is a 503, never a 202.
"""

from unittest.mock import AsyncMock, patch

from app.constants.email import BREVO_TEMPLATE_INVITATION
from app.enums.email_queue_result import EmailQueueResultEnum
from app.schemas.user_invitation import UserInvitationBatchResponse
from app.worker.tasks.email_task import send_email

from tests.utils.api import build_api_url


class TestInviteUser:
    """POST /users/invite — one invitation queued on the worker."""

    async def test_invitation_is_queued_not_sent(
        self, authenticated_async_client, user_token, procrastinate_in_memory
    ):
        """
        GIVEN an authenticated inviter
        WHEN inviting one address
        THEN the route answers 202 with the email and one send_email job carries the
        invitation template, the inviter's name and the login URL
        """
        response = await authenticated_async_client.post(
            build_api_url("users/invite"), json={"email": "invitee@example.com"}
        )

        assert response.status_code == 202
        assert response.json() == {"email": "invitee@example.com"}
        [job] = procrastinate_in_memory.jobs.values()
        assert job["task_name"] == send_email.name
        assert job["args"]["to_email"] == "invitee@example.com"
        assert job["args"]["template_id"] == BREVO_TEMPLATE_INVITATION
        inviter = user_token["user"]
        assert job["args"]["params"]["inviter_nom"] == (inviter.nom or "")
        assert job["args"]["params"]["inviter_prenom"] == (inviter.prenom or "")
        assert job["args"]["params"]["login_url"].endswith("/login")

    async def test_invalid_email_is_rejected_before_queueing(
        self, authenticated_async_client, procrastinate_in_memory
    ):
        """
        GIVEN an invalid address
        WHEN inviting it
        THEN the route answers 422 and nothing is queued
        """
        response = await authenticated_async_client.post(
            build_api_url("users/invite"), json={"email": "not-an-email"}
        )

        assert response.status_code == 422
        assert procrastinate_in_memory.jobs == {}

    async def test_unavailable_queue_answers_503_not_202(
        self, authenticated_async_client
    ):
        """
        GIVEN a worker connector refusing the job
        WHEN inviting one address
        THEN the route answers 503: nothing was queued, so no email will be sent
        """
        with patch(
            "app.controllers.v1.routes.user.send_invitation_email",
            AsyncMock(return_value=EmailQueueResultEnum.failed),
        ):
            response = await authenticated_async_client.post(
                build_api_url("users/invite"), json={"email": "invitee@example.com"}
            )

        assert response.status_code == 503


class TestInviteUsersBatch:
    """POST /users/invite/batch — one job per address."""

    async def test_batch_queues_one_job_per_address(
        self, authenticated_async_client, procrastinate_in_memory
    ):
        """
        GIVEN three addresses
        WHEN inviting them in one request
        THEN the route answers 202 with queued == total and three jobs are queued
        """
        emails = ["a@example.com", "b@example.com", "c@example.com"]

        response = await authenticated_async_client.post(
            build_api_url("users/invite/batch"), json={"emails": emails}
        )

        assert response.status_code == 202
        assert response.json() == {"total": 3, "queued": 3, "failedEmails": []}
        queued = sorted(
            j["args"]["to_email"] for j in procrastinate_in_memory.jobs.values()
        )
        assert queued == emails

    async def test_empty_batch_queues_nothing(
        self, authenticated_async_client, procrastinate_in_memory
    ):
        """
        GIVEN no address
        WHEN sending an empty batch
        THEN the route answers 202 with zero counters and no job
        """
        response = await authenticated_async_client.post(
            build_api_url("users/invite/batch"), json={"emails": []}
        )

        assert response.status_code == 202
        assert response.json() == {"total": 0, "queued": 0, "failedEmails": []}
        assert procrastinate_in_memory.jobs == {}

    async def test_partial_batch_lists_the_refused_addresses(
        self, authenticated_async_client
    ):
        """
        GIVEN a worker connector refusing two of five jobs
        WHEN sending the batch
        THEN the route answers 202 with queued < total and the two refused
        addresses in failedEmails, so the front can offer to retry them alone
        """
        emails = [f"user{i}@example.com" for i in range(1, 6)]
        results = [
            EmailQueueResultEnum.queued,
            EmailQueueResultEnum.failed,
            EmailQueueResultEnum.queued,
            EmailQueueResultEnum.queued,
            EmailQueueResultEnum.failed,
        ]

        with patch(
            "app.services.user_invitation.queue_transactional_email",
            AsyncMock(side_effect=results),
        ):
            response = await authenticated_async_client.post(
                build_api_url("users/invite/batch"), json={"emails": emails}
            )

        assert response.status_code == 202
        assert response.json() == {
            "total": 5,
            "queued": 3,
            "failedEmails": ["user2@example.com", "user5@example.com"],
        }

    async def test_batch_answers_503_when_nothing_could_be_queued(
        self, authenticated_async_client
    ):
        """
        GIVEN a worker connector refusing every job of a non-empty batch
        WHEN sending the batch
        THEN the route answers 503 instead of a 202 reporting zero queued
        """
        with patch(
            "app.controllers.v1.routes.user.send_invitation_emails_batch",
            AsyncMock(
                return_value=UserInvitationBatchResponse(
                    total=2,
                    queued=0,
                    failed_emails=["a@example.com", "b@example.com"],
                )
            ),
        ):
            response = await authenticated_async_client.post(
                build_api_url("users/invite/batch"),
                json={"emails": ["a@example.com", "b@example.com"]},
            )

        assert response.status_code == 503
