"""The contract of the referentiel dataset the front-end e2e tests rely on.

``app/fixtures/referentiel/dataset.json`` is not a convenience: the Playwright
suite hardcodes its keys (a cadastral reference to create a site from, the
buildings of a parcel, the two street names the address suggestions are expected
to return). Editing the file is normal; editing it *away* from those keys breaks
a run in the other repository, hours later and a long way from the edit.

What is pinned here is that contract, not the geometry: the keys, the identifier
of each row, and the facts the e2e asserts by text.
"""

from pathlib import Path

import pytest
import yaml

from app.core.settings import PROJECT_ROOT
from app.services.referentiel_sample import DATASET_PATH, read_dataset


#: The app fixtures of the same area (the sites, the addresses they point at).
APP_ADRESSES = Path(PROJECT_ROOT) / "app" / "fixtures" / "data" / "adresses.yaml"


@pytest.fixture(scope="module")
def dataset() -> dict:
    """The committed dataset, read once: nine buildings, five addresses."""
    return read_dataset(DATASET_PATH)


#: Cadastral references of the sites the e2e creates (``POST /sites`` resolves
#: them into an emprise; an unknown one answers 422).
PARCELLES = ("940800000C0051", "940800000C0052", "940800000E0135")

#: Buildings the front-end fixtures name explicitly.
RNBS = (
    "BM1TZPB6YQFZ",
    "EKC1W4JJJBV8",
    "6Z1RNJVX4CE7",
    "AA1TEST000001",
    "XX1NOADDR0001",
    "1MTHC8B11FFJ",
    "DFTXKJ183BF6",
    "FWMB8SW2VH4H",
    "P8YAWEJN7DS9",
)

#: Address keys the e2e selects from the suggestion list.
ADRESSES = (
    "94080_3185_00003",
    "94080_3185_00005",
    "94080_6030_00010",
    "94080_6160_00035",
    "94080_8115_00082",
)


class TestDatasetKeys:
    def test_the_parcels_the_e2e_creates_sites_from_are_there(self, dataset: dict):
        assert set(dataset["parcelle"]) == set(PARCELLES)
        for reference in PARCELLES:
            # without an emprise the creation answers 422: the row exists but
            # nothing can be computed from it
            assert dataset["parcelle"][reference]["emprise"] is not None

    def test_the_buildings_the_front_names_are_there(self, dataset: dict):
        assert set(dataset["rnb"]) == set(RNBS)

    def test_the_addresses_the_suggestions_return_are_there(self, dataset: dict):
        assert set(dataset["adresse"]) == set(ADRESSES)

    @pytest.mark.parametrize(
        ("key", "numero", "nom_voie"),
        [
            # the creation flow selects the option whose text holds "35"
            ("94080_6160_00035", 35, "Rue Mirabeau"),
            # and the second parcel is expected to bring "Rue Rabelais" along
            ("94080_6030_00010", 10, "Rue Rabelais"),
        ],
    )
    def test_the_two_streets_the_e2e_asserts_by_text(
        self, dataset: dict, key: str, numero: int, nom_voie: str
    ):
        row = dataset["adresse"][key]

        assert (row["numero"], row["nom_voie"]) == (numero, nom_voie)
        # a suggestion needs both to be displayable at all
        assert row["position"]["type"] == "Point"


class TestLinkedAddresses:
    """The suggestions are reached through ``rnb.cle_interop_ban``, not through
    geography: a building of the parcel carries the address key."""

    @pytest.mark.parametrize(
        ("rnb_id", "key"),
        [
            ("BM1TZPB6YQFZ", "94080_6160_00035"),
            ("EKC1W4JJJBV8", "94080_6160_00035"),
            ("6Z1RNJVX4CE7", "94080_6160_00035"),
            ("AA1TEST000001", "94080_6030_00010"),
        ],
    )
    def test_the_building_carries_its_address(
        self, dataset: dict, rnb_id: str, key: str
    ):
        assert dataset["rnb"][rnb_id]["cle_interop_ban"] == [key]
        assert key in dataset["adresse"]

    def test_a_building_without_address_is_kept_alone(self, dataset: dict):
        """``XX1NOADDR0001`` drives the "no address suggested, type one" case."""

        assert dataset["rnb"]["XX1NOADDR0001"]["cle_interop_ban"] == []
        # and it still has a position: the front draws it on the map
        assert dataset["rnb"]["XX1NOADDR0001"]["position"]["type"] == "Point"


class TestAppFixturesAgreement:
    """The dataset and the app fixtures describe the same Vincennes area: where
    they both know an address, they must not disagree — a site created from one
    and suggested from the other would be the same street with two spellings."""

    @pytest.mark.parametrize("key", ADRESSES)
    def test_a_shared_address_is_the_same_address(self, dataset: dict, key: str):
        app_addresses = {
            row["data"]["cle_interop_ban"]: row["data"]
            for row in yaml.safe_load(APP_ADRESSES.read_text(encoding="utf-8"))[
                "objects"
            ]
        }
        if key not in app_addresses:
            # the dataset holds addresses the app fixtures do not: only the
            # ones both know can disagree
            pytest.skip(f"{key} is not an app fixture")

        app_row = app_addresses[key]
        dataset_row = dataset["adresse"][key]

        assert dataset_row["numero"] == app_row["numero"]
        assert dataset_row["nom_voie"] == app_row["nom_voie"]
