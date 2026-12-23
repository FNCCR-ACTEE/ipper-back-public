"""Integration tests for the organisme public creation request endpoints.

Covers IS-1786 (entity, admin queue, accept / refuse), IS-1810 (request created
from the user's ProConnect context, no client-supplied SIREN) and IS-1811 /
IS-1814 (referencing state at (re)connection, "sent by me" flag).
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.demande_creation_op_source import DemandeCreationOpSourceEnum
from app.enums.demande_creation_op_state import DemandeCreationOpStateEnum
from app.enums.demande_creation_op_status import DemandeCreationOpStatusEnum
from app.enums.organisme_public_source import OrganismePublicSourceEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.demande_creation_op import DemandeCreationOp
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.models.user_role import UserRole

from tests.factory.demande_creation_op import DemandeCreationOpFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.utils import build_api_url


BASE_URL = "demandes-creation-op"
# SIREN of the authenticated test user (first 9 chars of its ProConnect SIRET).
SIREN = "219400801"
USER_SIRET = "21940080100012"
REQUESTER_IDENTITY_KEYS = {
    "requestedById",
    "requestedByEmail",
    "requestedByPrenom",
    "requestedByNom",
}


@pytest.fixture(autouse=True)
def _user_siret(new_user: User) -> None:
    """Give the test user a real-looking SIRET before ``user_token`` inserts it.

    The conftest default (``00000000000000``) would collide with the first
    ``OrganismePublicFactory`` id (``000000000``).
    """
    new_user.proconnect_siret = USER_SIRET


@pytest.fixture
def user_without_siret(new_user: User) -> User:
    """Test user whose ProConnect account carries no SIRET (must run before ``user_token``)."""
    new_user.proconnect_siret = None
    return new_user


@pytest.fixture
def user_with_api_entreprise_nom(new_user: User) -> User:
    """Test user with the organisme name snapshot taken at login."""
    new_user.api_entreprise_nom = "MINISTERE DE LA DEFENSE"
    return new_user


@pytest.fixture
async def global_admin_client(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
) -> AsyncClient:
    """Authenticated user promoted to the global ``ipper_admin`` role."""
    integration_db_session.add(
        UserRole(
            user_id=user_token["user"].id,
            op_id=None,
            role=RoleEnum.ipper_admin,
            is_inherited=False,
        )
    )
    await integration_db_session.commit()
    return authenticated_async_client


async def _get_op(db: AsyncSession, siren: str) -> OrganismePublic | None:
    result = await db.execute(
        select(OrganismePublic).where(OrganismePublic.id == siren)
    )
    return result.scalar_one_or_none()


async def _get_demandes(db: AsyncSession, siren: str) -> list[DemandeCreationOp]:
    result = await db.execute(
        select(DemandeCreationOp)
        .where(DemandeCreationOp.siren == siren)
        .order_by(DemandeCreationOp.created_at)
    )
    return list(result.scalars().all())


# --- POST /demandes-creation-op -------------------------------------------


@pytest.mark.asyncio
async def test_create_unauthenticated_401(async_integration_client: AsyncClient):
    """
    GIVEN no bearer token
    WHEN POST /demandes-creation-op
    THEN 401 is returned.
    """
    response = await async_integration_client.post(build_api_url(BASE_URL))
    assert response.status_code == 401, response.text


@pytest.mark.asyncio
async def test_create_without_siret_422(
    user_without_siret: User,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """
    GIVEN an authenticated user whose ProConnect account has no SIRET
    WHEN POST /demandes-creation-op
    THEN 422 DemandeCreationOpSirenIndisponibleError is returned and nothing is stored.
    """
    response = await authenticated_async_client.post(build_api_url(BASE_URL))

    assert response.status_code == 422, response.text
    assert response.json()["name"] == "DemandeCreationOpSirenIndisponibleError"
    assert (
        await integration_db_session.execute(select(DemandeCreationOp))
    ).scalars().all() == []


@pytest.mark.asyncio
async def test_create_rejects_existing_op_409(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN an organisme public already referenced with the user's SIREN
    WHEN POST /demandes-creation-op
    THEN 409 OrganismePublicAlreadyExistsError is returned and no request is stored.
    """
    await OrganismePublicFactory.create(session=integration_db_session, id=SIREN)

    response = await authenticated_async_client.post(build_api_url(BASE_URL))

    assert response.status_code == 409, response.text
    assert response.json()["name"] == "OrganismePublicAlreadyExistsError"
    assert await _get_demandes(integration_db_session, SIREN) == []


@pytest.mark.asyncio
async def test_create_rejects_duplicate_pending_409(
    authenticated_async_client: AsyncClient,
):
    """
    GIVEN a pending request already recorded for the user's SIREN
    WHEN POST /demandes-creation-op again
    THEN 409 DemandeCreationOpDuplicateError is returned.
    """
    first = await authenticated_async_client.post(build_api_url(BASE_URL))
    assert first.status_code == 201, first.text

    second = await authenticated_async_client.post(build_api_url(BASE_URL))

    assert second.status_code == 409, second.text
    assert second.json()["name"] == "DemandeCreationOpDuplicateError"


@pytest.mark.asyncio
async def test_create_rejects_pending_from_another_user_409(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a pending request for the user's SIREN submitted by a colleague
    WHEN POST /demandes-creation-op
    THEN 409 DemandeCreationOpDuplicateError is returned (one pending per SIREN,
         whoever asked).
    """
    await DemandeCreationOpFactory.create(session=integration_db_session, siren=SIREN)

    response = await authenticated_async_client.post(build_api_url(BASE_URL))

    assert response.status_code == 409, response.text
    assert response.json()["name"] == "DemandeCreationOpDuplicateError"


@pytest.mark.asyncio
async def test_create_success_201_records_siren_source_author_and_snapshot(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an authenticated user with no role, an unreferenced public SIREN on
          the ProConnect SIRET and no name snapshot on the account
    WHEN POST /demandes-creation-op (no body)
    THEN a pending request is stored for the user's SIREN with
         source=web_service, the author, the request date and the name from
         the (mocked) external lookup.
    """
    response = await authenticated_async_client.post(build_api_url(BASE_URL))

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["siren"] == SIREN
    assert body["status"] == DemandeCreationOpStatusEnum.pending.value
    assert body["source"] == DemandeCreationOpSourceEnum.web_service.value
    assert body["requestedById"] == str(user_token["user"].id)
    assert body["requestedByEmail"] == user_token["user"].email
    assert body["requestedByPrenom"] == user_token["user"].prenom
    assert body["requestedByNom"] == user_token["user"].nom
    assert body["requestedAt"] is not None
    assert body["nom"] == "Mocked External OP"
    assert body["processedAt"] is None
    assert body["processedById"] is None
    assert body["createdOpId"] is None

    stored = (await _get_demandes(integration_db_session, SIREN))[0]
    assert stored.status == DemandeCreationOpStatusEnum.pending
    assert stored.requested_by_id == user_token["user"].id


@pytest.mark.asyncio
async def test_create_ignores_client_supplied_siren_and_nom(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a client trying to submit another SIREN / name in the body
    WHEN POST /demandes-creation-op
    THEN the body is ignored: the stored SIREN is the user's own.
    """
    response = await authenticated_async_client.post(
        build_api_url(BASE_URL), json={"siren": "123456789", "nom": "Hacked"}
    )

    assert response.status_code == 201, response.text
    assert response.json()["siren"] == SIREN
    assert response.json()["nom"] == "Mocked External OP"
    assert await _get_demandes(integration_db_session, "123456789") == []


@pytest.mark.asyncio
async def test_create_uses_api_entreprise_nom_over_external_lookup(
    user_with_api_entreprise_nom: User,
    authenticated_async_client: AsyncClient,
    mock_lookup_siren_external: AsyncMock,
):
    """
    GIVEN a user whose account carries the organisme name snapshot from login
    WHEN POST /demandes-creation-op
    THEN that name is stored and the external API is not called again.
    """
    response = await authenticated_async_client.post(build_api_url(BASE_URL))

    assert response.status_code == 201, response.text
    assert response.json()["nom"] == "MINISTERE DE LA DEFENSE"
    mock_lookup_siren_external.assert_not_called()


@pytest.mark.asyncio
async def test_create_when_external_lookup_fails_still_201(
    authenticated_async_client: AsyncClient,
):
    """
    GIVEN no name snapshot on the account and the external SIREN lookup raises
    WHEN POST /demandes-creation-op
    THEN the request is still recorded (201) with an empty name.
    """
    with patch(
        "app.services.organisme_public.lookup_siren_external",
        AsyncMock(side_effect=RuntimeError("API down")),
    ):
        response = await authenticated_async_client.post(build_api_url(BASE_URL))

    assert response.status_code == 201, response.text
    assert response.json()["nom"] is None


@pytest.mark.asyncio
async def test_create_after_refusal_creates_new_row_and_keeps_old(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a refused request for the user's SIREN
    WHEN POST /demandes-creation-op
    THEN a new pending row is created and the refused one is kept untouched.
    """
    refused = await DemandeCreationOpFactory.create(
        session=integration_db_session,
        siren=SIREN,
        status=DemandeCreationOpStatusEnum.refused,
    )

    response = await authenticated_async_client.post(build_api_url(BASE_URL))

    assert response.status_code == 201, response.text
    rows = await _get_demandes(integration_db_session, SIREN)
    assert {r.status for r in rows} == {
        DemandeCreationOpStatusEnum.refused,
        DemandeCreationOpStatusEnum.pending,
    }
    assert len(rows) == 2
    await integration_db_session.refresh(refused)
    assert refused.status == DemandeCreationOpStatusEnum.refused


# --- GET /demandes-creation-op/state ----------------------------------------


@pytest.mark.asyncio
async def test_state_unauthenticated_401(async_integration_client: AsyncClient):
    """
    GIVEN no bearer token
    WHEN GET /demandes-creation-op/state
    THEN 401 is returned.
    """
    response = await async_integration_client.get(build_api_url(f"{BASE_URL}/state"))
    assert response.status_code == 401, response.text


@pytest.mark.asyncio
async def test_state_without_siret_422(
    user_without_siret: User, authenticated_async_client: AsyncClient
):
    """
    GIVEN a user whose ProConnect account has no SIRET
    WHEN GET /demandes-creation-op/state
    THEN 422 DemandeCreationOpSirenIndisponibleError is returned.
    """
    response = await authenticated_async_client.get(build_api_url(f"{BASE_URL}/state"))

    assert response.status_code == 422, response.text
    assert response.json()["name"] == "DemandeCreationOpSirenIndisponibleError"


@pytest.mark.asyncio
async def test_state_op_referenced_wins_over_request_status(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN the user's SIREN referenced as an organisme public and an older
          refused request for it
    WHEN GET /demandes-creation-op/state
    THEN state is op_referenced with the OP name, and no request info is returned.
    """
    await OrganismePublicFactory.create(
        session=integration_db_session, id=SIREN, nom="Ville de Vincennes"
    )
    await DemandeCreationOpFactory.create(
        session=integration_db_session,
        siren=SIREN,
        status=DemandeCreationOpStatusEnum.refused,
    )

    response = await authenticated_async_client.get(build_api_url(f"{BASE_URL}/state"))

    assert response.status_code == 200, response.text
    assert response.json() == {
        "state": DemandeCreationOpStateEnum.op_referenced.value,
        "siren": SIREN,
        "nom": "Ville de Vincennes",
        "requestedAt": None,
        "requestedByMe": None,
    }


@pytest.mark.asyncio
async def test_state_no_request_returns_account_snapshot_nom(
    user_with_api_entreprise_nom: User, authenticated_async_client: AsyncClient
):
    """
    GIVEN an unreferenced SIREN with no request
    WHEN GET /demandes-creation-op/state
    THEN state is no_request with the organisme name captured on the account.
    """
    response = await authenticated_async_client.get(build_api_url(f"{BASE_URL}/state"))

    assert response.status_code == 200, response.text
    assert response.json() == {
        "state": DemandeCreationOpStateEnum.no_request.value,
        "siren": SIREN,
        "nom": "MINISTERE DE LA DEFENSE",
        "requestedAt": None,
        "requestedByMe": None,
    }


@pytest.mark.asyncio
async def test_state_pending_sent_by_me(authenticated_async_client: AsyncClient):
    """
    GIVEN a request just submitted by the current user
    WHEN GET /demandes-creation-op/state
    THEN state is pending, requestedByMe is true and the request date is set.
    """
    created = await authenticated_async_client.post(build_api_url(BASE_URL))
    assert created.status_code == 201, created.text

    response = await authenticated_async_client.get(build_api_url(f"{BASE_URL}/state"))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == DemandeCreationOpStateEnum.pending.value
    assert body["siren"] == SIREN
    assert body["nom"] == "Mocked External OP"
    assert body["requestedByMe"] is True
    assert body["requestedAt"] == created.json()["requestedAt"]


@pytest.mark.asyncio
async def test_state_pending_sent_by_colleague_hides_identity(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a pending request for the user's SIREN submitted by another user
    WHEN GET /demandes-creation-op/state
    THEN state is pending, requestedByMe is false and the response carries no
         requester identity (IS-1814).
    """
    await DemandeCreationOpFactory.create(
        session=integration_db_session, siren=SIREN, nom="Syndicat du Val"
    )

    response = await authenticated_async_client.get(build_api_url(f"{BASE_URL}/state"))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == DemandeCreationOpStateEnum.pending.value
    assert body["requestedByMe"] is False
    assert body["nom"] == "Syndicat du Val"
    assert body["requestedAt"] is not None
    assert REQUESTER_IDENTITY_KEYS.isdisjoint(body.keys())


@pytest.mark.asyncio
async def test_state_refused_sent_by_colleague(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a refused request for the user's SIREN submitted by another user
    WHEN GET /demandes-creation-op/state
    THEN state is refused and requestedByMe is false.
    """
    await DemandeCreationOpFactory.create(
        session=integration_db_session,
        siren=SIREN,
        status=DemandeCreationOpStatusEnum.refused,
    )

    response = await authenticated_async_client.get(build_api_url(f"{BASE_URL}/state"))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == DemandeCreationOpStateEnum.refused.value
    assert body["requestedByMe"] is False
    assert REQUESTER_IDENTITY_KEYS.isdisjoint(body.keys())


@pytest.mark.asyncio
async def test_state_follows_most_recent_request(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN an older refused request and a newer pending one for the SIREN
    WHEN GET /demandes-creation-op/state
    THEN state is pending (the most recent request wins).
    """
    await DemandeCreationOpFactory.create(
        session=integration_db_session,
        siren=SIREN,
        status=DemandeCreationOpStatusEnum.refused,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    await DemandeCreationOpFactory.create(
        session=integration_db_session,
        siren=SIREN,
        status=DemandeCreationOpStatusEnum.pending,
        created_at=datetime(2026, 6, 1, tzinfo=UTC),
    )

    response = await authenticated_async_client.get(build_api_url(f"{BASE_URL}/state"))

    assert response.status_code == 200, response.text
    assert response.json()["state"] == DemandeCreationOpStateEnum.pending.value


@pytest.mark.asyncio
async def test_state_accepted_request_without_op_is_no_request(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN an accepted request for the SIREN but no organisme public row anymore
    WHEN GET /demandes-creation-op/state
    THEN state is no_request (a new request is possible).
    """
    await DemandeCreationOpFactory.create(
        session=integration_db_session,
        siren=SIREN,
        status=DemandeCreationOpStatusEnum.accepted,
    )

    response = await authenticated_async_client.get(build_api_url(f"{BASE_URL}/state"))

    assert response.status_code == 200, response.text
    assert response.json()["state"] == DemandeCreationOpStateEnum.no_request.value


# --- GET /demandes-creation-op/mine ---------------------------------------


@pytest.mark.asyncio
async def test_list_mine_returns_only_own_requests(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a request from another user and one from the current user
    WHEN GET /demandes-creation-op/mine
    THEN only the current user's request is returned.
    """
    await DemandeCreationOpFactory.create(session=integration_db_session)
    own = await authenticated_async_client.post(build_api_url(BASE_URL))
    assert own.status_code == 201, own.text

    response = await authenticated_async_client.get(build_api_url(f"{BASE_URL}/mine"))

    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["siren"] for item in body] == [SIREN]


# --- Admin gating ----------------------------------------------------------


@pytest.mark.asyncio
async def test_list_as_non_admin_403(authenticated_async_client: AsyncClient):
    """
    GIVEN an authenticated user without a global IPPER role
    WHEN GET /demandes-creation-op
    THEN 403 is returned.
    """
    response = await authenticated_async_client.get(build_api_url(BASE_URL))
    assert response.status_code == 403, response.text


@pytest.mark.asyncio
async def test_accept_and_refuse_as_non_admin_403(
    authenticated_async_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a pending request and a user without a global IPPER role
    WHEN POST accept / refuse
    THEN 403 is returned and the request stays pending.
    """
    demande = await DemandeCreationOpFactory.create(session=integration_db_session)

    accept = await authenticated_async_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/accept"), json={"typeOp": "commune"}
    )
    refuse = await authenticated_async_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/refuse"),
        json={"refusalReason": "non"},
    )

    assert accept.status_code == 403, accept.text
    assert refuse.status_code == 403, refuse.text
    await integration_db_session.refresh(demande)
    assert demande.status == DemandeCreationOpStatusEnum.pending


# --- GET /demandes-creation-op (back-office queue) -------------------------


@pytest.mark.asyncio
async def test_list_as_admin_paginated_with_status_filter_and_counts(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN two pending, one accepted and one refused requests
    WHEN GET /demandes-creation-op?status=pending&pageSize=1
    THEN one pending row is returned, total=2, and counts reflect every status
         regardless of the status filter.
    """
    await DemandeCreationOpFactory.create(session=integration_db_session)
    await DemandeCreationOpFactory.create(session=integration_db_session)
    await DemandeCreationOpFactory.create(
        session=integration_db_session, status=DemandeCreationOpStatusEnum.accepted
    )
    await DemandeCreationOpFactory.create(
        session=integration_db_session, status=DemandeCreationOpStatusEnum.refused
    )

    response = await global_admin_client.get(
        build_api_url(BASE_URL), params={"status": "pending", "pageSize": 1}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["status"] == "pending"
    assert body["total"] == 2
    assert body["totalPages"] == 2
    assert body["counts"] == {"pending": 2, "accepted": 1, "refused": 1}


@pytest.mark.asyncio
async def test_list_as_admin_search_by_siren_and_nom(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN requests with distinct SIRENs and names
    WHEN GET /demandes-creation-op?search=...
    THEN the search matches on SIREN (spaces ignored) and on the name.
    """
    await DemandeCreationOpFactory.create(
        session=integration_db_session, siren="111222333", nom="Ville de Test"
    )
    await DemandeCreationOpFactory.create(
        session=integration_db_session, siren="444555666", nom="Syndicat du Val"
    )

    by_siren = await global_admin_client.get(
        build_api_url(BASE_URL), params={"search": "111 222"}
    )
    by_nom = await global_admin_client.get(
        build_api_url(BASE_URL), params={"search": "syndicat"}
    )

    assert [i["siren"] for i in by_siren.json()["items"]] == ["111222333"]
    assert [i["siren"] for i in by_nom.json()["items"]] == ["444555666"]


# --- POST /{id}/accept -----------------------------------------------------


@pytest.mark.asyncio
async def test_accept_creates_op_with_source_demande_utilisateur(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a pending request with a name snapshot
    WHEN an IPPER admin accepts it with a typeOp
    THEN the organisme public is created with source=demande_utilisateur and
         the request is closed with the admin, the date and the created OP id.
    """
    demande = await DemandeCreationOpFactory.create(
        session=integration_db_session, siren=SIREN, nom="Ville de Vincennes"
    )

    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/accept"), json={"typeOp": "commune"}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == DemandeCreationOpStatusEnum.accepted.value
    assert body["createdOpId"] == SIREN
    assert body["processedById"] == str(user_token["user"].id)
    assert body["processedByEmail"] == user_token["user"].email
    assert body["processedAt"] is not None

    op = await _get_op(integration_db_session, SIREN)
    assert op is not None
    assert op.nom == "Ville de Vincennes"
    assert op.type_op == TypeOpEnum.commune
    assert op.source == OrganismePublicSourceEnum.demande_utilisateur.value


@pytest.mark.asyncio
async def test_accept_with_explicit_nom_overrides_snapshot(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a pending request with a name snapshot
    WHEN the admin accepts it with an explicit nom
    THEN the OP is created with the admin's name.
    """
    demande = await DemandeCreationOpFactory.create(
        session=integration_db_session, siren=SIREN, nom="Snapshot"
    )

    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/accept"),
        json={"typeOp": "cc", "nom": "Communauté de communes du Val"},
    )

    assert response.status_code == 200, response.text
    op = await _get_op(integration_db_session, SIREN)
    assert op.nom == "Communauté de communes du Val"
    assert op.type_op == TypeOpEnum.cc


@pytest.mark.asyncio
async def test_accept_op_created_concurrently_returns_409(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a pending request whose OP gets created between the existence
          check and the commit (simulated by bypassing the pre-check)
    WHEN the admin accepts it
    THEN 409 OrganismePublicAlreadyExistsError is returned (not a 500 from an
         expired instance after rollback) and the request stays pending.
    """
    demande = await DemandeCreationOpFactory.create(
        session=integration_db_session, siren=SIREN, nom="Snapshot"
    )
    await OrganismePublicFactory.create(session=integration_db_session, id=SIREN)

    with patch(
        "app.services.demande_creation_op.organisme_public_service.get_op_by_siren",
        AsyncMock(return_value=None),
    ):
        response = await global_admin_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/accept"),
            json={"typeOp": "commune"},
        )

    assert response.status_code == 409, response.text
    assert response.json()["name"] == "OrganismePublicAlreadyExistsError"

    await integration_db_session.refresh(demande)
    assert demande.status == DemandeCreationOpStatusEnum.pending
    assert demande.processed_by_id is None


@pytest.mark.asyncio
async def test_accept_without_any_nom_422(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a pending request with no name snapshot
    WHEN the admin accepts it without providing a nom
    THEN 422 is returned and no OP is created.
    """
    demande = await DemandeCreationOpFactory.create(
        session=integration_db_session, siren=SIREN, nom=None
    )

    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/accept"), json={"typeOp": "commune"}
    )

    assert response.status_code == 422, response.text
    assert response.json()["name"] == "DemandeCreationOpNomRequisError"
    assert await _get_op(integration_db_session, SIREN) is None


@pytest.mark.asyncio
async def test_accept_missing_type_op_422(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a pending request
    WHEN the admin accepts it without typeOp
    THEN 422 is returned.
    """
    demande = await DemandeCreationOpFactory.create(session=integration_db_session)

    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/accept"), json={}
    )

    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_accept_when_op_created_meanwhile_409(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a pending request whose SIREN got referenced in the meantime
    WHEN the admin accepts it
    THEN 409 is returned and the request stays pending.
    """
    demande = await DemandeCreationOpFactory.create(
        session=integration_db_session, siren=SIREN
    )
    await OrganismePublicFactory.create(session=integration_db_session, id=SIREN)

    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/accept"), json={"typeOp": "commune"}
    )

    assert response.status_code == 409, response.text
    assert response.json()["name"] == "OrganismePublicAlreadyExistsError"
    await integration_db_session.refresh(demande)
    assert demande.status == DemandeCreationOpStatusEnum.pending


@pytest.mark.asyncio
async def test_accept_already_processed_400(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a refused request
    WHEN the admin tries to accept it
    THEN 400 is returned and no OP is created.
    """
    demande = await DemandeCreationOpFactory.create(
        session=integration_db_session,
        siren=SIREN,
        status=DemandeCreationOpStatusEnum.refused,
    )

    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/accept"), json={"typeOp": "commune"}
    )

    assert response.status_code == 400, response.text
    assert response.json()["name"] == "DemandeCreationOpAlreadyProcessedError"
    assert await _get_op(integration_db_session, SIREN) is None


@pytest.mark.asyncio
async def test_accept_unknown_id_404(global_admin_client: AsyncClient):
    """
    GIVEN an unknown request id
    WHEN the admin accepts it
    THEN 404 is returned.
    """
    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{uuid4()}/accept"), json={"typeOp": "commune"}
    )
    assert response.status_code == 404, response.text


# --- POST /{id}/refuse -----------------------------------------------------


@pytest.mark.asyncio
async def test_refuse_sets_reason_and_status(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a pending request
    WHEN the admin refuses it with a reason
    THEN the request is refused with the reason, the admin and the date, and
         no OP is created.
    """
    demande = await DemandeCreationOpFactory.create(
        session=integration_db_session, siren=SIREN
    )

    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/refuse"),
        json={"refusalReason": "SIREN d'une entreprise privée"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == DemandeCreationOpStatusEnum.refused.value
    assert body["refusalReason"] == "SIREN d'une entreprise privée"
    assert body["processedById"] == str(user_token["user"].id)
    assert body["processedByEmail"] == user_token["user"].email
    assert body["createdOpId"] is None
    assert await _get_op(integration_db_session, SIREN) is None


@pytest.mark.asyncio
async def test_refuse_blank_reason_422(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a pending request
    WHEN the admin refuses it with a blank reason
    THEN 422 is returned.
    """
    demande = await DemandeCreationOpFactory.create(session=integration_db_session)

    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/refuse"), json={"refusalReason": "   "}
    )

    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_refuse_already_processed_400(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN an accepted request
    WHEN the admin tries to refuse it
    THEN 400 is returned.
    """
    demande = await DemandeCreationOpFactory.create(
        session=integration_db_session, status=DemandeCreationOpStatusEnum.accepted
    )

    response = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/refuse"), json={"refusalReason": "non"}
    )

    assert response.status_code == 400, response.text


# --- organisme_public.source exposure --------------------------------------


@pytest.mark.asyncio
async def test_organisme_public_response_exposes_source_after_acceptance(
    global_admin_client: AsyncClient, integration_db_session: AsyncSession
):
    """
    GIVEN a request accepted by an admin
    WHEN GET /organismes-publics/{siren}
    THEN the response carries source=demande_utilisateur.
    """
    demande = await DemandeCreationOpFactory.create(
        session=integration_db_session, siren=SIREN, nom="Ville de Vincennes"
    )
    accept = await global_admin_client.post(
        build_api_url(f"{BASE_URL}/{demande.id}/accept"), json={"typeOp": "commune"}
    )
    assert accept.status_code == 200, accept.text

    response = await global_admin_client.get(
        build_api_url(f"organismes-publics/{SIREN}")
    )

    assert response.status_code == 200, response.text
    assert (
        response.json()["source"] == OrganismePublicSourceEnum.demande_utilisateur.value
    )
