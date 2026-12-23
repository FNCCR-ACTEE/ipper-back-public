"""Integration tests for POST /users/propose-admin and GET /users/admin-propositions.

Propositions grant no role: the route queues one ``send_email`` job per
distinct address, with the template matching whether the address already has
an IPPER account, and records each queued proposition. It is refused once the
OP has an administrator. The list returns the history of an OP, newest first.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.email import (
    ADMIN_PROPOSITION_MAX_EMAILS,
    BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT,
    BREVO_TEMPLATE_PROPOSITION_ADMIN_SANS_COMPTE,
)
from app.db.database_util import async_insert_and_commit
from app.enums.email_queue_result import EmailQueueResultEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.admin_proposition import AdminProposition
from app.models.organisme_public import OrganismePublic
from app.models.user_role import UserRole
from app.worker.tasks.email_task import send_email

from tests.factory.user import UserFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


URL = build_api_url("users/propose-admin")
LIST_URL = build_api_url("users/admin-propositions")


@pytest.fixture
async def op(integration_db_session: AsyncSession) -> OrganismePublic:
    return await async_insert_and_commit(
        integration_db_session,
        OrganismePublic(
            id="444000111", nom="Commune Proposition", type_op=TypeOpEnum.commune
        ),
    )


@pytest.fixture
async def member_op(
    integration_db_session: AsyncSession, user_token: dict, op: OrganismePublic
) -> OrganismePublic:
    """The authenticated user is a plain reader of ``op``."""
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=user_token["user"],
        role=RoleEnum.reader,
    )
    return op


def _jobs_by_email(connector) -> dict[str, dict]:
    jobs = list(connector.jobs.values())
    assert all(job["task_name"] == send_email.name for job in jobs)
    return {job["args"]["to_email"]: job["args"] for job in jobs}


@pytest.mark.asyncio
async def test_each_address_gets_the_email_of_its_situation(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    member_op: OrganismePublic,
    procrastinate_in_memory,
):
    """
    GIVEN an existing account, a pending account, an unknown address and the
    caller's own address typed in upper case
    WHEN proposing them all
    THEN 202, one job per address: existing/pending/self get the CSM template,
    the unknown one the account-creation template, and no role is created
    """
    await UserFactory.create(
        session=integration_db_session,
        email="existant@commune.fr",
        prenom="Paul",
        is_active=True,
        is_pending=False,
    )
    await UserFactory.create(
        session=integration_db_session,
        email="pending@commune.fr",
        prenom="Lucie",
        is_active=False,
        is_pending=True,
    )
    me = user_token["user"]

    response = await authenticated_async_client.post(
        URL,
        json={
            "opId": member_op.id,
            "emails": [
                "existant@commune.fr",
                "pending@commune.fr",
                "inconnu@commune.fr",
                me.email.upper(),
            ],
        },
    )

    assert response.status_code == 202, response.text
    assert response.json() == {"total": 4, "queued": 4, "failedEmails": []}

    jobs = _jobs_by_email(procrastinate_in_memory)
    # EmailStr lower-cases the domain, the local part keeps its case.
    [me_as_typed] = [email for email in jobs if email.lower() == me.email.lower()]
    assert me_as_typed != me.email
    assert set(jobs) == {
        "existant@commune.fr",
        "pending@commune.fr",
        "inconnu@commune.fr",
        me_as_typed,
    }
    prenoms = {"existant@commune.fr": "Paul", "pending@commune.fr": "Lucie"}
    for email, prenom in prenoms.items():
        assert (
            jobs[email]["template_id"]
            == BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT
        )
        assert jobs[email]["params"] == {
            "proposeur_prenom": me.prenom,
            "proposeur_nom": me.nom,
            "op_nom": member_op.nom,
            "self_proposal": False,
            "csm_email": "contact@ipper.fr",
            "destinataire_prenom": prenom,
        }
    assert jobs[me_as_typed]["template_id"] == (
        BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT
    )
    assert jobs[me_as_typed]["params"]["self_proposal"] is True
    assert jobs[me_as_typed]["params"]["destinataire_prenom"] == (me.prenom or "")
    assert jobs["inconnu@commune.fr"]["template_id"] == (
        BREVO_TEMPLATE_PROPOSITION_ADMIN_SANS_COMPTE
    )
    assert jobs["inconnu@commune.fr"]["params"]["signup_url"].endswith("/login")
    assert "csm_email" not in jobs["inconnu@commune.fr"]["params"]

    admin_rows = await integration_db_session.execute(
        select(UserRole).where(
            UserRole.op_id == member_op.id, UserRole.role == RoleEnum.admin.value
        )
    )
    assert admin_rows.scalars().all() == []


@pytest.mark.asyncio
async def test_duplicate_addresses_are_queued_once(
    authenticated_async_client: AsyncClient,
    member_op: OrganismePublic,
    procrastinate_in_memory,
):
    """
    GIVEN the same address typed twice with different cases
    WHEN proposing
    THEN total is 1 and a single job is queued
    """
    response = await authenticated_async_client.post(
        URL,
        json={"opId": member_op.id, "emails": ["Maire@commune.fr", "maire@commune.fr"]},
    )

    assert response.status_code == 202, response.text
    assert response.json() == {"total": 1, "queued": 1, "failedEmails": []}
    assert len(procrastinate_in_memory.jobs) == 1


@pytest.mark.asyncio
async def test_non_member_is_rejected_and_nothing_is_queued(
    authenticated_async_client: AsyncClient,
    op: OrganismePublic,
    procrastinate_in_memory,
):
    """
    GIVEN a user with no role on the OP
    WHEN proposing an admin
    THEN 422 « introuvable » (same answer as an unknown OP) and no job
    """
    response = await authenticated_async_client.post(
        URL, json={"opId": op.id, "emails": ["maire@commune.fr"]}
    )

    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["type"] == "value_error.authorization"
    assert procrastinate_in_memory.jobs == {}


@pytest.mark.asyncio
async def test_unknown_op_is_rejected(
    authenticated_async_client: AsyncClient, procrastinate_in_memory
):
    """
    GIVEN a SIREN that is not in the base
    WHEN proposing an admin
    THEN 422 « introuvable » and no job
    """
    response = await authenticated_async_client.post(
        URL, json={"opId": "999999999", "emails": ["maire@commune.fr"]}
    )

    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["type"] == "value_error.authorization"
    assert procrastinate_in_memory.jobs == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "emails",
    [
        [],
        ["not-an-email"],
        [f"p{i}@commune.fr" for i in range(ADMIN_PROPOSITION_MAX_EMAILS + 1)],
    ],
    ids=["empty list", "invalid address", "over the cap"],
)
async def test_invalid_payload_is_rejected_before_queueing(
    authenticated_async_client: AsyncClient,
    member_op: OrganismePublic,
    procrastinate_in_memory,
    emails,
):
    """
    GIVEN an empty list, an invalid address or more addresses than the cap
    WHEN proposing
    THEN 422 and no job
    """
    response = await authenticated_async_client.post(
        URL, json={"opId": member_op.id, "emails": emails}
    )

    assert response.status_code == 422, response.text
    assert procrastinate_in_memory.jobs == {}


@pytest.mark.asyncio
async def test_unavailable_queue_answers_503(
    authenticated_async_client: AsyncClient,
    member_op: OrganismePublic,
):
    """
    GIVEN a connector that refuses every job
    WHEN proposing two addresses
    THEN 503, no silent 202
    """
    with patch(
        "app.services.admin_proposition.queue_transactional_email",
        AsyncMock(return_value=EmailQueueResultEnum.failed),
    ):
        response = await authenticated_async_client.post(
            URL,
            json={"opId": member_op.id, "emails": ["a@commune.fr", "b@commune.fr"]},
        )

    assert response.status_code == 503, response.text


@pytest.mark.asyncio
async def test_partial_failure_is_a_202_listing_the_refused_address(
    authenticated_async_client: AsyncClient,
    member_op: OrganismePublic,
):
    """
    GIVEN a connector that refuses the second job only
    WHEN proposing two addresses
    THEN 202 with queued 1 and the refused address in failedEmails
    """
    with patch(
        "app.services.admin_proposition.queue_transactional_email",
        AsyncMock(
            side_effect=[EmailQueueResultEnum.queued, EmailQueueResultEnum.failed]
        ),
    ):
        response = await authenticated_async_client.post(
            URL,
            json={"opId": member_op.id, "emails": ["a@commune.fr", "b@commune.fr"]},
        )

    assert response.status_code == 202, response.text
    assert response.json() == {
        "total": 2,
        "queued": 1,
        "failedEmails": ["b@commune.fr"],
    }


# --- IS-2064: no proposition once the OP has an administrator, history ---


async def _proposition_rows(db: AsyncSession, op_id: str) -> list[AdminProposition]:
    """Rows of the history table for an OP, fresh from the DB."""
    rows = await db.execute(
        select(AdminProposition)
        .where(AdminProposition.op_id == op_id)
        .execution_options(populate_existing=True)
    )
    return list(rows.scalars().all())


@pytest.mark.asyncio
async def test_propose_admin_when_op_has_admin_returns_409(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    member_op: OrganismePublic,
    procrastinate_in_memory,
):
    """
    GIVEN an OP that already has an active administrator
    WHEN a member proposes an administrator
    THEN 409, no job and no history row
    """
    op_id = member_op.id
    admin = await UserFactory.create(session=integration_db_session, is_active=True)
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=member_op,
        user=admin,
        role=RoleEnum.admin,
    )

    response = await authenticated_async_client.post(
        URL, json={"opId": op_id, "emails": ["maire@commune.fr"]}
    )

    assert response.status_code == 409, response.text
    assert procrastinate_in_memory.jobs == {}
    assert await _proposition_rows(integration_db_session, op_id) == []


@pytest.mark.asyncio
async def test_propose_admin_with_inherited_admin_only_is_accepted(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    member_op: OrganismePublic,
    procrastinate_in_memory,
):
    """
    GIVEN an OP whose only administrator holds the role by inheritance from a
          parent OP
    WHEN a member proposes an administrator
    THEN 202: only a direct administrator closes the proposition
    """
    inherited = await UserFactory.create(session=integration_db_session, is_active=True)
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=member_op,
        user=inherited,
        role=RoleEnum.admin,
        is_inherited=True,
    )

    response = await authenticated_async_client.post(
        URL, json={"opId": member_op.id, "emails": ["maire@commune.fr"]}
    )

    assert response.status_code == 202, response.text
    assert len(procrastinate_in_memory.jobs) == 1


@pytest.mark.asyncio
async def test_propose_admin_with_inactive_admin_only_is_accepted(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    member_op: OrganismePublic,
    procrastinate_in_memory,
):
    """
    GIVEN an OP whose only administrator is an inactive account
    WHEN a member proposes an administrator
    THEN 202: an inactive administrator does not count
    """
    inactive = await UserFactory.create(session=integration_db_session, is_active=False)
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=member_op,
        user=inactive,
        role=RoleEnum.admin,
    )

    response = await authenticated_async_client.post(
        URL, json={"opId": member_op.id, "emails": ["maire@commune.fr"]}
    )

    assert response.status_code == 202, response.text
    assert len(procrastinate_in_memory.jobs) == 1


@pytest.mark.asyncio
async def test_propose_admin_records_each_queued_proposition(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    member_op: OrganismePublic,
    procrastinate_in_memory,
):
    """
    GIVEN an OP without administrator
    WHEN a member proposes two addresses
    THEN 202, two jobs and one history row per address, with the member as author
    """
    op_id = member_op.id
    me_id = user_token["user"].id

    response = await authenticated_async_client.post(
        URL, json={"opId": op_id, "emails": ["a@commune.fr", "b@commune.fr"]}
    )

    assert response.status_code == 202, response.text
    assert len(procrastinate_in_memory.jobs) == 2
    rows = await _proposition_rows(integration_db_session, op_id)
    assert {row.email for row in rows} == {"a@commune.fr", "b@commune.fr"}
    assert {row.proposed_by_id for row in rows} == {me_id}
    assert all(row.created_at is not None for row in rows)


@pytest.mark.asyncio
async def test_propose_admin_with_refused_address_records_only_the_queued_one(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    member_op: OrganismePublic,
):
    """
    GIVEN a connector that refuses the second job only
    WHEN proposing two addresses
    THEN only the queued address is recorded
    """
    op_id = member_op.id
    with patch(
        "app.services.admin_proposition.queue_transactional_email",
        AsyncMock(
            side_effect=[EmailQueueResultEnum.queued, EmailQueueResultEnum.failed]
        ),
    ):
        response = await authenticated_async_client.post(
            URL, json={"opId": op_id, "emails": ["a@commune.fr", "b@commune.fr"]}
        )

    assert response.status_code == 202, response.text
    rows = await _proposition_rows(integration_db_session, op_id)
    assert [row.email for row in rows] == ["a@commune.fr"]


@pytest.mark.asyncio
async def test_propose_admin_same_address_twice_records_two_propositions(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    member_op: OrganismePublic,
    procrastinate_in_memory,
):
    """
    GIVEN an address already proposed for the OP
    WHEN the member proposes it again
    THEN 202 without error, a second email and a second history row
    """
    op_id = member_op.id
    payload = {"opId": op_id, "emails": ["maire@commune.fr"]}

    first = await authenticated_async_client.post(URL, json=payload)
    second = await authenticated_async_client.post(URL, json=payload)

    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    assert len(procrastinate_in_memory.jobs) == 2
    rows = await _proposition_rows(integration_db_session, op_id)
    assert [row.email for row in rows] == ["maire@commune.fr"] * 2


@pytest.mark.asyncio
async def test_list_admin_propositions_returns_newest_first_with_author(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    member_op: OrganismePublic,
):
    """
    GIVEN three propositions of the OP (two authors, one deleted author) and a
    proposition of another OP
    WHEN a member lists the propositions of the OP
    THEN 200, the three of the OP only, newest first, each with its address,
    date and author; the author is null when the account no longer exists
    """
    db = integration_db_session
    op_id = member_op.id
    other_op = await async_insert_and_commit(
        db,
        OrganismePublic(
            id="444000222", nom="Autre commune", type_op=TypeOpEnum.commune
        ),
    )
    colleague = await UserFactory.create(
        session=db, nom="Durand", prenom="Alice", is_active=True
    )
    db.add_all(
        [
            AdminProposition(
                op_id=op_id,
                proposed_by_id=colleague.id,
                email="ancien@commune.fr",
                created_at=datetime(2026, 11, 1, 9, 0, tzinfo=UTC),
            ),
            AdminProposition(
                op_id=op_id,
                proposed_by_id=user_token["user"].id,
                email="recent@commune.fr",
                created_at=datetime(2026, 11, 3, 9, 0, tzinfo=UTC),
            ),
            AdminProposition(
                op_id=op_id,
                proposed_by_id=None,
                email="milieu@commune.fr",
                created_at=datetime(2026, 11, 2, 9, 0, tzinfo=UTC),
            ),
            AdminProposition(
                op_id=other_op.id,
                proposed_by_id=colleague.id,
                email="ailleurs@commune.fr",
            ),
        ]
    )
    await db.commit()

    response = await authenticated_async_client.get(LIST_URL, params={"opId": op_id})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 3
    assert [(item["email"], item["proposedBy"]) for item in body["items"]] == [
        ("recent@commune.fr", {"nom": "User", "prenom": "Test"}),
        ("milieu@commune.fr", None),
        ("ancien@commune.fr", {"nom": "Durand", "prenom": "Alice"}),
    ]
    assert datetime.fromisoformat(body["items"][0]["createdAt"]) == datetime(
        2026, 11, 3, 9, 0, tzinfo=UTC
    )


@pytest.mark.asyncio
async def test_list_admin_propositions_without_proposition_returns_empty_list(
    authenticated_async_client: AsyncClient, member_op: OrganismePublic
):
    """
    GIVEN an OP without any proposition
    WHEN a member lists them
    THEN 200 with an empty list
    """
    response = await authenticated_async_client.get(
        LIST_URL, params={"opId": member_op.id}
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_list_admin_propositions_by_non_member_is_rejected(
    authenticated_async_client: AsyncClient, op: OrganismePublic
):
    """
    GIVEN a user with no role on the OP
    WHEN listing its propositions
    THEN 422 « introuvable » (same answer as an unknown OP)
    """
    response = await authenticated_async_client.get(LIST_URL, params={"opId": op.id})

    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["type"] == "value_error.authorization"
