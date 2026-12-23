"""Integration tests of the GRDF consent proof document (IS-2074)."""

from datetime import UTC, date, datetime, timedelta
import io
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
from pypdf import PdfReader
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database_util import async_insert_and_commit
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.models.consentement_collecte import ConsentementCollecte
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.models.organisme_public import OrganismePublic
from app.models.pdl import DistributionPDL

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLGazNaturelFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


GRDF_URL = f"consentements/collecte?provider={ConsentementProviderEnum.grdf.value}"
#: End of validity picked by the holder.
DATE_FIN = date.today() + timedelta(days=365)
TITULAIRE = {
    "raisonSociale": "Commune Gaz",
    "courriel": "energie@commune-gaz.fr",
    "telephone": "0712345678",
    "dateFin": DATE_FIN.isoformat(),
    "texteConsentementVersion": "grdf-v1",
}


def _preuve_url(consentement_id) -> str:
    return build_api_url(f"consentements/collecte/{consentement_id}/grdf/preuve")


def _pdf_text(pdf: bytes) -> str:
    """Text of the PDF on one line (the layout wraps sentences anywhere),
    without its generation date (footer of each page)."""
    reader = PdfReader(io.BytesIO(pdf))
    lines = "\n".join(page.extract_text() for page in reader.pages).splitlines()
    kept = (line for line in lines if "Document généré le" not in line)
    return " ".join(" ".join(kept).split())


async def _admin_on_new_op(session: AsyncSession, user, op_id: str) -> OrganismePublic:
    op = OrganismePublic(id=op_id, nom=f"Commune {op_id}", type_op=TypeOpEnum.commune)
    await UserRoleFactory.create(
        session=session, organisme_public=op, user=user, role=RoleEnum.admin
    )
    return op


async def _gas_pdl(session: AsyncSession, op, site, pce: str):
    pdl = await PDLGazNaturelFactory.create(
        session=session, op=op, type_energie="gaz_naturel", pdl_identifier=pce
    )
    await async_insert_and_commit(
        session, DistributionPDL(pdl_id=pdl.id, site_id=site.id, percentage=100)
    )
    return pdl


@pytest.mark.asyncio
async def test_proof_pdf_is_frozen_and_lists_meters_added_later(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """GIVEN a GRDF consent granted on an OP with one gas PCE, WHEN the proof
    is downloaded, THEN it is a PDF naming the holder, the PCE and the
    signer; renaming the OP, the PCE and the signer afterwards does not
    change it; a PCE declared to GRDF later is listed with its date."""
    session = integration_db_session
    user = user_token["user"]
    signer = f"{user.prenom} {user.nom}"
    op = await _admin_on_new_op(session, user, "120740001")
    op_id = op.id
    site = await SiteFactory.create(session=session, op=op)
    pdl = await _gas_pdl(session, op, site, "20740000000100")

    with patch("app.services.consentement.defer_declarer_droits_op", AsyncMock()):
        created = await authenticated_async_client.post(
            build_api_url(GRDF_URL),
            json={
                "opId": op_id,
                "dataCollectionAccepted": True,
                "privacyNoticeAcknowledged": True,
                "titulaire": TITULAIRE,
            },
        )
    assert created.status_code == 201, created.text
    consentement_id = created.json()["id"]

    # WHEN the proof is downloaded
    response = await authenticated_async_client.get(_preuve_url(consentement_id))

    # THEN it is the PDF of what was granted
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert (
        response.headers["content-disposition"]
        == f'attachment; filename="consentement-grdf-{consentement_id}.pdf"'
    )
    assert response.content.startswith(b"%PDF")
    text = _pdf_text(response.content)
    assert "Commune Gaz" in text
    assert "20740000000100" in text
    assert signer in text
    assert "grdf-v1" in text
    assert f"Date de fin du consentement : {DATE_FIN:%d/%m/%Y}" in text

    # WHEN the OP, the PCE and the signer change after the signature
    op.nom = "Commune renommée"
    pdl.pdl_identifier = "20740000000199"
    user.nom = "Renommé"
    await session.commit()

    # THEN the proof is unchanged
    response = await authenticated_async_client.get(_preuve_url(consentement_id))
    assert response.status_code == 200, response.text
    assert _pdf_text(response.content) == text

    # WHEN a PCE is created and declared to GRDF under the same consent
    added = await _gas_pdl(session, op, site, "20740000000200")
    await async_insert_and_commit(
        session,
        GrdfDroitAcces(
            pdl_id=added.id,
            consentement_id=consentement_id,
            id_droit_acces="34ed04b3-1371-4418-93fe-0467760c7919",
            etat="a_valider",
            code_postal="74000",
            declared_at=datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
        ),
    )

    # THEN it is listed apart, with its declaration date
    response = await authenticated_async_client.get(_preuve_url(consentement_id))
    assert response.status_code == 200, response.text
    assert "20740000000200 / CP : 74000 – déclaré le 20/11/2026" in _pdf_text(
        response.content
    )


@pytest.mark.asyncio
async def test_enedis_consent_has_no_proof_document(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
    user_token: dict,
):
    """An Enedis consent has no frozen proof: 404."""
    op = await _admin_on_new_op(integration_db_session, user_token["user"], "120740002")

    created = await authenticated_async_client.post(
        build_api_url("consentements/collecte?provider=enedis"),
        json={
            "opId": op.id,
            "dataCollectionAccepted": True,
            "privacyNoticeAcknowledged": True,
        },
    )
    assert created.status_code == 201, created.text

    response = await authenticated_async_client.get(_preuve_url(created.json()["id"]))

    assert response.status_code == 404, response.text
    assert response.json()["name"] == "ConsentementPreuveNotFoundError"


@pytest.mark.asyncio
async def test_proof_of_another_op_is_hidden(
    authenticated_async_client: AsyncClient,
    integration_db_session: AsyncSession,
):
    """A user without a role on the OP of the consent gets a 404."""
    session = integration_db_session
    op = await OrganismePublicFactory.create(session=session)
    consent = await async_insert_and_commit(
        session,
        ConsentementCollecte(
            op_id=op.id,
            provider=ConsentementProviderEnum.grdf.value,
            status=ConsentementCollecteStatutEnum.active.value,
            preuve={"texte_consentement_version": "grdf-v1"},
        ),
    )
    consent_id = (
        await session.execute(
            select(ConsentementCollecte.id).where(ConsentementCollecte.id == consent.id)
        )
    ).scalar_one()

    response = await authenticated_async_client.get(_preuve_url(consent_id))

    assert response.status_code == 404, response.text
    assert response.json()["name"] != "ConsentementPreuveNotFoundError"
