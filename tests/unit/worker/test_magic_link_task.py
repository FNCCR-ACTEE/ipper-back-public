"""Unit tests for the magic-link email Procrastinate task."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.constants.email import BREVO_TEMPLATE_MAGIC_LINK
from app.core.settings import CryptographySettings
from app.exceptions.email import EmailSendError
from app.utils.jwt import MAGIC_LINK_TOKEN_SCOPE, decode_magic_link_token
from app.worker.tasks.magic_link_task import send_magic_link


# Any environment but "local" emails the link; unit tests run as "local".
EMAILING_SETTINGS = SimpleNamespace(
    environment="develop", front_url="https://front.example"
)
LOCAL_SETTINGS = SimpleNamespace(environment="local", front_url="http://localhost:4200")

CRYPTO = CryptographySettings(
    secret_key="test_secret_key_for_testing_only",  # pragma: allowlist secret
    algorithm="HS256",
    token_duration=30,
)


def _session_factory_returning(user):
    """Build a session-factory mock whose query resolves to ``user``."""
    result = MagicMock()
    result.scalar_one_or_none.return_value = user

    session = AsyncMock()
    session.execute.return_value = result

    @asynccontextmanager
    async def _factory():
        yield session

    return lambda: _factory()


class TestSendMagicLink:
    async def test_noop_when_user_ineligible(self):
        """GIVEN a user id matching no active account (deleted or deactivated
        between the request and the execution)
        WHEN send_magic_link runs
        THEN it returns 'ineligible' and sends no email."""
        user_id = str(uuid.uuid4())
        factory = _session_factory_returning(None)

        with (
            patch(
                "app.worker.tasks.magic_link_task.require_session_factory",
                return_value=factory,
            ),
            patch(
                "app.worker.tasks.magic_link_task.send_template_or_raise"
            ) as mock_send,
        ):
            result = await send_magic_link(user_id=user_id)

        assert result == {"user_id": user_id, "status": "ineligible"}
        mock_send.assert_not_called()

    async def test_mints_token_and_sends_without_a_second_job(self):
        """GIVEN an existing user
        WHEN send_magic_link runs
        THEN the token is minted here and sent straight to Brevo, so the link
        never transits through another job's persisted arguments."""
        user_id = str(uuid.uuid4())
        user = SimpleNamespace(prenom="Magic", email="magic@fnccr.asso.fr")
        factory = _session_factory_returning(user)
        send = AsyncMock(return_value=True)

        with (
            patch(
                "app.worker.tasks.magic_link_task.require_session_factory",
                return_value=factory,
            ),
            patch(
                "app.worker.tasks.magic_link_task.get_cryptography_settings",
                return_value=CRYPTO,
            ),
            patch(
                "app.worker.tasks.magic_link_task.get_settings",
                return_value=EMAILING_SETTINGS,
            ),
            patch("app.worker.tasks.magic_link_task.send_template_or_raise", send),
        ):
            result = await send_magic_link(user_id=user_id)

        assert result == {"user_id": user_id, "status": "email_sent"}
        kwargs = send.await_args.kwargs
        assert kwargs["to_email"] == user.email
        assert kwargs["template_id"] == BREVO_TEMPLATE_MAGIC_LINK
        assert kwargs["params"]["prenom"] == "Magic"

        token = kwargs["params"]["magic_link_url"].split("token=")[1]
        payload = decode_magic_link_token(token, CRYPTO)
        assert payload["sub"] == user_id
        assert payload["scope"] == MAGIC_LINK_TOKEN_SCOPE

    async def test_noop_when_brevo_disabled(self):
        """GIVEN no BREVO_API_KEY (keyless local/dev)
        WHEN send_magic_link runs
        THEN the shared helper reports the no-op instead of burning retries."""
        user_id = str(uuid.uuid4())
        user = SimpleNamespace(prenom="Magic", email="magic@fnccr.asso.fr")
        factory = _session_factory_returning(user)

        with (
            patch(
                "app.worker.tasks.magic_link_task.require_session_factory",
                return_value=factory,
            ),
            patch(
                "app.worker.tasks.magic_link_task.get_cryptography_settings",
                return_value=CRYPTO,
            ),
            patch(
                "app.worker.tasks.magic_link_task.get_settings",
                return_value=EMAILING_SETTINGS,
            ),
            patch(
                "app.worker.tasks.magic_link_task.send_template_or_raise",
                AsyncMock(return_value=False),
            ),
        ):
            result = await send_magic_link(user_id=user_id)

        assert result == {"user_id": user_id, "status": "brevo_disabled"}

    async def test_failed_send_raises_for_retry(self):
        """GIVEN Brevo refusing the send
        WHEN send_magic_link runs
        THEN it raises so Procrastinate retries with a freshly minted token."""
        user_id = str(uuid.uuid4())
        user = SimpleNamespace(prenom="Magic", email="magic@fnccr.asso.fr")
        factory = _session_factory_returning(user)

        with (
            patch(
                "app.worker.tasks.magic_link_task.require_session_factory",
                return_value=factory,
            ),
            patch(
                "app.worker.tasks.magic_link_task.get_cryptography_settings",
                return_value=CRYPTO,
            ),
            patch(
                "app.worker.tasks.magic_link_task.get_settings",
                return_value=EMAILING_SETTINGS,
            ),
            patch(
                "app.worker.tasks.magic_link_task.send_template_or_raise",
                AsyncMock(side_effect=EmailSendError("brevo down")),
            ),
            pytest.raises(EmailSendError),
        ):
            await send_magic_link(user_id=user_id)

    async def test_logs_the_link_instead_of_emailing_it_in_local(self, caplog):
        """GIVEN ENVIRONMENT=local (fictitious @example.org accounts)
        WHEN send_magic_link runs
        THEN the working link is written to the worker logs and Brevo is not
        called."""
        user_id = str(uuid.uuid4())
        user = SimpleNamespace(prenom="Admin", email="admin@example.org")
        factory = _session_factory_returning(user)

        with (
            patch(
                "app.worker.tasks.magic_link_task.require_session_factory",
                return_value=factory,
            ),
            patch(
                "app.worker.tasks.magic_link_task.get_cryptography_settings",
                return_value=CRYPTO,
            ),
            patch(
                "app.worker.tasks.magic_link_task.get_settings",
                return_value=LOCAL_SETTINGS,
            ),
            patch(
                "app.worker.tasks.magic_link_task.send_template_or_raise"
            ) as mock_send,
            caplog.at_level("INFO", logger="app.worker.tasks.magic_link_task"),
        ):
            result = await send_magic_link(user_id=user_id)

        assert result == {"user_id": user_id, "status": "logged"}
        mock_send.assert_not_called()
        logged = caplog.text
        assert "admin@example.org" in logged
        assert "http://localhost:4200/magic-link?token=" in logged
        token = logged.split("token=")[1].split()[0]
        assert decode_magic_link_token(token, CRYPTO)["sub"] == user_id
