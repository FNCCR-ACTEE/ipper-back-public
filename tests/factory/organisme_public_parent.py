import factory

from app.models.organisme_public import OrganismePublicParent

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.organisme_public import OrganismePublicFactory


class OrganismePublicParentFactory(AsyncSQLAlchemyFactory):
    """Factory for creating parent-child relationships between OrganismePublic entities."""

    class Meta:
        model = OrganismePublicParent
        exclude = ("parent", "child")

    parent = factory.SubFactory(OrganismePublicFactory)
    parent_id = factory.SelfAttribute("parent.id")

    child = factory.SubFactory(OrganismePublicFactory)
    child_id = factory.SelfAttribute("child.id")
