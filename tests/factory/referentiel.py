"""Factories of the ``referentiel_*`` tables, and the dataset the queries need.

The geographic reference data of the app is read through four spatial queries,
and each of them has a blind spot a plausible dataset never hits.
:func:`create_referentiel_sample` therefore builds a dozen rows in one small
area of Saumur, with one row per blind spot:

- a building **without a footprint**: found by its id and by its addresses,
  invisible to the "discover the buildings of this area" query;
- a building whose footprint covers **less than half** of a query area: the
  50 % ratio rule keeps it out;
- a building with **no address**: its address suggestions are empty;
- an address **without a number** and one **without a street**: found through
  the building they belong to, but not *displayable* as a suggestion (they must
  not consume a limit slot either);
- an address **without a position**: linked, but at an unknown distance;
- a parcel **without an outline** and one **outside the area**: the by-reference
  lookup and the spatial lookup differ.

Everything else in the codebase can use the factories alone; a test that cares
about the semantics of the queries should start from the sample, whose keys are
the constants below.
"""

from dataclasses import dataclass

from factory import LazyFunction, Sequence
from geoalchemy2 import WKBElement
from geoalchemy2.shape import from_shape
from shapely.geometry import MultiPolygon, Polygon

from app.constants.geo import SRID_WGS_84
from app.models.referentiel import (
    ReferentielAdresse,
    ReferentielParcelle,
    ReferentielRnb,
)

from tests.factory.base import AsyncSQLAlchemyFactory


#: Centre of the sample, in the same area as the API snapshots of the data team
#: (Saumur).
CENTRE = (-0.1082, 47.2532)

#: The ~50 x 55 m area the spatial queries are expected to be asked about.
AREA = Polygon(
    [
        (-0.1085, 47.2530),
        (-0.1078, 47.2530),
        (-0.1078, 47.2535),
        (-0.1085, 47.2535),
        (-0.1085, 47.2530),
    ]
)

#: The footprint of the building that fills the area, and of the one that only
#: straddles its eastern edge (~14 % of it: below the 50 % ratio of the
#: discovery query).
INSIDE = Polygon(
    [
        (-0.10845, 47.25305),
        (-0.10785, 47.25305),
        (-0.10785, 47.25345),
        (-0.10845, 47.25345),
        (-0.10845, 47.25305),
    ]
)
STRADDLING = Polygon(
    [
        (-0.10790, 47.25300),
        (-0.10730, 47.25300),
        (-0.10730, 47.25350),
        (-0.10790, 47.25350),
        (-0.10790, 47.25300),
    ]
)
FAR_AWAY = Polygon(
    [
        (2.3300, 48.8500),
        (2.3310, 48.8500),
        (2.3310, 48.8510),
        (2.3300, 48.8510),
        (2.3300, 48.8500),
    ]
)


def multipolygon(polygon: Polygon) -> WKBElement:
    """A WGS84 ``MULTIPOLYGON`` element, as the three models expect."""
    return from_shape(MultiPolygon([polygon]), srid=SRID_WGS_84)


def box_around(longitude: float, latitude: float, size: float = 0.0005) -> WKBElement:
    """A small square footprint centred on a point, for a throwaway row."""
    half = size / 2
    return multipolygon(
        Polygon(
            [
                (longitude - half, latitude - half),
                (longitude + half, latitude - half),
                (longitude + half, latitude + half),
                (longitude - half, latitude + half),
                (longitude - half, latitude - half),
            ]
        )
    )


class ReferentielAdresseFactory(AsyncSQLAlchemyFactory):
    """One BAN address, by default a displayable one at the centre."""

    class Meta:
        model = ReferentielAdresse

    cle_interop_ban = Sequence(lambda n: f"49328_9900_{n:05d}")
    numero = Sequence(lambda n: n + 1)
    rep = None
    nom_voie = "Rue de la République"
    code_postal = "49400"
    code_insee = "49328"
    nom_commune = "Saumur"
    nom_ld = None
    position = f"POINT ({CENTRE[0]} {CENTRE[1]})"


class ReferentielParcelleFactory(AsyncSQLAlchemyFactory):
    """One cadastral parcel, by default with the footprint above the centre."""

    class Meta:
        model = ReferentielParcelle

    reference_cadastrale = Sequence(lambda n: f"49328000AB{n:04d}")
    emprise = LazyFunction(lambda: multipolygon(INSIDE))


class ReferentielRnbFactory(AsyncSQLAlchemyFactory):
    """One RNB building, with a footprint, a position and no address."""

    class Meta:
        model = ReferentielRnb

    rnb_id = Sequence(lambda n: f"RNB4932{n:07d}")
    emprise = LazyFunction(lambda: multipolygon(INSIDE))
    position = f"POINT ({CENTRE[0]} {CENTRE[1]})"
    cle_interop_ban = LazyFunction(list)
    hauteur = None


@dataclass(frozen=True)
class ReferentielSample:
    """The dataset of :func:`create_referentiel_sample`, keyed for assertions."""

    adresses: dict[str, ReferentielAdresse]
    parcelles: dict[str, ReferentielParcelle]
    rnbs: dict[str, ReferentielRnb]

    @property
    def displayable_address_keys(self) -> tuple[str, ...]:
        """The keys that carry a label, i.e. a number and a street (sorted).

        The label predicate of the suggestions does not look at the position:
        ``AREA``'s radius query adds that condition on top of it, and the
        dataset has one address of each kind.
        """
        return tuple(
            sorted(
                key
                for key, adresse in self.adresses.items()
                if adresse.numero is not None and adresse.nom_voie is not None
            )
        )


#: Keys of the dataset, spelled out: a test asserts on them by name.
ADRESSE_KEY = "49328_0000_00001"
ADRESSE_WITHOUT_NUMERO_KEY = "49328_0000_00002"
ADRESSE_WITHOUT_VOIE_KEY = "49328_0000_00003"
ADRESSE_WITHOUT_POSITION_KEY = "49328_0000_00004"
ADRESSE_NEIGHBOUR_KEY = "49328_0000_00005"

RNB_KEY = "RNB49328SAMPLE1"
RNB_STRADDLING_KEY = "RNB49328SAMPLE2"
RNB_WITHOUT_EMPRISE_KEY = "RNB49328SAMPLE3"
RNB_WITHOUT_ADRESSE_KEY = "RNB49328SAMPLE4"

PARCELLE_KEY = "49328000AA0001"
PARCELLE_WITHOUT_EMPRISE_KEY = "49328000AA0002"
PARCELLE_FAR_AWAY_KEY = "49328000AA0003"


async def create_referentiel_sample(session) -> ReferentielSample:
    """Create the ~12 rows the spatial queries are tested against.

    Commits as it goes (the factories commit), so the rows are visible to a
    second connection — which is what the sample builder and the load CLI use.
    """
    adresses = {
        ADRESSE_KEY: await ReferentielAdresseFactory.create(
            session,
            cle_interop_ban=ADRESSE_KEY,
            numero=12,
            nom_voie="Rue de la République",
            position=f"POINT ({CENTRE[0]} {CENTRE[1]})",
        ),
        ADRESSE_NEIGHBOUR_KEY: await ReferentielAdresseFactory.create(
            session,
            cle_interop_ban=ADRESSE_NEIGHBOUR_KEY,
            numero=14,
            nom_voie="Rue de la République",
            position="POINT (-0.108 47.2533)",
        ),
        ADRESSE_WITHOUT_NUMERO_KEY: await ReferentielAdresseFactory.create(
            session,
            cle_interop_ban=ADRESSE_WITHOUT_NUMERO_KEY,
            numero=None,
            nom_voie="Rue de la République",
            position="POINT (-0.1084 47.2531)",
        ),
        ADRESSE_WITHOUT_VOIE_KEY: await ReferentielAdresseFactory.create(
            session,
            cle_interop_ban=ADRESSE_WITHOUT_VOIE_KEY,
            numero=1,
            nom_voie=None,
            nom_ld="Le Bourg",
            position="POINT (-0.1083 47.2534)",
        ),
        ADRESSE_WITHOUT_POSITION_KEY: await ReferentielAdresseFactory.create(
            session,
            cle_interop_ban=ADRESSE_WITHOUT_POSITION_KEY,
            numero=3,
            nom_voie="Chemin des Vignes",
            position=None,
        ),
    }
    rnbs = {
        RNB_KEY: await ReferentielRnbFactory.create(
            session,
            rnb_id=RNB_KEY,
            emprise=multipolygon(INSIDE),
            cle_interop_ban=[ADRESSE_KEY, ADRESSE_NEIGHBOUR_KEY],
        ),
        RNB_STRADDLING_KEY: await ReferentielRnbFactory.create(
            session,
            rnb_id=RNB_STRADDLING_KEY,
            emprise=multipolygon(STRADDLING),
            position="POINT (-0.1076 47.2532)",
            cle_interop_ban=[ADRESSE_WITHOUT_NUMERO_KEY],
        ),
        RNB_WITHOUT_EMPRISE_KEY: await ReferentielRnbFactory.create(
            session,
            rnb_id=RNB_WITHOUT_EMPRISE_KEY,
            emprise=None,
            position="POINT (-0.1081 47.2532)",
            cle_interop_ban=[ADRESSE_WITHOUT_VOIE_KEY, ADRESSE_WITHOUT_POSITION_KEY],
        ),
        RNB_WITHOUT_ADRESSE_KEY: await ReferentielRnbFactory.create(
            session,
            rnb_id=RNB_WITHOUT_ADRESSE_KEY,
            emprise=multipolygon(INSIDE),
            position="POINT (-0.1082 47.2533)",
            cle_interop_ban=[],
            hauteur=1250,
        ),
    }
    parcelles = {
        PARCELLE_KEY: await ReferentielParcelleFactory.create(
            session, reference_cadastrale=PARCELLE_KEY, emprise=multipolygon(INSIDE)
        ),
        PARCELLE_WITHOUT_EMPRISE_KEY: await ReferentielParcelleFactory.create(
            session, reference_cadastrale=PARCELLE_WITHOUT_EMPRISE_KEY, emprise=None
        ),
        PARCELLE_FAR_AWAY_KEY: await ReferentielParcelleFactory.create(
            session,
            reference_cadastrale=PARCELLE_FAR_AWAY_KEY,
            emprise=multipolygon(FAR_AWAY),
        ),
    }
    return ReferentielSample(adresses=adresses, parcelles=parcelles, rnbs=rnbs)
