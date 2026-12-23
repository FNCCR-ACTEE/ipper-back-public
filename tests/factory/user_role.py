import factory

from app.enums.role import RoleEnum
from app.models.user_role import UserRole

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory


class UserRoleFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = UserRole

    user = factory.SubFactory(UserFactory)
    user_id = factory.SelfAttribute("user.id")

    organisme_public = factory.SubFactory(OrganismePublicFactory)
    op_id = factory.SelfAttribute("organisme_public.id")

    role = RoleEnum.editor
