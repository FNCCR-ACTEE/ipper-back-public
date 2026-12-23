import pytest

from app.enums.mandate_status import MandateStatusEnum

from tests.factory.batiment import BatimentFactory
from tests.factory.distribution_pdl import DistributionPDLBatimentsFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory
from tests.factory.site import SiteFactory


@pytest.fixture
async def pdl_hierarchy(integration_db_session):
    op = await OrganismePublicFactory.create(session=integration_db_session)
    site = await SiteFactory.create(
        session=integration_db_session, op_id=op.id, nom="Test Site 001"
    )
    pdl = await PDLElectriciteFactory.create(
        session=integration_db_session,
        pdl_identifier="12345678901234",
        op=op,
        type_energie="electricite",
        custom_identifier="PDL_00007",
        mandat_status=MandateStatusEnum.pending,
    )

    bat1 = await BatimentFactory.create(
        session=integration_db_session,
        site=site,
        nom="Test Batiment 001",
    )
    bat2 = await BatimentFactory.create(
        session=integration_db_session,
        site=site,
        nom="Test Batiment 002",
    )

    _ = await DistributionPDLBatimentsFactory.create(
        session=integration_db_session,
        batiment=bat1,
        pdl=pdl,
        percentage=45,
    )

    _ = await DistributionPDLBatimentsFactory.create(
        session=integration_db_session,
        batiment=bat2,
        pdl=pdl,
        percentage=55,
    )

    return {
        "op": op,
        "site": site,
        "pdl": pdl,
        "bat1": bat1,
        "bat2": bat2,
    }
