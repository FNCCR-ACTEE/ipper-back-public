import factory

from app.models.batiment import BatimentRNB

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.batiment import BatimentFactory


class BatimentRNBFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = BatimentRNB

    batiment = factory.SubFactory(BatimentFactory)
    batiment_id = factory.LazyAttribute(
        lambda obj: AsyncSQLAlchemyFactory.extract_id_async(obj.batiment)
    )

    rnb_id = factory.Sequence(lambda n: f"{n:015d}")
