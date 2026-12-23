"""Audit snapshots of the PDLs deleted along with their parent.

The snapshot is what the audit log keeps once the cascade has dropped the rows
and their data, so every count it carries has to be right at write time.
"""

from app.services.distribution_pdl import snapshot_pdls_for_deletion

from tests.factory.consommation_eau import ConsommationEauFactory
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLEauFactory, PDLElectriciteFactory
from tests.factory.site import SiteFactory


class TestSnapshotPdlsForDeletion:
    async def test_counts_the_annual_volumes_of_a_water_meter(
        self, integration_db_session
    ):
        """GIVEN a site with a water meter holding two years and an electricity
        PDL holding three months
        WHEN the audit snapshots of both are built for the site deletion
        THEN each one carries its own data counts, the water volumes apart, and
        the water meter its own column.
        """
        db = integration_db_session
        op = await OrganismePublicFactory.create(session=db)
        site = await SiteFactory.create(session=db, op_id=op.id, nom="Site Snapshot")
        eau = await PDLEauFactory.create(
            session=db, op=op, pdl_identifier="CPT-EAU-0001"
        )
        await DistributionPDLSitesFactory.create(
            session=db, pdl=eau, site=site, percentage=60
        )
        for annee in (2024, 2025):
            await ConsommationEauFactory.create(session=db, pdl=eau, annee=annee)
        electricite = await PDLElectriciteFactory.create(
            session=db, op=op, pdl_identifier="12345678901234"
        )
        await DistributionPDLSitesFactory.create(
            session=db, pdl=electricite, site=site, percentage=40
        )
        for mois in (1, 2, 3):
            await ConsommationPDLFactory.create(
                session=db, pdl=electricite, annee=2025, mois=mois
            )

        snapshots = await snapshot_pdls_for_deletion(
            db, {eau.id, electricite.id}, {site.id: site.nom}
        )

        par_pdl = {snapshot["pdl_id"]: snapshot for snapshot in snapshots}
        eau_values = par_pdl[eau.id]["old_values"]
        assert eau_values["consommations_eau_count"] == 2
        assert eau_values["consommations_count"] == 0
        assert eau_values["livraisons_count"] == 0
        assert eau_values["distributeur_eau"] == "Régie des eaux"
        assert eau_values["energy_class"] == "eau"
        assert eau_values["distribution_pdls"] == [
            {
                "site_id": str(site.id),
                "site_name": "Site Snapshot",
                "batiment_id": None,
                "percentage": 60,
            }
        ]

        electricite_values = par_pdl[electricite.id]["old_values"]
        assert electricite_values["consommations_count"] == 3
        assert electricite_values["consommations_eau_count"] == 0

    async def test_the_water_rows_are_read_through_the_polymorphic_class(
        self, integration_db_session
    ):
        """GIVEN a water meter with its operator
        WHEN the snapshots are built
        THEN the joined table is loaded, so the operator is part of the copy.
        """
        db = integration_db_session
        op = await OrganismePublicFactory.create(session=db)
        eau = await PDLEauFactory.create(
            session=db,
            op=op,
            pdl_identifier="CPT-EAU-0002",
            distributeur_eau="Saur",
        )

        (snapshot,) = await snapshot_pdls_for_deletion(db, {eau.id}, {})

        assert snapshot["pdl_name"] == "CPT-EAU-0002"
        assert snapshot["old_values"]["distributeur_eau"] == "Saur"
        assert snapshot["old_values"]["energy_class"] == "eau"
        assert snapshot["rows"] == []
