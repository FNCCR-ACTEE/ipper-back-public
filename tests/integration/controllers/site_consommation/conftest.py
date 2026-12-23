"""Fixtures for the grouped site consumption view integration tests."""

import pytest

from app.enums.energy_type import EnergyTypeEnum
from app.enums.role import RoleEnum

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLOffNetworkFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory


@pytest.fixture
async def site_consommation_hierarchy(integration_db_session):
    """OP -> Site -> one network PDL (elec) + one off-network PDL (fioul).

    Neither PDL is attached to the site: each test creates the distribution
    rows it needs.
    """
    op = await OrganismePublicFactory.create(session=integration_db_session)
    site = await SiteFactory.create(
        session=integration_db_session, op_id=op.id, nom="Test Site Consommations"
    )
    elec = await PDLElectriciteFactory.create(
        session=integration_db_session, op=op, custom_identifier="PDL_ELEC_001"
    )
    fioul = await PDLOffNetworkFactory.create(
        session=integration_db_session,
        op=op,
        type_energie=EnergyTypeEnum.fioul_domestique.value,
        unit="litre",
        custom_identifier="PDL_FIOUL_001",
    )

    return {"op": op, "site": site, "elec": elec, "fioul": fioul}


async def grant_editor_role(session, hierarchy, user):
    """Give ``user`` an editor role on the hierarchy's OP."""
    await UserRoleFactory.create(
        session=session,
        organisme_public=hierarchy["op"],
        user=user,
        role=RoleEnum.editor,
    )
