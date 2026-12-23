"""Integration tests for the child-OP perimeter declaration endpoints."""

from datetime import UTC, datetime
import io
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from httpx import AsyncClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.email import (
    BREVO_TEMPLATE_NOTIFICATION_ADMINS_DECLARATION,
    BREVO_TEMPLATE_VERIFICATION_PERIMETRE_CSM,
)
from app.core.settings import get_email_settings, get_settings
from app.enums.declaration_op_enfant_source import DeclarationOpEnfantSourceEnum
from app.enums.declaration_op_enfant_status import DeclarationOpEnfantStatusEnum
from app.enums.declaration_op_enfant_verification_status import (
    DeclarationOpEnfantVerificationStatusEnum,
)
from app.enums.email_queue_result import EmailQueueResultEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.declaration_op_enfant import DeclarationOpEnfant
from app.models.organisme_public import OrganismePublic, OrganismePublicParent
from app.models.user import User
from app.models.user_op_favorite import UserOpFavorite
from app.models.user_role import UserRole
from app.services import declaration_op_enfant as declaration_service
from app.worker.tasks.email_task import send_email

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.organisme_public_parent import OrganismePublicParentFactory
from tests.factory.user import UserFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


BASE_URL = "declarations-op-enfants"
VERIFICATIONS_URL = f"{BASE_URL}/verifications"
IMPORT_HORS_PLATEFORME_URL = "admin/declarations-op-enfants/import-hors-plateforme"
A_VERIFIER = DeclarationOpEnfantVerificationStatusEnum.a_verifier.value
VERIFIE = DeclarationOpEnfantVerificationStatusEnum.verifie.value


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


def _email_jobs(connector) -> list[dict]:
    """Jobs of the send_email task captured by the in-memory connector."""
    return [j for j in connector.jobs.values() if j["task_name"] == send_email.name]


async def _seed_verification(
    db: AsyncSession,
    *,
    op_id: str,
    user_id,
    enfants_cibles: list[str],
    enfants_actuels: list[str] | None = None,
    verification_status: str | None = A_VERIFIER,
    verified_by_id=None,
) -> DeclarationOpEnfant:
    """Insert one declaration row, optionally carrying a verification request.

    Recorded as a legacy ``pending`` Banatic row on purpose: the most tempting
    case to apply at verification, which must never happen (IS-1625).
    """
    row = DeclarationOpEnfant(
        op_id=op_id,
        enfants_actuels=enfants_actuels or [],
        enfants_cibles=enfants_cibles,
        status=DeclarationOpEnfantStatusEnum.pending,
        source=DeclarationOpEnfantSourceEnum.banatic,
        declared_by_id=user_id,
        verification_status=verification_status,
        verified_by_id=verified_by_id,
        verified_at=datetime.now(UTC) if verified_by_id else None,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _make_op_with_role(
    db: AsyncSession,
    user,
    op_id: str,
    child_ids: list[str] | None = None,
    role: RoleEnum = RoleEnum.admin,
) -> OrganismePublic:
    """Create an OP, grant the user ``role`` on it, and attach optional children."""
    op = OrganismePublic(id=op_id, nom=f"OP {op_id}", type_op=TypeOpEnum.commune)
    await UserRoleFactory.create(
        session=db,
        organisme_public=op,
        user=user,
        role=role,
    )
    for child_id in child_ids or []:
        child = await OrganismePublicFactory.create(session=db, id=child_id)
        await OrganismePublicParentFactory.create(session=db, parent=op, child=child)
    return op


async def _make_op_with_admin(
    db: AsyncSession, user, op_id: str, child_ids: list[str] | None = None
) -> OrganismePublic:
    """Create an OP, grant the user admin on it, and attach optional children."""
    return await _make_op_with_role(
        db, user, op_id, child_ids=child_ids, role=RoleEnum.admin
    )


async def _get_children_ids(db: AsyncSession, op_id: str) -> set[str]:
    """Return the ids of the direct children of ``op_id`` straight from the link table."""
    rows = await db.scalars(
        select(OrganismePublicParent.child_id).where(
            OrganismePublicParent.parent_id == op_id
        )
    )
    return set(rows.all())


async def _make_ops(db: AsyncSession, *op_ids: str) -> None:
    """Create bare OPs."""
    for op_id in op_ids:
        await OrganismePublicFactory.create(session=db, id=op_id)


async def _link(db: AsyncSession, parent_id: str, child_id: str) -> None:
    """Add a parent -> child link between two existing OPs."""
    db.add(OrganismePublicParent(parent_id=parent_id, child_id=child_id))
    await db.commit()


async def _make_user(db: AsyncSession) -> User:
    """Create a second user, not the declarant."""
    return await UserFactory.create(session=db)


async def _grant(
    db: AsyncSession,
    user: User,
    op_id: str | None,
    role: RoleEnum,
    inherited: bool = False,
) -> None:
    """Insert one user_op_role row as is (direct or inherited)."""
    db.add(
        UserRole(user_id=user.id, op_id=op_id, role=role.value, is_inherited=inherited)
    )
    await db.commit()


async def _favorite(db: AsyncSession, user: User, op_id: str) -> None:
    db.add(UserOpFavorite(user_id=user.id, op_id=op_id))
    await db.commit()


async def _get_role_rows(db: AsyncSession, user_id: UUID) -> dict[str | None, tuple]:
    """Return ``{op_id: (role, is_inherited)}`` for a user, fresh from the DB."""
    rows = await db.execute(
        select(UserRole.op_id, UserRole.role, UserRole.is_inherited)
        .where(UserRole.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    return {op_id: (role, inherited) for op_id, role, inherited in rows.all()}


async def _get_favorite_ids(db: AsyncSession, user_id: UUID) -> set[str]:
    rows = await db.scalars(
        select(UserOpFavorite.op_id).where(UserOpFavorite.user_id == user_id)
    )
    return set(rows.all())


async def _import(client: AsyncClient, op_id: str, enfants: list[str]):
    """POST an import_utilisateur declaration."""
    return await client.post(
        build_api_url(BASE_URL),
        json={"opId": op_id, "enfantsCibles": enfants, "source": "import_utilisateur"},
    )


@pytest.mark.asyncio
async def test_create_declaration_success_captures_current_children(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an OP with one existing child, a known OP and a user admin on it
    WHEN POST /declarations-op-enfants with a Banatic target children list
    THEN enfants_actuels is captured from the DB, the declared list replaces
         the perimeter right away, the declaration is accepted and processed
         by the declarant, a verification request is recorded and the CSM is
         notified (IS-1625); 201 is returned.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="111000111",
        child_ids=["222000222"],
    )
    await OrganismePublicFactory.create(session=integration_db_session, id="333000333")

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": ["222000222", "333000333"]},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["opId"] == op.id
    assert body["status"] == DeclarationOpEnfantStatusEnum.accepted.value
    assert body["source"] == DeclarationOpEnfantSourceEnum.banatic.value
    assert body["enfantsActuels"] == ["222000222"]
    assert body["enfantsCibles"] == ["222000222", "333000333"]
    assert body["declaredById"] == str(user_token["user"].id)
    assert body["processedById"] == str(user_token["user"].id)
    assert body["processedAt"] is not None
    assert body["verificationStatus"] == A_VERIFIER
    # Banatic confirmation: applied immediately, like an import.
    assert await _get_children_ids(integration_db_session, op.id) == {
        "222000222",
        "333000333",
    }

    result = await integration_db_session.execute(
        select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == op.id)
    )
    rows = result.scalars().all()
    assert len(rows) == 1
    assert rows[0].status == DeclarationOpEnfantStatusEnum.accepted
    assert rows[0].enfants_actuels == ["222000222"]
    assert rows[0].verification_status == A_VERIFIER
    [job] = _email_jobs(procrastinate_in_memory)
    assert job["args"]["to_email"] == get_email_settings().csm_email_address
    assert job["args"]["template_id"] == BREVO_TEMPLATE_VERIFICATION_PERIMETRE_CSM


@pytest.mark.asyncio
async def test_create_declaration_banatic_is_repeatable(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN a Banatic declaration already recorded for the OP
    WHEN POST /declarations-op-enfants again (Banatic) for the same OP
    THEN 201 is returned (no 409 since IS-1625), the perimeter is the last
         list, two accepted declarations exist and two CSM notifications were
         queued.
    """
    op = await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="444000444"
    )
    await _make_ops(integration_db_session, "555000555", "666000666")
    first = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": ["555000555"]},
    )
    assert first.status_code == 201, first.text

    second = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": ["666000666"]},
    )
    assert second.status_code == 201, second.text

    assert await _get_children_ids(integration_db_session, op.id) == {"666000666"}
    rows = (
        await integration_db_session.scalars(
            select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == op.id)
        )
    ).all()
    assert len(rows) == 2
    assert {r.status for r in rows} == {DeclarationOpEnfantStatusEnum.accepted}
    assert {r.verification_status for r in rows} == {A_VERIFIER}
    assert len(_email_jobs(procrastinate_in_memory)) == 2


@pytest.mark.asyncio
async def test_get_status_false_when_pending(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a legacy pending Banatic declaration for the OP (recorded before
          IS-1625, never applied)
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN declarationValidee is False and status is 'pending': the front
         proposes the step again.
    """
    op = await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="777000777"
    )
    integration_db_session.add(
        DeclarationOpEnfant(
            op_id=op.id,
            enfants_actuels=[],
            enfants_cibles=["888000888"],
            status=DeclarationOpEnfantStatusEnum.pending,
            source=DeclarationOpEnfantSourceEnum.banatic,
            declared_by_id=user_token["user"].id,
        )
    )
    await integration_db_session.commit()

    response = await authenticated_async_client.get(
        build_api_url(f"{BASE_URL}/{op.id}/status")
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["opId"] == op.id
    assert body["declarationValidee"] is False
    assert body["status"] == DeclarationOpEnfantStatusEnum.pending.value


@pytest.mark.asyncio
async def test_get_status_false_when_no_declaration(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP with no declaration
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN declarationValidee is False and status is null.
    """
    op = await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="999000999"
    )

    response = await authenticated_async_client.get(
        build_api_url(f"{BASE_URL}/{op.id}/status")
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["declarationValidee"] is False
    assert body["status"] is None


@pytest.mark.asyncio
async def test_get_status_true_when_accepted(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an accepted declaration for the OP (accept itself is IS-1625; here we
          seed the row directly)
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN declarationValidee is True and status is 'accepted'.
    """
    op = await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="121000121"
    )
    integration_db_session.add(
        DeclarationOpEnfant(
            op_id=op.id,
            enfants_actuels=[],
            enfants_cibles=["131000131"],
            status=DeclarationOpEnfantStatusEnum.accepted,
            declared_by_id=user_token["user"].id,
        )
    )
    await integration_db_session.commit()

    response = await authenticated_async_client.get(
        build_api_url(f"{BASE_URL}/{op.id}/status")
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["declarationValidee"] is True
    assert body["status"] == DeclarationOpEnfantStatusEnum.accepted.value


@pytest.mark.asyncio
async def test_get_status_allows_non_admin_op_member(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP with no declaration and a user holding only the ``editor`` role on it
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN 200 is returned with status null (IS-1652: the status is a UI hint any OP
         member can read, not manager-only — a non-admin member must not get a 404).
    """
    op = await _make_op_with_role(
        integration_db_session,
        user_token["user"],
        op_id="151000151",
        role=RoleEnum.editor,
    )

    response = await authenticated_async_client.get(
        build_api_url(f"{BASE_URL}/{op.id}/status")
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["declarationValidee"] is False
    assert body["status"] is None


@pytest.mark.asyncio
async def test_get_status_unknown_op_returns_404(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an op_id that does not exist (the user has no role on it)
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN 404 is returned — existence stays hidden for users with no access to the OP
         (IS-1652 must not weaken this behavior).
    """
    response = await authenticated_async_client.get(
        build_api_url(f"{BASE_URL}/161000161/status")
    )

    assert response.status_code == 404, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "op_id, enfants_cibles",
    [
        ("12", ["222000222"]),  # op_id too short
        ("abcdefghi", ["222000222"]),  # op_id not numeric
        ("181000181", ["12"]),  # target too short
        ("181000181", ["not-a-siren"]),  # target not a SIREN
    ],
)
async def test_create_declaration_rejects_invalid_siren_format(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_id: str,
    enfants_cibles: list[str],
):
    """
    GIVEN a payload whose op_id or a target entry is not a well-formed SIREN
    WHEN POST /declarations-op-enfants
    THEN 422 is returned by schema validation before any DB work.
    """
    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op_id, "enfantsCibles": enfants_cibles},
    )

    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_create_declaration_rejects_empty_targets(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a payload with an empty enfants_cibles list
    WHEN POST /declarations-op-enfants
    THEN 422 is returned (min_length=1 enforces at least one target).
    """
    op = await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="191000191"
    )

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": []},
    )

    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_create_declaration_rejects_self_reference(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a payload where op_id also appears in its own enfants_cibles
    WHEN POST /declarations-op-enfants
    THEN 422 is returned — an OP cannot declare itself as its own child.
    """
    op = await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="202000202"
    )

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": [op.id, "212000212"]},
    )

    assert response.status_code == 422, response.text


OP_MEMBER_ROLES_WITHOUT_ADMIN = [
    RoleEnum.reader,
    RoleEnum.editor,
    RoleEnum.editor_sites_pdl,
    RoleEnum.editor_eclairage_pdl,
    RoleEnum.editor_vehicules,
    RoleEnum.editor_sites_pdl_eclairage,
    RoleEnum.editor_sites_pdl_vehicules,
]


async def _count_declarations(db: AsyncSession, op_id: str) -> int:
    return await db.scalar(
        select(func.count())
        .select_from(DeclarationOpEnfant)
        .where(DeclarationOpEnfant.op_id == op_id)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("role", OP_MEMBER_ROLES_WITHOUT_ADMIN)
@pytest.mark.parametrize("source", ["banatic", "import_utilisateur"])
async def test_create_declaration_non_admin_member_returns_422(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
    role: RoleEnum,
    source: str,
):
    """
    GIVEN a user holding a non-admin role on an OP with one child
    WHEN POST /declarations-op-enfants with another known collectivité
    THEN 422 is returned (IS-2168: only the administrators of the OP declare its
         member collectivities, IS-2064), the perimeter is unchanged, no
         declaration is recorded and no CSM email is queued.
    """
    op_id = "222000202"
    await _make_op_with_role(
        integration_db_session,
        user_token["user"],
        op_id=op_id,
        child_ids=["222000212"],
        role=role,
    )
    await OrganismePublicFactory.create(session=integration_db_session, id="232000232")

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op_id, "enfantsCibles": ["232000232"], "source": source},
    )

    assert response.status_code == 422, response.text
    integration_db_session.expire_all()
    assert await _get_children_ids(integration_db_session, op_id) == {"222000212"}
    assert await _count_declarations(integration_db_session, op_id) == 0
    assert _email_jobs(procrastinate_in_memory) == []


@pytest.mark.asyncio
async def test_create_declaration_allowed_for_inherited_admin(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a user whose admin role on the OP is inherited from a parent OP
    WHEN POST /declarations-op-enfants
    THEN 201 is returned: an inherited admin has write on gestion_mandats.
    """
    await _make_ops(integration_db_session, "226000226", "227000227")
    await _grant(
        integration_db_session, user_token["user"], "226000226", RoleEnum.admin, True
    )

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": "226000226", "enfantsCibles": ["227000227"]},
    )

    assert response.status_code == 201, response.text
    assert await _get_children_ids(integration_db_session, "226000226") == {"227000227"}


@pytest.mark.asyncio
async def test_create_declaration_allowed_for_ipper_admin_without_op_role(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """
    GIVEN an IPPER global admin holding no role on the OP
    WHEN POST /declarations-op-enfants
    THEN 201 is returned and the perimeter is replaced: the global admin
         administers every OP (write on gestion_mandats).
    """
    await _make_ops(integration_db_session, "228000228", "229000229")

    response = await global_admin_client.post(
        build_api_url(BASE_URL),
        json={"opId": "228000228", "enfantsCibles": ["229000229"]},
    )

    assert response.status_code == 201, response.text
    assert await _get_children_ids(integration_db_session, "228000228") == {"229000229"}


@pytest.mark.asyncio
async def test_create_declaration_ipper_editor_returns_422(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an IPPER global editor (read only on gestion_mandats)
    WHEN POST /declarations-op-enfants
    THEN 422 is returned and no declaration is recorded.
    """
    await _make_ops(integration_db_session, "230000230", "231000231")
    await _grant(
        integration_db_session, user_token["user"], None, RoleEnum.ipper_editor
    )

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": "230000230", "enfantsCibles": ["231000231"]},
    )

    assert response.status_code == 422, response.text
    assert await _count_declarations(integration_db_session, "230000230") == 0


@pytest.mark.asyncio
async def test_create_declaration_without_role_on_op_returns_422(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """
    GIVEN an existing OP on which the user holds no role
    WHEN POST /declarations-op-enfants
    THEN 422 is returned — the body-sourced authorize() hides the OP from
         non-members behind a validation error.
    """
    await _make_ops(integration_db_session, "242000242", "252000252")

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": "242000242", "enfantsCibles": ["252000252"]},
    )

    assert response.status_code == 422, response.text
    assert await _count_declarations(integration_db_session, "242000242") == 0


@pytest.mark.asyncio
async def test_create_declaration_import_replaces_perimeter(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP with children A and B, a known OP C and an unknown SIREN X
    WHEN POST /declarations-op-enfants with source=import_utilisateur and [B, C, X]
    THEN the perimeter becomes exactly {B, C} (A left, X dropped), A still exists
         untouched, and the declaration is recorded accepted and processed by
         the declarant with the filtered list and source=import_utilisateur
         (IS-1923); the status endpoint then reports the perimeter as validated.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="711000711",
        child_ids=["721000721", "731000731"],
    )
    await OrganismePublicFactory.create(session=integration_db_session, id="741000741")

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={
            "opId": op.id,
            "enfantsCibles": ["731000731", "741000741", "799000799"],
            "source": "import_utilisateur",
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == DeclarationOpEnfantStatusEnum.accepted.value
    assert body["source"] == DeclarationOpEnfantSourceEnum.import_utilisateur.value
    assert body["enfantsActuels"] == ["721000721", "731000731"]
    assert body["enfantsCibles"] == ["731000731", "741000741"]
    assert body["declaredById"] == str(user_token["user"].id)
    assert body["declaredAt"] is not None
    assert body["processedById"] == str(user_token["user"].id)
    assert body["processedAt"] is not None

    # The imported list replaced the perimeter: nothing added to the old list.
    assert await _get_children_ids(integration_db_session, op.id) == {
        "731000731",
        "741000741",
    }
    # The former child A left the perimeter but its own row is intact.
    former_child = await integration_db_session.get(OrganismePublic, "721000721")
    assert former_child is not None

    declaration = await integration_db_session.scalar(
        select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == op.id)
    )
    assert declaration is not None
    assert declaration.source == DeclarationOpEnfantSourceEnum.import_utilisateur
    assert declaration.status == DeclarationOpEnfantStatusEnum.accepted
    assert declaration.enfants_cibles == ["731000731", "741000741"]

    # No team review needed: the perimeter is validated right away, and a
    # second import is not blocked by a pending declaration.
    status = await authenticated_async_client.get(
        build_api_url(f"{BASE_URL}/{op.id}/status")
    )
    assert status.status_code == 200, status.text
    assert status.json()["declarationValidee"] is True
    again = await _import(authenticated_async_client, op.id, ["741000741"])
    assert again.status_code == 201, again.text


@pytest.mark.asyncio
async def test_create_declaration_import_refuses_empty_perimeter(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP with one child and an imported list of unknown SIRENs only
    WHEN POST /declarations-op-enfants with source=import_utilisateur
    THEN 422 is returned, the perimeter is unchanged and no declaration exists
         (all or nothing: an import cannot empty the perimeter).
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="751000751",
        child_ids=["761000761"],
    )

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={
            "opId": op.id,
            "enfantsCibles": ["798000798", "797000797"],
            "source": "import_utilisateur",
        },
    )

    assert response.status_code == 422, response.text
    assert "vidé" in response.text
    assert await _get_children_ids(integration_db_session, op.id) == {"761000761"}
    declaration = await integration_db_session.scalar(
        select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == op.id)
    )
    assert declaration is None


@pytest.mark.asyncio
async def test_create_declaration_banatic_refuses_empty_perimeter(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an OP with one child and a Banatic list of unknown SIRENs only
    WHEN POST /declarations-op-enfants without source (Banatic default)
    THEN 422 is returned, the perimeter is unchanged, no declaration exists and
         no CSM notification is queued: a Banatic confirmation cannot empty the
         perimeter either (IS-1625).
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="752000752",
        child_ids=["762000762"],
    )

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": ["796000796", "795000795"]},
    )

    assert response.status_code == 422, response.text
    assert "vidé" in response.text
    assert await _get_children_ids(integration_db_session, op.id) == {"762000762"}
    declaration = await integration_db_session.scalar(
        select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == op.id)
    )
    assert declaration is None
    assert _email_jobs(procrastinate_in_memory) == []


@pytest.mark.asyncio
async def test_create_declaration_banatic_resyncs_inherited_roles(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP with child A, the user inheriting admin on A, and a known OP B
    WHEN POST /declarations-op-enfants (Banatic) with [B]
    THEN 201 is returned, the perimeter becomes {B} and the inherited role rows
         follow (A lost, B gained): a Banatic confirmation is applied exactly
         like an import (IS-1625).
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="771000771",
        child_ids=["781000781"],
    )
    await _grant(
        integration_db_session, user_token["user"], "781000781", RoleEnum.admin, True
    )
    await OrganismePublicFactory.create(session=integration_db_session, id="782000782")

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": ["782000782"]},
    )

    assert response.status_code == 201, response.text
    assert await _get_children_ids(integration_db_session, op.id) == {"782000782"}
    roles_after = await _get_role_rows(integration_db_session, user_token["user"].id)
    assert "781000781" not in roles_after
    assert roles_after["782000782"] == ("admin", True)


@pytest.mark.asyncio
async def test_create_declaration_unchanged_list_grants_children_to_direct_roles(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP with children A and B, the declarant holding a direct admin on
          the OP only (onboarded before the perimeter was confirmed), and a
          second user holding a direct editor on the OP only
    WHEN POST /declarations-op-enfants (Banatic) confirms [A, B] unchanged
    THEN 201 is returned and both users inherit their role on A and B: a
         confirmed perimeter opens the member collectivities to every direct
         role of the OP.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="773000773",
        child_ids=["774000774", "775000775"],
    )
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, op.id, RoleEnum.editor)

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": ["774000774", "775000775"]},
    )

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user_token["user"].id) == {
        op.id: ("admin", False),
        "774000774": ("admin", True),
        "775000775": ("admin", True),
    }
    assert await _get_role_rows(integration_db_session, user2.id) == {
        op.id: ("editor", False),
        "774000774": ("editor", True),
        "775000775": ("editor", True),
    }


@pytest.mark.asyncio
async def test_create_declaration_keeps_explicit_role_on_child(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP with children A and B and a user holding a direct editor on
          the OP and a direct reader on A
    WHEN POST /declarations-op-enfants (Banatic) confirms [A, B] unchanged
    THEN the explicit reader row on A is left untouched and only B is
         inherited as editor.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="776000776",
        child_ids=["777000777", "778000778"],
    )
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, op.id, RoleEnum.editor)
    await _grant(integration_db_session, user2, "777000777", RoleEnum.reader)

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": ["777000777", "778000778"]},
    )

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        op.id: ("editor", False),
        "777000777": ("reader", False),
        "778000778": ("editor", True),
    }


@pytest.mark.asyncio
async def test_create_declaration_import_with_diff_creates_verification_request(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an OP with children [A, B] and a known OP C
    WHEN POST /declarations-op-enfants with source=import_utilisateur and [B, C]
    THEN the declaration carries verificationStatus=a_verifier (not verified yet),
         the children are accessible at once (perimeter replaced), and exactly one
         CSM notification is queued to the support address with a link to the
         request in the superadmin screen (IS-2016).
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="811000811",
        child_ids=["812000812", "813000813"],
    )
    await OrganismePublicFactory.create(session=integration_db_session, id="814000814")

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={
            "opId": op.id,
            "enfantsCibles": ["813000813", "814000814"],
            "source": "import_utilisateur",
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["verificationStatus"] == A_VERIFIER
    assert await _get_children_ids(integration_db_session, op.id) == {
        "813000813",
        "814000814",
    }
    row = await integration_db_session.scalar(
        select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == op.id)
    )
    assert row.verification_status == A_VERIFIER
    assert row.verified_by_id is None
    assert row.verified_at is None

    [job] = _email_jobs(procrastinate_in_memory)
    assert job["args"]["to_email"] == get_email_settings().csm_email_address
    assert job["args"]["template_id"] == BREVO_TEMPLATE_VERIFICATION_PERIMETRE_CSM
    params = job["args"]["params"]
    assert params["op_siren"] == op.id
    assert params["op_nom"] == op.nom
    assert params["email"] == user_token["user"].email
    assert params["nb_enfants"] == 2
    assert params["lien"].endswith(f"/admin/verifications-perimetre/{body['id']}")


@pytest.mark.asyncio
async def test_create_declaration_import_without_diff_still_creates_verification_request(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an OP with children [A, B]
    WHEN POST /declarations-op-enfants with source=import_utilisateur and [B, A]
    THEN the declaration is still recorded with verificationStatus=a_verifier
         and one CSM email is queued: every user declaration is checked, even
         when the SIREN set is unchanged (IS-1625).
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="821000821",
        child_ids=["822000822", "823000823"],
    )

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={
            "opId": op.id,
            "enfantsCibles": ["823000823", "822000822"],
            "source": "import_utilisateur",
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["verificationStatus"] == A_VERIFIER
    assert len(_email_jobs(procrastinate_in_memory)) == 1


@pytest.mark.asyncio
async def test_create_declaration_import_twice_creates_two_requests(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an OP with child A and two known OPs B and C
    WHEN the user imports [B] then [C]
    THEN both are accepted (201), two distinct verification requests exist, two
         CSM notifications are queued and the perimeter is the last list.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="831000831",
        child_ids=["832000832"],
    )
    await OrganismePublicFactory.create(session=integration_db_session, id="833000833")
    await OrganismePublicFactory.create(session=integration_db_session, id="834000834")

    for target in ("833000833", "834000834"):
        response = await authenticated_async_client.post(
            build_api_url(BASE_URL),
            json={
                "opId": op.id,
                "enfantsCibles": [target],
                "source": "import_utilisateur",
            },
        )
        assert response.status_code == 201, response.text
        assert response.json()["verificationStatus"] == A_VERIFIER

    rows = (
        await integration_db_session.scalars(
            select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == op.id)
        )
    ).all()
    assert len(rows) == 2
    assert {r.verification_status for r in rows} == {A_VERIFIER}
    assert await _get_children_ids(integration_db_session, op.id) == {"834000834"}
    assert len(_email_jobs(procrastinate_in_memory)) == 2


@pytest.mark.asyncio
async def test_list_verifications_filters_by_status_and_counts(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN one request to verify, one verified and one declaration recorded before
          the verification queue existed (NULL status)
    WHEN GET /declarations-op-enfants/verifications as a global admin
    THEN only the two requests are listed (newest first) with OP name, declarant
         and children count, counts cover the whole queue, and the status filter
         narrows the items without changing the counts.
    """
    user = user_token["user"]
    op_a = await OrganismePublicFactory.create(
        session=integration_db_session, id="841000841", nom="CA Alpha"
    )
    op_b = await OrganismePublicFactory.create(
        session=integration_db_session, id="842000842", nom="CC Beta"
    )
    op_c = await OrganismePublicFactory.create(
        session=integration_db_session, id="843000843"
    )
    to_verify = await _seed_verification(
        integration_db_session,
        op_id=op_a.id,
        user_id=user.id,
        enfants_cibles=["844000844", "845000845"],
    )
    verified = await _seed_verification(
        integration_db_session,
        op_id=op_b.id,
        user_id=user.id,
        enfants_cibles=["846000846"],
        verification_status=VERIFIE,
        verified_by_id=user.id,
    )
    await _seed_verification(
        integration_db_session,
        op_id=op_c.id,
        user_id=user.id,
        enfants_cibles=["847000847"],
        verification_status=None,
    )

    response = await global_admin_client.get(build_api_url(VERIFICATIONS_URL))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2
    assert body["counts"] == {"aVerifier": 1, "verifie": 1}
    assert {item["id"] for item in body["items"]} == {
        str(to_verify.id),
        str(verified.id),
    }
    by_id = {item["id"]: item for item in body["items"]}
    item = by_id[str(to_verify.id)]
    assert item["opId"] == op_a.id
    assert item["opNom"] == "CA Alpha"
    assert item["declaredByEmail"] == user.email
    assert item["nbEnfants"] == 2
    assert item["verificationStatus"] == A_VERIFIER
    assert item["verifiedByEmail"] is None
    assert by_id[str(verified.id)]["verifiedByEmail"] == user.email
    assert by_id[str(verified.id)]["verifiedAt"] is not None

    filtered = await global_admin_client.get(
        build_api_url(VERIFICATIONS_URL), params={"verificationStatus": A_VERIFIER}
    )
    assert filtered.status_code == 200, filtered.text
    filtered_body = filtered.json()
    assert filtered_body["total"] == 1
    assert filtered_body["items"][0]["id"] == str(to_verify.id)
    assert filtered_body["counts"] == {"aVerifier": 1, "verifie": 1}


@pytest.mark.asyncio
async def test_list_verifications_denied_for_non_admin(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a user who is admin of an OP but holds no global role
    WHEN GET /declarations-op-enfants/verifications
    THEN 403 is returned: the queue is reserved to IPPER global admins.
    """
    await _make_op_with_admin(integration_db_session, user_token["user"], "851000851")

    response = await authenticated_async_client.get(build_api_url(VERIFICATIONS_URL))

    assert response.status_code == 403, response.text


@pytest.mark.asyncio
async def test_get_verification_detail_returns_children_with_names(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a request whose confirmed list holds a known OP and a SIREN no longer
          referenced, replacing a perimeter of one known OP
    WHEN GET /declarations-op-enfants/verifications/{id}
    THEN enfants lists (siren, nom) in file order with nom null for the unknown
         SIREN, and enfantsActuels is resolved the same way.
    """
    op = await OrganismePublicFactory.create(
        session=integration_db_session, id="861000861"
    )
    await OrganismePublicFactory.create(
        session=integration_db_session, id="862000862", nom="Commune de Test"
    )
    await OrganismePublicFactory.create(
        session=integration_db_session, id="863000863", nom="Ancien enfant"
    )
    row = await _seed_verification(
        integration_db_session,
        op_id=op.id,
        user_id=user_token["user"].id,
        enfants_cibles=["862000862", "869000869"],
        enfants_actuels=["863000863"],
    )

    response = await global_admin_client.get(
        build_api_url(f"{VERIFICATIONS_URL}/{row.id}")
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == str(row.id)
    assert body["opId"] == op.id
    assert body["enfants"] == [
        {"siren": "862000862", "nom": "Commune de Test"},
        {"siren": "869000869", "nom": None},
    ]
    assert body["enfantsActuels"] == [{"siren": "863000863", "nom": "Ancien enfant"}]
    assert body["nbEnfants"] == 2


@pytest.mark.asyncio
async def test_get_verification_detail_404_when_nothing_to_verify_or_unknown(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a declaration recorded before the verification queue existed (NULL
          status), and a random id
    WHEN GET /declarations-op-enfants/verifications/{id} for each
    THEN 404 is returned: only declarations carrying a request are in the queue.
    """
    op = await OrganismePublicFactory.create(
        session=integration_db_session, id="871000871"
    )
    row = await _seed_verification(
        integration_db_session,
        op_id=op.id,
        user_id=user_token["user"].id,
        enfants_cibles=["872000872"],
        verification_status=None,
    )

    no_request = await global_admin_client.get(
        build_api_url(f"{VERIFICATIONS_URL}/{row.id}")
    )
    unknown = await global_admin_client.get(
        build_api_url(f"{VERIFICATIONS_URL}/{uuid4()}")
    )

    assert no_request.status_code == 404, no_request.text
    assert unknown.status_code == 404, unknown.text


@pytest.mark.asyncio
async def test_verifier_marks_request_verified_then_rejects_second_call(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a request to verify whose declared child is a known OP not yet linked
    WHEN POST /declarations-op-enfants/verifications/{id}/verifier twice
    THEN the first call returns 200 with status verifie, the acting CSM and a
         date (persisted), the perimeter is left untouched (a verification is a
         plain marking, IS-1625), and the second call returns 400.
    """
    op = await OrganismePublicFactory.create(
        session=integration_db_session, id="881000881"
    )
    await OrganismePublicFactory.create(session=integration_db_session, id="882000882")
    row = await _seed_verification(
        integration_db_session,
        op_id=op.id,
        user_id=user_token["user"].id,
        enfants_cibles=["882000882"],
    )

    response = await global_admin_client.post(
        build_api_url(f"{VERIFICATIONS_URL}/{row.id}/verifier")
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verificationStatus"] == VERIFIE
    assert body["verifiedById"] == str(user_token["user"].id)
    assert body["verifiedByEmail"] == user_token["user"].email
    assert body["verifiedAt"] is not None

    await integration_db_session.refresh(row)
    assert row.verification_status == VERIFIE
    assert row.verified_by_id == user_token["user"].id
    assert row.verified_at is not None
    assert row.status == DeclarationOpEnfantStatusEnum.pending
    assert await _get_children_ids(integration_db_session, op.id) == set()

    again = await global_admin_client.post(
        build_api_url(f"{VERIFICATIONS_URL}/{row.id}/verifier")
    )
    assert again.status_code == 400, again.text


@pytest.mark.asyncio
async def test_verifier_denied_for_non_admin(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a request to verify and a user without any global role
    WHEN POST /declarations-op-enfants/verifications/{id}/verifier
    THEN 403 is returned and the request is left untouched.
    """
    op = await OrganismePublicFactory.create(
        session=integration_db_session, id="891000891"
    )
    row = await _seed_verification(
        integration_db_session,
        op_id=op.id,
        user_id=user_token["user"].id,
        enfants_cibles=["892000892"],
    )

    response = await authenticated_async_client.post(
        build_api_url(f"{VERIFICATIONS_URL}/{row.id}/verifier")
    )

    assert response.status_code == 403, response.text
    await integration_db_session.refresh(row)
    assert row.verification_status == A_VERIFIER
    assert row.verified_by_id is None


@pytest.mark.asyncio
async def test_create_declaration_rejects_unknown_source(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a payload whose source is outside the enum
    WHEN POST /declarations-op-enfants
    THEN 422 is returned and the perimeter is unchanged.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="791000791",
        child_ids=["792000792"],
    )

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={"opId": op.id, "enfantsCibles": ["792000792"], "source": "fichier"},
    )

    assert response.status_code == 422, response.text
    assert await _get_children_ids(integration_db_session, op.id) == {"792000792"}


# ---------------------------------------------------------------------------
# Import: inherited roles and favorites resync (IS-1923)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_import_resync_cascading_user_gains_added_and_loses_removed(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN P with children A and B, and a user holding a direct admin on P with
          inherited admin rows on A and B (a cascading grant)
    WHEN an import replaces the children of P with [B, C]
    THEN the user gains an inherited admin on C, loses the row on A, keeps the
         rows on P (direct) and B (inherited).
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="811000811",
        child_ids=["812000812", "813000813"],
    )
    await _make_ops(integration_db_session, "814000814")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, op.id, RoleEnum.admin)
    await _grant(integration_db_session, user2, "812000812", RoleEnum.admin, True)
    await _grant(integration_db_session, user2, "813000813", RoleEnum.admin, True)

    response = await _import(
        authenticated_async_client, op.id, ["813000813", "814000814"]
    )

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        op.id: ("admin", False),
        "813000813": ("admin", True),
        "814000814": ("admin", True),
    }


@pytest.mark.asyncio
async def test_import_resync_user_inheriting_from_ancestor(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN G -> P -> A and a user holding a direct editor on G, inherited on P and A
    WHEN an import replaces the children of P with [C]
    THEN the user gains an inherited editor on C, loses A, keeps G and P.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="821000821",
        child_ids=["822000822"],
    )
    await _make_ops(integration_db_session, "820000820", "823000823")
    await _link(integration_db_session, "820000820", op.id)
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, "820000820", RoleEnum.editor)
    await _grant(integration_db_session, user2, op.id, RoleEnum.editor, True)
    await _grant(integration_db_session, user2, "822000822", RoleEnum.editor, True)

    response = await _import(authenticated_async_client, op.id, ["823000823"])

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        "820000820": ("editor", False),
        op.id: ("editor", True),
        "823000823": ("editor", True),
    }


@pytest.mark.asyncio
async def test_import_resync_non_cascading_user_gains_the_perimeter(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN P with child A and a user holding a direct editor on P only (no
          inherited row on A: a grant without cascade, e.g. a demande d'accès
          accepted before the perimeter was confirmed)
    WHEN an import replaces the children of P with [A, C]
    THEN the user inherits editor on A and C: a declared perimeter is opened
         to every direct role of P.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="831000831",
        child_ids=["832000832"],
    )
    await _make_ops(integration_db_session, "833000833")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, op.id, RoleEnum.editor)

    response = await _import(
        authenticated_async_client, op.id, ["832000832", "833000833"]
    )

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        op.id: ("editor", False),
        "832000832": ("editor", True),
        "833000833": ("editor", True),
    }


@pytest.mark.asyncio
async def test_import_resync_childless_op_defaults_to_cascade(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN P without children and a user holding a direct admin on P
    WHEN an import gives P the child C
    THEN the user gains an inherited admin on C (product default: cascade).
    """
    op = await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="841000841"
    )
    await _make_ops(integration_db_session, "842000842")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, op.id, RoleEnum.admin)

    response = await _import(authenticated_async_client, op.id, ["842000842"])

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        op.id: ("admin", False),
        "842000842": ("admin", True),
    }
    # The declarant too: direct admin on a childless OP cascades by default.
    assert (await _get_role_rows(integration_db_session, user_token["user"].id))[
        "842000842"
    ] == ("admin", True)


@pytest.mark.asyncio
async def test_import_resync_diamond_keeps_row_via_other_parent(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN A has two parents P and Q, and a user holding a direct admin on Q
          with an inherited admin on A (and nothing on P)
    WHEN an import removes A from P (children of P become [C])
    THEN the row on A survives (still reachable through Q) and nothing is
         granted on C.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="851000851",
        child_ids=["852000852"],
    )
    await _make_ops(integration_db_session, "850000850", "853000853")
    await _link(integration_db_session, "850000850", "852000852")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, "850000850", RoleEnum.admin)
    await _grant(integration_db_session, user2, "852000852", RoleEnum.admin, True)

    response = await _import(authenticated_async_client, op.id, ["853000853"])

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        "850000850": ("admin", False),
        "852000852": ("admin", True),
    }


@pytest.mark.asyncio
async def test_import_resync_explicit_row_on_removed_child_survives(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN P -> A -> A1 and a user holding a direct editor on A with an
          inherited editor on A1
    WHEN an import removes A from P (children of P become [C])
    THEN the direct row on A and the inherited row on A1 are untouched.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="861000861",
        child_ids=["862000862"],
    )
    await _make_ops(integration_db_session, "863000863", "864000864")
    await _link(integration_db_session, "862000862", "863000863")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, "862000862", RoleEnum.editor)
    await _grant(integration_db_session, user2, "863000863", RoleEnum.editor, True)

    response = await _import(authenticated_async_client, op.id, ["864000864"])

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        "862000862": ("editor", False),
        "863000863": ("editor", True),
    }


@pytest.mark.asyncio
async def test_import_resync_deletes_favorite_on_removed_child(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a user inheriting A through a cascading admin on P, with A as favorite
    WHEN an import removes A from P
    THEN the favorite on A is deleted with the inherited row.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="871000871",
        child_ids=["872000872"],
    )
    await _make_ops(integration_db_session, "873000873")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, op.id, RoleEnum.admin)
    await _grant(integration_db_session, user2, "872000872", RoleEnum.admin, True)
    await _favorite(integration_db_session, user2, "872000872")
    await _favorite(integration_db_session, user2, op.id)

    response = await _import(authenticated_async_client, op.id, ["873000873"])

    assert response.status_code == 201, response.text
    assert await _get_favorite_ids(integration_db_session, user2.id) == {op.id}


@pytest.mark.asyncio
async def test_import_resync_keeps_favorite_when_access_remains_via_other_parent(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN A has parents P and Q, a user cascading from both with A as favorite
    WHEN an import removes A from P
    THEN the inherited row on A (via Q) and the favorite are kept.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="881000881",
        child_ids=["882000882"],
    )
    await _make_ops(integration_db_session, "880000880", "883000883")
    await _link(integration_db_session, "880000880", "882000882")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, op.id, RoleEnum.editor)
    await _grant(integration_db_session, user2, "880000880", RoleEnum.editor)
    await _grant(integration_db_session, user2, "882000882", RoleEnum.editor, True)
    await _favorite(integration_db_session, user2, "882000882")

    response = await _import(authenticated_async_client, op.id, ["883000883"])

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        op.id: ("editor", False),
        "880000880": ("editor", False),
        "882000882": ("editor", True),
        "883000883": ("editor", True),
    }
    assert await _get_favorite_ids(integration_db_session, user2.id) == {"882000882"}


@pytest.mark.asyncio
async def test_import_resync_deletes_favorite_of_global_role_user_losing_row(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an ipper_admin (global role) inheriting A through a cascading admin on
          P, with A as favorite
    WHEN an import removes A from P
    THEN the inherited row and the favorite on A both go: the favorite follows
         the lost row, whatever the global role (IS-2158).
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="891000891",
        child_ids=["892000892"],
    )
    await _make_ops(integration_db_session, "893000893")
    user3 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user3, None, RoleEnum.ipper_admin)
    await _grant(integration_db_session, user3, op.id, RoleEnum.admin)
    await _grant(integration_db_session, user3, "892000892", RoleEnum.admin, True)
    await _favorite(integration_db_session, user3, "892000892")
    await _favorite(integration_db_session, user3, op.id)
    user3_id = user3.id

    response = await _import(authenticated_async_client, op.id, ["893000893"])

    assert response.status_code == 201, response.text
    rows = await _get_role_rows(integration_db_session, user3_id)
    assert "892000892" not in rows
    assert await _get_favorite_ids(integration_db_session, user3_id) == {op.id}


@pytest.mark.asyncio
async def test_import_resync_keeps_favorite_of_global_role_user_without_row(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an ipper_admin (global role) inheriting A through a cascading admin on
          P, with favorites on A and on A1, a child of A carrying no row for
          this user
    WHEN an import removes A from P
    THEN only the favorite on A goes: the user lost no row on A1, and the
         global role still grants access to it (IS-2158).
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="894000894",
        child_ids=["895000895"],
    )
    await _make_ops(integration_db_session, "896000896", "897000897")
    await _link(integration_db_session, "895000895", "897000897")
    user3 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user3, None, RoleEnum.ipper_admin)
    await _grant(integration_db_session, user3, op.id, RoleEnum.admin)
    await _grant(integration_db_session, user3, "895000895", RoleEnum.admin, True)
    await _favorite(integration_db_session, user3, "895000895")
    await _favorite(integration_db_session, user3, "897000897")
    user3_id = user3.id

    response = await _import(authenticated_async_client, op.id, ["896000896"])

    assert response.status_code == 201, response.text
    assert await _get_favorite_ids(integration_db_session, user3_id) == {"897000897"}


@pytest.mark.asyncio
async def test_import_resync_does_not_touch_unrelated_ops(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a user holding a cascading admin on P and a non-cascading editor on an
          unrelated Z whose child Z1 carries no row
    WHEN an import changes the children of P
    THEN Z1 still carries no row: the resync never writes outside the subtree.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="901000901",
        child_ids=["902000902"],
    )
    await _make_ops(integration_db_session, "903000903", "904000904", "905000905")
    await _link(integration_db_session, "904000904", "905000905")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, op.id, RoleEnum.admin)
    await _grant(integration_db_session, user2, "902000902", RoleEnum.admin, True)
    await _grant(integration_db_session, user2, "904000904", RoleEnum.editor)

    response = await _import(authenticated_async_client, op.id, ["903000903"])

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        op.id: ("admin", False),
        "903000903": ("admin", True),
        "904000904": ("editor", False),
    }


@pytest.mark.asyncio
async def test_create_declaration_import_all_or_nothing_on_failure(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    GIVEN the declaration insert fails after the perimeter was replaced and the
          roles resynced
    WHEN POST /declarations-op-enfants with source=import_utilisateur
    THEN the error propagates and the perimeter, the role rows, the favorites
         and the declarations are all exactly as before.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="911000911",
        child_ids=["912000912"],
    )
    await _make_ops(integration_db_session, "913000913")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, op.id, RoleEnum.admin)
    await _grant(integration_db_session, user2, "912000912", RoleEnum.admin, True)
    await _favorite(integration_db_session, user2, "912000912")
    # Ids are captured now: the ORM instances expire on the rollback below.
    op_id, user2_id = op.id, user2.id
    roles_before = await _get_role_rows(integration_db_session, user2_id)

    def _boom(**_):
        raise RuntimeError("declaration insert failed")

    monkeypatch.setattr(declaration_service, "DeclarationOpEnfant", _boom)
    with pytest.raises(RuntimeError, match="declaration insert failed"):
        await _import(authenticated_async_client, op_id, ["913000913"])
    await integration_db_session.rollback()

    assert await _get_children_ids(integration_db_session, op_id) == {"912000912"}
    assert await _get_role_rows(integration_db_session, user2_id) == roles_before
    assert await _get_favorite_ids(integration_db_session, user2_id) == {"912000912"}
    declaration = await integration_db_session.scalar(
        select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == op_id)
    )
    assert declaration is None


# --- Off-platform import by the IPPER team (IS-2005) ----------------------------


async def _import_hors_plateforme(
    client: AsyncClient,
    op_id: str,
    content: bytes,
    *,
    filename: str = "adherents.csv",
    expediteur: str = "j.dupont@ville.fr",
    commentaire: str | None = "reçu sur support@ipper.fr le 14/10",
    content_type: str = "text/csv",
):
    """POST the back-office import as multipart/form-data (no comment part if None)."""
    data = {"opId": op_id, "expediteur": expediteur}
    if commentaire is not None:
        data["commentaire"] = commentaire
    return await client.post(
        build_api_url(IMPORT_HORS_PLATEFORME_URL),
        files={"file": (filename, io.BytesIO(content), content_type)},
        data=data,
    )


@pytest.mark.asyncio
async def test_import_hors_plateforme_replaces_perimeter_and_records_declaration(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP with children A and B, a known OP C, and a CSV (header, B twice,
          C, a malformed line, an unknown SIREN, the OP itself)
    WHEN an IPPER global admin POSTs it to the off-platform import
    THEN the perimeter becomes exactly {B, C}, A still exists untouched, the
         declaration is accepted with source import_ipper_hors_plateforme,
         declared and processed by the admin, recorded directly « vérifié » by
         that admin, and carries the sender, the comment, the file name and the
         check result; the response returns the ignored lines and duplicates;
         the status endpoint reports the perimeter as validated; the back-office
         queue lists it as verified with its import fields in the detail and
         refuses a second « vérifier »; a second import is not blocked.
    """
    await _make_ops(
        integration_db_session, "611000611", "612000612", "613000613", "614000614"
    )
    await _link(integration_db_session, "611000611", "612000612")
    await _link(integration_db_session, "611000611", "613000613")
    csv = (
        "SIREN\n613000613\n614000614\n613000613\n12 34\n699000699\n611000611\n"
    ).encode()

    response = await _import_hors_plateforme(global_admin_client, "611000611", csv)

    assert response.status_code == 201, response.text
    body = response.json()
    declaration = body["declaration"]
    assert declaration["status"] == DeclarationOpEnfantStatusEnum.accepted.value
    assert declaration["source"] == (
        DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme.value
    )
    assert declaration["enfantsActuels"] == ["612000612", "613000613"]
    assert declaration["enfantsCibles"] == ["613000613", "614000614"]
    assert declaration["declaredById"] == str(user_token["user"].id)
    assert declaration["processedById"] == str(user_token["user"].id)
    assert declaration["processedAt"] is not None
    assert declaration["verificationStatus"] == VERIFIE
    assert declaration["expediteur"] == "j.dupont@ville.fr"
    assert declaration["commentaire"] == "reçu sur support@ipper.fr le 14/10"
    assert declaration["fichierNom"] == "adherents.csv"
    controle = body["controle"]
    assert controle["nbLignesRetenues"] == 2
    assert [ligne["siren"] for ligne in controle["lignesRetenues"]] == [
        "613000613",
        "614000614",
    ]
    assert controle["nbLignesIgnorees"] == 3
    assert controle["lignesIgnorees"] == [
        {"valeur": "12 34", "motif": "format_incorrect"},
        {"valeur": "699000699", "motif": "introuvable"},
        {"valeur": "611000611", "motif": "op_parent"},
    ]
    assert controle["doublons"] == ["613000613"]

    assert await _get_children_ids(integration_db_session, "611000611") == {
        "613000613",
        "614000614",
    }
    former_child = await integration_db_session.get(OrganismePublic, "612000612")
    assert former_child is not None

    row = await integration_db_session.scalar(
        select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == "611000611")
    )
    assert row is not None
    assert row.source == DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme
    assert row.status == DeclarationOpEnfantStatusEnum.accepted
    assert row.expediteur == "j.dupont@ville.fr"
    assert row.commentaire == "reçu sur support@ipper.fr le 14/10"
    assert row.fichier_nom == "adherents.csv"
    assert row.controle_fichier == {
        "nb_lignes_retenues": 2,
        "nb_lignes_ignorees": 3,
        "lignes_ignorees": [
            {"valeur": "12 34", "motif": "format_incorrect"},
            {"valeur": "699000699", "motif": "introuvable"},
            {"valeur": "611000611", "motif": "op_parent"},
        ],
        "doublons": ["613000613"],
    }
    assert row.verification_status == VERIFIE
    assert row.verified_by_id == user_token["user"].id
    assert row.verified_at == row.processed_at

    status = await global_admin_client.get(
        build_api_url(f"{BASE_URL}/611000611/status")
    )
    assert status.status_code == 200, status.text
    assert status.json()["declarationValidee"] is True

    queue = await global_admin_client.get(build_api_url(VERIFICATIONS_URL))
    assert queue.status_code == 200, queue.text
    queue_body = queue.json()
    assert queue_body["counts"] == {"aVerifier": 0, "verifie": 1}
    assert [item["id"] for item in queue_body["items"]] == [str(row.id)]
    item = queue_body["items"][0]
    assert item["source"] == (
        DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme.value
    )
    assert item["verificationStatus"] == VERIFIE
    assert item["verifiedByEmail"] == user_token["user"].email
    assert item["verifiedAt"] is not None

    detail = await global_admin_client.get(
        build_api_url(f"{VERIFICATIONS_URL}/{row.id}")
    )
    assert detail.status_code == 200, detail.text
    detail_body = detail.json()
    assert detail_body["expediteur"] == "j.dupont@ville.fr"
    assert detail_body["commentaire"] == "reçu sur support@ipper.fr le 14/10"
    assert detail_body["fichierNom"] == "adherents.csv"
    assert [e["siren"] for e in detail_body["enfants"]] == ["613000613", "614000614"]

    verify_again = await global_admin_client.post(
        build_api_url(f"{VERIFICATIONS_URL}/{row.id}/verifier")
    )
    assert verify_again.status_code == 400, verify_again.text

    again = await _import_hors_plateforme(
        global_admin_client, "611000611", b"614000614\n"
    )
    assert again.status_code == 201, again.text
    assert await _get_children_ids(integration_db_session, "611000611") == {"614000614"}


@pytest.mark.asyncio
async def test_import_hors_plateforme_resyncs_inherited_roles(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """
    GIVEN P with children A and B, and a user holding a direct admin on P with
          inherited admin rows on A and B (a cascading grant)
    WHEN the IPPER team imports a file replacing the children of P with [B, C]
    THEN the user gains an inherited admin on C, loses the row on A, keeps the
         rows on P (direct) and B (inherited), as for a validated declaration
         (IS-1625).
    """
    await _make_ops(
        integration_db_session, "621000621", "622000622", "623000623", "624000624"
    )
    await _link(integration_db_session, "621000621", "622000622")
    await _link(integration_db_session, "621000621", "623000623")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, "621000621", RoleEnum.admin)
    await _grant(integration_db_session, user2, "622000622", RoleEnum.admin, True)
    await _grant(integration_db_session, user2, "623000623", RoleEnum.admin, True)

    response = await _import_hors_plateforme(
        global_admin_client, "621000621", b"623000623\n624000624\n"
    )

    assert response.status_code == 201, response.text
    assert await _get_role_rows(integration_db_session, user2.id) == {
        "621000621": ("admin", False),
        "623000623": ("admin", True),
        "624000624": ("admin", True),
    }


@pytest.mark.asyncio
async def test_import_hors_plateforme_deletes_favorite_of_global_role_user_losing_row(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """
    GIVEN an ipper_admin (global role) holding a cascading admin on P, with its
          children A and B as favorites
    WHEN the IPPER team imports a file replacing the children of P with [B]
    THEN the inherited row and the favorite on A both go, the favorite on B
         stays (IS-2158).
    """
    await _make_ops(integration_db_session, "625000625", "626000626", "627000627")
    await _link(integration_db_session, "625000625", "626000626")
    await _link(integration_db_session, "625000625", "627000627")
    user2 = await _make_user(integration_db_session)
    await _grant(integration_db_session, user2, None, RoleEnum.ipper_admin)
    await _grant(integration_db_session, user2, "625000625", RoleEnum.admin)
    await _grant(integration_db_session, user2, "626000626", RoleEnum.admin, True)
    await _grant(integration_db_session, user2, "627000627", RoleEnum.admin, True)
    await _favorite(integration_db_session, user2, "626000626")
    await _favorite(integration_db_session, user2, "627000627")
    user2_id = user2.id

    response = await _import_hors_plateforme(
        global_admin_client, "625000625", b"627000627\n"
    )

    assert response.status_code == 201, response.text
    rows = await _get_role_rows(integration_db_session, user2_id)
    assert "626000626" not in rows
    assert await _get_favorite_ids(integration_db_session, user2_id) == {"627000627"}


@pytest.mark.asyncio
@pytest.mark.parametrize("commentaire", [None, "", "   "])
async def test_import_hors_plateforme_without_comment(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
    commentaire: str | None,
):
    """
    GIVEN an OP and a known OP to attach
    WHEN the IPPER team imports a file with no comment, an empty one or a blank one
    THEN 201 is returned and the declaration is recorded with a null comment.
    """
    await _make_ops(integration_db_session, "671000671", "672000672")

    response = await _import_hors_plateforme(
        global_admin_client, "671000671", b"672000672\n", commentaire=commentaire
    )

    assert response.status_code == 201, response.text
    assert response.json()["declaration"]["commentaire"] is None
    row = await integration_db_session.scalar(
        select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == "671000671")
    )
    assert row is not None
    assert row.commentaire is None
    assert await _get_children_ids(integration_db_session, "671000671") == {"672000672"}


@pytest.mark.asyncio
async def test_import_hors_plateforme_refuses_file_without_known_siren(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """
    GIVEN an OP with one child and a file holding only unknown SIRENs
    WHEN the IPPER team imports it
    THEN 422 is returned, the perimeter is unchanged and no declaration is
         recorded: an import cannot empty a perimeter.
    """
    await _make_ops(integration_db_session, "631000631", "632000632")
    await _link(integration_db_session, "631000631", "632000632")

    response = await _import_hors_plateforme(
        global_admin_client, "631000631", b"699000699\n698000698\n"
    )

    assert response.status_code == 422, response.text
    assert await _get_children_ids(integration_db_session, "631000631") == {"632000632"}
    row = await integration_db_session.scalar(
        select(DeclarationOpEnfant).where(DeclarationOpEnfant.op_id == "631000631")
    )
    assert row is None


@pytest.mark.asyncio
async def test_import_hors_plateforme_denied_for_op_admin(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a user who is admin of the OP but holds no global role
    WHEN they POST the off-platform import for their own OP
    THEN 403 is returned and the perimeter is unchanged: the import is reserved
         to the IPPER team.
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="641000641",
        child_ids=["642000642"],
    )
    await _make_ops(integration_db_session, "643000643")

    response = await _import_hors_plateforme(
        authenticated_async_client, op.id, b"643000643\n"
    )

    assert response.status_code == 403, response.text
    assert await _get_children_ids(integration_db_session, "641000641") == {"642000642"}


@pytest.mark.asyncio
async def test_import_hors_plateforme_rejects_bad_inputs(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """
    GIVEN an existing OP
    WHEN the IPPER team posts an unsupported extension, a blank sender, a
         malformed opId, or an unknown OP
    THEN 415, 422, 422 and 404 are returned and nothing is recorded.
    """
    await _make_ops(integration_db_session, "651000651", "652000652")

    bad_ext = await _import_hors_plateforme(
        global_admin_client,
        "651000651",
        b"652000652\n",
        filename="adherents.txt",
        content_type="text/plain",
    )
    assert bad_ext.status_code == 415, bad_ext.text

    blank_sender = await _import_hors_plateforme(
        global_admin_client, "651000651", b"652000652\n", expediteur="   "
    )
    assert blank_sender.status_code == 422, blank_sender.text
    assert "expediteur" in blank_sender.text

    bad_op_id = await _import_hors_plateforme(global_admin_client, "12", b"652000652\n")
    assert bad_op_id.status_code == 422, bad_op_id.text

    unknown_op = await _import_hors_plateforme(
        global_admin_client, "659000659", b"652000652\n"
    )
    assert unknown_op.status_code == 404, unknown_op.text

    count = await integration_db_session.scalar(
        select(func.count())
        .select_from(DeclarationOpEnfant)
        .where(
            DeclarationOpEnfant.source
            == DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme,
            DeclarationOpEnfant.op_id.in_(["651000651", "659000659"]),
        )
    )
    assert count == 0
    assert await _get_children_ids(integration_db_session, "651000651") == set()


@pytest.mark.asyncio
async def test_create_declaration_rejects_back_office_source(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP admin
    WHEN POST /declarations-op-enfants with source=import_ipper_hors_plateforme
    THEN 422 is returned: that source is reserved to the back-office import.
    """
    op = await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="661000661"
    )
    await _make_ops(integration_db_session, "662000662")

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={
            "opId": op.id,
            "enfantsCibles": ["662000662"],
            "source": "import_ipper_hors_plateforme",
        },
    )

    assert response.status_code == 422, response.text
    assert await _get_children_ids(integration_db_session, "661000661") == set()


# --- IS-2063: declared status of member collectivities + administrators ---


async def _get_status(client: AsyncClient, op_id: str) -> dict:
    """GET the declaration status of an OP and return the JSON body."""
    response = await client.get(build_api_url(f"{BASE_URL}/{op_id}/status"))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_get_status_admin_of_undeclared_parent(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an admin of a parent OP with member collectivities and no declaration
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN the OP is not declared, the user is admin, and no list, date or
         author is returned (scenario C).
    """
    op = await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="631000001",
        child_ids=["631000002", "631000003"],
    )

    body = await _get_status(authenticated_async_client, op.id)

    assert body["declaree"] is False
    assert body["isAdmin"] is True
    assert body["collectivites"] is None
    assert body["majLe"] is None
    assert body["majPar"] is None
    assert body["administrateurs"] == [{"nom": "User", "prenom": "Test"}]


@pytest.mark.asyncio
async def test_get_status_user_of_undeclared_parent_sees_admins(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a reader of an undeclared parent OP that has a direct admin, an
          inherited admin, an inactive admin and an editor
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN the user is not admin and sees the two active direct admins, sorted by
         name case-insensitively;
         the inherited admin, the inactive admin and the editor are not counted
         (scenario D).
    """
    db = integration_db_session
    op = await _make_op_with_role(
        db,
        user_token["user"],
        op_id="632000001",
        child_ids=["632000002"],
        role=RoleEnum.reader,
    )
    direct = await UserFactory.create(
        session=db, nom="Zola", prenom="Emile", is_active=True
    )
    inherited = await UserFactory.create(
        session=db, nom="Arago", prenom="Louise", is_active=True
    )
    inactive = await UserFactory.create(
        session=db, nom="Inactif", prenom="Ines", is_active=False
    )
    editor = await UserFactory.create(
        session=db, nom="Editeur", prenom="Eric", is_active=True
    )
    # Lowercase particle: a case-sensitive sort would put it after "Zola".
    particle = await UserFactory.create(
        session=db, nom="de Gaulle", prenom="Anne", is_active=True
    )
    await _grant(db, direct, op.id, RoleEnum.admin)
    await _grant(db, particle, op.id, RoleEnum.admin)
    await _grant(db, inherited, op.id, RoleEnum.admin, inherited=True)
    await _grant(db, inactive, op.id, RoleEnum.admin)
    await _grant(db, editor, op.id, RoleEnum.editor)

    body = await _get_status(authenticated_async_client, op.id)

    assert body["declaree"] is False
    assert body["isAdmin"] is False
    assert body["administrateurs"] == [
        {"nom": "de Gaulle", "prenom": "Anne"},
        {"nom": "Zola", "prenom": "Emile"},
    ]


@pytest.mark.asyncio
async def test_get_status_with_inherited_admin_only_lists_no_admin(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a reader of an undeclared parent OP whose only administrator holds
          the role by inheritance from a parent OP
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN the list of administrators is empty: there is nobody to notify.
    """
    db = integration_db_session
    op = await _make_op_with_role(
        db,
        user_token["user"],
        op_id="637000001",
        child_ids=["637000002"],
        role=RoleEnum.reader,
    )
    inherited = await UserFactory.create(
        session=db, nom="Arago", prenom="Louise", is_active=True
    )
    await _grant(db, inherited, op.id, RoleEnum.admin, inherited=True)

    body = await _get_status(authenticated_async_client, op.id)

    assert body["isAdmin"] is False
    assert body["administrateurs"] == []


@pytest.mark.asyncio
async def test_get_status_user_of_undeclared_parent_without_admin(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a reader of an undeclared parent OP without any administrator
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN the list of administrators is empty (scenario E).
    """
    op = await _make_op_with_role(
        integration_db_session,
        user_token["user"],
        op_id="633000001",
        child_ids=["633000002"],
        role=RoleEnum.reader,
    )

    body = await _get_status(authenticated_async_client, op.id)

    assert body["declaree"] is False
    assert body["isAdmin"] is False
    assert body["administrateurs"] == []


@pytest.mark.asyncio
async def test_get_status_op_without_members_is_never_undeclared(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an OP without member collectivities nor administrator
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN declaree is null (never "not declared") and it has no administrator.
    """
    op = await _make_op_with_role(
        integration_db_session,
        user_token["user"],
        op_id="634000001",
        role=RoleEnum.reader,
    )

    body = await _get_status(authenticated_async_client, op.id)

    assert body["declaree"] is None
    assert body["collectivites"] is None
    assert body["administrateurs"] == []


@pytest.mark.asyncio
async def test_get_status_declared_right_after_declaration(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an admin of a parent OP with children A and B, and an older
          declaration made by another user
    WHEN the admin declares {B, C}, then GET the status
    THEN the OP is declared at once (no CSM verification), the list is exactly
         {B, C}, and the date and author are those of the new declaration.
    """
    db = integration_db_session
    op_id = "635000001"
    await _make_op_with_admin(
        db, user_token["user"], op_id=op_id, child_ids=["635000002", "635000003"]
    )
    await _make_ops(db, "635000004")
    previous_author = await UserFactory.create(
        session=db, nom="Ancien", prenom="Auteur", is_active=True
    )
    db.add(
        DeclarationOpEnfant(
            op_id=op_id,
            enfants_actuels=[],
            enfants_cibles=["635000002", "635000003"],
            status=DeclarationOpEnfantStatusEnum.accepted,
            source=DeclarationOpEnfantSourceEnum.banatic,
            declared_by_id=previous_author.id,
            declared_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    await db.commit()

    before = await _get_status(authenticated_async_client, op_id)
    assert before["declaree"] is True
    assert len(before["collectivites"]) == 2
    assert before["majPar"] == {"nom": "Ancien", "prenom": "Auteur"}

    response = await _import(
        authenticated_async_client, op_id, ["635000003", "635000004"]
    )
    assert response.status_code == 201, response.text

    after = await _get_status(authenticated_async_client, op_id)
    assert after["declaree"] is True
    assert {c["id"] for c in after["collectivites"]} == {"635000003", "635000004"}
    assert after["majPar"] == {"nom": "User", "prenom": "Test"}
    assert after["majLe"] > before["majLe"]


@pytest.mark.asyncio
async def test_get_status_back_office_import_does_not_count_as_declared(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN a parent OP whose only declaration is an accepted back-office import
          (legacy pending rows do not count either)
    WHEN GET /declarations-op-enfants/{op_id}/status
    THEN declarationValidee is True but the OP is not declared.
    """
    db = integration_db_session
    op = await _make_op_with_admin(
        db, user_token["user"], op_id="636000001", child_ids=["636000002"]
    )
    db.add_all(
        [
            DeclarationOpEnfant(
                op_id=op.id,
                enfants_actuels=[],
                enfants_cibles=["636000002"],
                status=DeclarationOpEnfantStatusEnum.pending,
                source=DeclarationOpEnfantSourceEnum.banatic,
                declared_by_id=user_token["user"].id,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
            DeclarationOpEnfant(
                op_id=op.id,
                enfants_actuels=[],
                enfants_cibles=["636000002"],
                status=DeclarationOpEnfantStatusEnum.accepted,
                source=DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme,
                declared_by_id=user_token["user"].id,
            ),
        ]
    )
    await db.commit()

    body = await _get_status(authenticated_async_client, op.id)

    assert body["declarationValidee"] is True
    assert body["declaree"] is False
    assert body["collectivites"] is None


# --- IS-2064: notify the administrators of an undeclared OP ---


def _notify_url(op_id: str) -> str:
    return build_api_url(f"{BASE_URL}/{op_id}/notify-admins")


async def _make_admin(
    db: AsyncSession, op_id: str, *, nom: str, prenom: str, **role_kwargs
) -> User:
    """Create an active user holding the admin role on ``op_id``."""
    admin = await UserFactory.create(session=db, nom=nom, prenom=prenom, is_active=True)
    await _grant(db, admin, op_id, RoleEnum.admin, **role_kwargs)
    return admin


@pytest.mark.asyncio
async def test_notify_admins_with_one_admin_queues_one_email(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN a reader of an undeclared parent OP that has one administrator
    WHEN POST /declarations-op-enfants/{op_id}/notify-admins
    THEN 202 and one email is queued for the administrator, naming the reader
         and the OP, with a link to the declaration flow of the OP.
    """
    db = integration_db_session
    op_id = "641000001"
    await _make_op_with_role(
        db, user_token["user"], op_id, child_ids=["641000002"], role=RoleEnum.reader
    )
    admin = await _make_admin(db, op_id, nom="Zola", prenom="Emile")
    admin_email = admin.email

    response = await authenticated_async_client.post(_notify_url(op_id))

    assert response.status_code == 202, response.text
    assert response.json() == {"total": 1, "queued": 1}
    jobs = _email_jobs(procrastinate_in_memory)
    assert len(jobs) == 1
    front_url = get_settings().front_url.rstrip("/")
    assert jobs[0]["args"] == {
        "to_email": admin_email,
        "template_id": BREVO_TEMPLATE_NOTIFICATION_ADMINS_DECLARATION,
        "params": {
            "admin_prenom": "Emile",
            "demandeur_prenom": "Test",
            "demandeur_nom": "User",
            "op_nom": f"OP {op_id}",
            "lien": f"{front_url}/app/{op_id}/configuration-perimetre",
        },
    }


@pytest.mark.asyncio
async def test_notify_admins_with_several_admins_queues_one_email_each(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an undeclared parent OP with a direct admin, an inherited admin, an
          inactive admin and an editor
    WHEN a reader notifies the administrators
    THEN 202 and each active direct administrator gets its own email, greeted
         by its first name; the inherited admin, the inactive admin and the
         editor get nothing.
    """
    db = integration_db_session
    op_id = "642000001"
    await _make_op_with_role(
        db, user_token["user"], op_id, child_ids=["642000002"], role=RoleEnum.reader
    )
    direct = await _make_admin(db, op_id, nom="Zola", prenom="Emile")
    other = await _make_admin(db, op_id, nom="Hugo", prenom="Victor")
    await _make_admin(db, op_id, nom="Arago", prenom="Louise", inherited=True)
    inactive = await UserFactory.create(session=db, is_active=False)
    await _grant(db, inactive, op_id, RoleEnum.admin)
    editor = await UserFactory.create(session=db, is_active=True)
    await _grant(db, editor, op_id, RoleEnum.editor)
    expected = {direct.email: "Emile", other.email: "Victor"}

    response = await authenticated_async_client.post(_notify_url(op_id))

    assert response.status_code == 202, response.text
    assert response.json() == {"total": 2, "queued": 2}
    jobs = _email_jobs(procrastinate_in_memory)
    assert {
        job["args"]["to_email"]: job["args"]["params"]["admin_prenom"] for job in jobs
    } == expected


@pytest.mark.asyncio
async def test_notify_admins_with_inherited_admin_only_returns_409(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an undeclared parent OP whose only administrator holds the role by
          inheritance from a parent OP
    WHEN a reader notifies the administrators
    THEN 409 and no email is queued: an inherited admin is not notified.
    """
    db = integration_db_session
    op_id = "650000001"
    await _make_op_with_role(
        db, user_token["user"], op_id, child_ids=["650000002"], role=RoleEnum.reader
    )
    await _make_admin(db, op_id, nom="Arago", prenom="Louise", inherited=True)

    response = await authenticated_async_client.post(_notify_url(op_id))

    assert response.status_code == 409, response.text
    assert _email_jobs(procrastinate_in_memory) == []


@pytest.mark.asyncio
async def test_notify_admins_twice_queues_the_emails_again(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an undeclared parent OP with one administrator
    WHEN a reader notifies the administrators twice in a row
    THEN both calls answer 202 and two emails are queued: there is no limit.
    """
    db = integration_db_session
    op_id = "643000001"
    await _make_op_with_role(
        db, user_token["user"], op_id, child_ids=["643000002"], role=RoleEnum.reader
    )
    await _make_admin(db, op_id, nom="Zola", prenom="Emile")

    first = await authenticated_async_client.post(_notify_url(op_id))
    second = await authenticated_async_client.post(_notify_url(op_id))

    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    assert second.json() == {"total": 1, "queued": 1}
    assert len(_email_jobs(procrastinate_in_memory)) == 2


@pytest.mark.asyncio
async def test_notify_admins_after_back_office_import_only_queues_the_email(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN a parent OP whose only declaration is an accepted back-office import
    WHEN a reader notifies the administrators
    THEN 202: like the status route, the OP is not declared yet.
    """
    db = integration_db_session
    op_id = "644000001"
    await _make_op_with_role(
        db, user_token["user"], op_id, child_ids=["644000002"], role=RoleEnum.reader
    )
    await _make_admin(db, op_id, nom="Zola", prenom="Emile")
    db.add(
        DeclarationOpEnfant(
            op_id=op_id,
            enfants_actuels=[],
            enfants_cibles=["644000002"],
            status=DeclarationOpEnfantStatusEnum.accepted,
            source=DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme,
            declared_by_id=user_token["user"].id,
        )
    )
    await db.commit()

    response = await authenticated_async_client.post(_notify_url(op_id))

    assert response.status_code == 202, response.text
    assert len(_email_jobs(procrastinate_in_memory)) == 1


@pytest.mark.asyncio
async def test_notify_admins_when_already_declared_returns_409(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN a parent OP whose member collectivities were declared by a user
    WHEN a reader notifies the administrators
    THEN 409 and no email is queued.
    """
    db = integration_db_session
    op_id = "645000001"
    await _make_op_with_role(
        db, user_token["user"], op_id, child_ids=["645000002"], role=RoleEnum.reader
    )
    admin = await _make_admin(db, op_id, nom="Zola", prenom="Emile")
    db.add(
        DeclarationOpEnfant(
            op_id=op_id,
            enfants_actuels=[],
            enfants_cibles=["645000002"],
            status=DeclarationOpEnfantStatusEnum.accepted,
            source=DeclarationOpEnfantSourceEnum.banatic,
            declared_by_id=admin.id,
            declared_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    await db.commit()

    response = await authenticated_async_client.post(_notify_url(op_id))

    assert response.status_code == 409, response.text
    assert _email_jobs(procrastinate_in_memory) == []


@pytest.mark.asyncio
async def test_notify_admins_when_op_has_no_member_returns_409(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an OP without member collectivities, with an administrator
    WHEN a reader notifies the administrators
    THEN 409 and no email is queued: there is nothing to declare.
    """
    db = integration_db_session
    op_id = "646000001"
    await _make_op_with_role(db, user_token["user"], op_id, role=RoleEnum.reader)
    await _make_admin(db, op_id, nom="Zola", prenom="Emile")

    response = await authenticated_async_client.post(_notify_url(op_id))

    assert response.status_code == 409, response.text
    assert _email_jobs(procrastinate_in_memory) == []


@pytest.mark.asyncio
async def test_notify_admins_when_op_has_no_admin_returns_409(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    procrastinate_in_memory,
):
    """
    GIVEN an undeclared parent OP without any active administrator
    WHEN a reader notifies the administrators
    THEN 409 and no email is queued.
    """
    db = integration_db_session
    op_id = "647000001"
    await _make_op_with_role(
        db, user_token["user"], op_id, child_ids=["647000002"], role=RoleEnum.reader
    )

    response = await authenticated_async_client.post(_notify_url(op_id))

    assert response.status_code == 409, response.text
    assert _email_jobs(procrastinate_in_memory) == []


@pytest.mark.asyncio
async def test_notify_admins_when_queue_refuses_everything_returns_503(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN an undeclared parent OP with an administrator and a connector that
          refuses every job
    WHEN a reader notifies the administrators
    THEN 503, no silent 202.
    """
    db = integration_db_session
    op_id = "648000001"
    await _make_op_with_role(
        db, user_token["user"], op_id, child_ids=["648000002"], role=RoleEnum.reader
    )
    await _make_admin(db, op_id, nom="Zola", prenom="Emile")

    with patch(
        "app.services.declaration_op_enfant.queue_transactional_email",
        AsyncMock(return_value=EmailQueueResultEnum.failed),
    ):
        response = await authenticated_async_client.post(_notify_url(op_id))

    assert response.status_code == 503, response.text


@pytest.mark.asyncio
async def test_notify_admins_by_non_member_is_rejected(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    procrastinate_in_memory,
):
    """
    GIVEN an undeclared parent OP with an administrator, and a user without any
          role on it
    WHEN that user notifies the administrators
    THEN 404 (the OP stays hidden) and no email is queued.
    """
    db = integration_db_session
    op_id = "649000001"
    other = await UserFactory.create(session=db, is_active=True)
    await _make_op_with_role(
        db, other, op_id, child_ids=["649000002"], role=RoleEnum.admin
    )

    response = await authenticated_async_client.post(_notify_url(op_id))

    assert response.status_code == 404, response.text
    assert _email_jobs(procrastinate_in_memory) == []


# --- Cycle prevention in the OP hierarchy (IS-2159) -----------------------------


async def _count_declarations(db: AsyncSession, op_id: str) -> int:
    return await db.scalar(
        select(func.count())
        .select_from(DeclarationOpEnfant)
        .where(DeclarationOpEnfant.op_id == op_id)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["banatic", "import_utilisateur"])
async def test_create_declaration_refuses_direct_parent_as_child(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    source: str,
):
    """
    GIVEN A parent of B, B without children, a known OP C, and a user admin of both
    WHEN POST /declarations-op-enfants for B with [A, C]
    THEN 422, B keeps no children (no B -> A cycle, C not attached either), no
         declaration is recorded and GET /user-roles/mine still lists the OPs.
    """
    await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="811000811",
        child_ids=["813000813"],
    )
    await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="812000812"
    )
    await _link(integration_db_session, "811000811", "812000812")

    response = await authenticated_async_client.post(
        build_api_url(BASE_URL),
        json={
            "opId": "812000812",
            "enfantsCibles": ["811000811", "813000813"],
            "source": source,
        },
    )

    assert response.status_code == 422, response.text
    assert "811000811" in response.text
    assert await _get_children_ids(integration_db_session, "812000812") == set()
    assert await _get_children_ids(integration_db_session, "811000811") == {
        "812000812",
        "813000813",
    }
    assert await _count_declarations(integration_db_session, "812000812") == 0

    mine = await authenticated_async_client.get(
        build_api_url("user-roles/mine"), params={"responseFormat": "tree"}
    )
    assert mine.status_code == 200, mine.text
    assert [op["id"] for op in mine.json()["organismes"]] == ["811000811"]


@pytest.mark.asyncio
async def test_create_declaration_refuses_distant_ancestor_as_child(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN the chain A -> B -> C
    WHEN POST /declarations-op-enfants for C with [A]
    THEN 422 and C keeps no children (no A -> B -> C -> A cycle).
    """
    await _make_ops(integration_db_session, "821000821", "822000822")
    await _make_op_with_admin(
        integration_db_session, user_token["user"], op_id="823000823"
    )
    await _link(integration_db_session, "821000821", "822000822")
    await _link(integration_db_session, "822000822", "823000823")

    response = await _import(authenticated_async_client, "823000823", ["821000821"])

    assert response.status_code == 422, response.text
    assert await _get_children_ids(integration_db_session, "823000823") == set()
    assert await _count_declarations(integration_db_session, "823000823") == 0


@pytest.mark.asyncio
async def test_create_declaration_accepts_sibling_and_descendant_as_children(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """
    GIVEN A parent of B and S (siblings), B parent of C, C parent of D
    WHEN POST /declarations-op-enfants for B with [S, D]
    THEN 201: neither a sibling nor a descendant closes a cycle.
    """
    await _make_ops(integration_db_session, "831000831", "833000833", "835000835")
    await _make_op_with_admin(
        integration_db_session,
        user_token["user"],
        op_id="832000832",
        child_ids=["834000834"],
    )
    await _link(integration_db_session, "831000831", "832000832")
    await _link(integration_db_session, "831000831", "833000833")
    await _link(integration_db_session, "834000834", "835000835")

    response = await _import(
        authenticated_async_client, "832000832", ["833000833", "835000835"]
    )

    assert response.status_code == 201, response.text
    assert await _get_children_ids(integration_db_session, "832000832") == {
        "833000833",
        "835000835",
    }


@pytest.mark.asyncio
async def test_import_hors_plateforme_ignores_ancestor_of_the_op(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """
    GIVEN A parent of B, a known OP C and a CSV listing A and C
    WHEN an IPPER global admin imports it for B
    THEN 201, A is ignored with motif op_parent and B only gets C as child.
    """
    await _make_ops(integration_db_session, "841000841", "842000842", "843000843")
    await _link(integration_db_session, "841000841", "842000842")

    response = await _import_hors_plateforme(
        global_admin_client, "842000842", b"841000841\n843000843\n"
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["declaration"]["enfantsCibles"] == ["843000843"]
    assert body["controle"]["lignesIgnorees"] == [
        {"valeur": "841000841", "motif": "op_parent"}
    ]
    assert await _get_children_ids(integration_db_session, "842000842") == {"843000843"}


@pytest.mark.asyncio
async def test_import_hors_plateforme_with_only_an_ancestor_is_refused(
    global_admin_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """
    GIVEN A parent of B and a CSV listing only A
    WHEN an IPPER global admin imports it for B
    THEN 422 (nothing retained) and B keeps no children.
    """
    await _make_ops(integration_db_session, "851000851", "852000852")
    await _link(integration_db_session, "851000851", "852000852")

    response = await _import_hors_plateforme(
        global_admin_client, "852000852", b"851000851\n"
    )

    assert response.status_code == 422, response.text
    assert await _get_children_ids(integration_db_session, "852000852") == set()
