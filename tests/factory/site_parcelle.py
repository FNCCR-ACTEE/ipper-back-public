import factory

from app.models.site import SiteParcelle

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.site import SiteFactory


class SiteParcelleFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = SiteParcelle

    site = factory.SubFactory(SiteFactory)
    site_id = factory.LazyAttribute(
        lambda obj: AsyncSQLAlchemyFactory.extract_id_async(obj.site)
    )

    reference_cadastrale = factory.Sequence(lambda n: f"{n:022d}")
