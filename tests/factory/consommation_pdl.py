"""Factory for generating ConsommationPDL test data."""

from datetime import UTC, datetime

import factory

from app.models.consommation_pdl import ConsommationPDL

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.pdl import (
    PDLElectriciteFactory,
)


class ConsommationPDLFactory(AsyncSQLAlchemyFactory):
    """Factory for creating ConsommationPDL instances for testing.

    Uses PDLElectriciteFactory by default (network PDL required).
    """

    class Meta:
        model = ConsommationPDL

    pdl = factory.SubFactory(PDLElectriciteFactory)
    pdl_id = factory.SelfAttribute("pdl.id")

    annee = 2025
    mois = 1
    consommation = 1234.56
    cout = 185.50
    consommation_api = None
    api_provider = None
    api_updated_at = None
    api_nature = None
    source_retenue = None
    motif = None
    motif_precision = None
    saisie_user_id = None
    saisie_user_name = None
    saisie_at = None
    selection_user_id = None
    selection_user_name = None
    selection_at = None


class ConsommationPDLAvecAPIFactory(ConsommationPDLFactory):
    """Factory for a mixed row: manual entry + API-retrieved value."""

    consommation_api = 1300.00
    api_provider = "enedis"
    api_updated_at = factory.LazyFunction(lambda: datetime.now(UTC))
    api_nature = "B"


class ConsommationPDLAPISeuleFactory(ConsommationPDLAvecAPIFactory):
    """Factory for an API-only row (no manual entry)."""

    consommation = None
    cout = None


class ConsommationPDLConflitFactory(ConsommationPDLAvecAPIFactory):
    """Factory for an unresolved conflict row (differing values, no source)."""

    consommation = 1234.56
    consommation_api = 1300.00
    source_retenue = None
