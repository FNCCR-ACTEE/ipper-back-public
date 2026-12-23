"""Integration tests for the data-collection consent endpoints (Enedis + GRDF)."""

from datetime import date, timedelta

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database_util import async_insert_and_commit
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.consentement_collecte import ConsentementCollecte
from app.models.organisme_public import OrganismePublic

from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


def _create_url(provider: ConsentementProviderEnum) -> str:
    return f"consentements/collecte?provider={provider.value}"


TITULAIRE = {
    "raisonSociale": "Commune Consent",
    "courriel": "energie@commune.fr",
    "telephone": "0612345678",
    "dateFin": (date.today() + timedelta(days=365)).isoformat(),
    "texteConsentementVersion": "grdf-v1",
}


def _valid_payload(
    op_id: str, provider: ConsentementProviderEnum = ConsentementProviderEnum.enedis
) -> dict:
    payload = {
        "opId": op_id,
        "dataCollectionAccepted": True,
        "privacyNoticeAcknowledged": True,
    }
    if provider == ConsentementProviderEnum.grdf:
        payload["titulaire"] = dict(TITULAIRE)
    return payload


@pytest.fixture(params=list(ConsentementProviderEnum))
def provider(request) -> ConsentementProviderEnum:
    return request.param


@pytest.mark.asyncio
async def test_create_consent_success(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    provider: ConsentementProviderEnum,
):
    """GIVEN a user with admin role on OP, WHEN POST with both checkboxes true,
    THEN a consent row is inserted for the given provider and 201 is returned."""
    op = OrganismePublic(
        id="111000111",
        nom="Commune Consent",
        type_op=TypeOpEnum.commune,
    )
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=user_token["user"],
        role=RoleEnum.admin,
    )

    response = await authenticated_async_client.post(
        build_api_url(_create_url(provider)),
        json=_valid_payload(op.id, provider),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["opId"] == op.id
    assert body["provider"] == provider.value
    assert body["status"] == "active"
    assert body["grantedById"] == str(user_token["user"].id)
    assert body["revokedAt"] is None

    result = await integration_db_session.execute(
        select(ConsentementCollecte).where(
            ConsentementCollecte.op_id == op.id,
            ConsentementCollecte.provider == provider.value,
        )
    )
    rows = result.scalars().all()
    assert len(rows) == 1
    assert rows[0].status == ConsentementCollecteStatutEnum.active.value


@pytest.mark.asyncio
async def test_create_consent_rejects_unchecked_checkbox(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    provider: ConsentementProviderEnum,
):
    """422 when either checkbox is false."""
    op = OrganismePublic(
        id="111000222",
        nom="Commune UnChecked",
        type_op=TypeOpEnum.commune,
    )
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=user_token["user"],
        role=RoleEnum.admin,
    )

    response = await authenticated_async_client.post(
        build_api_url(_create_url(provider)),
        json={
            "opId": op.id,
            "dataCollectionAccepted": True,
            "privacyNoticeAcknowledged": False,
        },
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_create_consent_conflict_when_active_exists(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    provider: ConsentementProviderEnum,
):
    """409 when an active consent already exists for this (OP, provider)."""
    op = OrganismePublic(
        id="111000333",
        nom="Commune Dup",
        type_op=TypeOpEnum.commune,
    )
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=user_token["user"],
        role=RoleEnum.admin,
    )

    first = await authenticated_async_client.post(
        build_api_url(_create_url(provider)),
        json=_valid_payload(op.id, provider),
    )
    assert first.status_code == 201

    second = await authenticated_async_client.post(
        build_api_url(_create_url(provider)),
        json=_valid_payload(op.id, provider),
    )
    assert second.status_code == 409


@pytest.mark.asyncio
async def test_create_consent_forbidden_without_op_role(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    provider: ConsentementProviderEnum,
):
    """A user with no role on the OP gets a 422 unauthorized body-field error."""
    op = OrganismePublic(
        id="111000444",
        nom="Commune NoRole",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    response = await authenticated_async_client.post(
        build_api_url(_create_url(provider)),
        json=_valid_payload(op.id, provider),
    )
    # authorize(body:op_id) returns 422 validation error for unauthorized body fields
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_create_consent_rejects_invalid_provider(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """422 when the URL provider is not a known ConsentementProviderEnum value."""
    op = OrganismePublic(
        id="111000777",
        nom="Commune BadProvider",
        type_op=TypeOpEnum.commune,
    )
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=user_token["user"],
        role=RoleEnum.admin,
    )

    response = await authenticated_async_client.post(
        build_api_url("consentements/collecte?provider=edf"),
        json=_valid_payload(op.id),
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_create_consent_rejects_missing_provider(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """422 when the URL has no `provider` query param (required field)."""
    op = OrganismePublic(
        id="111000999",
        nom="Commune NoProvider",
        type_op=TypeOpEnum.commune,
    )
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=user_token["user"],
        role=RoleEnum.admin,
    )

    response = await authenticated_async_client.post(
        build_api_url("consentements/collecte"),
        json=_valid_payload(op.id),
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_enedis_and_grdf_consents_coexist_for_same_op(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN an active Enedis consent for an OP, WHEN granting a GRDF consent
    for the same OP, THEN both consents are active in DB and the per-provider
    uniqueness invariant holds."""
    op = OrganismePublic(
        id="111000888",
        nom="Commune Both",
        type_op=TypeOpEnum.commune,
    )
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=user_token["user"],
        role=RoleEnum.admin,
    )

    enedis = await authenticated_async_client.post(
        build_api_url(_create_url(ConsentementProviderEnum.enedis)),
        json=_valid_payload(op.id),
    )
    assert enedis.status_code == 201, enedis.text

    grdf = await authenticated_async_client.post(
        build_api_url(_create_url(ConsentementProviderEnum.grdf)),
        json=_valid_payload(op.id, ConsentementProviderEnum.grdf),
    )
    assert grdf.status_code == 201, grdf.text

    result = await integration_db_session.execute(
        select(ConsentementCollecte).where(
            ConsentementCollecte.op_id == op.id,
            ConsentementCollecte.status == ConsentementCollecteStatutEnum.active.value,
        )
    )
    rows = result.scalars().all()
    providers = {row.provider for row in rows}
    assert providers == {
        ConsentementProviderEnum.enedis.value,
        ConsentementProviderEnum.grdf.value,
    }
