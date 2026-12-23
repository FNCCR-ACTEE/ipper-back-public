import pytest
from sqlalchemy import update

from app.enums.role import RoleEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.models.site import Site
from app.services.site import (
    recompute_all_sites_computed_fields,
    recompute_site_computed_fields,
    recompute_site_est_non_localise,
)

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.batiment_rnb import BatimentRNBFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.site import SiteFactory
from tests.factory.site_parcelle import SiteParcelleFactory
from tests.factory.user_role import UserRoleFactory


@pytest.mark.asyncio
async def test_site_verifiable_requirements(integration_db_session, new_user):
    """
    Requirement 1: a site should only be verifiable / verified if emprise+parcelle are filled,
    and emprise+rnb are filled for all included batiments
    """
    op = await OrganismePublicFactory.create(session=integration_db_session)
    _ = await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=op,
        user=new_user,
        role=RoleEnum.editor,
    )

    # 1. Site with emprise but no parcelles
    site = await SiteFactory.create(
        session=integration_db_session,
        op=op,
        usage_principal=UsageBatimentEnum.administratif,
        est_verifie=False,
    )
    assert site.emprise is not None

    await recompute_site_computed_fields(integration_db_session, site.id)
    await integration_db_session.refresh(site)
    # Site should be incomplete because parcelles are missing
    assert site.est_incomplet is True

    # 2. Add parcelles -> site becomes complete (if no buildings)
    _ = await SiteParcelleFactory.create(
        session=integration_db_session, site=site, reference_cadastrale="123"
    )
    await recompute_site_computed_fields(integration_db_session, site.id)
    await integration_db_session.refresh(site)
    assert site.est_incomplet is False

    # 3. Add a building missing emprise
    batiment = await BatimentFactory.create(
        session=integration_db_session,
        site=site,
        emprise=None,
        surface_plancher=100.0,
        est_chauffe_refroidi=True,
        usage_principal=UsageBatimentEnum.ecole,
        niveau_hpe="atteint",
    )
    # Give it an RNB so it's only missing emprise
    _ = await BatimentRNBFactory.create(
        session=integration_db_session, batiment=batiment
    )

    await recompute_site_computed_fields(integration_db_session, site.id)
    await integration_db_session.refresh(site)
    # Site should be incomplete because batiment emprise is missing
    assert site.est_incomplet is True

    # 4. Add emprise to building -> site becomes complete
    batiment.emprise = site.emprise
    integration_db_session.add(batiment)
    await integration_db_session.flush()
    await recompute_site_computed_fields(integration_db_session, site.id)
    await integration_db_session.refresh(site)
    assert site.est_incomplet is False


@pytest.mark.asyncio
async def test_site_localized_requirements(integration_db_session, new_user):
    """
    Requirement 2: a site is localized (est_non_localise False) as soon as it
    has a cadastral parcelle, whatever its address, emprise and batiments
    """
    op = await OrganismePublicFactory.create(session=integration_db_session)

    site_adresse = await AdresseFactory.create(session=integration_db_session)
    site = await SiteFactory.create(
        session=integration_db_session, op=op, adresse_principale=site_adresse
    )
    assert site.emprise is not None
    assert site.adresse_principale_id is not None

    # Emprise and address but no parcelle -> Not localized
    await recompute_site_est_non_localise(integration_db_session, site.id)
    await integration_db_session.refresh(site)
    assert site.est_non_localise is True

    # Add a parcelle -> Localized
    _ = await SiteParcelleFactory.create(session=integration_db_session, site=site)
    await recompute_site_est_non_localise(integration_db_session, site.id)
    await integration_db_session.refresh(site)
    assert site.est_non_localise is False

    # Add a batiment without emprise -> Still localized (est_non_localise is False)
    # as it no longer depends on buildings
    _ = await BatimentFactory.create(
        session=integration_db_session,
        site=site,
        emprise=None,
        adresse_principale=site_adresse,
    )

    await recompute_site_est_non_localise(integration_db_session, site.id)
    await integration_db_session.refresh(site)
    assert site.est_non_localise is False

    # Remove site address and emprise -> Still localized
    site.adresse_principale_id = None
    site.emprise = None
    integration_db_session.add(site)
    await integration_db_session.flush()

    await recompute_site_est_non_localise(integration_db_session, site.id)
    await integration_db_session.refresh(site)
    assert site.est_non_localise is False


@pytest.mark.asyncio
async def test_recompute_all_sites_uses_site_fallback_surface(
    integration_db_session,
):
    """Bulk recompute must apply the site-level fallback for surface_totale."""
    op = await OrganismePublicFactory.create(session=integration_db_session)

    # Site with all-NULL batiment surfaces but a site fallback
    site_fallback = await SiteFactory.create(
        session=integration_db_session, op=op, surface_plancher=5000.0
    )
    await BatimentFactory.create(
        session=integration_db_session,
        site=site_fallback,
        surface_plancher=None,
        niveau_hpe="atteint",
    )

    # Pollute the denormalized value so we can assert it was recomputed
    await integration_db_session.execute(
        update(Site).where(Site.id == site_fallback.id).values(surface_totale=9999.0)
    )
    await integration_db_session.commit()

    await recompute_all_sites_computed_fields(integration_db_session)
    await integration_db_session.commit()

    await integration_db_session.refresh(site_fallback)
    # All batiment surfaces NULL → fallback (5000) is used
    assert site_fallback.surface_totale == 5000.0
    assert site_fallback.surfaces_manquantes == 1
