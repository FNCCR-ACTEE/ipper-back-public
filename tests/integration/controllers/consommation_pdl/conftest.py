"""Fixtures for ConsommationPDL integration tests."""

import pytest

from tests.factory.consommation_pdl import (
    ConsommationPDLAPISeuleFactory,
    ConsommationPDLAvecAPIFactory,
    ConsommationPDLFactory,
)
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLOffNetworkFactory
from tests.factory.site import SiteFactory


@pytest.fixture
async def consommation_pdl_hierarchy(integration_db_session):
    """Create complete hierarchy for consommation_pdl tests: OP -> Site -> PDL (network).

    Uses PDLElectricite (network type) as required for consumption records.
    """
    op = await OrganismePublicFactory.create(session=integration_db_session)
    site = await SiteFactory.create(
        session=integration_db_session, op_id=op.id, nom="Test Site Consommation"
    )
    pdl = await PDLElectriciteFactory.create(
        session=integration_db_session,
        op=op,
        custom_identifier="PDL_ELEC_001",
    )
    _ = site  # site retained in fixture but no longer linked via FK

    return {
        "op": op,
        "site": site,
        "pdl": pdl,
    }


@pytest.fixture
async def consommation_pdl_with_data(
    integration_db_session, consommation_pdl_hierarchy
):
    """Create hierarchy with sample consumption data."""
    pdl = consommation_pdl_hierarchy["pdl"]

    consommation1 = await ConsommationPDLFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        annee=2025,
        mois=1,
        consommation=1234.56,
        cout=185.50,
    )

    consommation2 = await ConsommationPDLFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        annee=2025,
        mois=2,
        consommation=1100.00,
        cout=165.00,
    )

    return {
        **consommation_pdl_hierarchy,
        "consommation1": consommation1,
        "consommation2": consommation2,
    }


@pytest.fixture
async def consommation_pdl_with_multi_year_data(
    integration_db_session, consommation_pdl_hierarchy
):
    """Create hierarchy with consumption records spanning two years.

    The three records exercise the year/month filters and ordering:
      - conso_dec_2024: December 2024
      - conso_feb_2025: February 2025
      - conso_mar_2025: March 2025
    """
    pdl = consommation_pdl_hierarchy["pdl"]

    conso_dec_2024 = await ConsommationPDLFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        annee=2024,
        mois=12,
        consommation=900.00,
        cout=135.00,
    )

    conso_feb_2025 = await ConsommationPDLFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        annee=2025,
        mois=2,
        consommation=1100.00,
        cout=165.00,
    )

    conso_mar_2025 = await ConsommationPDLFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        annee=2025,
        mois=3,
        consommation=950.00,
        cout=142.50,
    )

    return {
        **consommation_pdl_hierarchy,
        "conso_dec_2024": conso_dec_2024,
        "conso_feb_2025": conso_feb_2025,
        "conso_mar_2025": conso_mar_2025,
    }


@pytest.fixture
async def consommation_pdl_with_api_data(
    integration_db_session, consommation_pdl_hierarchy
):
    """Create hierarchy with API-flavoured consumption rows.

    - conso_mixte: manual entry + differing API value (unresolved conflict)
    - conso_api_seule: API-only row (no manual entry)
    """
    pdl = consommation_pdl_hierarchy["pdl"]

    conso_mixte = await ConsommationPDLAvecAPIFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        annee=2025,
        mois=1,
        consommation=1234.56,
        cout=185.50,
        consommation_api=1300.00,
    )

    conso_api_seule = await ConsommationPDLAPISeuleFactory.create(
        session=integration_db_session,
        pdl=pdl,
        pdl_id=pdl.id,
        annee=2025,
        mois=2,
        consommation_api=1250.00,
    )

    return {
        **consommation_pdl_hierarchy,
        "conso_mixte": conso_mixte,
        "conso_api_seule": conso_api_seule,
    }


@pytest.fixture
async def off_network_pdl(integration_db_session):
    """Create an off-network PDL for testing rejection."""
    op = await OrganismePublicFactory.create(session=integration_db_session)
    site = await SiteFactory.create(
        session=integration_db_session, op_id=op.id, nom="Test Site Off-Network"
    )
    _ = site
    pdl = await PDLOffNetworkFactory.create(
        session=integration_db_session,
        op=op,
        custom_identifier="PDL_OFF_001",
    )

    return pdl
