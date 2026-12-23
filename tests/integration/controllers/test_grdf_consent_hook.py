"""Integration tests of the GRDF access rights lifecycle, against the ADICT mock
(IS-2136): consent -> one right per gas PDL -> tacit activation -> revocation.

The worker is not running in the tests: the deferred jobs are patched at the
hook and the service functions the tasks call are run directly with a
mock-backed client.
"""

from datetime import date, timedelta
from unittest.mock import AsyncMock, patch
import uuid

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.grdf import (
    GRDF_CODE_DROIT_EXISTANT,
    GRDF_DECLARATION_CONFLIT_MAX_TENTATIVES,
    GRDF_DROIT_ECHU_GRACE_DAYS,
)
from app.core.settings import get_grdf_adict_settings
from app.db.database_util import async_insert_and_commit
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.grdf_droit_acces_etat import GrdfDroitAccesEtatEnum
from app.enums.role import RoleEnum
from app.integrations.grdf.factory import get_grdf_adict_client, get_token_provider
from app.integrations.grdf.model import DroitAcces
from app.models.consentement_collecte import ConsentementCollecte
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.models.pdl import DistributionPDL
from app.services import grdf_droit_acces as service
from app.services.consentement import list_consentements

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLGazNaturelFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


TITULAIRE = {
    "raisonSociale": "Commune Gaz",
    "courriel": "energie@commune-gaz.fr",
    "dateFin": (date.today() + timedelta(days=365)).isoformat(),
    "texteConsentementVersion": "grdf-v1",
}


@pytest.fixture
def grdf_mock(monkeypatch):
    """Serve every ADICT call from the stateful mock."""
    monkeypatch.setenv("GRDF_ADICT_MOCK_ENABLED", "true")
    monkeypatch.setenv("GRDF_ADICT_SYNC_ENABLED", "true")
    get_grdf_adict_settings.cache_clear()
    get_token_provider.cache_clear()
    yield
    get_grdf_adict_settings.cache_clear()
    get_token_provider.cache_clear()


async def _gas_op(session: AsyncSession, user, *, with_postal_code: int = 2):
    """An OP the user administers, with ``with_postal_code`` gas PDLs split on
    a site (BAN address 75001), one gas PDL without site and one electricity
    PDL."""
    op = await OrganismePublicFactory.create(session=session)
    await UserRoleFactory.create(
        session=session, organisme_public=op, user=user, role=RoleEnum.admin
    )
    site = await SiteFactory.create(session=session, op=op)
    gaz = []
    for index in range(with_postal_code):
        pdl = await PDLGazNaturelFactory.create(
            session=session,
            op=op,
            type_energie="gaz_naturel",
            pdl_identifier=f"2136000000{index:02d}00",
        )
        await async_insert_and_commit(
            session,
            DistributionPDL(pdl_id=pdl.id, site_id=site.id, percentage=100),
        )
        gaz.append(pdl)
    sans_site = await PDLGazNaturelFactory.create(
        session=session,
        op=op,
        type_energie="gaz_naturel",
        pdl_identifier="21369999999900",
    )
    elec = await PDLElectriciteFactory.create(
        session=session, op=op, pdl_identifier="21368888888800"
    )
    return op, gaz, sans_site, elec


async def _grant_grdf(client: AsyncClient, op_id: str) -> dict:
    with patch(
        "app.services.consentement.defer_declarer_droits_op", AsyncMock()
    ) as defer_mock:
        response = await client.post(
            build_api_url("consentements/collecte?provider=grdf"),
            json={
                "opId": op_id,
                "dataCollectionAccepted": True,
                "privacyNoticeAcknowledged": True,
                "titulaire": TITULAIRE,
            },
        )
    assert response.status_code == 201, response.text
    defer_mock.assert_awaited_once_with(op_id)
    return response.json()


async def _droits(session: AsyncSession, pdl_ids) -> list[GrdfDroitAcces]:
    rows = await session.execute(
        select(GrdfDroitAcces)
        .where(GrdfDroitAcces.pdl_id.in_(pdl_ids))
        .execution_options(populate_existing=True)
    )
    return list(rows.scalars())


@pytest.mark.asyncio
async def test_grdf_rights_lifecycle_with_mock(
    grdf_mock,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN an OP with 2 gas PCE on a site, 1 gas PCE without site and an
    electricity PDL, WHEN a GRDF consent is granted and its jobs run,
    THEN 2 rights are A valider, the PCE without postal code is traced, the
    sync turns them Active and the consent revocation turns them Révoquée."""
    session = integration_db_session
    op, gaz, sans_site, elec = await _gas_op(session, user_token["user"])
    # A PCE counted in m3: GRDF readings are kWh, it is never collected.
    en_m3 = await PDLGazNaturelFactory.create(
        session=session,
        op=op,
        type_energie="gaz_naturel",
        pdl_identifier="21367777777700",
        unit="m3",
    )
    consent = await _grant_grdf(authenticated_async_client, op.id)

    # The OP fan-out only targets the GRDF PCE of the OP.
    assert set(await service.list_grdf_pdl_ids(session, op.id)) == {
        *(p.id for p in gaz),
        sans_site.id,
    }

    async with get_grdf_adict_client() as client:
        for pdl in [*gaz, sans_site]:
            await service.declarer_droit_pdl(session, client, pdl.id)
        # A second run is a no-op: one live right per PDL.
        assert (await service.declarer_droit_pdl(session, client, gaz[0].id)) == {
            "status": "skipped_already_declared"
        }
        assert (await service.declarer_droit_pdl(session, client, en_m3.id)) == {
            "status": "skipped_unit_not_kwh"
        }

    droits = await _droits(session, [p.id for p in gaz])
    assert len(droits) == 2
    assert {d.etat for d in droits} == {GrdfDroitAccesEtatEnum.a_valider.value}
    assert all(d.code_postal == "75001" for d in droits)
    assert len({d.id_droit_acces for d in droits}) == 2
    assert all(str(d.consentement_id) == consent["id"] for d in droits)

    (sans_cp,) = await _droits(session, [sans_site.id])
    assert sans_cp.etat is None
    assert sans_cp.last_message == service.MESSAGE_CODE_POSTAL_INTROUVABLE

    # Tacit activation picked up by the daily sync.
    async with get_grdf_adict_client() as client:
        result = await service.sync_droits_acces(session, client)
    assert result["matched"] == 2
    assert result["transitions"] == 2
    droits = await _droits(session, [p.id for p in gaz])
    assert {d.etat for d in droits} == {GrdfDroitAccesEtatEnum.active.value}

    # The admin listing summarizes the rights of the GRDF consent.
    (item,) = [
        i
        for i in await list_consentements(session, op_id=op.id)
        if str(i.id) == consent["id"]
    ]
    assert item.grdf_droits_resume.par_etat == {
        GrdfDroitAccesEtatEnum.active.value: 2,
        service.CLE_NON_DECLARE: 1,
    }

    # The PDL endpoint exposes the live right.
    response = await authenticated_async_client.get(
        build_api_url(f"pdls/{gaz[0].id}/grdf/droit-acces")
    )
    assert response.status_code == 200, response.text
    assert response.json()["etat"] == "active"

    # Consent revocation -> GRDF revocation job -> Révoquée.
    with patch(
        "app.services.consentement.defer_revoquer_droits_consentement", AsyncMock()
    ) as defer_revoke:
        response = await authenticated_async_client.post(
            build_api_url(f"consentements/collecte/{consent['id']}/revoke"),
            json={"revokeRequestedById": str(user_token["user"].id)},
        )
    assert response.status_code == 200, response.text
    defer_revoke.assert_awaited_once()
    async with get_grdf_adict_client() as client:
        result = await service.revoquer_droits_consentement(
            session, client, defer_revoke.await_args.args[0]
        )
    assert result["revoked"] == 2
    droits = await _droits(session, [p.id for p in gaz])
    assert {d.etat for d in droits} == {GrdfDroitAccesEtatEnum.revoquee.value}

    # The next sync keeps them revoked (GRDF agrees) and never re-declares.
    async with get_grdf_adict_client() as client:
        await service.sync_droits_acces(session, client)
    droits = await _droits(session, [p.id for p in gaz])
    assert {d.etat for d in droits} == {GrdfDroitAccesEtatEnum.revoquee.value}
    assert elec.id not in {d.pdl_id for d in droits}


@pytest.mark.asyncio
async def test_already_existing_right_is_stored_without_retry(
    grdf_mock,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """A 409 « droit déjà existant » (mock suffix 59) is stored with GRDF's
    code and message, the job does not fail."""
    session = integration_db_session
    op, _, _, _ = await _gas_op(session, user_token["user"], with_postal_code=0)
    site = await SiteFactory.create(session=session, op=op)
    pdl = await PDLGazNaturelFactory.create(
        session=session,
        op=op,
        type_energie="gaz_naturel",
        pdl_identifier="21360000000059",
    )
    await async_insert_and_commit(
        session, DistributionPDL(pdl_id=pdl.id, site_id=site.id, percentage=100)
    )
    await _grant_grdf(authenticated_async_client, op.id)

    async with get_grdf_adict_client() as client:
        result = await service.declarer_droit_pdl(session, client, pdl.id)

    assert result == {"status": "failed_refused", "code": "1000000003"}
    (droit,) = await _droits(session, [pdl.id])
    assert droit.etat is None
    assert droit.last_code_statut == "1000000003"
    assert droit.last_message


@pytest.mark.asyncio
async def test_pdl_endpoints(
    grdf_mock,
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GET 404 before any declaration, 400 on an electricity PDL; POST 409
    without GRDF consent, 202 with one."""
    session = integration_db_session
    op, gaz, _, elec = await _gas_op(session, user_token["user"], with_postal_code=1)
    url = build_api_url(f"pdls/{gaz[0].id}/grdf/droit-acces")

    assert (await authenticated_async_client.get(url)).status_code == 404
    response = await authenticated_async_client.get(
        build_api_url(f"pdls/{elec.id}/grdf/droit-acces")
    )
    assert response.status_code == 400

    response = await authenticated_async_client.post(url)
    assert response.status_code == 409, response.text

    # A gas PDL counted in m3 cannot be declared to GRDF
    en_m3 = await PDLGazNaturelFactory.create(
        session=session,
        op=op,
        type_energie="gaz_naturel",
        pdl_identifier="21367777777700",
        unit="m3",
    )
    response = await authenticated_async_client.post(
        build_api_url(f"pdls/{en_m3.id}/grdf/droit-acces")
    )
    assert response.status_code == 400, response.text

    await _grant_grdf(authenticated_async_client, op.id)
    with patch(
        "app.services.grdf_droit_acces.defer_declarer_droit_pdl",
        AsyncMock(return_value=True),
    ) as defer_mock:
        response = await authenticated_async_client.post(url)
    assert response.status_code == 202, response.text
    assert response.json() == {"pdlId": str(gaz[0].id), "queued": True}
    defer_mock.assert_awaited_once_with(gaz[0].id)


@pytest.mark.asyncio
async def test_second_live_right_is_refused_by_the_index(
    integration_db_session: AsyncSession,
):
    """The partial unique index allows one non-terminal right per PDL, any
    number of terminal ones."""
    session = integration_db_session
    op = await OrganismePublicFactory.create(session=session)
    pdl = await PDLGazNaturelFactory.create(
        session=session,
        op=op,
        type_energie="gaz_naturel",
        pdl_identifier="21360000000077",
    )
    consent = await async_insert_and_commit(
        session,
        ConsentementCollecte(
            op_id=op.id,
            provider=ConsentementProviderEnum.grdf.value,
            status=ConsentementCollecteStatutEnum.active.value,
            date_fin=date.today() + timedelta(days=365),
        ),
    )
    for etat in (None, "revoquee", "refusee", "a_valider"):
        await async_insert_and_commit(
            session,
            GrdfDroitAcces(pdl_id=pdl.id, consentement_id=consent.id, etat=etat),
        )

    session.add(
        GrdfDroitAcces(pdl_id=pdl.id, consentement_id=consent.id, etat="active")
    )
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


# -- renewal of an expired consent (IS-2257) ---------------------------------


async def _consent(
    session: AsyncSession, op_id: str, *, actif: bool = True
) -> ConsentementCollecte:
    """A GRDF consent of the OP: usable for a year, or expired yesterday."""
    statut = (
        ConsentementCollecteStatutEnum.active
        if actif
        else ConsentementCollecteStatutEnum.expired
    )
    return await async_insert_and_commit(
        session,
        ConsentementCollecte(
            op_id=op_id,
            provider=ConsentementProviderEnum.grdf.value,
            status=statut.value,
            titulaire_raison_sociale="Commune Gaz",
            titulaire_courriel="energie@commune-gaz.fr",
            date_fin=date.today() + timedelta(days=365 if actif else -1),
        ),
    )


async def _droit(session: AsyncSession, pdl_id, consentement_id, **values):
    return await async_insert_and_commit(
        session,
        GrdfDroitAcces(pdl_id=pdl_id, consentement_id=consentement_id, **values),
    )


async def _sync(
    session: AsyncSession, pdl_ids, *, grdf=(), queued: bool = True
) -> tuple[dict, list]:
    """Run the daily sync against the rights ``grdf`` lists; its result and
    which of ``pdl_ids`` it asked to declare."""
    client = AsyncMock()
    client.lister_droits_acces.return_value = list(grdf)
    defer = AsyncMock(return_value=queued)
    with (
        patch("app.services.grdf_droit_acces.defer_declarer_droit_pdl", defer),
        patch("app.services.grdf_droit_acces.defer_preuves_check", AsyncMock()),
    ):
        result = await service.sync_droits_acces(session, client)
    demandes = [call.args[0] for call in defer.await_args_list]
    return result, [pdl_id for pdl_id in demandes if pdl_id in pdl_ids]


async def _one_gas_pdl(session: AsyncSession, user) -> tuple[str, uuid.UUID]:
    op, gaz, _, _ = await _gas_op(session, user, with_postal_code=1)
    return op.id, gaz[0].id


@pytest.mark.asyncio
async def test_renewal_is_declared_when_granted_before_the_sync(
    grdf_mock, integration_db_session: AsyncSession, user_token: dict
):
    """GIVEN an expired consent whose right is still live in IPPER and a new
    consent already granted (its declaration skipped the PDL)
    WHEN the sync closes the former right and the declaration runs
    THEN the PDL holds one live right, under the new consent."""
    session = integration_db_session
    op_id, pdl_id = await _one_gas_pdl(session, user_token["user"])
    ancien_id = (await _consent(session, op_id, actif=False)).id
    await _droit(
        session,
        pdl_id,
        ancien_id,
        etat="active",
        id_droit_acces="droit-echu",
        date_fin=date.today() - timedelta(days=1),
    )
    nouveau_id = (await _consent(session, op_id)).id
    async with get_grdf_adict_client() as client:
        assert (await service.declarer_droit_pdl(session, client, pdl_id)) == {
            "status": "skipped_other_consent"
        }

    _, demandes = await _sync(session, [pdl_id])
    assert demandes == [pdl_id]
    async with get_grdf_adict_client() as client:
        result = await service.declarer_droit_pdl(session, client, pdl_id)

    assert result["status"] == "declared"
    droits = {d.consentement_id: d.etat for d in await _droits(session, [pdl_id])}
    assert droits == {ancien_id: "obsolete", nouveau_id: "a_valider"}


@pytest.mark.asyncio
async def test_lost_declaration_is_caught_up_by_the_next_sync(
    grdf_mock, integration_db_session: AsyncSession, user_token: dict
):
    """GIVEN a right closed and a new consent granted, but a declaration that
    never reached the queue (renewal granted after the sync included)
    WHEN the sync runs again
    THEN the PDL is asked again until a declaration has been tried."""
    session = integration_db_session
    op_id, pdl_id = await _one_gas_pdl(session, user_token["user"])
    ancien_id = (await _consent(session, op_id, actif=False)).id
    await _droit(session, pdl_id, ancien_id, etat="obsolete")
    # Without an active consent nothing is asked.
    assert (await _sync(session, [pdl_id]))[1] == []
    nouveau_id = (await _consent(session, op_id)).id

    _, demandes = await _sync(session, [pdl_id], queued=False)
    assert demandes == [pdl_id]
    _, demandes = await _sync(session, [pdl_id])
    assert demandes == [pdl_id]

    await _droit(session, pdl_id, nouveau_id, etat="a_valider", id_droit_acces="new")
    assert (await _sync(session, [pdl_id]))[1] == []


@pytest.mark.asyncio
async def test_conflict_after_a_renewal_is_tried_again_a_bounded_number_of_times(
    grdf_mock, integration_db_session: AsyncSession, user_token: dict
):
    """GIVEN GRDF answering 409 « droit déjà existant » under the new consent
    WHEN the sync runs
    THEN the PDL is asked again, up to the maximum number of attempts."""
    session = integration_db_session
    op_id, pdl_id = await _one_gas_pdl(session, user_token["user"])
    ancien_id = (await _consent(session, op_id, actif=False)).id
    await _droit(session, pdl_id, ancien_id, etat="obsolete")
    nouveau_id = (await _consent(session, op_id)).id

    for _ in range(GRDF_DECLARATION_CONFLIT_MAX_TENTATIVES - 1):
        await _droit(
            session, pdl_id, nouveau_id, last_code_statut=GRDF_CODE_DROIT_EXISTANT
        )
        assert (await _sync(session, [pdl_id]))[1] == [pdl_id]

    await _droit(session, pdl_id, nouveau_id, last_code_statut=GRDF_CODE_DROIT_EXISTANT)
    assert (await _sync(session, [pdl_id]))[1] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tentative", "ancien_droit"),
    [
        ({"etat": "refusee"}, True),
        ({"etat": "revoquee", "source_revocation": "eConso"}, True),
        ({"etat": "obsolete"}, True),
        ({"last_code_statut": "1000000005"}, True),
        ({"last_message": service.MESSAGE_CODE_POSTAL_INTROUVABLE}, True),
        # GRDF holds a right IPPER never had: not a renewal.
        ({"last_code_statut": GRDF_CODE_DROIT_EXISTANT}, False),
    ],
)
async def test_definitive_outcome_under_the_active_consent_is_not_tried_again(
    grdf_mock,
    integration_db_session: AsyncSession,
    user_token: dict,
    tentative: dict,
    ancien_droit: bool,
):
    """A right the holder refused or revoked, or a declaration GRDF refused
    for good, under the current consent waits for a user to ask again."""
    session = integration_db_session
    op_id, pdl_id = await _one_gas_pdl(session, user_token["user"])
    if ancien_droit:
        ancien_id = (await _consent(session, op_id, actif=False)).id
        await _droit(session, pdl_id, ancien_id, etat="obsolete")
    nouveau_id = (await _consent(session, op_id)).id
    await _droit(session, pdl_id, nouveau_id, **tentative)
    # A later conflict (manual retry) does not reopen it either.
    if "etat" in tentative:
        await _droit(
            session, pdl_id, nouveau_id, last_code_statut=GRDF_CODE_DROIT_EXISTANT
        )

    assert (await _sync(session, [pdl_id]))[1] == []


@pytest.mark.asyncio
async def test_catch_up_only_targets_the_pdls_grdf_can_collect(
    grdf_mock, integration_db_session: AsyncSession, user_token: dict
):
    """Electricity PDLs and gas PDLs counted in m3 are never asked."""
    session = integration_db_session
    op, gaz, sans_site, elec = await _gas_op(session, user_token["user"])
    op_id, attendus = op.id, {gaz[0].id, gaz[1].id, sans_site.id}
    en_m3 = await PDLGazNaturelFactory.create(
        session=session,
        op=op,
        type_energie="gaz_naturel",
        pdl_identifier="21367777777700",
        unit="m3",
    )
    pdl_ids = [*attendus, elec.id, en_m3.id]
    await _consent(session, op_id)

    _, demandes = await _sync(session, pdl_ids)

    assert len(demandes) == len(attendus)
    assert set(demandes) == attendus


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("jours", "etat"),
    [
        (GRDF_DROIT_ECHU_GRACE_DAYS, "active"),
        (GRDF_DROIT_ECHU_GRACE_DAYS + 1, "obsolete"),
    ],
)
async def test_ended_right_still_listed_as_active_is_closed_after_the_grace(
    grdf_mock,
    integration_db_session: AsyncSession,
    user_token: dict,
    jours: int,
    etat: str,
):
    """GRDF listing as Active a right already over is trusted for the grace
    period, then the right is closed and the PDL declared again."""
    session = integration_db_session
    op_id, pdl_id = await _one_gas_pdl(session, user_token["user"])
    date_fin = date.today() - timedelta(days=jours)
    ancien_id = (await _consent(session, op_id, actif=False)).id
    await _droit(
        session,
        pdl_id,
        ancien_id,
        etat="active",
        id_droit_acces="droit-liste",
        date_fin=date_fin,
    )
    await _consent(session, op_id)
    grdf = DroitAcces(
        id_droit_acces="droit-liste",
        id_pce="21360000000000",
        etat_droit_acces="Active",
        date_fin_droit_acces=date_fin,
    )

    _, demandes = await _sync(session, [pdl_id], grdf=[grdf])

    (droit,) = await _droits(session, [pdl_id])
    assert droit.etat == etat
    assert demandes == ([pdl_id] if etat == "obsolete" else [])
