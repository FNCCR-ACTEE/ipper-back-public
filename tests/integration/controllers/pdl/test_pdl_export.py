"""Integration tests of ``GET /pdls/export`` (IS-2229)."""

from datetime import datetime
from io import BytesIO
import re

from openpyxl import load_workbook
import pytest

from app.constants.pdl_export import EXPORT_HEADERS
from app.enums.role import RoleEnum
from app.models import ArmoireEclairage, OrganismePublic

from tests.factory.adresse import AdresseFactory
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLEauFactory, PDLElectriciteFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


URL = build_api_url("pdls/export")
ELEC, ECLAIRAGE, EAU = "01234567890123", "98765432109876", "EAU-1"


def _read_rows(response) -> list[dict]:
    assert response.status_code == 200, response.content
    ws = load_workbook(BytesIO(response.content))["PDL"]
    headers, *rows = ws.iter_rows(values_only=True)
    assert list(headers) == EXPORT_HEADERS
    return [dict(zip(headers, row, strict=True)) for row in rows]


@pytest.fixture
async def op(integration_db_session):
    return await OrganismePublicFactory.create(
        session=integration_db_session, nom="Saint-Étienne"
    )


@pytest.fixture
async def reader(op, integration_db_session, new_user):
    """Lowest role of the OP: the export is open to every user of the OP."""
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=new_user,
        role=RoleEnum.reader,
    )


@pytest.fixture
async def pdls(op, integration_db_session):
    """A two-site electricity PDL, a public lighting PDL and a water meter, plus
    a PDL of another OP."""
    session = integration_db_session
    elec = await PDLElectriciteFactory.create(
        session=session, op=op, pdl_identifier=ELEC, custom_identifier=None
    )
    for nom, percentage in (("Mairie", 60), ("École", 40)):
        site = await SiteFactory.create(session=session, op_id=op.id, nom=nom)
        await DistributionPDLSitesFactory.create(
            session=session, pdl=elec, site=site, percentage=percentage
        )
    await ConsommationPDLFactory.create(session=session, pdl=elec, annee=2026, mois=3)

    adresse = await AdresseFactory.create(
        session=session, numero=12, nom_voie="rue de Fontenay"
    )
    armoire = ArmoireEclairage(
        op_id=op.id,
        nom="=1+1",
        adresse_principale_id=adresse.cle_interop_ban,
    )
    session.add(armoire)
    await session.flush()
    await PDLElectriciteFactory.create(
        session=session,
        op=op,
        pdl_identifier=ECLAIRAGE,
        custom_identifier="EP 1",
        type_rattachement="armoire_eclairage",
        armoire_id=armoire.id,
    )
    await PDLEauFactory.create(
        session=session, op=op, pdl_identifier=EAU, custom_identifier="Piscine"
    )

    other_op = await OrganismePublicFactory.create(session=session)
    await PDLElectriciteFactory.create(
        session=session, op=other_op, pdl_identifier="11111111111111"
    )
    return {"other_op_id": other_op.id}


@pytest.mark.usefixtures("reader", "pdls")
class TestExportPdls:
    async def test_full_export(self, op, authenticated_async_client):
        """GIVEN a reader of an OP with three PDLs
        WHEN the export is requested without filter
        THEN the file holds one row per PDL of the OP, with typed and escaped
        values, under the expected name
        """
        response = await authenticated_async_client.get(URL, params={"opId": op.id})

        rows = _read_rows(response)
        assert [list(row.values()) for row in rows] == [
            ["Eau", EAU, "Piscine", "Sites & bâtiments", "Manquant", None, "Manquant"],
            [
                "Électricité",
                ELEC,
                "Manquant",
                "Sites & bâtiments",
                "Mairie (60 %) ; École (40 %)",
                None,
                datetime(2026, 3, 1),
            ],
            [
                "Électricité",
                ECLAIRAGE,
                "EP 1",
                "Éclairage public",
                "'=1+1",
                "12 rue de Fontenay, 75001 Paris",
                "Manquant",
            ],
        ]
        assert re.fullmatch(
            r'attachment; filename="IPPER_PDL_saint-etienne_\d{4}-\d{2}-\d{2}\.xlsx"',
            response.headers["content-disposition"],
        )

    @pytest.mark.parametrize(
        ("filters", "expected"),
        [
            ({"typeEnergie": "eau"}, [EAU]),
            ({"typeEnergie": ["eau", "electricite"]}, [EAU, ELEC, ECLAIRAGE]),
            ({"typeRattachement": "armoire_eclairage"}, [ECLAIRAGE]),
            (
                {"typeRattachement": ["sites_batiments", "armoire_eclairage"]},
                [EAU, ELEC, ECLAIRAGE],
            ),
            (
                {"typeEnergie": "electricite", "typeRattachement": "sites_batiments"},
                [ELEC],
            ),
            ({"search": "ecole"}, [ELEC]),
            (
                {"search": "electricite", "typeRattachement": "armoire_eclairage"},
                [ECLAIRAGE],
            ),
            ({"search": "introuvable"}, []),
        ],
    )
    async def test_filters(self, filters, expected, op, authenticated_async_client):
        """GIVEN the PDLs of an OP
        WHEN the export is requested with the filters of the list
        THEN only the matching PDLs are in the file
        """
        response = await authenticated_async_client.get(
            URL, params={"opId": op.id, **filters}
        )

        assert [row["Identifiant PDL"] for row in _read_rows(response)] == expected

    async def test_other_op_is_refused(
        self, pdls, integration_db_session, new_user, authenticated_async_client
    ):
        """GIVEN a user without any role on another OP
        WHEN they request the export of that OP
        THEN it is refused as if the OP did not exist (422, existence hidden),
        until they get a role on it
        """
        params = {"opId": pdls["other_op_id"]}

        refused = await authenticated_async_client.get(URL, params=params)

        assert refused.status_code == 422, refused.content
        assert "introuvable" in refused.json()["detail"][0]["msg"]

        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=await integration_db_session.get(
                OrganismePublic, pdls["other_op_id"]
            ),
            user=new_user,
            role=RoleEnum.reader,
        )
        allowed = await authenticated_async_client.get(URL, params=params)

        assert [row["Identifiant PDL"] for row in _read_rows(allowed)] == [
            "11111111111111"
        ]

    @pytest.mark.parametrize("params", [{}, {"typeEnergie": "electricite,eau"}])
    async def test_invalid_params(self, params, op, authenticated_async_client):
        """GIVEN a missing opId, or an unknown energy
        WHEN the export is requested
        THEN the request is invalid (422)
        """
        if params:
            params = {"opId": op.id, **params}
        response = await authenticated_async_client.get(URL, params=params)

        assert response.status_code == 422, response.content
