"""Integration tests of the end of validity of the consents (IS-2078):
expiry of the consents whose end date has passed, single reminder before the
end, both against the database with the emails and the audit patched."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ENTITY_CONSENTEMENT_COLLECTE, SYSTEM_ACTOR_IPPER
from app.constants.email import (
    BREVO_TEMPLATE_CONSENTEMENT_EXPIRATION_RAPPEL,
    BREVO_TEMPLATE_CONSENTEMENT_EXPIRE,
)
from app.core.constants import CONSENTEMENT_EXPIRY_REMINDER_DAYS
from app.db.database_util import async_insert_and_commit
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.email_queue_result import EmailQueueResultEnum
from app.models.consentement_collecte import ConsentementCollecte
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.services import consentement_expiration as service
from app.services.grdf_droit_acces import get_active_droit
from app.utils.date import format_date_fr

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLGazNaturelFactory
from tests.factory.user import UserFactory


MODULE = "app.services.consentement_expiration"
TODAY = date.today()
ACTIVE = ConsentementCollecteStatutEnum.active.value
REVOKED = ConsentementCollecteStatutEnum.revoked.value
EXPIRED = ConsentementCollecteStatutEnum.expired.value


@pytest.fixture
def queue_email():
    with patch(
        f"{MODULE}.queue_transactional_email",
        AsyncMock(return_value=EmailQueueResultEnum.queued),
    ) as mock:
        yield mock


@pytest.fixture
def audit():
    with patch(f"{MODULE}.log_update_audit", AsyncMock()) as mock:
        yield mock


async def _consent(
    session: AsyncSession,
    *,
    date_fin: date | None,
    provider: ConsentementProviderEnum = ConsentementProviderEnum.grdf,
    status: str = ACTIVE,
    signer_email: str | None = "signataire@commune.fr",
    signer_active: bool = True,
    holder_email: str | None = "energie@commune.fr",
    op=None,
    **values,
) -> ConsentementCollecte:
    op = op or await OrganismePublicFactory.create(session=session)
    signer = None
    if signer_email is not None:
        signer = await UserFactory.create(
            session=session, email=signer_email, is_active=signer_active
        )
    return await async_insert_and_commit(
        session,
        ConsentementCollecte(
            op_id=op.id,
            provider=provider.value,
            status=status,
            granted_by_id=signer.id if signer else None,
            titulaire_courriel=holder_email,
            date_debut=TODAY - timedelta(days=400) if date_fin else None,
            date_fin=date_fin,
            **values,
        ),
    )


async def _reload(session: AsyncSession, consentement_id) -> ConsentementCollecte:
    return (
        await session.execute(
            select(ConsentementCollecte)
            .where(ConsentementCollecte.id == consentement_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


def _recipients(queue_email) -> list[str]:
    return sorted(call.kwargs["to_email"] for call in queue_email.await_args_list)


@pytest.mark.asyncio
async def test_consent_past_its_end_expires_with_audit_and_emails(
    integration_db_session: AsyncSession, queue_email, audit
):
    """GIVEN an active GRDF consent whose end date was yesterday
    WHEN the daily pass runs
    THEN it is expired, audited as a system action, and the signer and the
    holder are told once with the expiry template."""
    session = integration_db_session
    op = await OrganismePublicFactory.create(session=session)
    op_id, op_nom = op.id, op.nom
    date_fin = TODAY - timedelta(days=1)
    consent = await _consent(session, date_fin=date_fin, op=op)
    consent_id = consent.id

    result = await service.expirer_consentements(session, TODAY)

    assert result == {"expires": 1, "emails": 2}
    row = await _reload(session, consent_id)
    assert row.status == EXPIRED
    assert row.revoked_at is None
    audit.assert_awaited_once_with(
        entity_type=ENTITY_CONSENTEMENT_COLLECTE,
        entity_id=consent_id,
        entity_name=f"GRDF — {op_nom}",
        old_values={"status": ACTIVE},
        new_values={"status": EXPIRED},
        op_id=op_id,
        op_name=op_nom,
        system_actor=SYSTEM_ACTOR_IPPER,
    )
    assert _recipients(queue_email) == ["energie@commune.fr", "signataire@commune.fr"]
    for call in queue_email.await_args_list:
        assert call.kwargs["template_id"] == BREVO_TEMPLATE_CONSENTEMENT_EXPIRE
        params = call.kwargs["params"]
        assert params["op_nom"] == op_nom
        assert params["fournisseur"] == "GRDF"
        assert params["date_fin"] == format_date_fr(date_fin)
        assert params["lien"].endswith(f"/app/{op_id}/consentements")

    # a second pass finds nothing left to expire
    queue_email.reset_mock()
    assert await service.expirer_consentements(session, TODAY) == {
        "expires": 0,
        "emails": 0,
    }
    queue_email.assert_not_awaited()


@pytest.mark.asyncio
async def test_consent_is_still_valid_on_its_last_day(
    integration_db_session: AsyncSession, queue_email, audit
):
    """The end date is the last day of validity: nothing expires that day."""
    consent = await _consent(integration_db_session, date_fin=TODAY)
    consent_id = consent.id

    await service.expirer_consentements(integration_db_session, TODAY)

    assert (await _reload(integration_db_session, consent_id)).status == ACTIVE
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_consents_without_end_or_already_revoked_are_left_alone(
    integration_db_session: AsyncSession, queue_email, audit
):
    """GIVEN an Enedis consent without end date and a revoked GRDF consent
    whose end date has passed
    WHEN the daily pass runs
    THEN neither changes: the revocation stays the recorded outcome."""
    session = integration_db_session
    enedis = await _consent(
        session,
        date_fin=None,
        provider=ConsentementProviderEnum.enedis,
        signer_email="a@commune.fr",
    )
    revoked = await _consent(
        session,
        date_fin=TODAY - timedelta(days=30),
        status=REVOKED,
        revoked_at=datetime.now(UTC) - timedelta(days=60),
        signer_email="b@commune.fr",
    )
    enedis_id, revoked_id = enedis.id, revoked.id

    result = await service.traiter_echeances(session, TODAY)

    assert result["expiration"]["expires"] == 0
    assert (await _reload(session, enedis_id)).status == ACTIVE
    assert (await _reload(session, revoked_id)).status == REVOKED
    queue_email.assert_not_awaited()
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_expired_consent_stops_collection_and_allows_a_new_one(
    integration_db_session: AsyncSession, queue_email, audit
):
    """GIVEN an active access right under a consent that expires
    WHEN the daily pass runs
    THEN the right is no longer usable (no consumption is collected) and the
    OP can be granted a new consent, the expired one staying as history."""
    session = integration_db_session
    op = await OrganismePublicFactory.create(session=session)
    op_id = op.id
    pdl = await PDLGazNaturelFactory.create(
        session=session,
        op=op,
        type_energie="gaz_naturel",
        pdl_identifier="20780000000117",
    )
    pdl_id = pdl.id
    consent = await _consent(session, date_fin=TODAY - timedelta(days=1), op=op)
    await async_insert_and_commit(
        session,
        GrdfDroitAcces(pdl_id=pdl_id, consentement_id=consent.id, etat="active"),
    )
    assert await get_active_droit(session, pdl_id) is not None

    await service.expirer_consentements(session, TODAY)

    assert await get_active_droit(session, pdl_id) is None
    await async_insert_and_commit(
        session,
        ConsentementCollecte(
            op_id=op_id,
            provider=ConsentementProviderEnum.grdf.value,
            status=ACTIVE,
            date_fin=TODAY + timedelta(days=365),
        ),
    )
    statuses = (
        (
            await session.execute(
                select(ConsentementCollecte.status)
                .where(ConsentementCollecte.op_id == op_id)
                .order_by(ConsentementCollecte.status)
            )
        )
        .scalars()
        .all()
    )
    assert statuses == [ACTIVE, EXPIRED]


@pytest.mark.asyncio
async def test_reminder_goes_out_once_within_the_window(
    integration_db_session: AsyncSession, queue_email, audit
):
    """GIVEN a consent ending in 20 days and another one in 31 days
    WHEN the daily pass runs twice
    THEN only the first is reminded, once, and stamped."""
    session = integration_db_session
    soon = await _consent(
        session, date_fin=TODAY + timedelta(days=20), signer_email="c@commune.fr"
    )
    later = await _consent(
        session,
        date_fin=TODAY + timedelta(days=CONSENTEMENT_EXPIRY_REMINDER_DAYS + 1),
        signer_email="d@commune.fr",
        holder_email="autre@commune.fr",
    )
    soon_id, later_id = soon.id, later.id

    first = await service.rappeler_echeances(session, TODAY)

    assert first == {"rappels": 1, "emails": 2, "candidats": 1}
    assert _recipients(queue_email) == ["c@commune.fr", "energie@commune.fr"]
    assert {call.kwargs["template_id"] for call in queue_email.await_args_list} == {
        BREVO_TEMPLATE_CONSENTEMENT_EXPIRATION_RAPPEL
    }
    row = await _reload(session, soon_id)
    assert row.expiry_reminder_sent_at is not None
    assert row.status == ACTIVE
    assert (await _reload(session, later_id)).expiry_reminder_sent_at is None

    queue_email.reset_mock()
    second = await service.rappeler_echeances(session, TODAY)

    assert second == {"rappels": 0, "emails": 0, "candidats": 0}
    queue_email.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [0, CONSENTEMENT_EXPIRY_REMINDER_DAYS])
async def test_reminder_window_bounds_are_included(
    integration_db_session: AsyncSession, queue_email, audit, days: int
):
    """A consent ending today or exactly at the horizon is reminded."""
    consent = await _consent(
        integration_db_session,
        date_fin=TODAY + timedelta(days=days),
        signer_email=f"borne-{days}@commune.fr",
    )
    consent_id = consent.id

    result = await service.rappeler_echeances(integration_db_session, TODAY)

    assert result["rappels"] == 1
    row = await _reload(integration_db_session, consent_id)
    assert row.expiry_reminder_sent_at is not None


@pytest.mark.asyncio
async def test_failed_reminder_is_tried_again_the_next_day(
    integration_db_session: AsyncSession, queue_email, audit
):
    """GIVEN a queue that accepts no email
    WHEN the reminder runs
    THEN the consent is not stamped, so the next run tries again."""
    session = integration_db_session
    consent = await _consent(
        session, date_fin=TODAY + timedelta(days=10), signer_email="e@commune.fr"
    )
    consent_id = consent.id
    queue_email.return_value = EmailQueueResultEnum.failed

    result = await service.rappeler_echeances(session, TODAY)

    assert result == {"rappels": 0, "emails": 0, "candidats": 1}
    assert (await _reload(session, consent_id)).expiry_reminder_sent_at is None

    queue_email.return_value = EmailQueueResultEnum.queued
    assert (await service.rappeler_echeances(session, TODAY))["rappels"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("signer_email", "signer_active", "holder_email", "expected"),
    [
        # the signer is also the holder: one email, whatever the case
        ("Energie@Commune.fr", True, "energie@commune.fr", ["Energie@Commune.fr"]),
        # the signer left: only the holder is told
        ("parti@commune.fr", False, "energie@commune.fr", ["energie@commune.fr"]),
        # the signer account was deleted
        (None, True, "energie@commune.fr", ["energie@commune.fr"]),
    ],
)
async def test_recipients_are_the_active_signer_and_the_holder_once(
    integration_db_session: AsyncSession,
    queue_email,
    audit,
    signer_email,
    signer_active,
    holder_email,
    expected,
):
    await _consent(
        integration_db_session,
        date_fin=TODAY + timedelta(days=5),
        signer_email=signer_email,
        signer_active=signer_active,
        holder_email=holder_email,
    )

    await service.rappeler_echeances(integration_db_session, TODAY)

    assert _recipients(queue_email) == expected
