"""Factories for ConsommationEclairagePublic model."""

import factory

from app.models.consommation_eclairage_public import ConsommationEclairagePublic

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.organisme_public import OrganismePublicFactory


class ConsommationEclairagePublicFactory(AsyncSQLAlchemyFactory):
    """Factory for ConsommationEclairagePublic model.

    Creates public lighting consumption records with realistic default values.
    """

    class Meta:
        model = ConsommationEclairagePublic

    # Metadata
    op_id = factory.LazyFunction(lambda: OrganismePublicFactory._meta.model().id)
    annee = 2024

    # Default values
    nombre_points_lumineux = 150
    donnee_points_lumineux = 250.5
