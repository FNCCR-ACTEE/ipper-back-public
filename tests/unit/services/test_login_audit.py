"""Unit tests of the LOGIN audit event written by create_session_for_user.

One event per connection (ProConnect or magic link), none on a token refresh;
the event carries the method, whether the account logged in for the first
time, and the user's main OP.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.core.settings import CryptographySettings
from app.enums.login_methode import LoginMethodeEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.session import SessionUser
from app.models.user import User
from app.schemas.organisme_public import OrganismePublicDetailResponse
from app.schemas.session import RequestMetadata
from app.schemas.user_role import UserRoleDetailResponse
from app.services.authentication import _organisme_principal, create_session_for_user


MODULE = "app.services.authentication"


def _role(nom: str, role: RoleEnum = RoleEnum.admin, inherited: bool = False):
    return UserRoleDetailResponse(
        role=role,
        is_inherited=inherited,
        op_detail=OrganismePublicDetailResponse(nom=nom, type_op=TypeOpEnum.commune),
    )


def _user(nombre_connexions: int, siret: str | None = None) -> User:
    return User(
        id=uuid4(),
        email="jean.dupont@example.org",
        prenom="Jean",
        nom="Dupont",
        proconnect_siret=siret,
        is_active=True,
        is_pending=False,
        nombre_connexions=nombre_connexions,
        created_at=datetime.now(UTC),
    )


@pytest.fixture
def metadata() -> RequestMetadata:
    return RequestMetadata(
        ip="10.0.0.1", user_agent="UA", browser="B", os="O", device="Desktop"
    )


@pytest.fixture
def crypto() -> CryptographySettings:
    return CryptographySettings(
        secret_key="test_secret_key_32_chars_minimum_length",  # pragma: allowlist secret
        algorithm="HS256",
    )


class TestOrganismePrincipal:
    def test_siret_match_wins_over_ordering(self):
        """GIVEN direct roles on two OPs, one matching the ProConnect SIRET
        WHEN the main OP is resolved
        THEN the SIRET match wins even if the other OP sorts first
        """
        user = _user(1, siret="21940080100012")
        roles = {"111111111": _role("Aaa"), "219400801": _role("Vincennes")}

        assert _organisme_principal(user, roles) == ("219400801", "Vincennes")

    def test_fallback_is_the_first_direct_role_by_role_then_name(self):
        """GIVEN direct roles on two OPs and no SIRET match, plus an inherited
        and a global role
        WHEN the main OP is resolved
        THEN the first direct OP role in (role, OP name) order is picked
        """
        user = _user(1, siret="99999999900012")
        roles = {
            "global": UserRoleDetailResponse(role=RoleEnum.ipper_admin),
            "333333333": _role("Zzz", RoleEnum.admin),
            "222222222": _role("Aaa", RoleEnum.reader),
            "444444444": _role("Aaa", inherited=True),
        }

        assert _organisme_principal(user, roles) == ("333333333", "Zzz")

    def test_without_direct_op_role(self):
        """GIVEN only a global role
        WHEN the main OP is resolved
        THEN there is none
        """
        roles = {"global": UserRoleDetailResponse(role=RoleEnum.ipper_admin)}

        assert _organisme_principal(_user(0), roles) == (None, None)


@pytest.mark.asyncio
class TestCreateSessionLoginAudit:
    @pytest.mark.parametrize(
        ("methode", "fournisseur", "nombre_connexions", "premiere"),
        [
            pytest.param(
                LoginMethodeEnum.oidc, "ProConnect", 0, True, id="first-provider"
            ),
            pytest.param(
                LoginMethodeEnum.magic_link, None, 3, False, id="magic-link-again"
            ),
        ],
    )
    async def test_one_login_event_per_session_created(
        self, methode, fournisseur, nombre_connexions, premiere, metadata, crypto
    ):
        """GIVEN a user creating a session through a login flow
        WHEN the session is created
        THEN exactly one LOGIN event is written after the session commit, with
        the method, the provider, whether it was the first login, and the
        user's main OP
        """
        user = _user(nombre_connexions, siret="21940080100012")
        session_entry = SessionUser(
            id=uuid4(),
            user_id=user.id,
            app_token="token",
            is_active=True,
            issued_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        db = AsyncMock()
        calls: list[str] = []

        async def _save(*_args, **_kwargs):
            calls.append("save")
            return session_entry

        async def _log(*_args, **_kwargs):
            calls.append("log")

        with (
            patch(f"{MODULE}.create_access_token", return_value="token"),
            patch(f"{MODULE}.build_user_session", return_value=session_entry),
            patch(f"{MODULE}.save_user_session", side_effect=_save),
            patch(f"{MODULE}.increment_user_login_count", new_callable=AsyncMock),
            patch(
                f"{MODULE}.load_roles_with_organisme_details",
                new_callable=AsyncMock,
                return_value={"219400801": _role("Vincennes")},
            ),
            patch(f"{MODULE}.cleanup_expired_user_sessions", new_callable=AsyncMock),
            patch(f"{MODULE}.log_login_audit", side_effect=_log) as mock_log,
        ):
            await create_session_for_user(
                user, db, crypto, metadata, methode=methode, fournisseur=fournisseur
            )

        assert calls == ["save", "log"]
        mock_log.assert_called_once_with(
            user,
            methode,
            metadata,
            premiere,
            fournisseur=fournisseur,
            op_id="219400801",
            op_name="Vincennes",
        )
