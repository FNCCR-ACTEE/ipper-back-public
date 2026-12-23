import factory

from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.models.demande_acces import DemandeAcces

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory


class DemandeAccesFactory(AsyncSQLAlchemyFactory):
    """Factory for DemandeAcces model (demandes d'acces / rattachement)."""

    class Meta:
        model = DemandeAcces

    user = factory.SubFactory(UserFactory)
    user_id = factory.SelfAttribute("user.id")

    organisme_public = factory.SubFactory(OrganismePublicFactory)
    op_id = factory.SelfAttribute("organisme_public.id")

    status = DemandeAccesStatusEnum.pending
    contact_prenom = factory.Faker("first_name")
    contact_nom = factory.Faker("last_name")
    contact_email = factory.Faker("email")
    justification = factory.Faker("sentence")
