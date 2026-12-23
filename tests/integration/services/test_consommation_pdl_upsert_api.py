"""DB-backed tests for upsert_from_api (Enedis monthly-reading merge, IS-1581).

Covers the merge rules against a real database: creation, conflict
materialization, idempotent replay, arbitration preservation and the
system-actor audit entries (mocked at the service boundary, as the audit
helper writes through the global session factory).
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.constants.audit import (
    ENTITY_CONSOMMATION_PDL,
    ENTITY_PDL,
    SYSTEM_ACTOR_ENEDIS,
    SYSTEM_ACTOR_GRDF,
)
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.consommation_statut import ConsommationStatutEnum
from app.exceptions.pdl import PDLNotFoundError, PDLNotNetworkError
from app.models.audit.activity import AuditActivity
from app.models.consommation_pdl import ConsommationPDL
from app.schemas.consommation_pdl import ConsommationPDLResponse
from app.services.consommation_pdl import ReleveAPI, upsert_from_api

from tests.factory.consommation_pdl import (
    ConsommationPDLAvecAPIFactory,
    ConsommationPDLFactory,
)
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import (
    PDLElectriciteFactory,
    PDLGazNaturelFactory,
    PDLOffNetworkFactory,
)


@pytest.fixture
async def op(integration_db_session):
    """Parent organisme public required by the PDL op_id FK."""
    return await OrganismePublicFactory.create(session=integration_db_session)


@pytest.fixture
def audit_mocks():
    """Mock the audit helpers imported by the consommation_pdl service."""
    with (
        patch(
            "app.services.consommation_pdl.log_create_audit", new_callable=AsyncMock
        ) as create_mock,
        patch(
            "app.services.consommation_pdl.log_update_audit", new_callable=AsyncMock
        ) as update_mock,
    ):
        yield create_mock, update_mock


async def _get_rows(session, pdl_id) -> list[ConsommationPDL]:
    stmt = select(ConsommationPDL).where(ConsommationPDL.pdl_id == pdl_id)
    return list((await session.execute(stmt)).scalars())


def _statut(row: ConsommationPDL) -> ConsommationStatutEnum:
    return ConsommationPDLResponse.model_validate(row).statut


@pytest.mark.asyncio
async def test_creates_row_with_api_fields_and_audit(
    integration_db_session, op, audit_mocks
):
    """AC1/AC6: no existing row -> created with api_* set, manual fields NULL,
    derived statut 'api', and a CREATE audit attributed to the system actor
    with the parent PDL context."""
    create_mock, update_mock = audit_mocks
    pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)

    result = await upsert_from_api(
        integration_db_session,
        pdl.id,
        [ReleveAPI(annee=2025, mois=3, valeur=1234.564, nature="B")],
    )

    assert (result.created, result.updated, result.unchanged) == (1, 0, 0)
    (row,) = await _get_rows(integration_db_session, pdl.id)
    assert row.consommation_api == 1234.56
    assert row.api_provider == "enedis"
    assert row.api_nature == "B"
    assert row.api_updated_at is not None
    assert row.consommation is None
    assert row.cout is None
    assert row.saisie_user_id is None
    assert row.source_retenue is None
    assert _statut(row) == ConsommationStatutEnum.api

    update_mock.assert_not_awaited()
    create_mock.assert_awaited_once()
    kwargs = create_mock.await_args.kwargs
    assert kwargs["entity_type"] == ENTITY_CONSOMMATION_PDL
    assert kwargs["entity_id"] == row.id
    assert kwargs["entity_name"] == "mars 2025"
    assert kwargs["parent_entity_type"] == ENTITY_PDL
    assert kwargs["parent_entity_id"] == pdl.id
    assert kwargs["parent_entity_name"] == pdl.pdl_identifier
    assert kwargs["system_actor"] == SYSTEM_ACTOR_ENEDIS


@pytest.mark.asyncio
async def test_diverging_reading_materializes_conflict(
    integration_db_session, op, audit_mocks
):
    """AC2: manual-only row + diverging reading -> api_* set, manual fields
    untouched, statut 'conflit'; the audit diff only holds api_* keys."""
    _, update_mock = audit_mocks
    pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
    row = await ConsommationPDLFactory.create(
        session=integration_db_session, pdl=pdl, pdl_id=pdl.id
    )

    result = await upsert_from_api(
        integration_db_session,
        row.pdl_id,
        [ReleveAPI(annee=row.annee, mois=row.mois, valeur=1300.0, nature="B")],
    )

    assert result.updated == 1
    await integration_db_session.refresh(row)
    assert row.consommation == 1234.56
    assert row.cout == 185.50
    assert row.saisie_user_id is None
    assert row.consommation_api == 1300.0
    response = ConsommationPDLResponse.model_validate(row)
    assert response.has_conflict is True
    assert response.statut == ConsommationStatutEnum.conflit

    update_mock.assert_awaited_once()
    kwargs = update_mock.await_args.kwargs
    api_fields = {"consommation_api", "api_provider", "api_nature", "api_updated_at"}
    assert set(kwargs["old_values"]) <= api_fields
    assert set(kwargs["new_values"]) <= api_fields
    assert kwargs["system_actor"] == SYSTEM_ACTOR_ENEDIS


@pytest.mark.asyncio
async def test_equal_reading_creates_no_conflict(
    integration_db_session, op, audit_mocks
):
    """AC3: a reading equal to the manual value once rounded to 2 decimals
    fills the api_* fields without materializing a conflict."""
    pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
    row = await ConsommationPDLFactory.create(
        session=integration_db_session, pdl=pdl, pdl_id=pdl.id
    )

    await upsert_from_api(
        integration_db_session,
        row.pdl_id,
        [ReleveAPI(annee=row.annee, mois=row.mois, valeur=1234.5649, nature="B")],
    )

    await integration_db_session.refresh(row)
    assert row.consommation_api == 1234.56
    assert ConsommationPDLResponse.model_validate(row).has_conflict is False


@pytest.mark.asyncio
async def test_zero_reading_is_persisted(integration_db_session, op, audit_mocks):
    """A month at 0 kWh (unoccupied building) is a legitimate reading."""
    pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)

    result = await upsert_from_api(
        integration_db_session,
        pdl.id,
        [ReleveAPI(annee=2025, mois=8, valeur=0.0, nature="B")],
    )

    assert result.created == 1
    assert result.ignored == 0
    rows = await _get_rows(integration_db_session, pdl.id)
    assert len(rows) == 1
    assert rows[0].consommation_api == 0.0
    assert _statut(rows[0]) == ConsommationStatutEnum.api


@pytest.mark.asyncio
async def test_replay_is_idempotent(integration_db_session, op, audit_mocks):
    """AC5: replaying the same reading creates no duplicate row, leaves
    api_updated_at untouched and emits no audit entry."""
    create_mock, update_mock = audit_mocks
    pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
    releves = [ReleveAPI(annee=2025, mois=4, valeur=500.0, nature="E")]

    first = await upsert_from_api(integration_db_session, pdl.id, releves)
    assert first.created == 1
    (row,) = await _get_rows(integration_db_session, pdl.id)
    first_updated_at = row.api_updated_at
    create_mock.reset_mock()
    update_mock.reset_mock()

    replay = await upsert_from_api(integration_db_session, pdl.id, releves)

    assert (replay.created, replay.updated, replay.unchanged) == (0, 0, 1)
    (row,) = await _get_rows(integration_db_session, pdl.id)
    assert row.api_updated_at == first_updated_at
    create_mock.assert_not_awaited()
    update_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_resync_keeps_existing_arbitration(
    integration_db_session, op, audit_mocks
):
    """A new reading on an arbitrated row updates the api_* fields only;
    the arbitration (source_retenue/motif/selection_*) is preserved."""
    selection_at = datetime(2025, 6, 1, tzinfo=UTC)
    pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)
    row = await ConsommationPDLAvecAPIFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        source_retenue="manuelle",
        motif="erreur_compteur",
        selection_user_id=None,
        selection_user_name="Jane Doe",
        selection_at=selection_at,
    )

    result = await upsert_from_api(
        integration_db_session,
        row.pdl_id,
        [ReleveAPI(annee=row.annee, mois=row.mois, valeur=1400.0, nature="B")],
    )

    assert result.updated == 1
    await integration_db_session.refresh(row)
    assert row.consommation_api == 1400.0
    assert row.source_retenue == "manuelle"
    assert row.motif == "erreur_compteur"
    assert row.selection_user_name == "Jane Doe"
    assert row.selection_at == selection_at


@pytest.mark.asyncio
async def test_nature_is_normalized(integration_db_session, op, audit_mocks):
    """Unknown provider nature codes (e.g. SGE 'BRUT') are stored as NULL;
    'B'/'E' are kept as-is."""
    pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)

    await upsert_from_api(
        integration_db_session,
        pdl.id,
        [
            ReleveAPI(annee=2025, mois=1, valeur=100.0, nature="BRUT"),
            ReleveAPI(annee=2025, mois=2, valeur=200.0, nature="E"),
        ],
    )

    rows = {r.mois: r for r in await _get_rows(integration_db_session, pdl.id)}
    assert rows[1].api_nature is None
    assert rows[2].api_nature == "E"
    assert {r.api_provider for r in rows.values()} == {"enedis"}


@pytest.mark.asyncio
async def test_out_of_range_readings_are_ignored(
    integration_db_session, op, audit_mocks
):
    """Readings violating DB checks (annee < 2020, valeur < 0) are skipped
    without aborting the rest of the batch."""
    pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)

    result = await upsert_from_api(
        integration_db_session,
        pdl.id,
        [
            ReleveAPI(annee=2019, mois=12, valeur=100.0),
            ReleveAPI(annee=2025, mois=2, valeur=-1.0),
            ReleveAPI(annee=2025, mois=3, valeur=300.0),
        ],
    )

    assert (result.ignored, result.created) == (2, 1)
    (row,) = await _get_rows(integration_db_session, pdl.id)
    assert (row.annee, row.mois) == (2025, 3)


@pytest.mark.asyncio
async def test_api_updated_at_moves_only_on_change(
    integration_db_session, op, audit_mocks
):
    """api_updated_at advances when the reading changes and stays put on
    an identical replay (covered here through a value change)."""
    pdl = await PDLElectriciteFactory.create(session=integration_db_session, op=op)

    await upsert_from_api(
        integration_db_session, pdl.id, [ReleveAPI(annee=2025, mois=5, valeur=100.0)]
    )
    (row,) = await _get_rows(integration_db_session, pdl.id)
    first_updated_at = row.api_updated_at

    result = await upsert_from_api(
        integration_db_session, pdl.id, [ReleveAPI(annee=2025, mois=5, valeur=250.0)]
    )

    assert result.updated == 1
    await integration_db_session.refresh(row)
    assert row.consommation_api == 250.0
    assert row.api_updated_at >= first_updated_at
    assert row.api_updated_at != first_updated_at


@pytest.mark.asyncio
async def test_unknown_or_off_network_pdl_raises(
    integration_db_session, op, audit_mocks
):
    """The target PDL must exist and be a network type."""
    with pytest.raises(PDLNotFoundError):
        await upsert_from_api(
            integration_db_session, uuid4(), [ReleveAPI(annee=2025, mois=1, valeur=1.0)]
        )

    off_network = await PDLOffNetworkFactory.create(
        session=integration_db_session, op=op
    )
    with pytest.raises(PDLNotNetworkError):
        await upsert_from_api(
            integration_db_session,
            off_network.id,
            [ReleveAPI(annee=2025, mois=1, valeur=1.0)],
        )


@pytest.mark.asyncio
async def test_audit_activity_accepts_system_actor(integration_db_session):
    """audit_activity accepts rows without a user (user_id nullable since
    IS-1581), attributed to the system actor via user_name."""
    entry = AuditActivity(
        user_id=None,
        user_name=SYSTEM_ACTOR_ENEDIS,
        action="CREATE",
        entity_type=ENTITY_CONSOMMATION_PDL,
        entity_id=uuid4(),
        description="Création de la consommation du point de livraison 'mars 2025'",
    )
    integration_db_session.add(entry)
    await integration_db_session.flush()
    assert entry.id is not None
    assert entry.user_id is None


async def _upsert_grdf(session, pdl_id, releves):
    return await upsert_from_api(
        session,
        pdl_id,
        releves,
        provider=ConsentementProviderEnum.grdf,
        system_actor=SYSTEM_ACTOR_GRDF,
    )


@pytest.mark.asyncio
async def test_grdf_reading_is_written_with_its_provider_and_actor(
    integration_db_session, op, audit_mocks
):
    """IS-2053: a GRDF reading lands on a gas PDL with api_provider='grdf'
    and its audit entry is attributed to the GRDF system actor."""
    create_mock, _ = audit_mocks
    pdl = await PDLGazNaturelFactory.create(session=integration_db_session, op=op)

    result = await _upsert_grdf(
        integration_db_session,
        pdl.id,
        [ReleveAPI(annee=2025, mois=9, valeur=45.0, nature="B")],
    )

    assert (result.created, result.updated, result.unchanged) == (1, 0, 0)
    (row,) = await _get_rows(integration_db_session, pdl.id)
    assert row.consommation_api == 45.0
    assert row.api_provider == "grdf"
    assert row.api_nature == "B"
    assert row.consommation is None
    assert _statut(row) == ConsommationStatutEnum.api
    assert create_mock.await_args.kwargs["system_actor"] == SYSTEM_ACTOR_GRDF


@pytest.mark.asyncio
async def test_grdf_reading_never_overwrites_a_manual_entry(
    integration_db_session, op, audit_mocks
):
    """IS-2053: a manual entry differing from the GRDF reading is kept as is
    and the gap shows as the 'conflit' statut."""
    pdl = await PDLGazNaturelFactory.create(session=integration_db_session, op=op)
    row = await ConsommationPDLFactory.create(
        session=integration_db_session, pdl=pdl, pdl_id=pdl.id
    )

    result = await _upsert_grdf(
        integration_db_session,
        pdl.id,
        [ReleveAPI(annee=row.annee, mois=row.mois, valeur=1300.0, nature="E")],
    )

    assert result.updated == 1
    await integration_db_session.refresh(row)
    assert row.consommation == 1234.56
    assert row.cout == 185.50
    assert row.consommation_api == 1300.0
    assert row.api_provider == "grdf"
    assert _statut(row) == ConsommationStatutEnum.conflit


@pytest.mark.asyncio
async def test_grdf_replay_creates_and_modifies_nothing(
    integration_db_session, op, audit_mocks
):
    """IS-2053: replaying the same GRDF readings (backfill run twice) leaves
    every row untouched and emits no audit entry."""
    create_mock, update_mock = audit_mocks
    pdl = await PDLGazNaturelFactory.create(session=integration_db_session, op=op)
    releves = [
        ReleveAPI(annee=2025, mois=9, valeur=45.0, nature="B"),
        ReleveAPI(annee=2025, mois=10, valeur=9262.826, nature="E"),
    ]
    await _upsert_grdf(integration_db_session, pdl.id, releves)
    before = {
        (row.annee, row.mois): row.api_updated_at
        for row in await _get_rows(integration_db_session, pdl.id)
    }
    create_mock.reset_mock()

    replay = await _upsert_grdf(integration_db_session, pdl.id, releves)

    assert (replay.created, replay.updated, replay.unchanged) == (0, 0, 2)
    after = {
        (row.annee, row.mois): row.api_updated_at
        for row in await _get_rows(integration_db_session, pdl.id)
    }
    assert after == before
    create_mock.assert_not_awaited()
    update_mock.assert_not_awaited()
