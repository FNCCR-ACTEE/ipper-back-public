"""Factory for generating LivraisonPDL test data."""

from datetime import date

import factory

from app.models.livraison_pdl import LivraisonPDL

from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.pdl import PDLOffNetworkFactory


class LivraisonFactory(AsyncSQLAlchemyFactory):
    """Factory for creating LivraisonPDL instances for testing."""

    class Meta:
        model = LivraisonPDL

    pdl = factory.SubFactory(PDLOffNetworkFactory)
    pdl_id = factory.SelfAttribute("pdl.id")

    date_livraison = date(2025, 1, 15)
    quantite_livree = 1000.0
    unit = "litre"
    cout = 1250.50
    stock_avant_livraison = 200.0
