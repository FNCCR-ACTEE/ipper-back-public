"""Integration tests: electricity PDL creation triggers the per-PDL Enedis
verification defer (which itself chains into the readings backfill once the
point is verified as connected to Enedis under an active consent) and, when
the PDL is declared eligible (PRM identifier, active Enedis consent), an
explicit readings backfill defer scheduled after it."""

from contextlib import contextmanager
from unittest.mock import AsyncMock, patch
import uuid

from app.core.settings import get_enedis_sge_settings
from app.db.database_util import async_insert_and_commit
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.role import RoleEnum
from app.models.consentement_collecte import ConsentementCollecte

from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


_DEFER_PATH = "app.services.pdl.defer_pdl_verification"
_DEFER_BACKFILL_PATH = "app.services.pdl.defer_pdl_backfill"
_BACKFILL_SPACING = get_enedis_sge_settings().sync_defer_spacing_seconds


async def _grant_consent(
    session, op_id: str, provider: ConsentementProviderEnum
) -> None:
    await async_insert_and_commit(
        session,
        ConsentementCollecte(
            op_id=op_id,
            provider=provider.value,
            status=ConsentementCollecteStatutEnum.active.value,
        ),
    )


async def _grant_editor(session, op, user) -> None:
    await UserRoleFactory.create(
        session=session, organisme_public=op, user=user, role=RoleEnum.editor
    )


def _electricity_payload(op_id: str, **overrides) -> dict:
    return {
        "opId": op_id,
        "typeEnergie": "electricite",
        "pdlIdentifier": "98765432109876",
        "distribution": {"items": []},
        **overrides,
    }


@contextmanager
def _patch_defers():
    """Patch both creation-time defers (verification + backfill) so no job
    reaches Procrastinate; yields ``(verify_mock, backfill_mock)``."""
    with (
        patch(_DEFER_PATH, AsyncMock()) as verify_mock,
        patch(_DEFER_BACKFILL_PATH, AsyncMock()) as backfill_mock,
    ):
        yield verify_mock, backfill_mock


class TestPDLCreateVerificationHook:
    async def test_create_electricity_pdl_with_active_consent_defers_verification(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN an OP with an active Enedis consent
        WHEN an electricity PDL is created
        THEN its Enedis verification is deferred."""
        await _grant_editor(integration_db_session, pdl_hierarchy["op"], new_user)
        await _grant_consent(
            integration_db_session,
            pdl_hierarchy["op"].id,
            ConsentementProviderEnum.enedis,
        )

        with _patch_defers() as (defer_mock, _backfill_mock):
            response = await authenticated_async_client.post(
                build_api_url("pdls"),
                json=_electricity_payload(str(pdl_hierarchy["op"].id)),
            )

        assert response.status_code == 201, response.text
        defer_mock.assert_awaited_once_with(
            uuid.UUID(response.json()["id"]), str(pdl_hierarchy["op"].id)
        )

    async def test_create_electricity_pdl_without_consent_still_defers_verification(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """The DTC verification does not need a consent (partial payload):
        ``distributeur`` must be computed for every new electricity PDL."""
        await _grant_editor(integration_db_session, pdl_hierarchy["op"], new_user)

        with _patch_defers() as (defer_mock, _backfill_mock):
            response = await authenticated_async_client.post(
                build_api_url("pdls"),
                json=_electricity_payload(str(pdl_hierarchy["op"].id)),
            )

        assert response.status_code == 201, response.text
        defer_mock.assert_awaited_once_with(
            uuid.UUID(response.json()["id"]), str(pdl_hierarchy["op"].id)
        )

    async def test_create_gaz_pdl_does_not_defer(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A non-electricity PDL never triggers the Enedis verification."""
        await _grant_editor(integration_db_session, pdl_hierarchy["op"], new_user)
        await _grant_consent(
            integration_db_session,
            pdl_hierarchy["op"].id,
            ConsentementProviderEnum.enedis,
        )

        payload = {
            "opId": str(pdl_hierarchy["op"].id),
            "typeEnergie": "gaz_naturel",
            "pdlIdentifier": "98765432109876",
            "distribution": {"items": []},
        }
        with _patch_defers() as (defer_mock, _backfill_mock):
            response = await authenticated_async_client.post(
                build_api_url("pdls"),
                json=payload,
            )

        assert response.status_code == 201, response.text
        defer_mock.assert_not_awaited()
        _backfill_mock.assert_not_awaited()

    async def test_distributeur_in_body_is_ignored(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """``distributeur`` is backend-computed: a value sent by the client
        is silently dropped and the response exposes null."""
        await _grant_editor(integration_db_session, pdl_hierarchy["op"], new_user)

        payload = {
            **_electricity_payload(str(pdl_hierarchy["op"].id)),
            "distributeur": "enedis",
        }
        with _patch_defers():
            response = await authenticated_async_client.post(
                build_api_url("pdls"), json=payload
            )

        assert response.status_code == 201, response.text
        assert response.json()["distributeur"] is None


class TestPDLCreateBackfillHook:
    """The explicit readings backfill defer at creation: PRM identifier and
    active Enedis consent (the declarative ``est_communicant`` flag does not
    gate it), scheduled after the verification job
    (``sync_defer_spacing_seconds``)."""

    async def test_declared_eligible_pdl_defers_backfill_after_verification(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        await _grant_editor(integration_db_session, pdl_hierarchy["op"], new_user)
        await _grant_consent(
            integration_db_session,
            pdl_hierarchy["op"].id,
            ConsentementProviderEnum.enedis,
        )

        with _patch_defers() as (verify_mock, backfill_mock):
            response = await authenticated_async_client.post(
                build_api_url("pdls"),
                json=_electricity_payload(
                    str(pdl_hierarchy["op"].id), est_communicant=True
                ),
            )

        assert response.status_code == 201, response.text
        pdl_id = uuid.UUID(response.json()["id"])
        op_id = str(pdl_hierarchy["op"].id)
        verify_mock.assert_awaited_once_with(pdl_id, op_id)
        backfill_mock.assert_awaited_once_with(
            pdl_id, op_id, schedule_in_seconds=_BACKFILL_SPACING
        )

    async def test_declared_non_communicating_pdl_still_defers_backfill(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """``est_communicant`` defaults to False and does not gate the backfill:
        a PRM under an active Enedis consent is backfilled, SGE decides per
        point what it can serve."""
        await _grant_editor(integration_db_session, pdl_hierarchy["op"], new_user)
        await _grant_consent(
            integration_db_session,
            pdl_hierarchy["op"].id,
            ConsentementProviderEnum.enedis,
        )

        with _patch_defers() as (verify_mock, backfill_mock):
            response = await authenticated_async_client.post(
                build_api_url("pdls"),
                json=_electricity_payload(str(pdl_hierarchy["op"].id)),
            )

        assert response.status_code == 201, response.text
        pdl_id = uuid.UUID(response.json()["id"])
        op_id = str(pdl_hierarchy["op"].id)
        verify_mock.assert_awaited_once_with(pdl_id, op_id)
        backfill_mock.assert_awaited_once_with(
            pdl_id, op_id, schedule_in_seconds=_BACKFILL_SPACING
        )

    async def test_without_consent_does_not_defer_backfill(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        await _grant_editor(integration_db_session, pdl_hierarchy["op"], new_user)

        with _patch_defers() as (verify_mock, backfill_mock):
            response = await authenticated_async_client.post(
                build_api_url("pdls"),
                json=_electricity_payload(
                    str(pdl_hierarchy["op"].id), est_communicant=True
                ),
            )

        assert response.status_code == 201, response.text
        verify_mock.assert_awaited_once()
        backfill_mock.assert_not_awaited()

    async def test_consent_of_another_provider_does_not_defer_backfill(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        await _grant_editor(integration_db_session, pdl_hierarchy["op"], new_user)
        await _grant_consent(
            integration_db_session,
            pdl_hierarchy["op"].id,
            ConsentementProviderEnum.grdf,
        )

        with _patch_defers() as (_verify_mock, backfill_mock):
            response = await authenticated_async_client.post(
                build_api_url("pdls"),
                json=_electricity_payload(
                    str(pdl_hierarchy["op"].id), est_communicant=True
                ),
            )

        assert response.status_code == 201, response.text
        backfill_mock.assert_not_awaited()
