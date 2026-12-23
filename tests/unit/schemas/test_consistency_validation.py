from pydantic import ValidationError
import pytest

from app.schemas.batiment import BatimentUpdate
from app.schemas.site import SiteUpdate


def test_site_update_consistency():
    # The site emprise is no longer an input: it is derived server-side from
    # the parcelles (referentiels API). Sending parcelles alone is valid;
    # omitting the field leaves the parcelles unchanged.
    SiteUpdate(nom="New Name")
    SiteUpdate(parcelles=["P1"])
    assert "emprise" not in SiteUpdate.model_fields

    # An API-managed site always has at least one parcelle: null/empty is
    # rejected (only the bulk import allows sites without parcelles).
    with pytest.raises(ValidationError):
        SiteUpdate(parcelles=None)
    with pytest.raises(ValidationError):
        SiteUpdate(parcelles=[])


def test_batiment_update_consistency():
    # Valid: both None
    BatimentUpdate(nom="New Name")

    # Valid: both provided
    BatimentUpdate(emprise={"type": "MultiPolygon", "coordinates": []}, rnbs=["R1"])

    # Invalid: only emprise
    with pytest.raises(ValidationError) as excinfo:
        BatimentUpdate(emprise={"type": "MultiPolygon", "coordinates": []})
    assert "L'emprise et les identifiants RNB doivent être tous deux présents" in str(
        excinfo.value
    )

    # Invalid: only rnbs
    with pytest.raises(ValidationError) as excinfo:
        BatimentUpdate(rnbs=["R1"])
    assert "L'emprise et les identifiants RNB doivent être tous deux présents" in str(
        excinfo.value
    )
