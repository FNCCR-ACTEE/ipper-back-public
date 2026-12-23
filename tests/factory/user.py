import factory

from app.models import User

from tests.factory.base import AsyncSQLAlchemyFactory


class UserFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = User

    email = factory.Sequence(lambda n: f"user-{n}@test.fr")
