import factory
from factory import Faker

from app.enums.type_op import TypeOpEnum
from app.models import OrganismePublic

from tests.factory.base import AsyncSQLAlchemyFactory


class OrganismePublicFactory(AsyncSQLAlchemyFactory):
    """Factory for OrganismePublic model."""

    class Meta:
        model = OrganismePublic

    # id is now the primary key containing the SIREN value
    id = factory.Sequence(lambda n: f"{n:09d}")
    nom = Faker("name")
    type_op = TypeOpEnum.commune
