"""Validation of the MCP site payloads."""

from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from app.exceptions.batiment import (
    SurfaceChauffeeValidationError,
    SurfacePlancherValidationError,
)
from app.schemas.batiment import BatimentUpdate
from app.schemas.site_preparation import (
    BatimentMcpCreate,
    BatimentMcpUpdate,
    SiteMcpUpdate,
)
import app.services.batiment as batiment_service


def test_batiment_mcp_create_accepts_a_surface_above_plancher():
    # GIVEN a building whose heated surface exceeds its floor surface
    # WHEN the payload is validated
    # THEN the schema accepts it: the cross-field rule needs the persisted
    #      values and lives in the service, which the creation path
    #      (``create_site_with_batiments``) calls before any write, with the
    #      index of the item
    payload = BatimentMcpCreate(
        nom="Annexe",
        rnb_ids=["EZ47J89JZ577"],
        surface_plancher=100,
        surface_chauffee=200,
    )

    assert payload.surface_chauffee == 200

    with pytest.raises(SurfaceChauffeeValidationError) as exc_info:
        batiment_service.check_payload_surfaces_within_plancher(
            surface_plancher=payload.surface_plancher,
            surface_chauffee=payload.surface_chauffee,
            surface_refroidie=payload.surface_refroidie,
            loc_prefix=("body", "batiments", 0),
        )

    assert exc_info.value.errors[0]["loc"] == (
        "body",
        "batiments",
        0,
        "surfaceChauffee",
    )


def test_site_mcp_update_rejects_null_parcelles():
    # GIVEN a partial update clearing the parcels with an explicit null
    # WHEN the payload is validated
    # THEN it is rejected: a site always keeps at least one parcel
    with pytest.raises(ValidationError, match="au moins une parcelle"):
        SiteMcpUpdate.model_validate({"parcelles": None})


def test_site_mcp_update_omitted_fields_are_not_set():
    # GIVEN a partial update carrying only a new name
    payload = SiteMcpUpdate.model_validate({"nom": "Groupe scolaire"})

    # WHEN the fields actually sent are read
    # THEN only the name is part of the update
    assert payload.model_dump(exclude_unset=True) == {"nom": "Groupe scolaire"}


def test_batiment_mcp_update_surfaces_are_checked_against_the_stored_plancher():
    # GIVEN a building update from the MCP lowering the floor surface below the
    #       heated surface already recorded on the building
    payload = BatimentMcpUpdate.model_validate({"surfacePlancher": 50})
    stored = SimpleNamespace(
        surface_plancher=None, surface_chauffee=80.0, surface_refroidie=None
    )
    # The update route validates the MCP fields as a BatimentUpdate before
    # calling the service, so the rule sees the same values.
    update = BatimentUpdate.model_validate(payload.model_dump(exclude_unset=True))

    # WHEN the service enforces the cross-field rule
    with pytest.raises(SurfacePlancherValidationError) as exc_info:
        batiment_service.check_surface_chauffee_consistency(
            stored, update.model_dump(exclude_unset=True)
        )

    # THEN the error names the field to correct
    assert exc_info.value.errors[0]["loc"] == ("body", "surfacePlancher")
