"""Integration tests for the user fiche organisation endpoint (IS-1491).

The fiche demandes listing moved to GET /demandes-acces?userId=... —
covered by tests/integration/controllers/test_demande_acces_controller.py.
"""

from uuid import uuid4

import pytest

from app.core.settings import get_cryptography_settings
from app.enums.role import RoleEnum
from app.models.user import User
from app.models.user_role import UserRole
from app.utils.jwt import create_access_token

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory
from tests.utils.api import build_api_url


async def _make_global_admin(integration_db_session) -> User:
    """Create an ipper_admin user (global role, no OP) in DB for JWT auth."""
    admin = await UserFactory.create(
        session=integration_db_session,
        email="fiche-admin@test.fr",
        is_active=True,
        is_pending=False,
    )
    integration_db_session.add(
        UserRole(user_id=admin.id, role=RoleEnum.ipper_admin, op_id=None)
    )
    await integration_db_session.commit()
    return admin


@pytest.fixture
async def admin_client(async_integration_client, integration_db_session):
    """Async HTTP client authenticated as a global ipper_admin (real DB auth)."""
    admin = await _make_global_admin(integration_db_session)
    token = create_access_token(admin, get_cryptography_settings())
    async_integration_client.headers["Authorization"] = f"Bearer {token}"
    return async_integration_client


class TestUserOrganisationFiche:
    """GET /users/{user_id}/organisation (IS-1491)."""

    async def test_public_org_resolved_from_op(
        self, admin_client, integration_db_session
    ):
        """GIVEN a user whose SIREN matches a seeded OP
        WHEN reading the organisation
        THEN nom/type come from the OP and siret/siren from ProConnect
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, id="219400801", nom="Vincennes"
        )
        user = await UserFactory.create(
            session=integration_db_session,
            email="public.org@test.fr",
            proconnect_siret="21940080100017",
            is_active=True,
            is_pending=False,
        )

        response = await admin_client.get(
            build_api_url(f"users/{user.id}/organisation")
        )

        assert response.status_code == 200
        assert response.json() == {
            "nom": "Vincennes",
            "siret": "21940080100017",
            "siren": "219400801",
            "type": "commune",
        }

    async def test_private_org_with_api_entreprise_snapshot(
        self, admin_client, integration_db_session
    ):
        """GIVEN a private-org user with the SIREN-resolution snapshot populated
        WHEN reading the organisation
        THEN nom comes from the snapshot and type is derived from the statut
        """
        user = await UserFactory.create(
            session=integration_db_session,
            email="private.org@test.fr",
            proconnect_siret="99988877700011",
            api_entreprise_nom="BTP CONSULTANTS",
            api_entreprise_statut="private_entity",
            is_active=True,
            is_pending=False,
        )

        response = await admin_client.get(
            build_api_url(f"users/{user.id}/organisation")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["nom"] == "BTP CONSULTANTS"
        assert data["type"] == "private"
        assert data["siren"] == "999888777"
        assert data["siret"] == "99988877700011"

    async def test_private_org_without_snapshot(
        self, admin_client, integration_db_session
    ):
        """GIVEN a private-org user whose SIREN snapshot was never resolved
        WHEN reading the organisation
        THEN nom/type are null but siret/siren are still returned
        """
        user = await UserFactory.create(
            session=integration_db_session,
            email="private.raw@test.fr",
            proconnect_siret="99988877700011",
            is_active=True,
            is_pending=False,
        )

        response = await admin_client.get(
            build_api_url(f"users/{user.id}/organisation")
        )

        assert response.status_code == 200
        assert response.json() == {
            "nom": None,
            "siret": "99988877700011",
            "siren": "999888777",
            "type": None,
        }

    async def test_unknown_user_404(self, admin_client):
        response = await admin_client.get(
            build_api_url(f"users/{uuid4()}/organisation")
        )
        assert response.status_code == 404

    async def test_self_access_allowed(self, user_token, authenticated_async_client):
        """GIVEN the authenticated user (no role)
        WHEN reading their own organisation
        THEN returns 200 (SIREN 000000000 is not a known OP => private, nulls)
        """
        response = await authenticated_async_client.get(
            build_api_url(f"users/{user_token['user'].id}/organisation")
        )
        assert response.status_code == 200
        data = response.json()
        assert data["siret"] == "00000000000000"
        assert data["siren"] == "000000000"
        assert data["nom"] is None
        assert data["type"] is None

    async def test_other_user_404(
        self, authenticated_async_client, integration_db_session
    ):
        """GIVEN a regular user reading another user's organisation
        WHEN calling the endpoint
        THEN returns 404 (access denied masked as not found)
        """
        other = await UserFactory.create(
            session=integration_db_session,
            email="other-org@test.fr",
            is_active=True,
            is_pending=False,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"users/{other.id}/organisation")
        )

        assert response.status_code == 404


class TestUserApiEntrepriseFieldsExposure:
    """API Entreprise snapshot fields exposed on user responses (IS-1793)."""

    async def test_get_user_returns_snapshot_fields(
        self, admin_client, integration_db_session
    ):
        """GIVEN a user with the SIREN-resolution snapshot populated
        WHEN reading GET /users/{id}
        THEN apiEntrepriseNom and apiEntrepriseStatut are returned
        """
        user = await UserFactory.create(
            session=integration_db_session,
            email="snapshot.detail@test.fr",
            api_entreprise_nom="BTP CONSULTANTS",
            api_entreprise_statut="private_entity",
            is_active=True,
            is_pending=False,
        )

        response = await admin_client.get(build_api_url(f"users/{user.id}"))

        assert response.status_code == 200
        data = response.json()
        assert data["apiEntrepriseNom"] == "BTP CONSULTANTS"
        assert data["apiEntrepriseStatut"] == "private_entity"

    async def test_get_user_without_snapshot_returns_nulls(
        self, admin_client, integration_db_session
    ):
        """GIVEN a user whose snapshot was never taken
        WHEN reading GET /users/{id}
        THEN both fields are present and null
        """
        user = await UserFactory.create(
            session=integration_db_session,
            email="snapshot.null@test.fr",
            is_active=True,
            is_pending=False,
        )

        response = await admin_client.get(build_api_url(f"users/{user.id}"))

        assert response.status_code == 200
        data = response.json()
        assert data["apiEntrepriseNom"] is None
        assert data["apiEntrepriseStatut"] is None

    async def test_list_users_returns_snapshot_fields(
        self, admin_client, integration_db_session
    ):
        """GIVEN a user with the snapshot populated
        WHEN listing GET /users
        THEN the paginated items carry the snapshot fields
        """
        user = await UserFactory.create(
            session=integration_db_session,
            email="snapshot.list@test.fr",
            api_entreprise_nom="MINISTERE DE LA TRANSITION ECOLOGIQUE",
            api_entreprise_statut="public_op_external",
            is_active=True,
            is_pending=False,
        )

        response = await admin_client.get(
            build_api_url("users"), params={"pageSize": 100}
        )

        assert response.status_code == 200
        items = response.json()["items"]
        listed = next(item for item in items if item["id"] == str(user.id))
        assert listed["apiEntrepriseNom"] == "MINISTERE DE LA TRANSITION ECOLOGIQUE"
        assert listed["apiEntrepriseStatut"] == "public_op_external"
