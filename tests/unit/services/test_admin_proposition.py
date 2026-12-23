"""Unit tests for the « Proposer un administrateur » service."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.constants.email import (
    BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT,
    BREVO_TEMPLATE_PROPOSITION_ADMIN_SANS_COMPTE,
)
from app.core.settings import EmailSettings, Settings
from app.enums.email_queue_result import EmailQueueResultEnum
from app.schemas.user import UserResponse
from app.services.admin_proposition import (
    _dedupe_emails,
    get_existing_account_emails,
    send_admin_proposition_email,
    send_admin_proposition_emails_batch,
)


QUEUE = "app.services.admin_proposition.queue_transactional_email"
EXISTING = "app.services.admin_proposition.get_existing_account_emails"
ADMINS = "app.services.admin_proposition.get_active_admins_by_op_id"


@pytest.fixture
def settings():
    return Settings(front_url="http://localhost:4200/", environment="local")


@pytest.fixture
def email_settings():
    return EmailSettings(csm_email_address="contact@ipper.fr", brevo_api_key="")


@pytest.fixture
def op():
    op = MagicMock()
    op.id = "219400012"
    op.nom = "Commune de Test"
    return op


@pytest.fixture
def proposer():
    return UserResponse(
        id=uuid4(),
        email="Moi@Commune.fr",
        prenom="Jeanne",
        nom="Martin",
        is_active=True,
        is_pending=False,
        roles={},
    )


class TestSendAdminPropositionEmail:
    """One address, one template depending on the account situation."""

    async def test_existing_account_asks_the_csm(
        self, settings, email_settings, op, proposer
    ):
        """
        GIVEN an address that already has an IPPER account
        WHEN queueing the proposition
        THEN the « compte existant » template carries the proposer, the OP, the
        CSM address, the first name of the recipient and self_proposal false
        """
        queue = AsyncMock(return_value=EmailQueueResultEnum.queued)
        with patch(QUEUE, queue):
            result = await send_admin_proposition_email(
                settings,
                email_settings,
                email="dgs@commune.fr",
                account_exists=True,
                op=op,
                proposer=proposer,
                recipient_prenom="Paul",
            )

        assert result is EmailQueueResultEnum.queued
        queue.assert_awaited_once_with(
            to_email="dgs@commune.fr",
            template_id=BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT,
            params={
                "proposeur_prenom": "Jeanne",
                "proposeur_nom": "Martin",
                "op_nom": "Commune de Test",
                "self_proposal": False,
                "csm_email": "contact@ipper.fr",
                "destinataire_prenom": "Paul",
            },
        )

    async def test_own_address_is_a_self_proposal(
        self, settings, email_settings, op, proposer
    ):
        """
        GIVEN the proposer types their own address with another case
        WHEN queueing the proposition
        THEN the existing-account template is used with self_proposal true
        """
        queue = AsyncMock(return_value=EmailQueueResultEnum.queued)
        with patch(QUEUE, queue):
            await send_admin_proposition_email(
                settings,
                email_settings,
                email="moi@commune.fr",
                account_exists=True,
                op=op,
                proposer=proposer,
            )

        params = queue.await_args.kwargs["params"]
        assert params["self_proposal"] is True
        assert params["destinataire_prenom"] == ""
        assert (
            queue.await_args.kwargs["template_id"]
            == BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT
        )

    async def test_unknown_address_is_sent_to_account_creation(
        self, settings, email_settings, op, proposer
    ):
        """
        GIVEN an address without IPPER account
        WHEN queueing the proposition
        THEN the « sans compte » template carries the login URL without double slash
        """
        queue = AsyncMock(return_value=EmailQueueResultEnum.queued)
        with patch(QUEUE, queue):
            await send_admin_proposition_email(
                settings,
                email_settings,
                email="maire@commune.fr",
                account_exists=False,
                op=op,
                proposer=proposer,
            )

        queue.assert_awaited_once_with(
            to_email="maire@commune.fr",
            template_id=BREVO_TEMPLATE_PROPOSITION_ADMIN_SANS_COMPTE,
            params={
                "proposeur_prenom": "Jeanne",
                "proposeur_nom": "Martin",
                "op_nom": "Commune de Test",
                "signup_url": "http://localhost:4200/login",
            },
        )

    async def test_missing_names_become_empty_strings(
        self, settings, email_settings, op, proposer
    ):
        """
        GIVEN a proposer without prenom/nom
        WHEN queueing the proposition
        THEN the params carry empty strings, never None
        """
        proposer = proposer.model_copy(update={"prenom": None, "nom": None})
        queue = AsyncMock(return_value=EmailQueueResultEnum.queued)
        with patch(QUEUE, queue):
            await send_admin_proposition_email(
                settings,
                email_settings,
                email="x@commune.fr",
                account_exists=False,
                op=op,
                proposer=proposer,
            )

        params = queue.await_args.kwargs["params"]
        assert params["proposeur_prenom"] == ""
        assert params["proposeur_nom"] == ""


class TestBatch:
    """Deduplication, one DB lookup, pairing of the queue results."""

    def test_dedupe_ignores_case_and_keeps_order(self):
        assert _dedupe_emails(["A@x.fr", "b@x.fr", "a@X.fr", "B@x.fr"]) == [
            "A@x.fr",
            "b@x.fr",
        ]

    async def test_lookup_skips_db_on_empty_list(self, mock_db_session):
        """
        GIVEN no address
        WHEN looking up the accounts
        THEN no query runs
        """
        assert await get_existing_account_emails(mock_db_session, []) == {}
        mock_db_session.execute.assert_not_awaited()

    async def test_batch_routes_each_address_to_its_template(
        self, mock_db_session, settings, email_settings, op, proposer
    ):
        """
        GIVEN two existing accounts (one being the proposer, typed twice) and an
        unknown address
        WHEN queueing the batch
        THEN three jobs are queued, duplicates removed, each with its template
        """
        queue = AsyncMock(return_value=EmailQueueResultEnum.queued)
        existing = AsyncMock(
            return_value={"moi@commune.fr": "Jeanne", "dgs@commune.fr": None}
        )
        with (
            patch(QUEUE, queue),
            patch(EXISTING, existing),
            patch(ADMINS, AsyncMock(return_value=[])),
        ):
            result = await send_admin_proposition_emails_batch(
                mock_db_session,
                settings,
                email_settings,
                emails=[
                    "moi@commune.fr",
                    "DGS@commune.fr",
                    "new@commune.fr",
                    "MOI@commune.fr",
                ],
                op=op,
                proposer=proposer,
            )

        assert result.total == 3
        assert result.queued == 3
        assert result.failed_emails == []
        existing.assert_awaited_once_with(
            mock_db_session, ["moi@commune.fr", "DGS@commune.fr", "new@commune.fr"]
        )
        by_email = {
            call.kwargs["to_email"]: call.kwargs for call in queue.await_args_list
        }
        assert (
            by_email["moi@commune.fr"]["template_id"]
            == BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT
        )
        assert by_email["moi@commune.fr"]["params"]["self_proposal"] is True
        assert by_email["moi@commune.fr"]["params"]["destinataire_prenom"] == "Jeanne"
        assert (
            by_email["DGS@commune.fr"]["template_id"]
            == BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT
        )
        assert by_email["DGS@commune.fr"]["params"]["self_proposal"] is False
        assert by_email["DGS@commune.fr"]["params"]["destinataire_prenom"] == ""
        assert (
            by_email["new@commune.fr"]["template_id"]
            == BREVO_TEMPLATE_PROPOSITION_ADMIN_SANS_COMPTE
        )

    async def test_batch_lists_refused_addresses(
        self, mock_db_session, settings, email_settings, op, proposer
    ):
        """
        GIVEN the connector refuses the second job
        WHEN queueing three addresses
        THEN queued is 2 and the refused address is listed
        """
        queue = AsyncMock(
            side_effect=[
                EmailQueueResultEnum.queued,
                EmailQueueResultEnum.failed,
                EmailQueueResultEnum.already_queued,
            ]
        )
        with (
            patch(QUEUE, queue),
            patch(EXISTING, AsyncMock(return_value={})),
            patch(ADMINS, AsyncMock(return_value=[])),
        ):
            result = await send_admin_proposition_emails_batch(
                mock_db_session,
                settings,
                email_settings,
                emails=["a@x.fr", "b@x.fr", "c@x.fr"],
                op=op,
                proposer=proposer,
            )

        assert result.total == 3
        assert result.queued == 2
        assert result.failed_emails == ["b@x.fr"]
