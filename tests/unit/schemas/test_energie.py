"""Unit tests for the energy conversion referentiel schemas."""

from pydantic import ValidationError
import pytest

from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.schemas.energie import (
    FacteurConversionEnergieResponse,
    FacteursConversionEnergieResponse,
)


class TestFacteurConversionEnergieResponse:
    def test_serializes_in_camel_case(self):
        """GIVEN one line of the table
        WHEN dumped by alias
        THEN the energy key is typeEnergie and the rate a plain number."""
        line = FacteurConversionEnergieResponse(
            type_energie=EnergyTypeEnum.fioul_domestique,
            unit=EnergyStorageUnitEnum.litre,
            facteur=9.97,
        )
        assert line.model_dump(by_alias=True, mode="json") == {
            "typeEnergie": "fioul_domestique",
            "unit": "litre",
            "facteur": 9.97,
        }

    def test_rejects_a_non_positive_rate(self):
        """GIVEN a zero rate
        WHEN the line is built
        THEN validation fails: a rate of the decree is always positive."""
        with pytest.raises(ValidationError):
            FacteurConversionEnergieResponse(
                type_energie=EnergyTypeEnum.electricite,
                unit=EnergyStorageUnitEnum.kwh,
                facteur=0,
            )


class TestFacteursConversionEnergieResponse:
    def test_extends_the_list_response_with_version_and_source(self):
        """GIVEN the whole table response
        WHEN built
        THEN it carries items, total, version and source."""
        response = FacteursConversionEnergieResponse(
            items=[
                FacteurConversionEnergieResponse(
                    type_energie=EnergyTypeEnum.gaz_naturel,
                    unit=EnergyStorageUnitEnum.kwh,
                    facteur=0.9,
                )
            ],
            total=1,
            version="annexe-I-2024-02-01",
            source="Arrêté du 10 avril 2020, annexe I",
        )
        payload = response.model_dump(by_alias=True, mode="json")
        assert payload["total"] == 1
        assert payload["version"] == "annexe-I-2024-02-01"
        assert payload["items"][0]["typeEnergie"] == "gaz_naturel"
