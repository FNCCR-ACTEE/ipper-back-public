import factory
from factory import Faker
from geoalchemy2.shape import from_shape
from shapely import MultiPolygon, Polygon

from app.constants.geo import SRID_WGS_84
from app.enums.usage_batiment import UsageBatimentEnum
from app.models import Site

from tests.factory.adresse import AdresseFactory
from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.organisme_public import OrganismePublicFactory


class SiteFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = Site
        exclude = ("op", "adresse_principale")

    op = factory.SubFactory(OrganismePublicFactory)
    op_id = factory.LazyAttribute(
        lambda obj: AsyncSQLAlchemyFactory.extract_id_async(obj.op)
    )

    est_verifie = False
    est_incomplet = False  # Factory creates sites with all required fields
    est_non_localise = False
    # DB-only fallback surface (NULL by default; tests can override it).
    surface_plancher = None
    surface_totale = 0
    surfaces_manquantes = None
    niveau_hpe = None

    adresse_principale = factory.SubFactory(AdresseFactory)
    adresse_principale_id = factory.LazyAttribute(
        lambda obj: AsyncSQLAlchemyFactory.extract_id_async(
            obj.adresse_principale, "cle_interop_ban"
        )
    )

    # Main usage (required field)
    usage_principal = UsageBatimentEnum.administratif

    nom = Faker("name")

    emprise = from_shape(
        MultiPolygon([Polygon([(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)])]),
        srid=SRID_WGS_84,
    )
