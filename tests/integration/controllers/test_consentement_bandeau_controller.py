"""Integration tests for GET /consentements/bandeau.

The banner status is open to every member of the OP, unlike the consent
listing: a reader gets the variant matching their situation and the emails
of the active admins (inherited ones included).
"""

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database_util import async_insert_and_commit
from app.enums.bandeau_consentement_variante import BandeauConsentementVarianteEnum
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.consentement_collecte import ConsentementCollecte
from app.models.organisme_public import OrganismePublic

from tests.factory.user import UserFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


URL = build_api_url("consentements/bandeau")


@pytest.fixture
async def op(integration_db_session: AsyncSession) -> OrganismePublic:
    return await async_insert_and_commit(
        integration_db_session,
        OrganismePublic(
            id="333000111", nom="Commune Bandeau", type_op=TypeOpEnum.commune
        ),
    )


async def _attach(session, op, user, role, is_inherited=False):
    await UserRoleFactory.create(
        session=session,
        organisme_public=op,
        user=user,
        role=role,
        is_inherited=is_inherited,
    )


async def _other_user(session, email, is_active=True):
    return await UserFactory.create(
        session=session, email=email, is_active=is_active, is_pending=False
    )


@pytest.mark.asyncio
async def test_admin_without_consent_gets_admin_variant(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op: OrganismePublic,
):
    """
    GIVEN an OP admin and no active consent
    WHEN fetching the banner
    THEN the variant is admin and the caller is in the admin emails
    """
    await _attach(integration_db_session, op, user_token["user"], RoleEnum.admin)

    response = await authenticated_async_client.get(URL, params={"opId": op.id})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["consentementEnedisActif"] is False
    assert body["isAdmin"] is True
    assert body["hasAdmin"] is True
    assert body["adminEmails"] == [user_token["user"].email]
    assert body["variante"] == BandeauConsentementVarianteEnum.admin


@pytest.mark.asyncio
async def test_reader_with_admins_gets_relancer_admin_and_their_emails(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op: OrganismePublic,
):
    """
    GIVEN a reader on an OP with a direct admin, an inherited admin and an
    inactive admin
    WHEN fetching the banner
    THEN the variant is relancer_admin and only the active admins are listed,
    inherited one included, sorted
    """
    await _attach(integration_db_session, op, user_token["user"], RoleEnum.reader)
    direct = await _other_user(integration_db_session, "zoe@commune.fr")
    inherited = await _other_user(integration_db_session, "epci@commune.fr")
    inactive = await _other_user(
        integration_db_session, "ancien@commune.fr", is_active=False
    )
    await _attach(integration_db_session, op, direct, RoleEnum.admin)
    await _attach(
        integration_db_session, op, inherited, RoleEnum.admin, is_inherited=True
    )
    await _attach(integration_db_session, op, inactive, RoleEnum.admin)

    response = await authenticated_async_client.get(URL, params={"opId": op.id})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["isAdmin"] is False
    assert body["hasAdmin"] is True
    assert body["adminEmails"] == ["epci@commune.fr", "zoe@commune.fr"]
    assert body["variante"] == BandeauConsentementVarianteEnum.relancer_admin


@pytest.mark.asyncio
async def test_reader_without_admin_gets_proposer_admin(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op: OrganismePublic,
):
    """
    GIVEN an editor on an OP whose only admin is inactive
    WHEN fetching the banner
    THEN the variant is proposer_admin with no admin email
    """
    await _attach(integration_db_session, op, user_token["user"], RoleEnum.editor)
    inactive = await _other_user(
        integration_db_session, "parti@commune.fr", is_active=False
    )
    await _attach(integration_db_session, op, inactive, RoleEnum.admin)

    response = await authenticated_async_client.get(URL, params={"opId": op.id})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["hasAdmin"] is False
    assert body["adminEmails"] == []
    assert body["variante"] == BandeauConsentementVarianteEnum.proposer_admin


@pytest.mark.asyncio
async def test_active_enedis_consent_hides_the_banner(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op: OrganismePublic,
):
    """
    GIVEN an active Enedis consent on the OP
    WHEN a reader fetches the banner
    THEN the variant is aucun
    """
    await _attach(integration_db_session, op, user_token["user"], RoleEnum.reader)
    await async_insert_and_commit(
        integration_db_session,
        ConsentementCollecte(
            op_id=op.id,
            provider=ConsentementProviderEnum.enedis.value,
            status=ConsentementCollecteStatutEnum.active.value,
        ),
    )

    response = await authenticated_async_client.get(URL, params={"opId": op.id})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["consentementEnedisActif"] is True
    assert body["variante"] == BandeauConsentementVarianteEnum.aucun


@pytest.mark.asyncio
async def test_grdf_consent_alone_does_not_hide_the_banner(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op: OrganismePublic,
):
    """
    GIVEN only an active GRDF consent and a revoked Enedis one
    WHEN an admin fetches the banner
    THEN the electricity banner is still shown
    """
    await _attach(integration_db_session, op, user_token["user"], RoleEnum.admin)
    for provider, statut in (
        (ConsentementProviderEnum.grdf, ConsentementCollecteStatutEnum.active),
        (ConsentementProviderEnum.enedis, ConsentementCollecteStatutEnum.revoked),
    ):
        await async_insert_and_commit(
            integration_db_session,
            ConsentementCollecte(
                op_id=op.id, provider=provider.value, status=statut.value
            ),
        )

    response = await authenticated_async_client.get(URL, params={"opId": op.id})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["consentementEnedisActif"] is False
    assert body["variante"] == BandeauConsentementVarianteEnum.admin


@pytest.mark.asyncio
async def test_non_member_is_rejected(
    authenticated_async_client: AsyncClient,
    op: OrganismePublic,
):
    """
    GIVEN a user with no role on the OP
    WHEN fetching the banner
    THEN 422 « introuvable », the same answer as an unknown OP (no existence leak)
    """
    response = await authenticated_async_client.get(URL, params={"opId": op.id})

    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["type"] == "value_error.authorization"


@pytest.mark.asyncio
async def test_unknown_op_is_rejected(authenticated_async_client: AsyncClient):
    """
    GIVEN a SIREN that is not in the base
    WHEN fetching the banner
    THEN 422 « introuvable »
    """
    response = await authenticated_async_client.get(URL, params={"opId": "999999999"})

    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["type"] == "value_error.authorization"


@pytest.mark.asyncio
async def test_missing_op_id_is_rejected(authenticated_async_client: AsyncClient):
    """
    GIVEN no opId
    WHEN fetching the banner
    THEN 422
    """
    response = await authenticated_async_client.get(URL)

    assert response.status_code == 422, response.text
