"""Integration tests of the admin feature flag endpoints and their public exposure."""

from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.role import RoleEnum
from app.models.user_role import UserRole

from tests.utils import build_api_url


FLAGS_URL = "admin/feature-flags"
CONFIG_URL = "config"
FLAG_NAME = "siteTableInlineEdit"


def _flag_url(name: str) -> str:
    return f"{FLAGS_URL}/{name}"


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
async def test_list_is_empty_until_a_flag_is_switched(
    admin_authenticated_async_client: AsyncClient,
):
    """GIVEN no flag has ever been switched
    WHEN an admin lists the flags
    THEN the list is empty (an unknown flag is off)."""
    response = await admin_authenticated_async_client.get(build_api_url(FLAGS_URL))

    assert response.status_code == 200
    assert response.json() == {"items": []}


@pytest.mark.asyncio
async def test_switch_on_then_list_and_public_config(
    admin_authenticated_async_client: AsyncClient,
    async_integration_client: AsyncClient,
):
    """GIVEN an admin switches a flag on
    WHEN the flags are listed and the public configuration is fetched anonymously
    THEN both expose the flag as enabled, attributed to the admin."""
    response = await admin_authenticated_async_client.put(
        build_api_url(_flag_url(FLAG_NAME)), json={"isEnabled": True}
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["name"] == FLAG_NAME
    assert payload["isEnabled"] is True
    assert payload["updatedByName"] == "Test User"
    assert payload["updatedAt"]

    listed = await admin_authenticated_async_client.get(build_api_url(FLAGS_URL))
    assert [item["name"] for item in listed.json()["items"]] == [FLAG_NAME]

    config = await async_integration_client.get(build_api_url(CONFIG_URL))
    assert config.status_code == 200
    assert config.json()["featureFlags"] == [FLAG_NAME]


@pytest.mark.asyncio
async def test_switch_off_removes_it_from_the_public_config(
    admin_authenticated_async_client: AsyncClient,
    async_integration_client: AsyncClient,
):
    """GIVEN a flag switched on
    WHEN the admin switches it off
    THEN the row is kept (history) but the public configuration no longer lists it."""
    await admin_authenticated_async_client.put(
        build_api_url(_flag_url(FLAG_NAME)), json={"isEnabled": True}
    )

    response = await admin_authenticated_async_client.put(
        build_api_url(_flag_url(FLAG_NAME)), json={"isEnabled": False}
    )

    assert response.status_code == 200
    assert response.json()["isEnabled"] is False
    listed = await admin_authenticated_async_client.get(build_api_url(FLAGS_URL))
    assert listed.json()["items"][0]["isEnabled"] is False
    config = await async_integration_client.get(build_api_url(CONFIG_URL))
    assert config.json()["featureFlags"] == []


@pytest.mark.asyncio
async def test_delete_removes_the_flag_from_the_list_and_public_config(
    admin_authenticated_async_client: AsyncClient,
    async_integration_client: AsyncClient,
):
    """GIVEN an enabled flag removed from the front catalog (orphan row)
    WHEN the admin deletes it
    THEN it disappears from the list and from the public configuration."""
    await admin_authenticated_async_client.put(
        build_api_url(_flag_url("oldFlag")), json={"isEnabled": True}
    )

    response = await admin_authenticated_async_client.delete(
        build_api_url(_flag_url("oldFlag"))
    )

    assert response.status_code == 204
    listed = await admin_authenticated_async_client.get(build_api_url(FLAGS_URL))
    assert listed.json() == {"items": []}
    config = await async_integration_client.get(build_api_url(CONFIG_URL))
    assert config.json()["featureFlags"] == []


@pytest.mark.asyncio
async def test_delete_an_unknown_flag_returns_404(
    admin_authenticated_async_client: AsyncClient,
):
    """GIVEN no stored row for the flag
    WHEN the admin deletes it
    THEN the request fails with 404."""
    response = await admin_authenticated_async_client.delete(
        build_api_url(_flag_url("oldFlag"))
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_rejects_an_invalid_flag_name(
    admin_authenticated_async_client: AsyncClient,
):
    """GIVEN a flag name outside [A-Za-z0-9_]
    WHEN the admin tries to switch it
    THEN the request is rejected with 422."""
    response = await admin_authenticated_async_client.put(
        build_api_url(_flag_url("bad-name")), json={"isEnabled": True}
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_requires_administration_permission(
    authenticated_async_client: AsyncClient,
):
    """GIVEN an authenticated user without any global role
    WHEN listing, switching or deleting a flag
    THEN all are refused with 403."""
    listed = await authenticated_async_client.get(build_api_url(FLAGS_URL))
    switched = await authenticated_async_client.put(
        build_api_url(_flag_url(FLAG_NAME)), json={"isEnabled": True}
    )
    deleted = await authenticated_async_client.delete(
        build_api_url(_flag_url(FLAG_NAME))
    )

    assert listed.status_code == 403
    assert switched.status_code == 403
    assert deleted.status_code == 403


@pytest.mark.asyncio
async def test_requires_authentication(async_integration_client: AsyncClient):
    """GIVEN no authentication
    WHEN listing the flags
    THEN the request is refused with 401."""
    response = await async_integration_client.get(build_api_url(FLAGS_URL))

    assert response.status_code == 401
