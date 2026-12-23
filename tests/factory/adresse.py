from factory import Faker, Sequence

from app.models import Adresse

from tests.factory.base import AsyncSQLAlchemyFactory


class AdresseFactory(AsyncSQLAlchemyFactory):
    class Meta:
        model = Adresse

    # Required unique field
    cle_interop_ban = Sequence(lambda n: f"TEST_BAN_{n:06d}")

    # Address fields
    numero = Faker("building_number")
    nom_voie = Faker("street_name")
    code_postal = "75001"
    code_insee = "75056"
    nom_commune = "Paris"
    rep = None

    position = "POINT (2.4255611 48.8481729)"
