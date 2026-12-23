import factory

from app.models.pdl import DistributionPDL

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.pdl import PDLFactory
from tests.factory.site import SiteFactory


class DistributionPDLBatimentsFactory(AsyncSQLAlchemyFactory):
    """Factory for PDL distribution rows in **batiments** mode.

    Creates a row with a non-null ``batiment_id``. ``site_id`` defaults to
    the batiment's parent site so the composite FK
    ``(batiment_id, site_id) -> batiment(id, site_id)`` is satisfied.
    """

    class Meta:
        model = DistributionPDL

    pdl = factory.SubFactory(PDLFactory)
    pdl_id = factory.SelfAttribute("pdl.id")

    batiment = factory.SubFactory(BatimentFactory)
    batiment_id = factory.SelfAttribute("batiment.id")
    site_id = factory.SelfAttribute("batiment.site_id")

    percentage = 100


class DistributionPDLSitesFactory(AsyncSQLAlchemyFactory):
    """Factory for PDL distribution rows in **sites** mode.

    Creates a row targeting a site directly (``batiment_id`` left NULL).
    """

    class Meta:
        model = DistributionPDL

    pdl = factory.SubFactory(PDLFactory)
    pdl_id = factory.SelfAttribute("pdl.id")

    site = factory.SubFactory(SiteFactory)
    site_id = factory.SelfAttribute("site.id")

    batiment_id = None
    percentage = 100
