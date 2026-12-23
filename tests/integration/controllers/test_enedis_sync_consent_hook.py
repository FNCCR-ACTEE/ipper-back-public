"""Integration tests: consent creation triggers the Enedis backfill defer."""

from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.organisme_public import OrganismePublic

from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


def _create_url(provider: ConsentementProviderEnum) -> str:
    return f"consentements/collecte?provider={provider.value}"


def _valid_payload(op_id: str) -> dict:
    return {
        "opId": op_id,
        "dataCollectionAccepted": True,
        "privacyNoticeAcknowledged": True,
    }


async def _op_with_admin_role(
    integration_db_session: AsyncSession, user_token: dict, op_id: str
) -> OrganismePublic:
    op = OrganismePublic(
        id=op_id,
        nom="Commune Sync Hook",
        type_op=TypeOpEnum.commune,
    )
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=user_token["user"],
        role=RoleEnum.admin,
    )
    return op


@pytest.mark.asyncio
async def test_create_enedis_consent_defers_verification(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN an OP without consent
    WHEN an Enedis consent is created
    THEN the OP-level Enedis verification (which chains into the readings
    backfill of each verified communicating PDL) is deferred exactly once."""
    op = await _op_with_admin_role(integration_db_session, user_token, "111000331")

    with patch(
        "app.services.consentement.defer_op_verification", AsyncMock()
    ) as defer_mock:
        response = await authenticated_async_client.post(
            build_api_url(_create_url(ConsentementProviderEnum.enedis)),
            json=_valid_payload(op.id),
        )

    assert response.status_code == 201, response.text
    defer_mock.assert_awaited_once_with(op.id)


@pytest.mark.asyncio
async def test_create_grdf_consent_does_not_defer_verification(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """A GRDF consent must not trigger the Enedis verification."""
    op = await _op_with_admin_role(integration_db_session, user_token, "111000332")

    with patch(
        "app.services.consentement.defer_op_verification", AsyncMock()
    ) as defer_mock:
        response = await authenticated_async_client.post(
            build_api_url(_create_url(ConsentementProviderEnum.grdf)),
            json={
                **_valid_payload(op.id),
                "titulaire": {
                    "raisonSociale": "Commune Gaz",
                    "courriel": "energie@commune-gaz.fr",
                    "dateFin": (date.today() + timedelta(days=365)).isoformat(),
                    "texteConsentementVersion": "grdf-v1",
                },
            },
        )

    assert response.status_code == 201, response.text
    defer_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_consent_succeeds_even_if_defer_fails(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """The defer contract never raises into the HTTP flow; if it did anyway
    (unexpected bug), verify the fallback via the real defer helper with a
    broken broker: the request must still succeed."""
    op = await _op_with_admin_role(integration_db_session, user_token, "111000333")

    # No patch: the real defer_op_verification runs against a connector that is
    # not opened in the test app, so defer_async raises internally and the
    # helper swallows the error.
    response = await authenticated_async_client.post(
        build_api_url(_create_url(ConsentementProviderEnum.enedis)),
        json=_valid_payload(op.id),
    )

    assert response.status_code == 201, response.text
