"""Unit tests for the electricity-consent banner status."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.enums.bandeau_consentement_variante import BandeauConsentementVarianteEnum
from app.enums.role import RoleEnum
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleDetailResponse
from app.services.consentement import _bandeau_variante, get_bandeau_consentement


OP_ID = "219400012"
CONSENT = "app.services.consentement.get_active_consentement_by_op_id"
ADMINS = "app.services.consentement.get_active_admins_by_op_id"


def _admins(*emails: str) -> list[MagicMock]:
    """Admin users as returned by ``get_active_admins_by_op_id``."""
    return [MagicMock(email=email) for email in emails]


def _user(roles: dict[str, tuple[RoleEnum, bool]]) -> UserResponse:
    return UserResponse(
        id=uuid4(),
        email="me@commune.fr",
        prenom="Test",
        nom="User",
        is_active=True,
        is_pending=False,
        roles={
            key: UserRoleDetailResponse(role=role, is_inherited=inherited)
            for key, (role, inherited) in roles.items()
        },
    )


class TestBandeauVariante:
    """The business rule, most favourable situation first."""

    @pytest.mark.parametrize(
        ("consentement_actif", "is_admin", "has_admin", "expected"),
        [
            (True, True, True, BandeauConsentementVarianteEnum.aucun),
            (True, False, False, BandeauConsentementVarianteEnum.aucun),
            (False, True, True, BandeauConsentementVarianteEnum.admin),
            (False, True, False, BandeauConsentementVarianteEnum.admin),
            (False, False, True, BandeauConsentementVarianteEnum.relancer_admin),
            (False, False, False, BandeauConsentementVarianteEnum.proposer_admin),
        ],
    )
    def test_rule(self, consentement_actif, is_admin, has_admin, expected):
        """
        GIVEN the three inputs
        WHEN computing the variant
        THEN consent given wins, then the caller's ability, then an admin's existence
        """
        assert (
            _bandeau_variante(
                consentement_actif=consentement_actif,
                is_admin=is_admin,
                has_admin=has_admin,
            )
            == expected
        )


class TestGetBandeauConsentement:
    """Assembly of the response from the consent, the roles and the admins."""

    async def test_reader_with_admins_and_no_consent(self, mock_db_session):
        """
        GIVEN a reader on an OP that has two admins and no active consent
        WHEN fetching the banner
        THEN the variant is relancer_admin and the admin emails are returned
        """
        user = _user({OP_ID: (RoleEnum.reader, False)})
        with (
            patch(CONSENT, AsyncMock(return_value=None)),
            patch(ADMINS, AsyncMock(return_value=_admins("a@op.fr", "b@op.fr"))),
        ):
            result = await get_bandeau_consentement(mock_db_session, user, OP_ID)

        assert result.consentement_enedis_actif is False
        assert result.is_admin is False
        assert result.has_admin is True
        assert result.admin_emails == ["a@op.fr", "b@op.fr"]
        assert result.variante == BandeauConsentementVarianteEnum.relancer_admin

    async def test_reader_without_any_admin(self, mock_db_session):
        """
        GIVEN a reader on an OP without admin
        WHEN fetching the banner
        THEN the variant is proposer_admin
        """
        user = _user({OP_ID: (RoleEnum.editor, False)})
        with (
            patch(CONSENT, AsyncMock(return_value=None)),
            patch(ADMINS, AsyncMock(return_value=_admins())),
        ):
            result = await get_bandeau_consentement(mock_db_session, user, OP_ID)

        assert result.has_admin is False
        assert result.admin_emails == []
        assert result.variante == BandeauConsentementVarianteEnum.proposer_admin

    @pytest.mark.parametrize(
        "roles",
        [
            {OP_ID: (RoleEnum.admin, False)},
            {OP_ID: (RoleEnum.admin, True)},
            {"global": (RoleEnum.ipper_admin, False)},
        ],
        ids=["direct admin", "inherited admin", "ipper_admin"],
    )
    async def test_caller_who_can_grant_gets_admin_variant(
        self, mock_db_session, roles
    ):
        """
        GIVEN a caller able to grant the consent (direct, inherited or global)
        WHEN fetching the banner without consent
        THEN the variant is admin
        """
        with (
            patch(CONSENT, AsyncMock(return_value=None)),
            patch(ADMINS, AsyncMock(return_value=_admins("me@commune.fr"))),
        ):
            result = await get_bandeau_consentement(
                mock_db_session, _user(roles), OP_ID
            )

        assert result.is_admin is True
        assert result.variante == BandeauConsentementVarianteEnum.admin

    async def test_ipper_editor_cannot_grant(self, mock_db_session):
        """
        GIVEN a global ipper_editor (read-only on gestion_mandats)
        WHEN fetching the banner of an OP without admin
        THEN they are not an admin for the banner
        """
        user = _user({"global": (RoleEnum.ipper_editor, False)})
        with (
            patch(CONSENT, AsyncMock(return_value=None)),
            patch(ADMINS, AsyncMock(return_value=_admins())),
        ):
            result = await get_bandeau_consentement(mock_db_session, user, OP_ID)

        assert result.is_admin is False
        assert result.variante == BandeauConsentementVarianteEnum.proposer_admin

    async def test_active_consent_hides_banner_for_everyone(self, mock_db_session):
        """
        GIVEN an active Enedis consent
        WHEN fetching the banner as a reader
        THEN the variant is aucun while the other fields stay informative
        """
        user = _user({OP_ID: (RoleEnum.reader, False)})
        with (
            patch(CONSENT, AsyncMock(return_value=MagicMock())),
            patch(ADMINS, AsyncMock(return_value=_admins("a@op.fr"))),
        ):
            result = await get_bandeau_consentement(mock_db_session, user, OP_ID)

        assert result.consentement_enedis_actif is True
        assert result.has_admin is True
        assert result.variante == BandeauConsentementVarianteEnum.aucun
