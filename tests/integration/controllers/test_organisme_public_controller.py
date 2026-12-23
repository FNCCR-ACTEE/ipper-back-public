"""Integration tests for organisme public controller endpoints."""

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.user import User
from app.models.user_role import UserRole

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.organisme_public_parent import OrganismePublicParentFactory
from tests.utils import build_api_url


class TestOrganismePublicController:
    """Integration tests for organisme public controller endpoints."""

    @pytest.mark.asyncio
    async def test_get_organisme_public_by_id_success(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """Test successful get organisme public by SIREN."""
        # Create OP
        op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Test Commune",
            type_op=TypeOpEnum.commune,
            id="123456789",
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{op.id}")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["nom"] == "Test Commune"
        assert data["siren"] == "123456789"
        assert data["typeOp"] == "commune"

    @pytest.mark.asyncio
    async def test_get_organisme_public_by_id_with_children(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """Test get organisme public by ID with children (always loaded)."""
        # Create parent OP
        parent_op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Parent Commune",
            type_op=TypeOpEnum.commune,
            id="123456789",
        )

        # Create child OP
        child_op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Child Commune",
            type_op=TypeOpEnum.commune,
            id="987654321",
        )

        _ = await OrganismePublicParentFactory.create(
            session=integration_db_session,
            parent=parent_op,
            child=child_op,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{parent_op.id}")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["nom"] == "Parent Commune"
        assert "children" in data
        assert len(data["children"]) == 1
        assert data["children"][0]["nom"] == "Child Commune"
        assert data["children"][0]["id"] == child_op.id

    @pytest.mark.asyncio
    async def test_get_organisme_public_by_id_children_always_included(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """Test get OP always includes children (empty list if none)."""
        # Create OP without children
        op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Lonely Commune",
            type_op=TypeOpEnum.commune,
            id="111222333",
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{op.id}")
        )

        assert response.status_code == 200
        data = response.json()
        # Children always present in response
        assert "children" in data
        assert data["children"] == []


class TestOrganismePublicControllerErrorHandling:
    """Error handling tests for organisme public controller."""

    @pytest.mark.asyncio
    async def test_get_organisme_public_by_id_not_found(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """Test get organisme public when entity is not found."""
        # Use a SIREN that doesn't exist
        fake_siren = "000000001"

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{fake_siren}")
        )

        assert response.status_code == 404, response.json()
        data = response.json()
        assert data["name"] == "OrganismePublicNotFoundError"


class TestOrganismePublicControllerMethods:
    """HTTP method tests for organisme public controller."""

    @pytest.mark.asyncio
    async def test_wrong_http_methods(self, authenticated_async_client: AsyncClient):
        """Test organisme public endpoints with wrong HTTP methods."""
        op_id = "123456789"

        # POST on GET endpoint (should return 405 Method Not Allowed)
        response = await authenticated_async_client.post(
            build_api_url(f"organismes-publics/{op_id}")
        )
        assert response.status_code == 405


class TestOrganismePublicTreeEndpoint:
    """Tests for the /tree endpoint (recursive children)."""

    @pytest.mark.asyncio
    async def test_get_op_tree_single_op_without_children(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP without children.
        WHEN: GET /organismes-publics/{op_id}/tree is called.
        THEN: Returns OP with children=None.
        """
        # Create OP without children
        op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Lonely Commune",
            type_op=TypeOpEnum.commune,
            id="111111111",
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{op.id}/tree")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == op.id
        assert data["nom"] == "Lonely Commune"
        assert data["children"] is None

    @pytest.mark.asyncio
    async def test_get_op_tree_with_direct_children(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP with direct children (no grandchildren).
        WHEN: GET /organismes-publics/{op_id}/tree is called.
        THEN: Returns OP with children nested, grandchildren=None.
        """
        # Create parent OP
        parent_op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Parent Region",
            type_op=TypeOpEnum.region,
            id="111111111",
        )

        # Create child OP
        child_op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Child Commune",
            type_op=TypeOpEnum.commune,
            id="222222222",
        )

        # Link parent-child
        _ = await OrganismePublicParentFactory.create(
            session=integration_db_session,
            parent=parent_op,
            child=child_op,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{parent_op.id}/tree")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == parent_op.id
        assert data["nom"] == "Parent Region"
        assert data["children"] is not None
        assert len(data["children"]) == 1
        assert data["children"][0]["id"] == child_op.id
        assert data["children"][0]["nom"] == "Child Commune"
        assert data["children"][0]["children"] is None

    @pytest.mark.asyncio
    async def test_get_op_tree_with_three_levels(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP with children and grandchildren (3 levels).
        WHEN: GET /organismes-publics/{op_id}/tree is called.
        THEN: Returns complete recursive tree structure.
        """
        # Create parent OP
        parent_op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Parent Region",
            type_op=TypeOpEnum.region,
            id="111111111",
        )

        # Create child OP
        child_op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Child Departement",
            type_op=TypeOpEnum.departement,
            id="222222222",
        )

        # Create grandchild OP
        grandchild_op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Grandchild Commune",
            type_op=TypeOpEnum.commune,
            id="333333333",
        )

        # Link parent → child
        _ = await OrganismePublicParentFactory.create(
            session=integration_db_session,
            parent=parent_op,
            child=child_op,
        )

        # Link child → grandchild
        _ = await OrganismePublicParentFactory.create(
            session=integration_db_session,
            parent=child_op,
            child=grandchild_op,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{parent_op.id}/tree")
        )

        assert response.status_code == 200
        data = response.json()

        # Verify parent
        assert data["id"] == parent_op.id
        assert data["nom"] == "Parent Region"
        assert data["children"] is not None
        assert len(data["children"]) == 1

        # Verify child
        child_data = data["children"][0]
        assert child_data["id"] == child_op.id
        assert child_data["nom"] == "Child Departement"
        assert child_data["children"] is not None
        assert len(child_data["children"]) == 1

        # Verify grandchild
        grandchild_data = child_data["children"][0]
        assert grandchild_data["id"] == grandchild_op.id
        assert grandchild_data["nom"] == "Grandchild Commune"
        assert grandchild_data["children"] is None

    @pytest.mark.asyncio
    async def test_get_op_tree_with_multiple_children(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
    ):
        """
        GIVEN: An OP with multiple direct children.
        WHEN: GET /organismes-publics/{op_id}/tree is called.
        THEN: Returns all children in tree.
        """
        # Create parent OP
        parent_op = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Parent Region",
            type_op=TypeOpEnum.region,
            id="111111111",
        )

        # Create children
        child1 = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Child 1",
            type_op=TypeOpEnum.commune,
            id="222222222",
        )

        child2 = await OrganismePublicFactory.create(
            session=integration_db_session,
            nom="Child 2",
            type_op=TypeOpEnum.commune,
            id="333333333",
        )

        # Link parent → children
        _ = await OrganismePublicParentFactory.create(
            session=integration_db_session,
            parent=parent_op,
            child=child1,
        )

        _ = await OrganismePublicParentFactory.create(
            session=integration_db_session,
            parent=parent_op,
            child=child2,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{parent_op.id}/tree")
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == parent_op.id
        assert data["children"] is not None
        assert len(data["children"]) == 2
        child_ids = {child["id"] for child in data["children"]}
        assert child_ids == {"222222222", "333333333"}

    @pytest.mark.asyncio
    async def test_get_op_tree_not_found(self, authenticated_async_client: AsyncClient):
        """
        GIVEN: A non-existent OP ID.
        WHEN: GET /organismes-publics/{op_id}/tree is called.
        THEN: Returns 404.
        """
        response = await authenticated_async_client.get(
            build_api_url("organismes-publics/888888888/tree")
        )

        assert response.status_code == 404


async def _add_member(
    session: AsyncSession,
    op_id: str | None,
    role: RoleEnum,
    slug: str,
    *,
    prenom: str = "Prenom",
    nom: str | None = None,
    is_active: bool = True,
    is_inherited: bool = False,
) -> User:
    """Create a user holding the given role on the OP (or a global role)."""
    user = User(
        email=f"equipe-{slug}@test.fr",
        prenom=prenom,
        nom=nom if nom is not None else f"Nom {slug}",
        is_active=is_active,
        is_pending=not is_active,
    )
    session.add(user)
    await session.flush()
    session.add(
        UserRole(user_id=user.id, op_id=op_id, role=role, is_inherited=is_inherited)
    )
    await session.commit()
    return user


async def _add_role(
    session: AsyncSession, user: User, op_id: str, role: RoleEnum
) -> None:
    """Give the authenticated user a role on the OP."""
    session.add(UserRole(user_id=user.id, op_id=op_id, role=role))
    await session.commit()


class TestOrganismePublicEquipe:
    """Integration tests for GET /organismes-publics/{op_id}/equipe."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role", [RoleEnum.reader, RoleEnum.editor_sites_pdl])
    async def test_member_gets_the_team(
        self,
        role: RoleEnum,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """
        GIVEN a member (reader or editor) of an OP that also has an admin
        WHEN GET /organismes-publics/{op_id}/equipe
        THEN the team is returned, sorted by name, with only prenom, nom and
             isAdmin for each user.
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, id="610000001"
        )
        op_id = op.id
        await _add_role(integration_db_session, user_token["user"], op_id, role)
        await _add_member(
            integration_db_session, op_id, RoleEnum.admin, "adm", nom="Admin"
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{op_id}/equipe")
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"items", "total", "adminCount"}
        assert body["items"] == [
            {"prenom": "Prenom", "nom": "Admin", "isAdmin": True},
            {"prenom": "Test", "nom": "User", "isAdmin": False},
        ]
        assert body["total"] == 2
        assert body["adminCount"] == 1

    @pytest.mark.asyncio
    async def test_admin_gets_the_team(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """
        GIVEN an administrator of the OP
        WHEN GET /organismes-publics/{op_id}/equipe
        THEN the team is returned and the administrator is flagged.
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, id="610000002"
        )
        op_id = op.id
        await _add_role(
            integration_db_session, user_token["user"], op_id, RoleEnum.admin
        )

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{op_id}/equipe")
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["items"] == [{"prenom": "Test", "nom": "User", "isAdmin": True}]
        assert body["total"] == 1
        assert body["adminCount"] == 1

    @pytest.mark.asyncio
    async def test_user_without_role_on_the_op_is_refused(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """
        GIVEN a user holding a role on another OP only
        WHEN GET /organismes-publics/{op_id}/equipe
        THEN 404, as for an unknown OP (path-scoped authorization).
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, id="610000003"
        )
        other = await OrganismePublicFactory.create(
            session=integration_db_session, id="610000004"
        )
        op_id = op.id
        await _add_role(
            integration_db_session, user_token["user"], other.id, RoleEnum.admin
        )
        await _add_member(integration_db_session, op_id, RoleEnum.admin, "adm")

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{op_id}/equipe")
        )

        assert response.status_code == 404, response.text

    @pytest.mark.asyncio
    async def test_unknown_op_returns_404(
        self, authenticated_async_client: AsyncClient
    ):
        """
        GIVEN a non-existent OP
        WHEN GET /organismes-publics/{op_id}/equipe
        THEN 404.
        """
        response = await authenticated_async_client.get(
            build_api_url("organismes-publics/619999999/equipe")
        )

        assert response.status_code == 404, response.text

    @pytest.mark.asyncio
    async def test_inherited_inactive_and_global_excluded(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """
        GIVEN an OP with direct, inherited, inactive and pending members, and a
              user holding only a global role
        WHEN GET /organismes-publics/{op_id}/equipe
        THEN only the active members with a direct role are listed, a member
             holding the admin role only by inheritance is not flagged, and
             /status lists the same direct administrators.
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, id="610000005"
        )
        op_id = op.id
        session = integration_db_session
        await _add_role(session, user_token["user"], op_id, RoleEnum.reader)
        await _add_member(session, op_id, RoleEnum.admin, "a1", nom="Alpha")
        await _add_member(
            session, op_id, RoleEnum.admin, "a2", nom="Bravo", is_inherited=True
        )
        await _add_member(
            session, op_id, RoleEnum.editor, "e1", nom="Charlie", is_inherited=True
        )
        await _add_member(
            session, op_id, RoleEnum.admin, "a3", nom="Delta", is_active=False
        )
        await _add_member(
            session, op_id, RoleEnum.reader, "r1", nom="Echo", is_active=False
        )
        await _add_member(session, None, RoleEnum.ipper_admin, "g1", nom="Foxtrot")
        golf = await _add_member(session, op_id, RoleEnum.editor, "e2", nom="Golf")
        session.add(
            UserRole(
                user_id=golf.id, op_id=op_id, role=RoleEnum.admin, is_inherited=True
            )
        )
        await session.commit()

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{op_id}/equipe")
        )
        status_response = await authenticated_async_client.get(
            build_api_url(f"declarations-op-enfants/{op_id}/status")
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert [(m["nom"], m["isAdmin"]) for m in body["items"]] == [
            ("Alpha", True),
            ("Golf", False),
            ("User", False),
        ]
        assert body["total"] == 3
        assert body["adminCount"] == 1
        assert status_response.status_code == 200, status_response.text
        assert status_response.json()["administrateurs"] == [
            {"nom": "Alpha", "prenom": "Prenom"}
        ]

    @pytest.mark.asyncio
    async def test_returns_more_than_100_members(
        self,
        authenticated_async_client: AsyncClient,
        integration_db_session: AsyncSession,
        user_token: dict,
    ):
        """
        GIVEN an OP with more than 100 active members
        WHEN GET /organismes-publics/{op_id}/equipe
        THEN every member is returned.
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, id="610000006"
        )
        op_id = op.id
        session = integration_db_session
        users = [
            User(
                email=f"equipe-bulk-{i}@test.fr",
                prenom="Bulk",
                nom=f"Membre {i:03d}",
                is_active=True,
                is_pending=False,
            )
            for i in range(120)
        ]
        session.add_all(users)
        await session.flush()
        session.add_all(
            UserRole(user_id=u.id, op_id=op_id, role=RoleEnum.reader) for u in users
        )
        await _add_role(session, user_token["user"], op_id, RoleEnum.reader)

        response = await authenticated_async_client.get(
            build_api_url(f"organismes-publics/{op_id}/equipe")
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total"] == 121
        assert len(body["items"]) == 121
        assert body["adminCount"] == 0
