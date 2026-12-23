from datetime import date

from geoalchemy2.shape import from_shape
from pydantic import TypeAdapter, ValidationError
import pytest
from shapely.geometry import Point as ShapelyPoint

from app.controllers.v1.routes.pdl import create_pdl_examples
from app.enums.energy_type import EnergyTypeEnum
from app.enums.type_rattachement_pdl import TypeRattachementPDLEnum
from app.schemas.pdl import (
    PDLCreate,
    PDLEauCreate,
    PDLElectriciteCreate,
    PDLGazNaturelCreate,
    PDLOffNetworkCreate,
    PDLRCURFUCreate,
)


# PDLCreateRequest is an annotated type, not a model, so we have to create
# a TypeAdapter around it to access .model_validate()
PDLCreateRequestAdapter = TypeAdapter(PDLCreate)


@pytest.fixture
def valid_eau_create_payload() -> dict:
    return {
        "opId": "123456789",
        "typeEnergie": "eau",
        "pdlIdentifier": "CPT-EAU-01",
        "distribution": {
            "items": [],
        },
    }


class TestPDLEauCreateSchema:
    """Water meter creation: meter number only, unit m³, no contract."""

    def test_minimal(self, valid_eau_create_payload):
        result = PDLCreateRequestAdapter.validate_python(valid_eau_create_payload)

        assert isinstance(result, PDLEauCreate)
        assert result.model_dump()["unit"] == "m3"
        assert result.distributeur_eau is None

    def test_full(self, valid_eau_create_payload):
        payload = valid_eau_create_payload
        payload.update(
            {
                "customIdentifier": "EAU_00001",
                "distributeurEau": "Veolia",
                "description": "Compteur de l'entrée",
            }
        )

        result = PDLCreateRequestAdapter.validate_python(payload)
        dumped = result.model_dump()

        assert dumped["custom_identifier"] == "EAU_00001"
        assert dumped["distributeur_eau"] == "Veolia"
        assert dumped["description"] == "Compteur de l'entrée"
        # No contract column is filled for a water meter
        assert "contrat" not in dumped
        assert "fournisseur" not in dumped
        assert "identifiant_contrat" not in dumped

    def test_requires_pdl_identifier(self, valid_eau_create_payload):
        payload = valid_eau_create_payload
        payload.pop("pdlIdentifier")

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("eau", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "missing"

    @pytest.mark.parametrize(
        "pdl_identifier",
        ["EAU-1", "12345", "a" * 30, "CPT-EAU-0000000001"],
    )
    def test_accepts_letters_digits_and_hyphen(
        self, valid_eau_create_payload, pdl_identifier
    ):
        payload = valid_eau_create_payload
        payload.update({"pdlIdentifier": pdl_identifier})

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert result.pdl_identifier == pdl_identifier

    @pytest.mark.parametrize(
        "pdl_identifier",
        ["EAU 1234", "EAU_1234", "EAU.1234", "/12345", "-----"],
    )
    def test_refuses_other_characters(self, valid_eau_create_payload, pdl_identifier):
        payload = valid_eau_create_payload
        payload.update({"pdlIdentifier": pdl_identifier})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("eau", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_pattern_mismatch"

    def test_refuses_identifier_shorter_than_five(self, valid_eau_create_payload):
        payload = valid_eau_create_payload
        payload.update({"pdlIdentifier": "EAU1"})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert e.value.errors()[0]["loc"] == ("eau", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_pattern_mismatch"

    def test_refuses_identifier_longer_than_thirty(self, valid_eau_create_payload):
        payload = valid_eau_create_payload
        payload.update({"pdlIdentifier": "A" * 31})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert e.value.errors()[0]["loc"] == ("eau", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_pattern_mismatch"

    def test_unit_is_always_m3(self, valid_eau_create_payload):
        payload = valid_eau_create_payload
        payload.update({"unit": "kg"})

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert result.model_dump()["unit"] == "m3"

    def test_refuses_a_contract(self, valid_eau_create_payload):
        payload = valid_eau_create_payload
        payload.update({"contrat": {"fournisseur": "Veolia"}})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert e.value.errors()[0]["loc"] == ("eau", "contrat")

    def test_distribution_is_mandatory(self, valid_eau_create_payload):
        payload = valid_eau_create_payload
        payload.pop("distribution")

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert e.value.errors()[0]["loc"] == ("eau",)


@pytest.fixture
def valid_electricite_create_payload() -> dict:
    return {
        "opId": "123456789",
        "typeEnergie": "electricite",
        "pdlIdentifier": "12345678901235",
        "distribution": {
            "items": [],
        },
    }


@pytest.fixture
def valid_gaz_naturel_create_payload() -> dict:
    return {
        "opId": "123456789",
        "typeEnergie": "gaz_naturel",
        "pdlIdentifier": "12345678901235",
        "distribution": {
            "items": [],
        },
    }


@pytest.fixture
def valid_rcu_create_payload() -> dict:
    return {
        "opId": "123456789",
        "typeEnergie": "rcu",
        "pdlIdentifier": "12345678901235",
        "distribution": {
            "items": [],
        },
    }


@pytest.fixture
def valid_propane_create_payload() -> dict:
    return {
        "opId": "123456789",
        "typeEnergie": "propane",
        "pdlIdentifier": "PDL_00007",
        "unit": "kg",
        "distribution": {
            "items": [],
        },
    }


@pytest.fixture
def valid_bois_create_payload() -> dict:
    return {
        "opId": "123456789",
        "typeEnergie": "pellets",
        "pdlIdentifier": "PDL_00007",
        "unit": "kg",
        "distribution": {
            "items": [],
        },
    }


class TestPDLCreateSchema:
    def test_route_examples(self):
        for example_name, example_data in create_pdl_examples.items():
            # There is no assert here, we only test that validate_python() runs
            # without raising
            _ = PDLCreateRequestAdapter.validate_python(example_data["value"])

    def test_electricite_full(self):
        payload = {
            "opId": "123456789",
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901235",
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

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLElectriciteCreate)

        assert result.model_dump() == {
            "op_id": "123456789",
            "type_rattachement": TypeRattachementPDLEnum.sites_batiments,
            "type_energie": EnergyTypeEnum.electricite,
            "pdl_identifier": "12345678901235",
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
            "est_communicant": False,
            "description_equipements": None,
        }

    def test_electricite_minimal(self, valid_electricite_create_payload):
        result = PDLCreateRequestAdapter.validate_python(
            valid_electricite_create_payload
        )
        assert isinstance(result, PDLElectriciteCreate)

        assert result.model_dump() == {
            "op_id": "123456789",
            "type_rattachement": TypeRattachementPDLEnum.sites_batiments,
            "type_energie": EnergyTypeEnum.electricite,
            "pdl_identifier": "12345678901235",
            "custom_identifier": None,
            "position": None,
            "unit": "kwh",
            "description": None,
            "identifiant_contrat": None,
            "fournisseur": None,
            "date_debut_contrat": None,
            "date_fin_contrat": None,
            "puissance_souscrite": None,
            "tarif": None,
            "marque_modele": None,
            "date_mise_en_service": None,
            "est_communicant": False,
            "description_equipements": None,
        }

    def test_electricite_requires_pdl_identifier(
        self, valid_electricite_create_payload
    ):
        payload = valid_electricite_create_payload
        payload.pop("pdlIdentifier")

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("electricite", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "missing"

    @pytest.mark.parametrize(
        "pdl_identifier",
        ["ABC-12345", "abc12", "A" * 30, "12345678901234"],
    )
    def test_electricite_accepts_alphanumeric_pdl_identifier(
        self, valid_electricite_create_payload, pdl_identifier
    ):
        payload = valid_electricite_create_payload
        payload.update({"pdlIdentifier": pdl_identifier})

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLElectriciteCreate)
        assert result.pdl_identifier == pdl_identifier

    @pytest.mark.parametrize(
        "pdl_identifier",
        ["ABC 12345", "ABC@12345", "ABC.12345", "-----", "----------"],
    )
    def test_electricite_validates_pdl_identifier_format(
        self, valid_electricite_create_payload, pdl_identifier
    ):
        payload = valid_electricite_create_payload
        payload.update({"pdlIdentifier": pdl_identifier})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("electricite", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_pattern_mismatch"

    def test_electricite_validates_pdl_identifier_min_length(
        self, valid_electricite_create_payload
    ):
        payload = valid_electricite_create_payload
        payload.update({"pdlIdentifier": "AB12"})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("electricite", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_pattern_mismatch"

    def test_electricite_validates_pdl_identifier_max_length(
        self, valid_electricite_create_payload
    ):
        payload = valid_electricite_create_payload
        payload.update({"pdlIdentifier": "A" * 31})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("electricite", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_pattern_mismatch"

    def test_electricite_ignores_unit(self, valid_electricite_create_payload):
        payload = valid_electricite_create_payload
        payload.update({"unit": "kg"})

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLElectriciteCreate)
        assert result.model_dump()["unit"] == "kwh"

    def test_gaz_naturel_full(self):
        payload = {
            "opId": "123456789",
            "typeEnergie": "gaz_naturel",
            "pdlIdentifier": "12345678901235",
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

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLGazNaturelCreate)

        assert result.model_dump() == {
            "op_id": "123456789",
            "type_rattachement": TypeRattachementPDLEnum.sites_batiments,
            "type_energie": EnergyTypeEnum.gaz_naturel,
            "pdl_identifier": "12345678901235",
            "custom_identifier": "PDL_00007",
            "position": from_shape(ShapelyPoint([2.4255611, 48.8481729])),
            "unit": "kwh",
            "description": "PDL Description",
            "identifiant_contrat": "0000111",
            "fournisseur": "Engie",
            "date_debut_contrat": date(2025, 1, 1),
            "date_fin_contrat": date(2025, 12, 31),
            "consommation_annuelle_reference": 9000,
            "profil_consommation": "P011",
            "marque_modele": "Autre",
            "date_mise_en_service": date(2025, 1, 2),
            "est_communicant": False,
            "option_tarifaire": None,
        }

    def test_gaz_naturel_minimal(self, valid_gaz_naturel_create_payload):
        result = PDLCreateRequestAdapter.validate_python(
            valid_gaz_naturel_create_payload
        )
        assert isinstance(result, PDLGazNaturelCreate)

        assert result.model_dump() == {
            "op_id": "123456789",
            "type_rattachement": TypeRattachementPDLEnum.sites_batiments,
            "type_energie": EnergyTypeEnum.gaz_naturel,
            "pdl_identifier": "12345678901235",
            "custom_identifier": None,
            "position": None,
            "unit": "kwh",
            "description": None,
            "identifiant_contrat": None,
            "fournisseur": None,
            "date_debut_contrat": None,
            "date_fin_contrat": None,
            "consommation_annuelle_reference": None,
            "profil_consommation": None,
            "marque_modele": None,
            "date_mise_en_service": None,
            "est_communicant": False,
            "option_tarifaire": None,
        }

    def test_gaz_naturel_requires_pdl_identifier(
        self, valid_gaz_naturel_create_payload
    ):
        payload = valid_gaz_naturel_create_payload
        payload.pop("pdlIdentifier")

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("gaz_naturel", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "missing"

    @pytest.mark.parametrize(
        "pdl_identifier",
        ["GRT-GAZ-01", "gaz12", "G" * 30, "12345678901234"],
    )
    def test_gaz_naturel_accepts_alphanumeric_pdl_identifier(
        self, valid_gaz_naturel_create_payload, pdl_identifier
    ):
        payload = valid_gaz_naturel_create_payload
        payload.update({"pdlIdentifier": pdl_identifier})

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLGazNaturelCreate)
        assert result.pdl_identifier == pdl_identifier

    @pytest.mark.parametrize(
        "pdl_identifier",
        ["GAZ 12345", "GAZ@12345", "GAZ.12345", "-----", "----------"],
    )
    def test_gaz_naturel_validates_pdl_identifier_format(
        self, valid_gaz_naturel_create_payload, pdl_identifier
    ):
        payload = valid_gaz_naturel_create_payload
        payload.update({"pdlIdentifier": pdl_identifier})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("gaz_naturel", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_pattern_mismatch"

    def test_gaz_naturel_validates_pdl_identifier_min_length(
        self, valid_gaz_naturel_create_payload
    ):
        payload = valid_gaz_naturel_create_payload
        payload.update({"pdlIdentifier": "GZ12"})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("gaz_naturel", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_pattern_mismatch"

    def test_gaz_naturel_validates_pdl_identifier_max_length(
        self, valid_gaz_naturel_create_payload
    ):
        payload = valid_gaz_naturel_create_payload
        payload.update({"pdlIdentifier": "G" * 31})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("gaz_naturel", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_pattern_mismatch"

    @pytest.mark.parametrize("unit", ["m3", "kwh"])
    def test_gaz_naturel_keeps_chosen_unit(
        self, valid_gaz_naturel_create_payload, unit
    ):
        payload = valid_gaz_naturel_create_payload
        payload.update({"unit": unit})

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLGazNaturelCreate)
        assert result.model_dump()["unit"] == unit

    def test_gaz_naturel_defaults_to_kwh_without_unit(
        self, valid_gaz_naturel_create_payload
    ):
        result = PDLCreateRequestAdapter.validate_python(
            valid_gaz_naturel_create_payload
        )
        assert isinstance(result, PDLGazNaturelCreate)
        assert result.model_dump()["unit"] == "kwh"

    def test_gaz_naturel_rejects_unit_outside_m3_and_kwh(
        self, valid_gaz_naturel_create_payload
    ):
        payload = valid_gaz_naturel_create_payload
        payload.update({"unit": "kg"})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert "invalid unit for type_energie=gaz_naturel" in e.value.errors()[0]["msg"]

    def test_rcu_full(self):
        payload = {
            "opId": "123456789",
            "typeEnergie": "rcu",
            "pdlIdentifier": "12345678901235",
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

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLRCURFUCreate)

        assert result.model_dump() == {
            "op_id": "123456789",
            "type_rattachement": TypeRattachementPDLEnum.sites_batiments,
            "type_energie": EnergyTypeEnum.rcu,
            "pdl_identifier": "12345678901235",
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

    def test_rcu_minimal(self, valid_rcu_create_payload):
        result = PDLCreateRequestAdapter.validate_python(valid_rcu_create_payload)
        assert isinstance(result, PDLRCURFUCreate)

        assert result.model_dump() == {
            "op_id": "123456789",
            "type_rattachement": TypeRattachementPDLEnum.sites_batiments,
            "type_energie": EnergyTypeEnum.rcu,
            "pdl_identifier": "12345678901235",
            "custom_identifier": None,
            "position": None,
            "unit": "kwh",
            "description": None,
            "identifiant_contrat": None,
            "fournisseur": None,
            "date_debut_contrat": None,
            "date_fin_contrat": None,
            "puissance_souscrite": None,
            "prestataire_reseau": None,
            "sous_station_associee": None,
            "marque_modele": None,
            "date_mise_en_service": None,
        }

    def test_rcu_requires_pdl_identifier(self, valid_rcu_create_payload):
        payload = valid_rcu_create_payload
        payload.pop("pdlIdentifier")

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("rcu_rfu", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "missing"

    def test_rcu_ignores_unit(self, valid_rcu_create_payload):
        payload = valid_rcu_create_payload
        payload.update({"unit": "kg"})

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLRCURFUCreate)
        assert result.model_dump()["unit"] == "kwh"

    def test_propane_full(self):
        payload = {
            "opId": "123456789",
            "typeEnergie": "propane",
            "pdlIdentifier": "12345",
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

        result = PDLCreateRequestAdapter.validate_python(payload)
        assert isinstance(result, PDLOffNetworkCreate)

        assert result.model_dump() == {
            "op_id": "123456789",
            "type_rattachement": TypeRattachementPDLEnum.sites_batiments,
            "type_energie": EnergyTypeEnum.propane,
            "pdl_identifier": "12345",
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

    def test_propane_minimal(self, valid_propane_create_payload):
        result = PDLCreateRequestAdapter.validate_python(valid_propane_create_payload)
        assert isinstance(result, PDLOffNetworkCreate)

        assert result.model_dump() == {
            "op_id": "123456789",
            "type_rattachement": TypeRattachementPDLEnum.sites_batiments,
            "type_energie": EnergyTypeEnum.propane,
            "pdl_identifier": "PDL_00007",
            "custom_identifier": None,
            "position": None,
            "unit": "kg",
            "description": None,
            "identifiant_contrat": None,
            "fournisseur": None,
            "date_debut_contrat": None,
            "date_fin_contrat": None,
            "volume_de_stockage": None,
        }

    def test_propane_requires_pdl_identifier(self, valid_propane_create_payload):
        payload = valid_propane_create_payload
        payload.pop("pdlIdentifier")

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("hors_reseau", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "missing"

    def test_propane_validates_pdl_identifier_max_length(
        self, valid_propane_create_payload
    ):
        payload = valid_propane_create_payload
        payload.update({"pdlIdentifier": "123456789012345678901"})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("hors_reseau", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_too_long"

    @pytest.mark.parametrize(
        "type_energie", ["propane", "butane", "gaz_naturel_liquefie"]
    )
    def test_off_network_gas_unit(self, valid_propane_create_payload, type_energie):
        payload = valid_propane_create_payload
        payload.update({"typeEnergie": type_energie, "unit": "m3"})
        result = PDLCreateRequestAdapter.validate_python(valid_propane_create_payload)
        assert isinstance(result, PDLOffNetworkCreate)
        assert result.model_dump()["unit"] == "m3"

        payload = valid_propane_create_payload
        payload.update({"typeEnergie": type_energie, "unit": "invalid_unit"})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(valid_propane_create_payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("hors_reseau",)
        assert e.value.errors()[0]["type"] == "value_error"
        assert "invalid unit for type_energie" in e.value.errors()[0]["msg"]

    valid_units = [
        ("plaquettes_industrie", "kg"),
        ("plaquettes_forestieres", "kg"),
        ("pellets", "kg"),
        ("bois_buches", "stere"),
        ("fioul_domestique", "litre"),
        ("charbon_agglomeres_briquettes", "kwh"),
        ("autres_combustibles_fossiles", "kwh"),
    ]

    @pytest.mark.parametrize("type_energie,valid_unit", valid_units)
    def test_off_network_default_units(
        self, valid_bois_create_payload, type_energie, valid_unit
    ):
        payload = valid_bois_create_payload
        payload.update(
            {
                "typeEnergie": type_energie,
                "unit": valid_unit,
            }
        )
        result = PDLCreateRequestAdapter.validate_python(valid_bois_create_payload)
        assert isinstance(result, PDLOffNetworkCreate)
        assert result.model_dump()["unit"] == valid_unit

    def test_invalid_distribution(self, valid_bois_create_payload):
        payload = valid_bois_create_payload
        payload.update(
            {
                "distribution": {
                    "items": [
                        {
                            "siteId": "223e4567-e89b-12d3-a456-426614174000",
                            "batiments": [
                                {
                                    "batimentId": "123e4567-e89b-12d3-a456-426614174000",
                                    "percentage": -1,
                                },
                            ],
                        },
                    ],
                },
            }
        )
        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["type"] == "greater_than_equal"
        assert (
            "Input should be greater than or equal to 0" in e.value.errors()[0]["msg"]
        )

    def test_distribution_rejects_site_at_0_percent(self, valid_bois_create_payload):
        """A selected site must carry a strictly positive share in sites mode."""
        payload = valid_bois_create_payload
        payload.update(
            {
                "distribution": {
                    "items": [
                        {
                            "siteId": "223e4567-e89b-12d3-a456-426614174000",
                            "percentage": 70,
                        },
                        {
                            "siteId": "223e4567-e89b-12d3-a456-426614174001",
                            "percentage": 0,
                        },
                    ],
                },
            }
        )
        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["type"] == "greater_than"
        assert "Input should be greater than 0" in e.value.errors()[0]["msg"]

    def test_distribution_rejects_site_with_all_batiments_at_0(
        self, valid_bois_create_payload
    ):
        """In batiments mode a site needs at least one batiment above 0 %."""
        payload = valid_bois_create_payload
        payload.update(
            {
                "distribution": {
                    "items": [
                        {
                            "siteId": "223e4567-e89b-12d3-a456-426614174000",
                            "batiments": [
                                {
                                    "batimentId": "123e4567-e89b-12d3-a456-426614174000",
                                    "percentage": 0,
                                },
                                {
                                    "batimentId": "123e4567-e89b-12d3-a456-426614174001",
                                    "percentage": 0,
                                },
                            ],
                        },
                    ],
                },
            }
        )
        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert (
            "Each site must have at least one batiment with a percentage above 0"
            in e.value.errors()[0]["msg"]
        )

    def test_distribution_accepts_batiment_at_0_when_site_is_served(
        self, valid_bois_create_payload
    ):
        """A batiment not served by the PDL may stay at 0 % next to a served one."""
        payload = valid_bois_create_payload
        payload.update(
            {
                "distribution": {
                    "items": [
                        {
                            "siteId": "223e4567-e89b-12d3-a456-426614174000",
                            "batiments": [
                                {
                                    "batimentId": "123e4567-e89b-12d3-a456-426614174000",
                                    "percentage": 0,
                                },
                                {
                                    "batimentId": "123e4567-e89b-12d3-a456-426614174001",
                                    "percentage": 60,
                                },
                            ],
                        },
                    ],
                },
            }
        )
        pdl = PDLCreateRequestAdapter.validate_python(payload)
        assert len(pdl.distribution.items[0].batiments) == 2

    def test_empty_fields(
        self,
        valid_bois_create_payload,
    ):
        payload = valid_bois_create_payload
        payload.update({"pdlIdentifier": ""})

        with pytest.raises(ValidationError) as e:
            PDLCreateRequestAdapter.validate_python(payload)

        assert len(e.value.errors()) == 1
        assert e.value.errors()[0]["loc"] == ("hors_reseau", "pdlIdentifier")
        assert e.value.errors()[0]["type"] == "string_too_short"
        assert "String should have at least 1 character" in e.value.errors()[0]["msg"]
