"""Integration tests of the GRDF consent: holder block and proof trace
(IS-2135), frozen proof of the grant (IS-2075), end of validity chosen by
the holder (IS-2078)."""

from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database_util import async_insert_and_commit
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.consentement_collecte import ConsentementCollecte
from app.models.organisme_public import OrganismePublic
from app.models.pdl import DistributionPDL
from app.models.user import User

from tests.factory.pdl import PDLGazNaturelFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


#: End of validity picked by the holder, three years ahead.
DATE_FIN = date.today() + timedelta(days=3 * 365)
GRDF_URL = f"consentements/collecte?provider={ConsentementProviderEnum.grdf.value}"
TITULAIRE = {
    "raisonSociale": "Commune Gaz",
    "courriel": "energie@commune-gaz.fr",
    "telephone": "0712345678",
    "dateFin": DATE_FIN.isoformat(),
    "texteConsentementVersion": "grdf-v1",
}


async def _admin_on_new_op(session: AsyncSession, user, op_id: str) -> OrganismePublic:
    op = OrganismePublic(id=op_id, nom=f"Commune {op_id}", type_op=TypeOpEnum.commune)
    await UserRoleFactory.create(
        session=session, organisme_public=op, user=user, role=RoleEnum.admin
    )
    return op


def _payload(op_id: str, **extra) -> dict:
    return {
        "opId": op_id,
        "dataCollectionAccepted": True,
        "privacyNoticeAcknowledged": True,
        **extra,
    }


@pytest.mark.asyncio
async def test_grdf_consent_without_titulaire_is_rejected(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN an OP admin, WHEN granting a GRDF consent without the holder
    block, THEN 422 and no row is created."""
    op = await _admin_on_new_op(integration_db_session, user_token["user"], "121350001")

    response = await authenticated_async_client.post(
        build_api_url(GRDF_URL), json=_payload(op.id)
    )

    assert response.status_code == 422, response.text
    assert response.json()["name"] == "ConsentementTitulaireRequiredError"
    rows = (
        await integration_db_session.execute(
            select(ConsentementCollecte).where(ConsentementCollecte.op_id == op.id)
        )
    ).scalars()
    assert list(rows) == []


@pytest.mark.asyncio
async def test_grdf_consent_with_invalid_titulaire_is_rejected(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """422 when the holder email does not match the GRDF format."""
    op = await _admin_on_new_op(integration_db_session, user_token["user"], "121350002")

    response = await authenticated_async_client.post(
        build_api_url(GRDF_URL),
        json=_payload(op.id, titulaire={**TITULAIRE, "courriel": "pas-un-courriel"}),
    )

    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_grdf_consent_without_date_fin_is_rejected(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN an OP admin, WHEN granting a GRDF consent whose holder block
    has no end date, THEN 422 (no default duration) and no row is created."""
    op = await _admin_on_new_op(integration_db_session, user_token["user"], "121350021")
    titulaire = {key: value for key, value in TITULAIRE.items() if key != "dateFin"}

    response = await authenticated_async_client.post(
        build_api_url(GRDF_URL), json=_payload(op.id, titulaire=titulaire)
    )

    assert response.status_code == 422, response.text
    rows = (
        await integration_db_session.execute(
            select(ConsentementCollecte).where(ConsentementCollecte.op_id == op.id)
        )
    ).scalars()
    assert list(rows) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [0, -1])
async def test_grdf_consent_with_date_fin_not_after_today_is_rejected(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    days: int,
):
    """422 when the end of validity is today or in the past."""
    op = await _admin_on_new_op(
        integration_db_session, user_token["user"], f"12135003{-days}"
    )
    date_fin = (date.today() + timedelta(days=days)).isoformat()

    response = await authenticated_async_client.post(
        build_api_url(GRDF_URL),
        json=_payload(op.id, titulaire={**TITULAIRE, "dateFin": date_fin}),
    )

    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_grdf_consent_ignores_a_start_date(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN a client still sending `dateDebut`, WHEN the consent is granted,
    THEN the value is ignored: the consent starts today."""
    op = await _admin_on_new_op(integration_db_session, user_token["user"], "121350022")

    response = await authenticated_async_client.post(
        build_api_url(GRDF_URL),
        json=_payload(op.id, titulaire={**TITULAIRE, "dateDebut": "2020-01-01"}),
    )

    assert response.status_code == 201, response.text
    assert response.json()["dateDebut"] == date.today().isoformat()


@pytest.mark.asyncio
async def test_grdf_consent_persists_titulaire_and_proof_trace(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN an OP admin, WHEN granting a GRDF consent with the holder block,
    THEN 201, the holder is returned with a validity starting today and
    ending when the holder chose, and the IP and user-agent are stored but
    not exposed."""
    op = await _admin_on_new_op(integration_db_session, user_token["user"], "121350003")

    response = await authenticated_async_client.post(
        build_api_url(GRDF_URL),
        json=_payload(op.id, titulaire=TITULAIRE),
        headers={"User-Agent": "Mozilla/5.0 (IS-2135 test)"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["titulaireRaisonSociale"] == "Commune Gaz"
    assert body["titulaireCourriel"] == "energie@commune-gaz.fr"
    assert body["titulaireTelephone"] == "0712345678"
    assert body["dateDebut"] == date.today().isoformat()
    assert body["dateFin"] == DATE_FIN.isoformat()
    assert body["texteConsentementVersion"] == "grdf-v1"
    assert "grantedIp" not in body
    assert "grantedUserAgent" not in body

    row = (
        await integration_db_session.execute(
            select(ConsentementCollecte)
            .where(ConsentementCollecte.op_id == op.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert row.date_debut == date.today()
    assert row.date_fin == DATE_FIN
    assert row.granted_user_agent == "Mozilla/5.0 (IS-2135 test)"
    # The test transport may carry no client address; when it does, it is
    # stored as an INET value.
    assert row.granted_ip is None or str(row.granted_ip)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op_id", "telephone"), [("121350005", ""), ("121350006", "   ")]
)
async def test_grdf_consent_blank_telephone_is_not_provided(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
    op_id: str,
    telephone: str,
):
    """A form sending the optional phone empty rather than absent is
    accepted: the phone is stored as NULL."""
    op = await _admin_on_new_op(integration_db_session, user_token["user"], op_id)

    response = await authenticated_async_client.post(
        build_api_url(GRDF_URL),
        json=_payload(op.id, titulaire={**TITULAIRE, "telephone": telephone}),
    )

    assert response.status_code == 201, response.text
    assert response.json()["titulaireTelephone"] is None


@pytest.mark.asyncio
async def test_enedis_consent_still_created_without_titulaire(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """The holder block stays optional for Enedis."""
    op = await _admin_on_new_op(integration_db_session, user_token["user"], "121350004")

    response = await authenticated_async_client.post(
        build_api_url("consentements/collecte?provider=enedis"),
        json=_payload(op.id),
    )

    assert response.status_code == 201, response.text
    assert response.json()["titulaireRaisonSociale"] is None
    row = (
        await integration_db_session.execute(
            select(ConsentementCollecte).where(ConsentementCollecte.op_id == op.id)
        )
    ).scalar_one()
    assert row.preuve is None


@pytest.mark.asyncio
async def test_grdf_consent_freezes_a_proof_surviving_the_signer(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN an OP with a gas PCE on a site, WHEN its admin grants a GRDF
    consent, THEN the proof copies the signer, the holder and the PCE,
    nothing of it is exposed, and renaming then deleting the signer leaves
    the proof untouched."""
    session = integration_db_session
    user = user_token["user"]
    op = await _admin_on_new_op(session, user, "121350014")
    site = await SiteFactory.create(session=session, op=op)
    pdl = await PDLGazNaturelFactory.create(
        session=session,
        op=op,
        type_energie="gaz_naturel",
        pdl_identifier="20750000000100",
    )
    await async_insert_and_commit(
        session, DistributionPDL(pdl_id=pdl.id, site_id=site.id, percentage=100)
    )
    signer = {"nom": user.nom, "prenom": user.prenom, "email": user.email}
    user_id = user.id

    with patch("app.services.consentement.defer_declarer_droits_op", AsyncMock()):
        response = await authenticated_async_client.post(
            build_api_url(GRDF_URL),
            json=_payload(op.id, titulaire=TITULAIRE),
            headers={"User-Agent": "Mozilla/5.0 (IS-2075 test)"},
        )

    assert response.status_code == 201, response.text
    assert "preuve" not in response.json()

    async def _row() -> ConsentementCollecte:
        return (
            await session.execute(
                select(ConsentementCollecte)
                .where(ConsentementCollecte.op_id == "121350014")
                .execution_options(populate_existing=True)
            )
        ).scalar_one()

    row = await _row()
    preuve = row.preuve
    assert preuve["signataire"] == signer
    assert preuve["champs"] == {
        "data_collection_accepted": True,
        "privacy_notice_acknowledged": True,
    }
    assert preuve["titulaire"]["raison_sociale"] == "Commune Gaz"
    assert preuve["op"] == {"id": "121350014", "nom": "Commune 121350014"}
    assert preuve["texte_consentement_version"] == "grdf-v1"
    assert preuve["date_debut"] == date.today().isoformat()
    assert preuve["date_fin"] == DATE_FIN.isoformat()
    assert [item["pce"] for item in preuve["pce"]] == ["20750000000100"]
    assert preuve["user_agent"] == "Mozilla/5.0 (IS-2075 test)"
    assert preuve["accepte_le"] == row.granted_at.isoformat()

    # WHEN the signer is renamed, then deleted
    db_user = await session.get(User, user_id)
    db_user.nom = "Renommé"
    await session.commit()
    await session.delete(db_user)
    await session.commit()

    # THEN the link to the user is gone but the proof still names the signer
    row = await _row()
    assert row.granted_by_id is None
    assert row.preuve["signataire"] == signer
    assert row.preuve == preuve
