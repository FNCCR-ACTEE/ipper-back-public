from datetime import date

from geoalchemy2.shape import from_shape
from pydantic import TypeAdapter, ValidationError
import pytest
from shapely.geometry import Point as ShapelyPoint

from app.controllers.v1.routes.pdl import update_pdl_examples
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.schemas.pdl import (
    PDLEauUpdate,
    PDLElectriciteUpdate,
    PDLGazNaturelUpdate,
    PDLOffNetworkUpdate,
    PDLRCURFUUpdate,
    PDLUpdate,
)


# PDLUpdateRequest is an annotated type, not a model, so we have to create
# a TypeAdapter around it to access .model_validate()
PDLUpdateRequestAdapter = TypeAdapter(PDLUpdate)


@pytest.fixture
def full_electricite_update_payload() -> dict:
    return {
        "typeEnergie": "electricite",
        "customIdentifier": "PDL_00007",
        "position": {
            "type": "Point",
            "coordinates": [2.4255611, 48.8481729],
        },
        "description": "PDL Description",
        "contrat": {
            "identifiant": "0000111",
            "fournisseur": "Enedis",
            "dateDebut": "2025-01-01",
            "dateFin": "2025-12-31",
            "tarif": "C1",
            "puissanceSouscrite": 9,
        },
        "marqueModele": "Linky",
        "dateMiseEnService": "2025-01-02",
        "distribution": {
            "items": [
                {
                    "siteId": "223e4567-e89b-12d3-a456-426614174000",
                    "batiments": [
                        {
                            "batimentId": "123e4567-e89b-12d3-a456-426614174000",
                            "percentage": 45,
                        },
                        {
                            "batimentId": "123e4567-e89b-12d3-a456-426614174001",
                            "percentage": 55,
                        },
                    ],
                },
            ],
        },
    }


@pytest.fixture
def full_gaz_naturel_update_payload() -> dict:
    return {
        "typeEnergie": "gaz_naturel",
        "customIdentifier": "PDL_00007",
        "position": {
            "type": "Point",
            "coordinates": [2.4255611, 48.8481729],
        },
        "description": "PDL Description",
        "contrat": {
            "identifiant": "0000111",
            "fournisseur": "Engie",
            "dateDebut": "2025-01-01",
            "dateFin": "2025-12-31",
            "consommationAnnuelleReference": 9000,
            "profilConsommation": "P011",
        },
        "marqueModele": "Autre",
        "dateMiseEnService": "2025-01-02",
        "distribution": {
            "items": [
                {
                    "siteId": "223e4567-e89b-12d3-a456-426614174000",
                    "batiments": [
                        {
                            "batimentId": "123e4567-e89b-12d3-a456-426614174000",
                            "percentage": 45,
                        },
                        {
                            "batimentId": "123e4567-e89b-12d3-a456-426614174001",
                            "percentage": 55,
                        },
                    ],
                },
            ],
        },
    }


@pytest.fixture
def full_rcu_update_payload() -> dict:
    return {
        "typeEnergie": "rcu",
        "customIdentifier": "PDL_00007",
        "position": {
            "type": "Point",
            "coordinates": [2.4255611, 48.8481729],
        },
        "description": "PDL Description",
        "contrat": {
            "identifiant": "0000111",
            "fournisseur": "CPCU",
            "dateDebut": "2025-01-01",
            "dateFin": "2025-12-31",
            "puissanceSouscrite": 15,
            "prestataireReseau": "Reseau CPCU",
            "sousStationAssociee": "Paris",
        },
        "marqueModele": "Autre",
        "dateMiseEnService": "2025-01-02",
        "distribution": {
            "items": [
                {
                    "siteId": "223e4567-e89b-12d3-a456-426614174000",
                    "batiments": [
                        {
                            "batimentId": "123e4567-e89b-12d3-a456-426614174000",
                            "percentage": 45,
                        },
                        {
                            "batimentId": "123e4567-e89b-12d3-a456-426614174001",
                            "percentage": 55,
                        },
                    ],
                },
            ],
        },
    }


@pytest.fixture
def full_propane_update_payload() -> dict:
    return {
        "typeEnergie": "propane",
        "customIdentifier": "PDL_00007",
        "unit": "m3",
        "position": {
            "type": "Point",
            "coordinates": [2.4255611, 48.8481729],
        },
        "description": "PDL Description",
        "contrat": {
            "identifiant": "0000111",
            "fournisseur": "Engine",
            "dateDebut": "2025-01-01",
            "dateFin": "2025-12-31",
        },
        "volumeDeStockage": 5000,
        "distribution": {
            "items": [
                {
                    "siteId": "223e4567-e89b-12d3-a456-426614174000",
                    "batiments": [
                        {
                            "batimentId": "123e4567-e89b-12d3-a456-426614174000",
                            "percentage": 45,
                        },
                        {
                            "batimentId": "123e4567-e89b-12d3-a456-426614174001",
                            "percentage": 55,
                        },
                    ],
                },
            ],
        },
    }


class TestPDLUpdateSchema:
    def test_route_examples(self):
        for example_name, example_data in update_pdl_examples.items():
            # There is no assert here, we only test that validate_python() runs
            # without raising
            _ = PDLUpdateRequestAdapter.validate_python(example_data["value"])

    def test_electricite_full(self, full_electricite_update_payload):
        result = PDLUpdateRequestAdapter.validate_python(
            full_electricite_update_payload
        )
        assert isinstance(result, PDLElectriciteUpdate)

        assert result.model_dump(exclude_unset=True) == {
            "type_energie": EnergyTypeEnum.electricite,
            "custom_identifier": "PDL_00007",
            "position": from_shape(ShapelyPoint([2.4255611, 48.8481729])),
            "unit": "kwh",
            "description": "PDL Description",
            "identifiant_contrat": "0000111",
            "fournisseur": "Enedis",
            "date_debut_contrat": date(2025, 1, 1),
            "date_fin_contrat": date(2025, 12, 31),
            "puissance_souscrite": 9,
            "tarif": "C1",
            "marque_modele": "Linky",
            "date_mise_en_service": date(2025, 1, 2),
        }

    def test_gaz_naturel_full(self, full_gaz_naturel_update_payload):
        result = PDLUpdateRequestAdapter.validate_python(
            full_gaz_naturel_update_payload
        )
        assert isinstance(result, PDLGazNaturelUpdate)

        assert result.model_dump(exclude_unset=True) == {
            "type_energie": EnergyTypeEnum.gaz_naturel,
            "custom_identifier": "PDL_00007",
            "position": from_shape(ShapelyPoint([2.4255611, 48.8481729])),
            "description": "PDL Description",
            "identifiant_contrat": "0000111",
            "fournisseur": "Engie",
            "date_debut_contrat": date(2025, 1, 1),
            "date_fin_contrat": date(2025, 12, 31),
            "consommation_annuelle_reference": 9000,
            "profil_consommation": "P011",
            "marque_modele": "Autre",
            "date_mise_en_service": date(2025, 1, 2),
        }

    @pytest.mark.parametrize("unit", ["m3", "kwh"])
    def test_gaz_naturel_keeps_chosen_unit(self, unit):
        result = PDLUpdateRequestAdapter.validate_python(
            {"typeEnergie": "gaz_naturel", "unit": unit}
        )
        assert isinstance(result, PDLGazNaturelUpdate)
        assert result.model_dump(exclude_unset=True)["unit"] == unit

    def test_gaz_naturel_without_unit_leaves_it_untouched(self):
        result = PDLUpdateRequestAdapter.validate_python(
            {"typeEnergie": "gaz_naturel", "description": "PDL Description"}
        )
        assert "unit" not in result.model_dump(exclude_unset=True)

    def test_gaz_naturel_rejects_unit_outside_m3_and_kwh(self):
        with pytest.raises(ValidationError) as e:
            PDLUpdateRequestAdapter.validate_python(
                {"typeEnergie": "gaz_naturel", "unit": "kg"}
            )

        assert "invalid unit for type_energie=gaz_naturel" in e.value.errors()[0]["msg"]

    def test_rcu_full(self, full_rcu_update_payload):
        result = PDLUpdateRequestAdapter.validate_python(full_rcu_update_payload)
        assert isinstance(result, PDLRCURFUUpdate)

        assert result.model_dump(exclude_unset=True) == {
            "type_energie": EnergyTypeEnum.rcu,
            "custom_identifier": "PDL_00007",
            "position": from_shape(ShapelyPoint([2.4255611, 48.8481729])),
            "unit": "kwh",
            "description": "PDL Description",
            "identifiant_contrat": "0000111",
            "fournisseur": "CPCU",
            "date_debut_contrat": date(2025, 1, 1),
            "date_fin_contrat": date(2025, 12, 31),
            "puissance_souscrite": 15,
            "prestataire_reseau": "Reseau CPCU",
            "sous_station_associee": "Paris",
            "marque_modele": "Autre",
            "date_mise_en_service": date(2025, 1, 2),
        }

    def test_propane_full(self, full_propane_update_payload):
        result = PDLUpdateRequestAdapter.validate_python(full_propane_update_payload)
        assert isinstance(result, PDLOffNetworkUpdate)

        assert result.model_dump(exclude_unset=True) == {
            "type_energie": EnergyTypeEnum.propane,
            "custom_identifier": "PDL_00007",
            "position": from_shape(ShapelyPoint([2.4255611, 48.8481729])),
            "unit": "m3",
            "description": "PDL Description",
            "identifiant_contrat": "0000111",
            "fournisseur": "Engine",
            "date_debut_contrat": date(2025, 1, 1),
            "date_fin_contrat": date(2025, 12, 31),
            "volume_de_stockage": 5000,
        }

    def test_minimal_payload(self):
        payload = {
            "typeEnergie": "fioul_domestique",
        }

        result = PDLUpdateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLOffNetworkUpdate)

        assert result.model_dump(exclude_unset=True) == {
            "type_energie": EnergyTypeEnum.fioul_domestique
        }


class TestPDLEauUpdateSchema:
    """Water meter update: unit fixed to m³, no contract, number editable."""

    def test_minimal_payload(self):
        result = PDLUpdateRequestAdapter.validate_python({"typeEnergie": "eau"})

        assert isinstance(result, PDLEauUpdate)
        assert result.model_dump(exclude_unset=True) == {
            "type_energie": EnergyTypeEnum.eau,
            "unit": EnergyStorageUnitEnum.m3,
        }

    def test_update_the_number_and_the_water_operator(self):
        result = PDLUpdateRequestAdapter.validate_python(
            {
                "typeEnergie": "eau",
                "pdlIdentifier": "CPT-EAU-2027",
                "distributeurEau": "Saur",
                "description": "Compteur remplacé",
            }
        )

        dumped = result.model_dump(exclude_unset=True)
        assert dumped["pdl_identifier"] == "CPT-EAU-2027"
        assert dumped["distributeur_eau"] == "Saur"
        assert dumped["description"] == "Compteur remplacé"

    def test_one_field_does_not_clear_the_others(self):
        result = PDLUpdateRequestAdapter.validate_python(
            {"typeEnergie": "eau", "description": "Nouvelle description"}
        )

        assert set(result.model_dump(exclude_unset=True)) == {
            "type_energie",
            "unit",
            "description",
        }

    @pytest.mark.parametrize("pdl_identifier", ["EAU1", "A" * 31, "EAU 2027"])
    def test_refuses_an_identifier_outside_the_rules(self, pdl_identifier):
        with pytest.raises(ValidationError) as e:
            PDLUpdateRequestAdapter.validate_python(
                {"typeEnergie": "eau", "pdlIdentifier": pdl_identifier}
            )

        assert e.value.errors()[0]["loc"] == ("eau", "pdlIdentifier")

    def test_refuses_an_explicit_null_identifier(self):
        with pytest.raises(ValidationError) as e:
            PDLUpdateRequestAdapter.validate_python(
                {"typeEnergie": "eau", "pdlIdentifier": None}
            )

        assert e.value.errors()[0]["loc"] == ("eau", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "value_error.none_forbidden"

    def test_unit_cannot_be_another_one(self):
        result = PDLUpdateRequestAdapter.validate_python(
            {"typeEnergie": "eau", "unit": "kwh"}
        )

        assert result.model_dump()["unit"] == EnergyStorageUnitEnum.m3

    def test_refuses_a_contract(self):
        with pytest.raises(ValidationError) as e:
            PDLUpdateRequestAdapter.validate_python(
                {"typeEnergie": "eau", "contrat": {"fournisseur": "Veolia"}}
            )

        assert e.value.errors()[0]["loc"] == ("eau", "contrat")
