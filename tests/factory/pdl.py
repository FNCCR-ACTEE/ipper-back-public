from datetime import date

import factory

from app.enums.mandate_status import MandateStatusEnum
from app.models import PDL
from app.models.pdl import (
    PDLRCURFU,
    PDLEau,
    PDLElectricite,
    PDLGazNaturel,
    PDLOffNetwork,
)

from tests.factory.base import AsyncSQLAlchemyFactory


class PDLFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = PDL

    type_energie = "electricite"

    pdl_identifier = factory.sequence(lambda n: f"{n:014d}")
    custom_identifier = factory.sequence(lambda n: f"PDL_{n:05d}")

    mandat_status = MandateStatusEnum.not_applicable

    # Coordinates are in (longitude, latitude) order
    position = "POINT (2.4255611 48.8481729)"
    description = "PDL Description"

    identifiant_contrat = "0000111"
    fournisseur = "Enedis"
    date_debut_contrat = date(2025, 1, 1)
    date_fin_contrat = date(2025, 12, 31)


class PDLElectriciteFactory(PDLFactory):
    class Meta:
        model = PDLElectricite

    unit = "kwh"

    marque_modele = "Linky"
    date_mise_en_service = date(2025, 1, 2)

    tarif = "C1"
    puissance_souscrite = 9
    est_communicant = False


class PDLGazNaturelFactory(PDLFactory):
    class Meta:
        model = PDLGazNaturel

    unit = "kwh"

    marque_modele = "Linky"
    date_mise_en_service = date(2025, 1, 2)

    consommation_annuelle_reference = 5000
    profil_consommation = "P011"
    option_tarifaire = "T1"
    est_communicant = False


class PDLRCURFUFactory(PDLFactory):
    class Meta:
        model = PDLRCURFU

    unit = "kwh"

    marque_modele = "Linky"
    date_mise_en_service = date(2025, 1, 2)

    puissance_souscrite = 50
    prestataire_reseau = "RCU Corp."
    sous_station_associee = "Paris"


class PDLEauFactory(PDLFactory):
    """Water meter: unit m³, no distributor connection, no energy contract."""

    class Meta:
        model = PDLEau

    type_energie = "eau"
    unit = "m3"
    mandat_status = MandateStatusEnum.not_applicable
    distributeur_eau = "Régie des eaux"
    identifiant_contrat = None
    fournisseur = None
    date_debut_contrat = None
    date_fin_contrat = None


class PDLOffNetworkFactory(PDLFactory):
    class Meta:
        model = PDLOffNetwork

    unit = "m3"
    volume_de_stockage = 30
