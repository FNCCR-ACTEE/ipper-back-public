"""Integration tests for demande_acces controller endpoints."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
import uuid
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.constants.email import (
    BREVO_TEMPLATE_BIENVENUE,
    BREVO_TEMPLATE_DEMANDE_ACCES_NOTIFICATION_CSM,
)
from app.controllers.dependencies.authorization import current_user_dependency
from app.core.settings import get_cryptography_settings
from app.enums.declaration_op_enfant_status import DeclarationOpEnfantStatusEnum
from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.enums.role import RoleEnum
from app.exceptions.demande_acces import (
    DemandeAccesDuplicateError,
    DemandeAccesUserAlreadyHasRoleError,
)
from app.exceptions.organisme_public import OrganismePublicNotFoundError
from app.models.declaration_op_enfant import DeclarationOpEnfant
from app.models.demande_acces import DemandeAcces
from app.models.organisme_public import OrganismePublicParent
from app.models.user import User
from app.models.user_role import UserRole
from app.schemas.demande_acces import (
    DemandeAccesCountsResponse,
    DemandeAccesListItemResponse,
    DemandeAccesListResponse,
    DemandeAccesResponse,
)
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleDetailResponse
from app.utils.jwt import create_access_token
from app.worker.tasks.email_task import send_email

from tests.factory.demande_acces import DemandeAccesFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory
from tests.utils.api import build_api_url


def _email_jobs(connector) -> list[dict]:
    """Jobs of the send_email task captured by the in-memory connector."""
    return [j for j in connector.jobs.values() if j["task_name"] == send_email.name]


BASE_URL = "demandes-acces"
TEST_OP_ID = "219400801"


@pytest.fixture
def op_admin_client(integration_app: FastAPI) -> TestClient:
    """Client authenticated as an OP admin (admin on TEST_OP_ID, not global)."""
    op_admin_user = User(
        id=uuid.uuid4(),
        email="op-admin@test.fr",
        is_active=True,
        created_at=datetime.now(UTC),
        proconnect_siret="00000000000000",
        prenom="OP",
        nom="Admin",
        is_pending=False,
    )

    op_admin_schema = UserResponse(
        id=op_admin_user.id,
        email=op_admin_user.email,
        prenom="OP",
        nom="Admin",
        is_active=True,
        is_pending=False,
        proconnect_siret="00000000000000",
        roles={
            TEST_OP_ID: UserRoleDetailResponse(
                role=RoleEnum.admin,
                is_inherited=False,
                op_detail=None,
            )
        },
    )

    async def _get_current_user():
        yield op_admin_schema

    integration_app.dependency_overrides[current_user_dependency] = _get_current_user
    client = TestClient(integration_app)
    client.headers["Authorization"] = "Bearer fake-token"

    yield client

    integration_app.dependency_overrides.pop(current_user_dependency, None)


def _make_demande_payload(op_id: str = "219400801") -> dict:
    """Build a single demande item payload."""
    return {
        "opId": op_id,
        "contactPrenom": "Marie",
        "contactNom": "Martin",
        "contactEmail": "marie.martin@mairie.fr",
        "justification": "Responsable energie",
    }


@pytest.fixture
def sample_demande_response():
    """Sample DemandeAccesResponse for mocking service returns."""
    user_id = uuid4()
    demande_id = uuid4()
    return DemandeAccesResponse(
        id=demande_id,
        user_id=user_id,
        op_id="219400801",
        status=DemandeAccesStatusEnum.pending,
        processed_by_id=None,
        created_at=None,
        updated_at=None,
        contact_prenom="Marie",
        contact_nom="Martin",
        contact_email="marie.martin@mairie.fr",
        justification="Responsable energie",
        user_email="test@example.com",
        user_nom="Dupont",
        user_prenom="Jean",
        op_nom="Ville de Test",
        processed_by_email=None,
    )


class TestCreateDemandeAcces:
    """Integration tests for POST /demandes-acces endpoint."""

    @patch(
        "app.controllers.v1.routes.demande_acces.create_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_create_success(
        self,
        mock_create,
        authenticated_client: TestClient,
        sample_demande_response,
    ):
        """Test successful creation of access request(s)."""
        mock_create.return_value = [sample_demande_response]

        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={
                "demandes": [_make_demande_payload()],
                "cguAccepted": True,
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert len(data) == 1
        assert data[0]["opId"] == "219400801"
        assert data[0]["status"] == "pending"
        assert data[0]["contactPrenom"] == "Marie"
        assert data[0]["contactNom"] == "Martin"
        assert data[0]["contactEmail"] == "marie.martin@mairie.fr"
        assert data[0]["justification"] == "Responsable energie"
        mock_create.assert_called_once()
        # Verify cgu_accepted is passed to the service
        _, kwargs = mock_create.call_args
        assert kwargs["cgu_accepted"] is True

    @patch(
        "app.controllers.v1.routes.demande_acces.create_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_create_multiple_ops(
        self,
        mock_create,
        authenticated_client: TestClient,
        sample_demande_response,
    ):
        """Test creating requests for multiple OPs."""
        resp2 = sample_demande_response.model_copy(
            update={"id": uuid4(), "op_id": "219200466", "op_nom": "Autre OP"}
        )
        mock_create.return_value = [sample_demande_response, resp2]

        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={
                "demandes": [
                    _make_demande_payload("219400801"),
                    _make_demande_payload("219200466"),
                ],
                "cguAccepted": True,
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert len(data) == 2
        mock_create.assert_called_once()

    def test_create_empty_demandes_422(
        self,
        authenticated_client: TestClient,
    ):
        """Test that empty demandes list returns 422 validation error."""
        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={"demandes": []},
        )

        assert response.status_code == 422

    def test_create_missing_contact_fields_422(
        self,
        authenticated_client: TestClient,
    ):
        """Test that missing contact fields returns 422."""
        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={"demandes": [{"opId": "219400801"}]},
        )

        assert response.status_code == 422

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("contactPrenom", "   "),
            ("contactNom", None),
            ("contactNom", ""),
        ],
    )
    def test_create_with_blank_or_missing_contact_name_422(
        self,
        authenticated_client: TestClient,
        field: str,
        value: str | None,
    ):
        """GIVEN a demande whose contact last name is missing or blank, or whose
        contact first name is sent blank
        WHEN POST /demandes-acces
        THEN returns 422: the last name is mandatory, and a client without a
        first name omits the field instead of sending it empty
        """
        payload = _make_demande_payload()
        if value is None:
            del payload[field]
        else:
            payload[field] = value

        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={"demandes": [payload], "cguAccepted": True},
        )

        assert response.status_code == 422

    @patch(
        "app.controllers.v1.routes.demande_acces.create_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_create_without_contact_first_name_splits_the_full_name(
        self,
        mock_create,
        authenticated_client: TestClient,
        sample_demande_response,
    ):
        """GIVEN a demande without contactPrenom, whose contactNom holds the
        full name
        WHEN POST /demandes-acces
        THEN returns 201 and the service receives the first name and the last
        name separately
        """
        mock_create.return_value = [sample_demande_response]

        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={
                "demandes": [
                    {
                        "opId": "219400801",
                        "contactNom": "Marie Dupont",
                        "contactEmail": "marie.dupont@mairie.fr",
                        "justification": "Responsable energie",
                    }
                ],
                "cguAccepted": True,
            },
        )

        assert response.status_code == 201
        _, kwargs = mock_create.call_args
        [item] = kwargs["demandes"]
        assert item.contact_prenom == "Marie"
        assert item.contact_nom == "Dupont"

    def test_create_invalid_contact_email_422(
        self,
        authenticated_client: TestClient,
    ):
        """Test that invalid contact email returns 422."""
        payload = _make_demande_payload()
        payload["contactEmail"] = "not-an-email"

        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={"demandes": [payload]},
        )

        assert response.status_code == 422

    @patch(
        "app.controllers.v1.routes.demande_acces.create_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_create_duplicate_pending_409(
        self,
        mock_create,
        authenticated_client: TestClient,
    ):
        """Test that duplicate pending request returns 409."""
        mock_create.side_effect = DemandeAccesDuplicateError(
            user_id=uuid4(), op_id="219400801"
        )

        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={
                "demandes": [_make_demande_payload()],
                "cguAccepted": True,
            },
        )

        assert response.status_code == 409

    @patch(
        "app.controllers.v1.routes.demande_acces.create_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_create_user_already_has_role_409(
        self,
        mock_create,
        authenticated_client: TestClient,
    ):
        """Test that existing role returns 409."""
        mock_create.side_effect = DemandeAccesUserAlreadyHasRoleError(
            user_id=uuid4(), op_id="219400801"
        )

        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={
                "demandes": [_make_demande_payload()],
                "cguAccepted": True,
            },
        )

        assert response.status_code == 409

    @patch(
        "app.controllers.v1.routes.demande_acces.create_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_create_op_not_found_404(
        self,
        mock_create,
        authenticated_client: TestClient,
    ):
        """Test that non-existent OP returns 404."""
        mock_create.side_effect = OrganismePublicNotFoundError(op_id="999999999")

        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={
                "demandes": [_make_demande_payload("999999999")],
                "cguAccepted": True,
            },
        )

        assert response.status_code == 404

    @patch(
        "app.controllers.v1.routes.demande_acces.create_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_create_without_cgu_returns_422(
        self,
        mock_create,
        authenticated_client: TestClient,
    ):
        """Test that missing CGU acceptance returns 422."""
        from app.exceptions.cgu import CguNotAcceptedError

        mock_create.side_effect = CguNotAcceptedError()

        response = authenticated_client.post(
            build_api_url(BASE_URL),
            json={"demandes": [_make_demande_payload()]},
        )

        assert response.status_code == 422

    async def test_create_stamps_cgu_accepted_at(
        self,
        authenticated_async_client,
        integration_db_session,
        procrastinate_in_memory,
        user_token,
    ):
        """GIVEN an authenticated user with no prior CGU acceptance
        WHEN POST /demandes-acces with cguAccepted=true
        THEN returns 201, stamps users.cgu_accepted_at in the DB and queues the
        CSM notification email on the worker
        """
        # -- Arrange --
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP CGU Test"
        )

        # -- Act --
        response = await authenticated_async_client.post(
            build_api_url(BASE_URL),
            json={
                "demandes": [
                    {
                        "opId": op.id,
                        "contactPrenom": "Marie",
                        "contactNom": "Martin",
                        "contactEmail": "marie.martin@mairie.fr",
                        "justification": "Responsable energie",
                    }
                ],
                "cguAccepted": True,
            },
        )

        # -- Assert --
        assert response.status_code == 201

        # Verify cgu_accepted_at was stamped in the DB
        from sqlalchemy import select

        from app.models.user import User

        stmt = select(User).where(User.email == "test@fnccr.asso.fr")
        result = await integration_db_session.execute(stmt)
        user = result.scalar_one()
        assert user.cgu_accepted_at is not None
        # The CSM notification left through the worker queue, not the request
        # (a private-organisation user also gets a confirmation, not asserted here)
        [job] = [
            j
            for j in _email_jobs(procrastinate_in_memory)
            if j["args"]["template_id"] == BREVO_TEMPLATE_DEMANDE_ACCES_NOTIFICATION_CSM
        ]
        assert job["args"]["params"]["email"] == user_token["user"].email
        assert job["args"]["params"]["lien"].endswith(
            f"/admin/demandes-ajouts/organismes-prives/{user.id}"
        )

    @pytest.mark.parametrize(
        ("full_name", "expected_prenom", "expected_nom"),
        [
            ("Marie Dupont", "Marie", "Dupont"),
            ("Dupont", "", "Dupont"),
        ],
    )
    async def test_create_with_whole_name_in_contact_nom_is_stored_split(
        self,
        authenticated_async_client,
        integration_db_session,
        procrastinate_in_memory,
        full_name: str,
        expected_prenom: str,
        expected_nom: str,
    ):
        """GIVEN the payload of a client that sends the whole referent name in
        contactNom and no contactPrenom
        WHEN POST /demandes-acces
        THEN returns 201 and the row stores the first name and the last name
        separately, and the CSM notification carries both
        """
        # -- Arrange --
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Nom Complet"
        )

        # -- Act --
        response = await authenticated_async_client.post(
            build_api_url(BASE_URL),
            json={
                "demandes": [
                    {
                        "opId": op.id,
                        "contactNom": full_name,
                        "contactEmail": "marie.dupont@mairie.fr",
                        "justification": "Responsable energie",
                    }
                ],
                "cguAccepted": True,
            },
        )

        # -- Assert --
        assert response.status_code == 201
        [created] = response.json()
        assert created["contactPrenom"] == expected_prenom
        assert created["contactNom"] == expected_nom

        stmt = select(DemandeAcces).where(DemandeAcces.op_id == op.id)
        demande = (await integration_db_session.execute(stmt)).scalar_one()
        assert demande.contact_prenom == expected_prenom
        assert demande.contact_nom == expected_nom

        [job] = [
            j
            for j in _email_jobs(procrastinate_in_memory)
            if j["args"]["template_id"] == BREVO_TEMPLATE_DEMANDE_ACCES_NOTIFICATION_CSM
        ]
        assert job["args"]["params"]["contact_prenom"] == expected_prenom
        assert job["args"]["params"]["contact_nom"] == expected_nom


class TestGetMyDemandesAcces:
    """Integration tests for GET /demandes-acces/mine endpoint."""

    @patch(
        "app.controllers.v1.routes.demande_acces.get_user_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_get_my_demandes_success(
        self,
        mock_get,
        authenticated_client: TestClient,
        sample_demande_response,
    ):
        """Test successful retrieval of user's own requests."""
        mock_get.return_value = [sample_demande_response]

        response = authenticated_client.get(
            build_api_url(f"{BASE_URL}/mine"),
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data) == 1
        assert data[0]["opId"] == "219400801"
        mock_get.assert_called_once()

    @patch(
        "app.controllers.v1.routes.demande_acces.get_user_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_get_my_demandes_empty(
        self,
        mock_get,
        authenticated_client: TestClient,
    ):
        """Test empty list when user has no requests."""
        mock_get.return_value = []

        response = authenticated_client.get(
            build_api_url(f"{BASE_URL}/mine"),
        )

        assert response.status_code == 200
        assert response.json() == []


class TestListDemandesAcces:
    """Integration tests for GET /demandes-acces endpoint (admin) — service mocked."""

    @patch(
        "app.controllers.v1.routes.demande_acces.get_paginated_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_list_as_admin_success(
        self,
        mock_get,
        admin_authenticated_client: TestClient,
        sample_paginated_response,
    ):
        """Test admin can list all access requests (paginated response)."""
        mock_get.return_value = sample_paginated_response

        response = admin_authenticated_client.get(
            build_api_url(BASE_URL),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        assert len(data["items"]) == 1
        assert data["page"] == 1
        assert data["pageSize"] == 10
        mock_get.assert_called_once()

    def test_list_as_non_admin_403(
        self,
        authenticated_client: TestClient,
    ):
        """Test that non-admin user gets 403."""
        response = authenticated_client.get(
            build_api_url(BASE_URL),
        )

        assert response.status_code == 403

    @patch(
        "app.controllers.v1.routes.demande_acces.get_paginated_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_list_with_status_filter(
        self,
        mock_get,
        admin_authenticated_client: TestClient,
        sample_paginated_response,
    ):
        """Test listing with status filter query param."""
        mock_get.return_value = sample_paginated_response

        response = admin_authenticated_client.get(
            build_api_url(BASE_URL),
            params={"status": "pending"},
        )

        assert response.status_code == 200
        mock_get.assert_called_once()

    @patch(
        "app.controllers.v1.routes.demande_acces.get_paginated_demandes_acces",
        new_callable=AsyncMock,
    )
    def test_list_with_op_id_filter(
        self,
        mock_get,
        admin_authenticated_client: TestClient,
        sample_paginated_response,
    ):
        """Test listing with opId filter query param."""
        mock_get.return_value = sample_paginated_response

        response = admin_authenticated_client.get(
            build_api_url(BASE_URL),
            params={"opId": "219400801"},
        )

        assert response.status_code == 200
        mock_get.assert_called_once()


TABLE_SEED_BASE_TIME = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)


async def _make_global_admin(integration_db_session) -> User:
    """Create an ipper_admin user (global role, no OP) in DB for JWT auth."""
    admin = await UserFactory.create(
        session=integration_db_session,
        email="table-admin@test.fr",
        is_active=True,
        is_pending=False,
    )
    integration_db_session.add(
        UserRole(user_id=admin.id, role=RoleEnum.ipper_admin, op_id=None)
    )
    await integration_db_session.commit()
    return admin


@pytest.fixture
def sample_demande_list_item():
    """Sample DemandeAccesListItemResponse for mocking the paginated table service."""
    return DemandeAccesListItemResponse(
        id=uuid4(),
        user_id=uuid4(),
        date_demande=datetime(2026, 8, 1, 12, 0, tzinfo=UTC),
        nom="Dupont",
        prenom="Jean",
        statut=DemandeAccesStatusEnum.pending,
        role=None,
        collectivite="Ville de Test",
        siren="219400801",
        email="test@example.com",
    )


@pytest.fixture
def sample_paginated_response(sample_demande_list_item):
    """Sample DemandeAccesListResponse for mocked service returns."""
    return DemandeAccesListResponse(
        items=[sample_demande_list_item],
        total=1,
        page=1,
        page_size=10,
        total_pages=1,
        counts=DemandeAccesCountsResponse(pending=1, accepted=0, refused=0),
    )


@pytest.fixture
async def async_admin_client(async_integration_client, integration_db_session):
    """Async HTTP client authenticated as a global ipper_admin (real DB auth)."""
    admin = await _make_global_admin(integration_db_session)
    token = create_access_token(admin, get_cryptography_settings())
    async_integration_client.headers["Authorization"] = f"Bearer {token}"
    return async_integration_client


async def _seed_admin_table_data(integration_db_session) -> dict:
    """Seed the admin table scenario (IS-1490) with real DB records.

    - 2 OPs: Vincennes (219400801), Malakoff (219200466)
    - 3 requesters: public org (SIREN matches an OP), private org (unknown
      SIREN), no SIRET at all (considered private)
    - 6 demandes, one row per demande (the public user has 2 on Vincennes):
        d1 public × Vincennes    pending   (oldest)
        d2 public × Malakoff     accepted  (role=editor)
        d3 private × Vincennes   pending
        d4 private × Malakoff    refused   (motif)
        d5 no-siret × Vincennes  accepted  (role=admin)
        d6 public × Vincennes    refused   (most recent)
    """
    op_vincennes = await OrganismePublicFactory.create(
        session=integration_db_session, id="219400801", nom="Vincennes"
    )
    op_malakoff = await OrganismePublicFactory.create(
        session=integration_db_session, id="219200466", nom="Malakoff"
    )

    user_public = await UserFactory.create(
        session=integration_db_session,
        email="alain.public@test.fr",
        proconnect_siret="21940080100017",  # SIREN = Vincennes => public
        nom="Alain",
        prenom="Public",
        is_active=True,
        is_pending=False,
    )
    user_private = await UserFactory.create(
        session=integration_db_session,
        email="bernard.prive@test.fr",
        proconnect_siret="99988877700011",  # SIREN unknown => private
        nom="Bernard",
        prenom="Prive",
        is_active=True,
        is_pending=False,
    )
    user_no_siret = await UserFactory.create(
        session=integration_db_session,
        email="chantal.sansiret@test.fr",
        proconnect_siret=None,
        nom="Chantal",
        prenom="Sansiret",
        is_active=True,
        is_pending=False,
    )

    def _at(hour: int) -> datetime:
        return TABLE_SEED_BASE_TIME.replace(hour=hour)

    d1 = await DemandeAccesFactory.create(
        session=integration_db_session,
        user=user_public,
        organisme_public=op_vincennes,
        status=DemandeAccesStatusEnum.pending,
        created_at=_at(10),
    )
    d2 = await DemandeAccesFactory.create(
        session=integration_db_session,
        user=user_public,
        organisme_public=op_malakoff,
        status=DemandeAccesStatusEnum.accepted,
        assigned_role="editor",
        processed_at=_at(15),
        created_at=_at(11),
    )
    d3 = await DemandeAccesFactory.create(
        session=integration_db_session,
        user=user_private,
        organisme_public=op_vincennes,
        status=DemandeAccesStatusEnum.pending,
        created_at=_at(12),
    )
    d4 = await DemandeAccesFactory.create(
        session=integration_db_session,
        user=user_private,
        organisme_public=op_malakoff,
        status=DemandeAccesStatusEnum.refused,
        refusal_reason="Hors perimetre",
        processed_at=_at(16),
        created_at=_at(13),
    )
    d5 = await DemandeAccesFactory.create(
        session=integration_db_session,
        user=user_no_siret,
        organisme_public=op_vincennes,
        status=DemandeAccesStatusEnum.accepted,
        assigned_role="admin",
        processed_at=_at(17),
        created_at=_at(14),
    )
    d6 = await DemandeAccesFactory.create(
        session=integration_db_session,
        user=user_public,
        organisme_public=op_vincennes,
        status=DemandeAccesStatusEnum.refused,
        processed_at=_at(18),
        created_at=_at(15),
    )

    return {
        "op_vincennes": op_vincennes,
        "op_malakoff": op_malakoff,
        "user_public": user_public,
        "user_private": user_private,
        "user_no_siret": user_no_siret,
        "d1": d1,
        "d2": d2,
        "d3": d3,
        "d4": d4,
        "d5": d5,
        "d6": d6,
    }


class TestListDemandesAccesTable:
    """Integration tests for the paginated admin table (IS-1490) — real DB data."""

    async def test_table_shape_one_row_per_demande(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN 6 demandes (a user with 2 demandes on the same OP)
        WHEN GET /demandes-acces
        THEN 6 rows, one per demande, with the table columns
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(build_api_url(BASE_URL))

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 6
        assert data["totalPages"] == 1
        assert len(data["items"]) == 6

        item_keys = set(data["items"][0].keys())
        assert item_keys == {
            "id",
            "userId",
            "dateDemande",
            "nom",
            "prenom",
            "statut",
            "role",
            "collectivite",
            "siren",
            "email",
            # Fiche fields (IS-1491/1494) served by the same listing
            "responsablePrenom",
            "responsableNom",
            "responsableEmail",
            "contexteMission",
            "motifRefus",
            "dateTraitement",
        }

        # One row per demande, not per user: Alain (public) appears 3 times
        alain_rows = [i for i in data["items"] if i["email"] == "alain.public@test.fr"]
        assert len(alain_rows) == 3

        # Pending demandes have no role yet; accepted ones carry the assigned role
        roles_by_id = {i["id"]: i["role"] for i in data["items"]}
        assert roles_by_id[str(seeded["d1"].id)] is None
        assert roles_by_id[str(seeded["d2"].id)] == "editor"
        assert roles_by_id[str(seeded["d5"].id)] == "admin"

    async def test_default_sort_most_recent_first(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN demandes with distinct creation dates
        WHEN GET /demandes-acces (default orderBy=dateDemande desc)
        THEN rows are sorted most recent first
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(build_api_url(BASE_URL))
        data = response.json()

        assert data["items"][0]["id"] == str(seeded["d6"].id)
        assert data["items"][-1]["id"] == str(seeded["d1"].id)

    async def test_pagination(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN 6 demandes
        WHEN GET /demandes-acces?pageSize=2&page=2
        THEN page 2 holds 2 items and pagination metadata is correct
        """
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"pageSize": 2, "page": 2},
        )
        data = response.json()

        assert response.status_code == 200
        assert data["total"] == 6
        assert data["pageSize"] == 2
        assert data["page"] == 2
        assert data["totalPages"] == 3
        assert len(data["items"]) == 2

        # Out-of-range page returns no item but keeps the total
        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"pageSize": 2, "page": 4},
        )
        data = response.json()
        assert data["total"] == 6
        assert data["items"] == []

    async def test_status_filter(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN demandes in every status
        WHEN GET /demandes-acces?status=pending
        THEN only pending demandes are returned
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"status": "pending"},
        )
        data = response.json()

        assert response.status_code == 200
        assert data["total"] == 2
        assert {i["id"] for i in data["items"]} == {
            str(seeded["d1"].id),
            str(seeded["d3"].id),
        }
        assert all(i["statut"] == "pending" for i in data["items"])

    @pytest.mark.parametrize(
        "search,expected_ids",
        [
            ("219200466", ["d2", "d4"]),  # exact SIREN
            ("219 400 801", ["d1", "d3", "d5", "d6"]),  # SIREN with spaces
            ("vinc", ["d1", "d3", "d5", "d6"]),  # partial, lowercase
            ("MALA", ["d2", "d4"]),  # partial, uppercase
        ],
    )
    async def test_search_by_siren_and_collectivite_name(
        self,
        search,
        expected_ids,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN demandes on 2 collectivités
        WHEN searching by SIREN (spaces tolerated) or collectivité name
        THEN only matching demandes are returned (case-insensitive)
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"search": search},
        )
        data = response.json()

        assert response.status_code == 200
        assert data["total"] == len(expected_ids)
        assert {i["id"] for i in data["items"]} == {
            str(seeded[expected].id) for expected in expected_ids
        }

    async def test_search_no_result(
        self,
        async_admin_client,
        integration_db_session,
    ):
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"search": "inexistant"},
        )
        data = response.json()

        assert response.status_code == 200
        assert data["total"] == 0
        assert data["items"] == []

    async def test_type_organisation_private_filter(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN requesters from public org, private org and without SIRET
        WHEN GET /demandes-acces?typeOrganisation=private
        THEN only demandes from private-org users are returned
        (unknown SIREN or missing SIRET both count as private)
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"typeOrganisation": "private"},
        )
        data = response.json()

        assert response.status_code == 200
        assert data["total"] == 3
        assert {i["id"] for i in data["items"]} == {
            str(seeded["d3"].id),
            str(seeded["d4"].id),
            str(seeded["d5"].id),
        }

    async def test_type_organisation_public_filter(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN requesters from public and private orgs
        WHEN GET /demandes-acces?typeOrganisation=public
        THEN only demandes from public-org users are returned
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"typeOrganisation": "public"},
        )
        data = response.json()

        assert response.status_code == 200
        assert data["total"] == 3
        assert {i["id"] for i in data["items"]} == {
            str(seeded["d1"].id),
            str(seeded["d2"].id),
            str(seeded["d6"].id),
        }

    async def test_combined_filters(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN demandes in every status and org type
        WHEN filtering on status=pending AND typeOrganisation=private
        THEN only the intersection is returned
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"status": "pending", "typeOrganisation": "private"},
        )
        data = response.json()

        assert response.status_code == 200
        assert data["total"] == 1
        assert {i["id"] for i in data["items"]} == {str(seeded["d3"].id)}

    @pytest.mark.parametrize(
        "order_by",
        [
            "dateDemande",
            "nom",
            "prenom",
            "statut",
            "roles",
            "collectivite",
            "siren",
            "email",
        ],
    )
    async def test_sort_on_every_table_column(
        self,
        order_by,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN demandes
        WHEN sorting on each table column (asc and desc)
        THEN the request succeeds and pagination metadata stays consistent
        """
        await _seed_admin_table_data(integration_db_session)

        for direction in ("asc", "desc"):
            response = await async_admin_client.get(
                build_api_url(BASE_URL),
                params={"orderBy": order_by, "orderDirection": direction},
            )
            data = response.json()
            assert response.status_code == 200
            assert data["total"] == 6
            assert len(data["items"]) == 6

    async def test_sort_by_nom_asc(
        self,
        async_admin_client,
        integration_db_session,
    ):
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"orderBy": "nom", "orderDirection": "asc"},
        )
        data = response.json()

        noms = [i["nom"] for i in data["items"]]
        assert noms == sorted(noms)
        assert noms[0] == "Alain"

    async def test_sort_by_roles_nulls_last(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN demandes with and without assigned role
        WHEN sorting by roles asc
        THEN roles are sorted and pending/refused (no role) come last
        """
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"orderBy": "roles", "orderDirection": "asc"},
        )
        data = response.json()

        roles = [i["role"] for i in data["items"]]
        assert roles[0] == "admin"  # d5
        assert roles[1] == "editor"  # d2
        assert all(r is None for r in roles[2:])  # no-role demandes last

    async def test_sort_by_collectivite(
        self,
        async_admin_client,
        integration_db_session,
    ):
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"orderBy": "collectivite", "orderDirection": "asc"},
        )
        data = response.json()

        collectivites = [i["collectivite"] for i in data["items"]]
        assert collectivites == sorted(collectivites)
        assert collectivites[0] == "Malakoff"

    async def test_invalid_order_by_422(
        self,
        async_admin_client,
        integration_db_session,
    ):
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"orderBy": "hack"},
        )

        assert response.status_code == 422

    def test_list_op_admin_with_other_op_id_422(
        self,
        op_admin_client: TestClient,
    ):
        """
        GIVEN an OP admin on TEST_OP_ID (not global)
        WHEN listing demandes with opId=OTHER_OP
        THEN returns 422 (no permission on that OP)
        """
        response = op_admin_client.get(
            build_api_url(BASE_URL),
            params={"opId": "999999999"},
        )

        assert response.status_code == 422

    def test_list_op_admin_without_op_id_403(
        self,
        op_admin_client: TestClient,
    ):
        """
        GIVEN an OP admin on TEST_OP_ID (not global)
        WHEN listing demandes without opId (global listing)
        THEN returns 403 (no global role, falls back to global check)
        """
        response = op_admin_client.get(
            build_api_url(BASE_URL),
        )

        assert response.status_code == 403


class TestListDemandesAccesCountsMetadata:
    """Per-status counts exposed as metadata of GET /demandes-acces (badges, IS-1490).

    The counts are global: computed over the whole filtered + scoped set (all
    pages) and ignoring the status filter.
    """

    async def test_counts_in_list_response(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN 2 pending / 2 accepted / 2 refused demandes
        WHEN GET /demandes-acces
        THEN counts match per status
        """
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(build_api_url(BASE_URL))

        assert response.status_code == 200
        data = response.json()
        assert data["counts"] == {"pending": 2, "accepted": 2, "refused": 2}

    async def test_counts_stay_global_across_pages(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN 6 demandes requested 2 per page
        WHEN GET /demandes-acces?pageSize=2&page=2
        THEN counts still cover the whole set (not only the returned page)
        """
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"pageSize": 2, "page": 2},
        )

        data = response.json()
        assert len(data["items"]) == 2
        assert data["counts"] == {"pending": 2, "accepted": 2, "refused": 2}

    async def test_counts_ignore_status_filter(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN demandes in every status
        WHEN GET /demandes-acces?status=pending
        THEN items are pending-only but the counts stay comparable across statuses
        """
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"status": "pending"},
        )

        data = response.json()
        assert data["total"] == 2
        assert all(i["statut"] == "pending" for i in data["items"])
        assert data["counts"] == {"pending": 2, "accepted": 2, "refused": 2}

    async def test_counts_respect_type_organisation_filter(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN demandes from public and private requesters
        WHEN GET /demandes-acces?typeOrganisation=private
        THEN only private requesters' demandes are counted (badge onglet "Organisme privé")
        """
        await _seed_admin_table_data(integration_db_session)

        private_response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"typeOrganisation": "private"},
        )
        public_response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"typeOrganisation": "public"},
        )

        assert private_response.json()["counts"] == {
            "pending": 1,
            "accepted": 1,
            "refused": 1,
        }
        assert public_response.json()["counts"] == {
            "pending": 1,
            "accepted": 1,
            "refused": 1,
        }

    async def test_counts_respect_search_filter(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN demandes on 2 collectivités
        WHEN searching by collectivité name
        THEN counts reflect the search results
        """
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"search": "vinc"},
        )

        # vinc => d1 pending, d3 pending, d5 accepted, d6 refused
        assert response.json()["counts"] == {
            "pending": 2,
            "accepted": 1,
            "refused": 1,
        }

    async def test_counts_empty_db(
        self,
        async_admin_client,
    ):
        """GIVEN no demande at all
        WHEN GET /demandes-acces
        THEN all counts are 0
        """
        response = await async_admin_client.get(build_api_url(BASE_URL))

        assert response.status_code == 200
        assert response.json()["counts"] == {"pending": 0, "accepted": 0, "refused": 0}


class TestListDemandesAccesUserIdFilter:
    """userId filter on GET /demandes-acces — serves the user fiche (IS-1491/1494)."""

    async def test_user_id_filter_returns_only_that_users_demandes(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN a requester with demandes on 2 OPs
        WHEN GET /demandes-acces?userId=<requester>
        THEN only their demandes are returned (all OPs for a global admin)
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"userId": str(seeded["user_public"].id)},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 3
        assert {i["id"] for i in data["items"]} == {
            str(seeded["d1"].id),
            str(seeded["d2"].id),
            str(seeded["d6"].id),
        }

    async def test_user_id_filter_unknown_user_returns_empty(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN a userId without any demande
        WHEN GET /demandes-acces?userId=<unknown>
        THEN an empty page is returned (a filter, not a resource: no 404)
        """
        await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"userId": str(uuid4())},
        )

        data = response.json()
        assert response.status_code == 200
        assert data["total"] == 0
        assert data["items"] == []
        assert data["counts"] == {"pending": 0, "accepted": 0, "refused": 0}

    async def test_user_id_filter_combined_with_status(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN the fiche tabs
        WHEN GET /demandes-acces?userId=<user>&status=refused
        THEN only that user's refused demandes are returned
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"userId": str(seeded["user_public"].id), "status": "refused"},
        )

        data = response.json()
        assert data["total"] == 1
        assert {i["id"] for i in data["items"]} == {str(seeded["d6"].id)}

    async def test_fiche_fields_on_user_filtered_listing(
        self,
        async_admin_client,
        integration_db_session,
    ):
        """GIVEN a requester with a pending and a refused (with motif) demande
        WHEN GET /demandes-acces?userId=<requester>
        THEN each row carries the fiche fields (responsable, contexte, motif, dates)
        """
        seeded = await _seed_admin_table_data(integration_db_session)

        response = await async_admin_client.get(
            build_api_url(BASE_URL),
            params={"userId": str(seeded["user_private"].id)},
        )

        data = response.json()
        items_by_id = {i["id"]: i for i in data["items"]}

        pending = items_by_id[str(seeded["d3"].id)]
        assert pending["statut"] == "pending"
        assert pending["role"] is None
        assert pending["motifRefus"] is None
        assert pending["dateTraitement"] is None
        assert pending["responsablePrenom"] is not None
        assert pending["responsableNom"] is not None
        assert pending["contexteMission"] is not None

        refused = items_by_id[str(seeded["d4"].id)]
        assert refused["statut"] == "refused"
        assert refused["motifRefus"] == "Hors perimetre"
        assert refused["dateTraitement"] is not None
        assert refused["role"] is None


class TestListDemandesAccesOpAdminScoping:
    """OP admins only see demandes targeting their own OP (real JWT auth).

    The service-level scope is enforced on top of the route permission check,
    so filters (opId, userId) can never leak demandes of other OPs.
    """

    async def _login_as_op_admin(
        self,
        async_integration_client,
        integration_db_session,
        op_id: str = "219400801",
    ):
        """Seed the table scenario and authenticate as an admin of `op_id`.

        Returns (client, seeded).
        """
        seeded = await _seed_admin_table_data(integration_db_session)
        admin = await UserFactory.create(
            session=integration_db_session,
            email="op-admin-scoped@test.fr",
            is_active=True,
            is_pending=False,
        )
        integration_db_session.add(
            UserRole(user_id=admin.id, role=RoleEnum.admin, op_id=op_id)
        )
        await integration_db_session.commit()
        async_integration_client.headers["Authorization"] = (
            f"Bearer {create_access_token(admin, get_cryptography_settings())}"
        )
        return async_integration_client, seeded

    async def test_op_admin_sees_only_demandes_targeting_their_op(
        self,
        async_integration_client,
        integration_db_session,
    ):
        """GIVEN an OP admin on Vincennes and demandes on Vincennes + Malakoff
        WHEN GET /demandes-acces?opId=219400801
        THEN only Vincennes demandes are returned and counted
        """
        client, _ = await self._login_as_op_admin(
            async_integration_client, integration_db_session
        )

        response = await client.get(
            build_api_url(BASE_URL),
            params={"opId": "219400801"},
        )

        assert response.status_code == 200
        data = response.json()
        assert {i["siren"] for i in data["items"]} == {"219400801"}
        assert data["total"] == 4
        assert data["counts"] == {"pending": 2, "accepted": 1, "refused": 1}

    async def test_op_admin_user_filter_cannot_leak_other_ops(
        self,
        async_integration_client,
        integration_db_session,
    ):
        """GIVEN an OP admin on Vincennes and a requester with demandes on both OPs
        WHEN GET /demandes-acces?opId=219400801&userId=<requester>
        THEN only the Vincennes demandes of that requester are returned
        (their accepted Malakoff demande must not appear)
        """
        client, seeded = await self._login_as_op_admin(
            async_integration_client, integration_db_session
        )

        response = await client.get(
            build_api_url(BASE_URL),
            params={
                "opId": "219400801",
                "userId": str(seeded["user_public"].id),
            },
        )

        assert response.status_code == 200
        data = response.json()
        # user_public has d1 (Vincennes, pending), d2 (Malakoff, accepted) and
        # d6 (Vincennes, refused): d2 must not leak
        assert {i["siren"] for i in data["items"]} == {"219400801"}
        assert {i["id"] for i in data["items"]} == {
            str(seeded["d1"].id),
            str(seeded["d6"].id),
        }
        assert data["counts"] == {"pending": 1, "accepted": 0, "refused": 1}

    async def test_op_admin_without_op_id_forbidden(
        self,
        async_integration_client,
        integration_db_session,
    ):
        """GIVEN an OP admin (no global role)
        WHEN GET /demandes-acces without opId
        THEN returns 403 (the global listing is reserved to global roles)
        """
        client, _ = await self._login_as_op_admin(
            async_integration_client, integration_db_session
        )

        response = await client.get(build_api_url(BASE_URL))

        assert response.status_code == 403

    async def test_op_admin_with_other_op_id_rejected(
        self,
        async_integration_client,
        integration_db_session,
    ):
        """GIVEN an OP admin on Vincennes
        WHEN GET /demandes-acces?opId=219200466 (Malakoff)
        THEN returns 422 (no permission on that OP)
        """
        client, _ = await self._login_as_op_admin(
            async_integration_client, integration_db_session
        )

        response = await client.get(
            build_api_url(BASE_URL),
            params={"opId": "219200466"},
        )

        assert response.status_code == 422

    async def test_regular_user_forbidden(
        self,
        authenticated_async_client,
        integration_db_session,
    ):
        """GIVEN a regular user (no gestion_equipe permission)
        WHEN GET /demandes-acces
        THEN returns 403
        """
        response = await authenticated_async_client.get(build_api_url(BASE_URL))

        assert response.status_code == 403


class TestAcceptDemandeAcces:
    """Integration tests for POST /demandes-acces/{id}/accept endpoint.

    Uses real DB records instead of mocking load_and_authorize dependencies.
    """

    async def test_accept_success(
        self,
        async_integration_client,
        integration_db_session,
        procrastinate_in_memory,
    ):
        """GIVEN a pending demande_acces in DB and an admin user with ipper_admin role
        WHEN POST /demandes-acces/{demande_id}/accept
        THEN returns 200 with status=accepted, and the welcome email of the
        pending private-organisation requester is queued (IS-1761)
        """
        # -- Arrange --
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Accept Test"
        )
        admin_user = User(
            id=uuid4(),
            email="admin-accept@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Admin",
            nom="Accept",
            is_pending=False,
        )
        integration_db_session.add(admin_user)
        await integration_db_session.flush()

        # Global role: no OP (a global role stored on an OP row is rejected
        # by ck_user_op_role_global_no_op).
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        await integration_db_session.flush()

        requesting_user = User(
            id=uuid4(),
            email="requester-accept@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            # Private organisation: a SIREN the OP factory sequence (which
            # starts at 000000000) never reaches.
            proconnect_siret="99999999900017",
            prenom="Requester",
            nom="Accept",
            is_pending=True,
        )
        integration_db_session.add(requesting_user)
        await integration_db_session.flush()

        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="Test",
            contact_email="contact@test.fr",
            justification="test accept",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()

        admin_token = create_access_token(admin_user, get_cryptography_settings())

        # -- Act --
        response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/accept"),
            json={},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        # -- Assert --
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "accepted"
        assert data["id"] == str(demande.id)
        assert data["opId"] == op.id
        # Role chosen at accept time is persisted on the demande
        assert data["assignedRole"] == "editor"
        assert data["processedAt"] is not None

        await integration_db_session.refresh(demande)
        assert demande.assigned_role == "editor"
        assert demande.processed_at is not None
        # The decision itself waits for the periodic recap task...
        assert demande.notified_at is None
        # ...but the validation of this pending private account (SIRET matching
        # no OP) releases its welcome email, held back at account creation.
        [job] = _email_jobs(procrastinate_in_memory)
        assert job["args"]["template_id"] == BREVO_TEMPLATE_BIENVENUE
        assert job["args"]["to_email"] == "requester-accept@test.fr"

    async def test_accept_public_requester_gets_no_welcome_email(
        self,
        async_integration_client,
        integration_db_session,
        procrastinate_in_memory,
    ):
        """GIVEN a pending demande_acces from a public agent (SIRET matching an OP)
        WHEN POST /demandes-acces/{demande_id}/accept
        THEN no email is queued: the agent got the welcome email at account
        creation, and the decision waits for the periodic recap (IS-1761)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Accept Public"
        )
        admin_user = User(
            id=uuid4(),
            email="admin-accept-public@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Admin",
            nom="Accept",
            is_pending=False,
        )
        integration_db_session.add(admin_user)
        await integration_db_session.flush()
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        await integration_db_session.flush()

        requesting_user = User(
            id=uuid4(),
            email="requester-accept-public@test.fr",
            is_active=False,
            created_at=datetime.now(UTC),
            proconnect_siret=f"{op.id}00017",
            prenom="Requester",
            nom="Public",
            is_pending=True,
        )
        integration_db_session.add(requesting_user)
        await integration_db_session.flush()

        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="Test",
            contact_email="contact@test.fr",
            justification="test accept public",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()

        admin_token = create_access_token(admin_user, get_cryptography_settings())

        response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/accept"),
            json={},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert response.status_code == 200
        assert response.json()["status"] == "accepted"
        assert _email_jobs(procrastinate_in_memory) == []

    async def test_accept_after_manual_activation_sends_welcome_email(
        self,
        async_integration_client,
        integration_db_session,
        procrastinate_in_memory,
    ):
        """GIVEN a pending private-organisation user activated by hand
        (POST /users/{user_id}/activate, which sends no email)
        WHEN POST /demandes-acces/{demande_id}/accept
        THEN the welcome email is queued: it goes with the first accepted
        request, even though the account is no longer pending (IS-1761)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Accept Activated"
        )
        admin_user = User(
            id=uuid4(),
            email="admin-accept-activated@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Admin",
            nom="Accept",
            is_pending=False,
        )
        integration_db_session.add(admin_user)
        await integration_db_session.flush()
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        await integration_db_session.flush()

        requesting_user = User(
            id=uuid4(),
            email="requester-accept-activated@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="11111111111111",
            prenom="Requester",
            nom="Activated",
            is_pending=True,
        )
        integration_db_session.add(requesting_user)
        await integration_db_session.flush()

        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="Test",
            contact_email="contact@test.fr",
            justification="test accept after manual activation",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()
        demande_id = demande.id
        requesting_user_id = requesting_user.id

        admin_token = create_access_token(admin_user, get_cryptography_settings())
        headers = {"Authorization": f"Bearer {admin_token}"}

        # Manual activation: the account leaves the pending state, no email.
        response = await async_integration_client.post(
            build_api_url(f"users/{requesting_user_id}/activate"), headers=headers
        )
        assert response.status_code == 200, response.text
        assert response.json()["isPending"] is False
        assert _email_jobs(procrastinate_in_memory) == []

        response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{demande_id}/accept"),
            json={},
            headers=headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["status"] == "accepted"
        [job] = _email_jobs(procrastinate_in_memory)
        assert job["args"]["template_id"] == BREVO_TEMPLATE_BIENVENUE
        assert job["args"]["to_email"] == "requester-accept-activated@test.fr"

    async def test_accept_with_custom_role(
        self,
        async_integration_client,
        integration_db_session,
    ):
        """GIVEN a pending demande_acces in DB
        WHEN POST /demandes-acces/{demande_id}/accept with role=admin
        THEN returns 200 and assigns admin role
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Custom Role"
        )
        admin_user = User(
            id=uuid4(),
            email="admin-custom@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Admin",
            nom="Custom",
            is_pending=False,
        )
        integration_db_session.add(admin_user)
        await integration_db_session.flush()

        # Global role: no OP (a global role stored on an OP row is rejected
        # by ck_user_op_role_global_no_op).
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        await integration_db_session.flush()

        requesting_user = User(
            id=uuid4(),
            email="requester-custom@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Requester",
            nom="Custom",
            is_pending=True,
        )
        integration_db_session.add(requesting_user)
        await integration_db_session.flush()

        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="Custom",
            contact_email="contact-custom@test.fr",
            justification="test custom role",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()

        admin_token = create_access_token(admin_user, get_cryptography_settings())

        response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/accept"),
            json={"role": "admin"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "accepted"
        assert data["assignedRole"] == "admin"

        await integration_db_session.refresh(demande)
        assert demande.assigned_role == "admin"

    @pytest.mark.parametrize(
        ("perimeter_confirmed", "expected_child_role"),
        [(True, ("admin", True)), (False, None)],
        ids=["perimeter-confirmed", "perimeter-not-confirmed"],
    )
    async def test_accept_cascades_only_on_a_confirmed_perimeter(
        self,
        async_integration_client,
        integration_db_session,
        perimeter_confirmed,
        expected_child_role,
    ):
        """GIVEN a pending demande_acces on an OP with one member collectivity
        WHEN POST /demandes-acces/{demande_id}/accept with role=admin
        THEN the requester gets the direct admin on the OP, and inherits it on
             the member collectivity only when the perimeter is confirmed
        """
        op = await OrganismePublicFactory.create(session=integration_db_session)
        child = await OrganismePublicFactory.create(session=integration_db_session)
        integration_db_session.add(
            OrganismePublicParent(parent_id=op.id, child_id=child.id)
        )
        if perimeter_confirmed:
            integration_db_session.add(
                DeclarationOpEnfant(
                    op_id=op.id,
                    enfants_actuels=[child.id],
                    enfants_cibles=[child.id],
                    status=DeclarationOpEnfantStatusEnum.accepted,
                )
            )
        admin_user = await UserFactory.create(session=integration_db_session)
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        requesting_user = await UserFactory.create(
            session=integration_db_session, is_pending=True
        )
        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="Cascade",
            contact_email="contact-cascade@test.fr",
            justification="test cascade",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()
        op_id, child_id, requester_id = op.id, child.id, requesting_user.id
        admin_token = create_access_token(admin_user, get_cryptography_settings())

        response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/accept"),
            json={"role": "admin"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert response.status_code == 200, response.text
        rows = await integration_db_session.execute(
            select(UserRole.op_id, UserRole.role, UserRole.is_inherited)
            .where(UserRole.user_id == requester_id)
            .execution_options(populate_existing=True)
        )
        roles = {row_op: (role, inherited) for row_op, role, inherited in rows.all()}
        assert roles[op_id] == ("admin", False)
        assert roles.get(child_id) == expected_child_role

    async def test_accept_non_admin_404(
        self,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN a pending demande_acces in DB and a non-admin authenticated user
        WHEN POST /demandes-acces/{demande_id}/accept
        THEN returns 404 (permission denied is masked as not found)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP NonAdmin Accept"
        )
        requesting_user = User(
            id=uuid4(),
            email="requester-nonadmin-a@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Requester",
            nom="NonAdmin",
            is_pending=True,
        )
        integration_db_session.add(requesting_user)
        await integration_db_session.flush()

        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="NA",
            contact_email="contact-na@test.fr",
            justification="test non-admin accept",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/accept"),
            json={},
        )

        assert response.status_code == 404

    async def test_accept_not_found_404(
        self,
        async_integration_client,
        integration_db_session,
    ):
        """GIVEN a random UUID that does not match any demande_acces
        WHEN POST /demandes-acces/{random_uuid}/accept as admin
        THEN returns 404
        """
        admin_user = User(
            id=uuid4(),
            email="admin-notfound-a@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Admin",
            nom="NotFoundAccept",
            is_pending=False,
        )
        integration_db_session.add(admin_user)
        await integration_db_session.flush()

        # Global role: no OP (a global role stored on an OP row is rejected
        # by ck_user_op_role_global_no_op).
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        await integration_db_session.flush()

        admin_token = create_access_token(admin_user, get_cryptography_settings())
        random_id = uuid4()

        response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{random_id}/accept"),
            json={},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert response.status_code == 404

    def test_accept_invalid_uuid_422(
        self,
        admin_authenticated_client: TestClient,
    ):
        """GIVEN an invalid UUID string in the path
        WHEN POST /demandes-acces/not-a-uuid/accept
        THEN returns 422 validation error
        """
        response = admin_authenticated_client.post(
            build_api_url(f"{BASE_URL}/not-a-uuid/accept"),
            json={},
        )

        assert response.status_code == 422


class TestRefuseDemandeAcces:
    """Integration tests for POST /demandes-acces/{id}/refuse endpoint.

    Uses real DB records instead of mocking load_and_authorize dependencies.
    """

    async def test_refuse_success(
        self,
        async_integration_client,
        integration_db_session,
        procrastinate_in_memory,
    ):
        """GIVEN a pending demande_acces in DB and an admin user with ipper_admin role
        WHEN POST /demandes-acces/{demande_id}/refuse with a refusal reason
        THEN returns 200 with status=refused and the persisted reason
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Refuse Test"
        )
        admin_user = User(
            id=uuid4(),
            email="admin-refuse@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Admin",
            nom="Refuse",
            is_pending=False,
        )
        integration_db_session.add(admin_user)
        await integration_db_session.flush()

        # Global role: no OP (a global role stored on an OP row is rejected
        # by ck_user_op_role_global_no_op).
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        await integration_db_session.flush()

        requesting_user = User(
            id=uuid4(),
            email="requester-refuse@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Requester",
            nom="Refuse",
            is_pending=True,
        )
        integration_db_session.add(requesting_user)
        await integration_db_session.flush()

        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="Refuse",
            contact_email="contact-refuse@test.fr",
            justification="test refuse",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()

        admin_token = create_access_token(admin_user, get_cryptography_settings())

        response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/refuse"),
            json={"refusalReason": "Demande hors perimetre"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "refused"
        assert data["id"] == str(demande.id)
        assert data["opId"] == op.id
        assert data["refusalReason"] == "Demande hors perimetre"
        assert data["assignedRole"] is None
        assert data["processedAt"] is not None

        await integration_db_session.refresh(demande)
        assert demande.refusal_reason == "Demande hors perimetre"
        assert demande.processed_at is not None
        # No immediate email: the decision waits for the periodic recap task
        assert demande.notified_at is None
        assert _email_jobs(procrastinate_in_memory) == []

    async def test_refuse_with_reason(
        self,
        async_integration_client,
        integration_db_session,
    ):
        """GIVEN a pending demande_acces in DB
        WHEN POST /demandes-acces/{demande_id}/refuse with a refusalReason
        THEN returns 200 and persists the refusal reason (stripped)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Refuse Motif"
        )
        admin_user = User(
            id=uuid4(),
            email="admin-refuse-motif@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Admin",
            nom="RefuseMotif",
            is_pending=False,
        )
        integration_db_session.add(admin_user)
        await integration_db_session.flush()

        # Global role: no OP (a global role stored on an OP row is rejected
        # by ck_user_op_role_global_no_op).
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        await integration_db_session.flush()

        requesting_user = User(
            id=uuid4(),
            email="requester-refuse-motif@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Requester",
            nom="RefuseMotif",
            is_pending=True,
        )
        integration_db_session.add(requesting_user)
        await integration_db_session.flush()

        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="Motif",
            contact_email="contact-motif@test.fr",
            justification="test refuse motif",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()

        admin_token = create_access_token(admin_user, get_cryptography_settings())

        response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/refuse"),
            json={"refusalReason": "  Hors perimetre de la collectivite  "},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "refused"
        assert data["refusalReason"] == "Hors perimetre de la collectivite"

        await integration_db_session.refresh(demande)
        assert demande.refusal_reason == "Hors perimetre de la collectivite"
        assert demande.processed_at is not None

    async def test_refuse_missing_or_blank_reason_422(
        self,
        async_integration_client,
        integration_db_session,
    ):
        """GIVEN the refusal reason is mandatory
        WHEN POST /demandes-acces/{demande_id}/refuse without a body or with
        a whitespace-only reason
        THEN returns 422 and the demande stays pending, untouched
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Refuse NoBody"
        )
        admin_user = User(
            id=uuid4(),
            email="admin-refuse-nobody@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Admin",
            nom="RefuseNoBody",
            is_pending=False,
        )
        integration_db_session.add(admin_user)
        await integration_db_session.flush()

        # Global role: no OP (a global role stored on an OP row is rejected
        # by ck_user_op_role_global_no_op).
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        await integration_db_session.flush()

        requesting_user = User(
            id=uuid4(),
            email="requester-refuse-nobody@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Requester",
            nom="RefuseNoBody",
            is_pending=True,
        )
        integration_db_session.add(requesting_user)
        await integration_db_session.flush()

        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="NoBody",
            contact_email="contact-nobody@test.fr",
            justification="test refuse no body",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()

        admin_token = create_access_token(admin_user, get_cryptography_settings())

        no_body_response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/refuse"),
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        blank_reason_response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/refuse"),
            json={"refusalReason": "   "},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert no_body_response.status_code == 422
        assert blank_reason_response.status_code == 422

        await integration_db_session.refresh(demande)
        assert demande.status == DemandeAccesStatusEnum.pending
        assert demande.refusal_reason is None
        assert demande.processed_at is None

    async def test_refuse_non_admin_404(
        self,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """GIVEN a pending demande_acces in DB and a non-admin authenticated user
        WHEN POST /demandes-acces/{demande_id}/refuse
        THEN returns 404 (permission denied is masked as not found)
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP NonAdmin Refuse"
        )
        requesting_user = User(
            id=uuid4(),
            email="requester-nonadmin-r@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Requester",
            nom="NonAdminR",
            is_pending=True,
        )
        integration_db_session.add(requesting_user)
        await integration_db_session.flush()

        demande = DemandeAcces(
            user_id=requesting_user.id,
            op_id=op.id,
            status=DemandeAccesStatusEnum.pending,
            contact_prenom="Contact",
            contact_nom="NAR",
            contact_email="contact-nar@test.fr",
            justification="test non-admin refuse",
        )
        integration_db_session.add(demande)
        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url(f"{BASE_URL}/{demande.id}/refuse"),
            json={"refusalReason": "Hors perimetre"},
        )

        assert response.status_code == 404

    async def test_refuse_not_found_404(
        self,
        async_integration_client,
        integration_db_session,
    ):
        """GIVEN a random UUID that does not match any demande_acces
        WHEN POST /demandes-acces/{random_uuid}/refuse as admin
        THEN returns 404
        """
        admin_user = User(
            id=uuid4(),
            email="admin-notfound-r@test.fr",
            is_active=True,
            created_at=datetime.now(UTC),
            proconnect_siret="00000000000000",
            prenom="Admin",
            nom="NotFoundRefuse",
            is_pending=False,
        )
        integration_db_session.add(admin_user)
        await integration_db_session.flush()

        # Global role: no OP (a global role stored on an OP row is rejected
        # by ck_user_op_role_global_no_op).
        integration_db_session.add(
            UserRole(user_id=admin_user.id, op_id=None, role=RoleEnum.ipper_admin)
        )
        await integration_db_session.flush()

        admin_token = create_access_token(admin_user, get_cryptography_settings())
        random_id = uuid4()

        response = await async_integration_client.post(
            build_api_url(f"{BASE_URL}/{random_id}/refuse"),
            json={"refusalReason": "Hors perimetre"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert response.status_code == 404

    def test_refuse_invalid_uuid_422(
        self,
        admin_authenticated_client: TestClient,
    ):
        """GIVEN an invalid UUID string in the path
        WHEN POST /demandes-acces/not-a-uuid/refuse
        THEN returns 422 validation error
        """
        response = admin_authenticated_client.post(
            build_api_url(f"{BASE_URL}/not-a-uuid/refuse"),
            json={"refusalReason": "Hors perimetre"},
        )

        assert response.status_code == 422
