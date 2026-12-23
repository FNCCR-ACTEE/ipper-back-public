"""Unit tests for the cooled surface of a building."""

import pytest

from app.schemas.batiment import BatimentCreate, BatimentUpdate


def _create_payload(**overrides):
    payload = {
        "nom": "Gymnase",
        "emprise": {
            "type": "MultiPolygon",
            "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
        },
        "rnbs": ["RNB_001"],
        "surface_plancher": 1000.0,
    }
    payload.update(overrides)
    return payload


class TestSurfaceRefroidie:
    def test_create_accepts_a_cooled_surface_below_the_floor_area(self):
        """GIVEN a cooled surface below the floor area
        WHEN the create payload is validated
        THEN it is kept, rounded to two decimals."""
        batiment = BatimentCreate(**_create_payload(surface_refroidie=249.999))
        assert batiment.surface_refroidie == 250.0

    def test_create_accepts_a_cooled_surface_above_the_floor_area(self):
        """GIVEN a cooled surface above the floor area
        WHEN the create payload is validated
        THEN the schema accepts it: the cross-field rule lives in the service,
        which rejects it with the loc of the field (see
        ``check_payload_surfaces_within_plancher``)."""
        payload = BatimentCreate(**_create_payload(surface_refroidie=1200.0))

        assert payload.surface_refroidie == 1200.0

    def test_update_only_cooled_surface_is_accepted_by_the_schema(self):
        """GIVEN a patch with only the cooled surface
        WHEN validated
        THEN the schema accepts it (the service checks against the stored floor area)."""
        assert BatimentUpdate(surface_refroidie=30.0).surface_refroidie == 30.0

    def test_update_rejects_negative_cooled_surface(self):
        """GIVEN a negative cooled surface
        WHEN validated
        THEN it is rejected."""
        with pytest.raises(ValueError):
            BatimentUpdate(surface_refroidie=-1.0)
