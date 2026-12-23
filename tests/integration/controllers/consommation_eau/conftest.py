"""Fixtures for the water meter annual consumption integration tests."""

import pytest

from tests.factory.consommation_eau import ConsommationEauFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLEauFactory
from tests.factory.site import SiteFactory


@pytest.fixture
async def eau_hierarchy(integration_db_session):
    """OP -> site -> water meter attached at 100 %, with two entered years."""
    op = await OrganismePublicFactory.create(session=integration_db_session)
    site = await SiteFactory.create(
        session=integration_db_session, op_id=op.id, nom="Site Eau 001"
    )
    pdl = await PDLEauFactory.create(
        session=integration_db_session,
        op=op,
        pdl_identifier="CPT-EAU-0001",
        custom_identifier="EAU_00001",
        distributeur_eau="Veolia",
    )
    _ = await DistributionPDLSitesFactory.create(
        session=integration_db_session, pdl=pdl, site=site, percentage=100
    )
    premiere = await ConsommationEauFactory.create(
        session=integration_db_session, pdl=pdl, annee=2023, volume=1250.0
    )
    seconde = await ConsommationEauFactory.create(
        session=integration_db_session, pdl=pdl, annee=2024, volume=1310.5
    )

    return {
        "op": op,
        "site": site,
        "pdl": pdl,
        "annees": {"premiere": premiere, "seconde": seconde},
    }
