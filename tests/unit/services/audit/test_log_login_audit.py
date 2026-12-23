"""Unit tests for log_login_audit.

A LOGIN event is carried by the user who logged in: the request has no
authenticated context yet, so the actor is passed explicitly.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.constants.audit import ACTION_LOGIN, ENTITY_USER
from app.enums.audit_source import AuditSourceEnum
from app.enums.login_methode import LoginMethodeEnum
from app.models.user import User
from app.schemas.session import RequestMetadata
from app.services.audit.helper import log_login_audit


_LOG_ACTIVITY = "app.services.audit.helper._log_activity"


@pytest.fixture
def user() -> User:
    return User(
        id=uuid4(), email="jean.dupont@example.org", prenom="Jean", nom="Dupont"
    )


@pytest.fixture
def metadata() -> RequestMetadata:
    return RequestMetadata(
        ip="10.0.0.1",
        user_agent="Mozilla/5.0",
        browser="Firefox",
        os="macOS",
        device="Desktop",
    )


@pytest.mark.asyncio
class TestLogLoginAudit:
    async def test_provider_first_login_is_carried_by_the_user(self, user, metadata):
        """GIVEN a user completing their first login through the identity
        provider ProConnect on an OP
        WHEN log_login_audit is called
        THEN the LOGIN entry names the user as actor and entity, says the
        method, the provider and the first login, keeps the client details,
        and is a UI event
        """
        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_login_audit(
                user,
                LoginMethodeEnum.oidc,
                metadata,
                premiere_connexion=True,
                fournisseur="ProConnect",
                op_id="219400801",
                op_name="Vincennes",
            )

        kwargs = mock_log.await_args.kwargs
        assert kwargs["action"] == ACTION_LOGIN
        assert kwargs["entity_type"] == ENTITY_USER
        assert kwargs["entity_id"] == user.id
        assert kwargs["entity_name"] == "Jean Dupont"
        assert kwargs["description"] == "Connexion de 'Jean Dupont' (ProConnect)"
        assert kwargs["new_values"] == {
            "methode": "oidc",
            "fournisseur": "ProConnect",
            "premiere_connexion": True,
            "ip": "10.0.0.1",
            "user_agent": "Mozilla/5.0",
            "device": "Desktop",
        }
        assert kwargs["op_id"] == "219400801"
        assert kwargs["op_name"] == "Vincennes"
        assert kwargs["actor_id"] == user.id
        assert kwargs["actor_name"] == "Jean Dupont"
        assert kwargs["actor_source"] == AuditSourceEnum.ui

    async def test_magic_link_login_without_op(self, user, metadata):
        """GIVEN a returning user logging in with a magic link and no OP role
        WHEN log_login_audit is called
        THEN the description names the magic link, the login is not a first
        one and no OP is attached
        """
        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_login_audit(
                user, LoginMethodeEnum.magic_link, metadata, premiere_connexion=False
            )

        kwargs = mock_log.await_args.kwargs
        assert kwargs["description"] == "Connexion de 'Jean Dupont' (lien magique)"
        assert kwargs["new_values"]["methode"] == "magic_link"
        assert "fournisseur" not in kwargs["new_values"]
        assert kwargs["new_values"]["premiere_connexion"] is False
        assert kwargs["op_id"] is None
        assert kwargs["op_name"] is None
