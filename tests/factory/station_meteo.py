from datetime import UTC, datetime

import factory

from app.models import DjuMensuel, DjuNormale, StationMeteo, StationMeteoDepartement

from tests.factory.base import AsyncSQLAlchemyFactory


class StationMeteoFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = StationMeteo

    numero_poste = factory.Sequence(lambda n: f"{n:08d}")
    nom_annexe = factory.Sequence(lambda n: f"Station {n}")
    nom_meteo_france = factory.LazyAttribute(lambda obj: obj.nom_annexe.upper())
    zone_climatique = "H1c"
    com_part = None
    altitude_m = 250
    position = "SRID=4326;POINT(5.33 45.98)"
    version_arrete = "test"
    origine = "annexe_iii"
    est_remplacee = False
    remplacee_par_id = None
    statut_normale = "complete"
    verifiee_at = factory.LazyFunction(lambda: datetime.now(UTC))


class StationMeteoDepartementFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = StationMeteoDepartement
        exclude = ("station",)

    station = factory.SubFactory(StationMeteoFactory)
    station_meteo_id = factory.LazyAttribute(
        lambda obj: AsyncSQLAlchemyFactory.extract_id_async(obj.station, "numero_poste")
    )
    departement = "01"


class DjuNormaleFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = DjuNormale
        exclude = ("station",)

    station = factory.SubFactory(StationMeteoFactory)
    station_meteo_id = factory.LazyAttribute(
        lambda obj: AsyncSQLAlchemyFactory.extract_id_async(obj.station, "numero_poste")
    )
    mois = 1
    djch = 400.0
    djfr = 0.0
    periode_reference = "2001-2020"
    nombre_annees = 20
    calculee_at = factory.LazyFunction(lambda: datetime.now(UTC))


class DjuMensuelFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = DjuMensuel
        exclude = ("station",)

    station = factory.SubFactory(StationMeteoFactory)
    station_meteo_id = factory.LazyAttribute(
        lambda obj: AsyncSQLAlchemyFactory.extract_id_async(obj.station, "numero_poste")
    )
    annee = 2024
    mois = 1
    djch = 350.0
    djfr = 0.0
    nombre_jours = 31
    est_complet = True
    source_fichier = "previous-1950-2024"
    calcule_at = factory.LazyFunction(lambda: datetime.now(UTC))
