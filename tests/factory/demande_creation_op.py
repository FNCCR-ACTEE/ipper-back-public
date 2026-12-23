import factory

from app.enums.demande_creation_op_source import DemandeCreationOpSourceEnum
from app.enums.demande_creation_op_status import DemandeCreationOpStatusEnum
from app.models.demande_creation_op import DemandeCreationOp

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.user import UserFactory


class DemandeCreationOpFactory(AsyncSQLAlchemyFactory):
    """Factory for DemandeCreationOp (organisme public creation requests)."""

    class Meta:
        model = DemandeCreationOp

    # 9-digit SIREN that never collides with OrganismePublicFactory ids
    siren = factory.Sequence(lambda n: f"9{n:08d}")
    nom = factory.Faker("company")
    source = DemandeCreationOpSourceEnum.web_service.value
    status = DemandeCreationOpStatusEnum.pending

    # The relationship assignment sets requested_by_id at flush time (the
    # SubFactory resolves to an awaited User instance in AsyncSQLAlchemyFactory).
    requested_by = factory.SubFactory(UserFactory)
