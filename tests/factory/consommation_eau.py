"""Factory for generating ConsommationEau test data."""

from datetime import UTC, datetime

import factory

from app.models.consommation_eau import ConsommationEau

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.pdl import PDLEauFactory


class ConsommationEauFactory(AsyncSQLAlchemyFactory):
    """Factory for one yearly water volume of a water meter."""

    class Meta:
        model = ConsommationEau

    pdl = factory.SubFactory(PDLEauFactory)
    pdl_id = factory.SelfAttribute("pdl.id")

    annee = 2025
    volume = 1250.0
    saisie_user_id = None
    saisie_user_name = "Test User"
    saisie_at = datetime(2026, 1, 15, tzinfo=UTC)
