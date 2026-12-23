"""Fixtures for the site-level LivraisonPDL integration tests."""

import pytest

from app.enums.energy_type import EnergyTypeEnum
from app.enums.role import RoleEnum

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLOffNetworkFactory
from tests.factory.site import SiteFactory
from tests.factory.user_role import UserRoleFactory


@pytest.fixture
async def livraison_site_hierarchy(integration_db_session):
    """Create the hierarchy for the site views: OP -> Site -> PDL (off-network).

    The PDL is a fioul PDL in liters; it is NOT attached to the site (each
    test creates the distribution rows it needs).
    """
    op = await OrganismePublicFactory.create(session=integration_db_session)
    site = await SiteFactory.create(
        session=integration_db_session, op_id=op.id, nom="Test Site Livraison"
    )
    pdl = await PDLOffNetworkFactory.create(
        session=integration_db_session,
        op=op,
        type_energie=EnergyTypeEnum.fioul_domestique.value,
        unit="litre",
        custom_identifier="PDL_FIOUL_001",
    )

    return {"op": op, "site": site, "pdl": pdl}


async def grant_editor_role(session, hierarchy, user):
    """Give ``user`` an editor role on the hierarchy's OP."""
    await UserRoleFactory.create(
        session=session,
        organisme_public=hierarchy["op"],
        user=user,
        role=RoleEnum.editor,
    )
