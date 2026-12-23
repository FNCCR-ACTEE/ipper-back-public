"""Integration tests for the admin consent endpoints (Enedis + GRDF)."""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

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
from app.models.user import User
from app.models.user_role import UserRole

from tests.utils import build_api_url


def _revoke_url(consentement_id) -> str:
    return f"consentements/collecte/{consentement_id}/revoke"


LIST_URL = "consentements/collecte"


def _list_params(provider: ConsentementProviderEnum) -> dict:
    return {"provider": provider.value}


@pytest.fixture(params=list(ConsentementProviderEnum))
def provider(request) -> ConsentementProviderEnum:
    return request.param


@pytest.fixture
async def admin_authenticated_async_client(
    user_token: dict,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
) -> AsyncClient:
    """Promote the already-authenticated user to ipper_admin global role."""
    admin_role = UserRole(
        user_id=user_token["user"].id,
        role=RoleEnum.ipper_admin,
        op_id=None,
    )
    integration_db_session.add(admin_role)
    await integration_db_session.commit()
    return authenticated_async_client


@pytest.mark.asyncio
async def test_revoke_consent_success(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    provider: ConsentementProviderEnum,
):
    op = OrganismePublic(
        id="222000111",
        nom="Commune AdminRevoke",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    consent = ConsentementCollecte(
        op_id=op.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    await async_insert_and_commit(integration_db_session, consent)

    # The requester must belong to the consent's OP.
    await async_insert_and_commit(
        integration_db_session,
        UserRole(user_id=user_token["user"].id, op_id=op.id, role=RoleEnum.editor),
    )

    requester_id = str(user_token["user"].id)
    response = await admin_authenticated_async_client.post(
        build_api_url(_revoke_url(consent.id)),
        json={"revokeRequestedById": requester_id},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == provider.value
    assert body["status"] == "revoked"
    assert body["revokeRequestedById"] == requester_id
    assert body["revokedAt"] is not None

    result = await integration_db_session.execute(
        select(ConsentementCollecte).where(ConsentementCollecte.id == consent.id)
    )
    refreshed = result.scalar_one()
    assert refreshed.status == ConsentementCollecteStatutEnum.revoked.value
    assert refreshed.revoked_at is not None
    assert str(refreshed.revoke_requested_by_id) == requester_id


@pytest.mark.asyncio
async def test_revoke_consent_conflict_when_already_revoked(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    provider: ConsentementProviderEnum,
):
    op = OrganismePublic(
        id="222000222",
        nom="Commune AlreadyRevoked",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    consent = ConsentementCollecte(
        op_id=op.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.revoked.value,
    )
    await async_insert_and_commit(integration_db_session, consent)

    response = await admin_authenticated_async_client.post(
        build_api_url(_revoke_url(consent.id)),
        json={"revokeRequestedById": str(user_token["user"].id)},
    )
    assert response.status_code == 409


@pytest.mark.asyncio
async def test_revoke_consent_422_when_requester_unknown(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    provider: ConsentementProviderEnum,
):
    """422 (not a raw 500 FK violation) when revokeRequestedById is not a user."""
    op = OrganismePublic(
        id="222000999",
        nom="Commune UnknownRequester",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    consent = ConsentementCollecte(
        op_id=op.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    await async_insert_and_commit(integration_db_session, consent)

    response = await admin_authenticated_async_client.post(
        build_api_url(_revoke_url(consent.id)),
        json={"revokeRequestedById": str(uuid4())},
    )
    assert response.status_code == 422, response.text
    assert response.json()["name"] == "ConsentementRevokeRequesterNotFoundError"

    # The consent must remain active — the revoke was rejected before commit.
    result = await integration_db_session.execute(
        select(ConsentementCollecte).where(ConsentementCollecte.id == consent.id)
    )
    refreshed = result.scalar_one()
    assert refreshed.status == ConsentementCollecteStatutEnum.active.value
    assert refreshed.revoked_at is None
    assert refreshed.revoke_requested_by_id is None


@pytest.mark.asyncio
async def test_revoke_consent_422_when_requester_not_in_op(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    provider: ConsentementProviderEnum,
):
    """422 when the requester exists but has no role on the consent's OP."""
    op = OrganismePublic(
        id="222000444",
        nom="Commune RequesterNotInOp",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    other_op = OrganismePublic(
        id="222000555",
        nom="Commune OtherOp",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, other_op)

    # Requester belongs to another OP, not the consent's one.
    requester = User(
        id=uuid4(),
        email="requester.other.op@example.com",
        is_active=True,
        is_pending=False,
    )
    await async_insert_and_commit(integration_db_session, requester)
    await async_insert_and_commit(
        integration_db_session,
        UserRole(user_id=requester.id, op_id=other_op.id, role=RoleEnum.editor),
    )

    consent = ConsentementCollecte(
        op_id=op.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    await async_insert_and_commit(integration_db_session, consent)

    response = await admin_authenticated_async_client.post(
        build_api_url(_revoke_url(consent.id)),
        json={"revokeRequestedById": str(requester.id)},
    )
    assert response.status_code == 422, response.text
    assert response.json()["name"] == "ConsentementRevokeRequesterNotFoundError"

    result = await integration_db_session.execute(
        select(ConsentementCollecte).where(ConsentementCollecte.id == consent.id)
    )
    refreshed = result.scalar_one()
    assert refreshed.status == ConsentementCollecteStatutEnum.active.value
    assert refreshed.revoke_requested_by_id is None


@pytest.mark.asyncio
async def test_revoke_consent_422_when_requester_has_only_global_role(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    provider: ConsentementProviderEnum,
):
    """A global role (op_id NULL) does not count as OP membership."""
    op = OrganismePublic(
        id="222000666",
        nom="Commune GlobalRequester",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    consent = ConsentementCollecte(
        op_id=op.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    await async_insert_and_commit(integration_db_session, consent)

    # The authenticated admin only holds the ipper_admin global role.
    response = await admin_authenticated_async_client.post(
        build_api_url(_revoke_url(consent.id)),
        json={"revokeRequestedById": str(user_token["user"].id)},
    )
    assert response.status_code == 422, response.text
    assert response.json()["name"] == "ConsentementRevokeRequesterNotFoundError"


@pytest.mark.asyncio
async def test_revoke_consent_404_for_unknown_id(
    admin_authenticated_async_client: AsyncClient,
    user_token: dict,
    provider: ConsentementProviderEnum,
):
    response = await admin_authenticated_async_client.post(
        build_api_url(_revoke_url(uuid4())),
        json={"revokeRequestedById": str(user_token["user"].id)},
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_revoke_consent_forbidden_for_non_global_admin(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    provider: ConsentementProviderEnum,
):
    op = OrganismePublic(
        id="222000333",
        nom="Commune Forbidden",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    consent = ConsentementCollecte(
        op_id=op.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    await async_insert_and_commit(integration_db_session, consent)

    response = await authenticated_async_client.post(
        build_api_url(_revoke_url(consent.id)),
        json={"revokeRequestedById": str(user_token["user"].id)},
    )
    # load_and_authorize returns 404 to hide resource existence
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_list_consents_returns_all_ordered_asc(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    provider: ConsentementProviderEnum,
):
    op = OrganismePublic(
        id="222000444",
        nom="Commune List",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    now = datetime.now(UTC)
    older = ConsentementCollecte(
        op_id=op.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.revoked.value,
        created_at=now - timedelta(days=2),
        revoked_at=now - timedelta(days=1),
    )
    newer = ConsentementCollecte(
        op_id=op.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
        created_at=now,
    )
    await async_insert_and_commit(integration_db_session, older)
    await async_insert_and_commit(integration_db_session, newer)

    response = await admin_authenticated_async_client.get(
        build_api_url(LIST_URL), params=_list_params(provider)
    )
    assert response.status_code == 200, response.text
    body = response.json()

    ids = [
        item["id"] for item in body["items"] if item["organismePublic"]["id"] == op.id
    ]
    assert ids == [str(older.id), str(newer.id)]
    assert body["total"] == len(body["items"])
    # All listed rows are scoped to the requested provider.
    assert all(item["provider"] == provider.value for item in body["items"])


@pytest.mark.asyncio
async def test_list_consents_exposes_grdf_holder_and_validity(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """GIVEN a GRDF consent with its holder and validity period, WHEN the
    consents are listed, THEN the item carries them (expiry banner of the
    front); an Enedis consent carries none."""
    op = OrganismePublic(
        id="222000477",
        nom="Commune Echeance",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)
    date_debut = date.today()
    date_fin = date_debut + timedelta(days=3 * 365)
    grdf = ConsentementCollecte(
        op_id=op.id,
        provider=ConsentementProviderEnum.grdf.value,
        status=ConsentementCollecteStatutEnum.active.value,
        titulaire_raison_sociale="Commune Echeance",
        titulaire_courriel="energie@commune-echeance.fr",
        titulaire_telephone="0612345678",
        date_debut=date_debut,
        date_fin=date_fin,
        texte_consentement_version="grdf-v1",
    )
    enedis = ConsentementCollecte(
        op_id=op.id,
        provider=ConsentementProviderEnum.enedis.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    await async_insert_and_commit(integration_db_session, grdf)
    await async_insert_and_commit(integration_db_session, enedis)

    response = await admin_authenticated_async_client.get(
        build_api_url(LIST_URL), params={"opId": op.id}
    )

    assert response.status_code == 200, response.text
    items = {item["provider"]: item for item in response.json()["items"]}
    assert items["grdf"]["titulaireRaisonSociale"] == "Commune Echeance"
    assert items["grdf"]["titulaireCourriel"] == "energie@commune-echeance.fr"
    assert items["grdf"]["titulaireTelephone"] == "0612345678"
    assert items["grdf"]["dateDebut"] == date_debut.isoformat()
    assert items["grdf"]["dateFin"] == date_fin.isoformat()
    assert items["grdf"]["texteConsentementVersion"] == "grdf-v1"
    assert items["enedis"]["dateFin"] is None
    assert items["enedis"]["titulaireRaisonSociale"] is None


@pytest.mark.asyncio
async def test_list_consents_filters_by_op_id(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    provider: ConsentementProviderEnum,
):
    op_a = OrganismePublic(
        id="222000555",
        nom="Commune A",
        type_op=TypeOpEnum.commune,
    )
    op_b = OrganismePublic(
        id="222000666",
        nom="Commune B",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op_a)
    await async_insert_and_commit(integration_db_session, op_b)

    consent_a = ConsentementCollecte(
        op_id=op_a.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    consent_b = ConsentementCollecte(
        op_id=op_b.id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    await async_insert_and_commit(integration_db_session, consent_a)
    await async_insert_and_commit(integration_db_session, consent_b)

    response = await admin_authenticated_async_client.get(
        build_api_url(LIST_URL),
        params={"opId": op_a.id, **_list_params(provider)},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert all(item["organismePublic"]["id"] == op_a.id for item in body["items"])
    assert body["total"] == len(body["items"])


@pytest.mark.asyncio
async def test_list_consents_scoped_to_provider(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """GIVEN both an Enedis and a GRDF consent for an OP, WHEN listing one
    provider, THEN only that provider's rows are returned."""
    op = OrganismePublic(
        id="222000777",
        nom="Commune Scoped",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    enedis_row = ConsentementCollecte(
        op_id=op.id,
        provider=ConsentementProviderEnum.enedis.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    grdf_row = ConsentementCollecte(
        op_id=op.id,
        provider=ConsentementProviderEnum.grdf.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    await async_insert_and_commit(integration_db_session, enedis_row)
    await async_insert_and_commit(integration_db_session, grdf_row)

    enedis_resp = await admin_authenticated_async_client.get(
        build_api_url(LIST_URL),
        params={"opId": op.id, **_list_params(ConsentementProviderEnum.enedis)},
    )
    grdf_resp = await admin_authenticated_async_client.get(
        build_api_url(LIST_URL),
        params={"opId": op.id, **_list_params(ConsentementProviderEnum.grdf)},
    )

    assert enedis_resp.status_code == 200
    assert grdf_resp.status_code == 200

    enedis_ids = {item["id"] for item in enedis_resp.json()["items"]}
    grdf_ids = {item["id"] for item in grdf_resp.json()["items"]}
    assert str(enedis_row.id) in enedis_ids
    assert str(grdf_row.id) not in enedis_ids
    assert str(grdf_row.id) in grdf_ids
    assert str(enedis_row.id) not in grdf_ids


@pytest.mark.asyncio
async def test_list_consents_returns_all_providers_when_no_filter(
    admin_authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """GIVEN one Enedis and one GRDF consent on the same OP, WHEN listing
    without provider filter, THEN both rows are returned."""
    op = OrganismePublic(
        id="222000888",
        nom="Commune NoFilter",
        type_op=TypeOpEnum.commune,
    )
    await async_insert_and_commit(integration_db_session, op)

    enedis_row = ConsentementCollecte(
        op_id=op.id,
        provider=ConsentementProviderEnum.enedis.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    grdf_row = ConsentementCollecte(
        op_id=op.id,
        provider=ConsentementProviderEnum.grdf.value,
        status=ConsentementCollecteStatutEnum.active.value,
    )
    await async_insert_and_commit(integration_db_session, enedis_row)
    await async_insert_and_commit(integration_db_session, grdf_row)

    response = await admin_authenticated_async_client.get(
        build_api_url(LIST_URL), params={"opId": op.id}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    providers_returned = {item["provider"] for item in body["items"]}
    assert ConsentementProviderEnum.enedis.value in providers_returned
    assert ConsentementProviderEnum.grdf.value in providers_returned


@pytest.mark.asyncio
async def test_list_consents_forbidden_for_non_global_admin(
    authenticated_async_client: AsyncClient,
    provider: ConsentementProviderEnum,
):
    response = await authenticated_async_client.get(
        build_api_url(LIST_URL), params=_list_params(provider)
    )
    assert response.status_code == 403
