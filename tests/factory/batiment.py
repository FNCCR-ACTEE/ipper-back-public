import factory

from app.enums.usage_batiment import UsageBatimentEnum
from app.models import Batiment

from tests.factory.adresse import AdresseFactory
from tests.factory.base import AsyncSQLAlchemyFactory
from tests.factory.site import SiteFactory


# Stable SIRENs seeded by app/fixtures/data/organisme_public.yaml. Using these
# keeps factory-built rows compatible with the SIREN existence check that
# integration tests trigger through the API layer.
_FIXTURE_SIRENS = ("237500079", "219400801", "219200466")


class BatimentFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = Batiment

    site = factory.SubFactory(SiteFactory)
    site_id = factory.LazyAttribute(
        lambda obj: AsyncSQLAlchemyFactory.extract_id_async(obj.site)
    )
    id_metier = factory.Sequence(lambda n: f"{n:32d}")
    nom = factory.Faker("name")
    usage_principal = UsageBatimentEnum.ecole
    annee_construction = 1980
    siren_proprietaire = factory.Sequence(
        lambda n: _FIXTURE_SIRENS[n % len(_FIXTURE_SIRENS)]
    )
    siren_occupant = factory.Sequence(
        lambda n: _FIXTURE_SIRENS[n % len(_FIXTURE_SIRENS)]
    )
    est_occupation_totale = True
    surface_plancher = 100.0
    source_surface_plancher = "utilisateur"
    surface_chauffee = None
    est_chauffe_refroidi = True

    emprise = "MULTIPOLYGON (((-1.176199573286626 45.7599782371272, -1.176344131964271 45.75996476480744, -1.176323509201114 45.75981132982842, -1.17617475679635 45.759820448783486, -1.176199573286626 45.7599782371272)))"

    adresse_principale = factory.SubFactory(AdresseFactory)
    adresse_principale_id = factory.LazyAttribute(
        lambda obj: AsyncSQLAlchemyFactory.extract_id_async(obj.adresse_principale)
    )

    niveau_hpe = "non_renseigne"
