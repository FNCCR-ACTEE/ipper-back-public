"""Shared-edge detection of the RNB grouping (port of the front's turf logic)."""

from unittest.mock import AsyncMock, patch

import pytest
from shapely import Polygon

from app.exceptions.referentiel import ReferentielUnavailableError
from app.schemas.site_preparation import BatimentMcpCreate, SiteMcpCreate
from app.services.site_preparation import (
    _shared_segment_length,
    _sont_contigus,
    construire_site_create,
)


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        pytest.param(
            ((0, 0), (0, 10)), ((0, 0), (0, 10)), 10.0, id="two common corners"
        ),
        pytest.param(
            ((0, 0), (0, 10)), ((0, 10), (0, 0)), 10.0, id="opposite direction"
        ),
        pytest.param(
            ((0, 0), (0, 10)), ((0, 0), (0, 15)), 10.0, id="one common corner"
        ),
        pytest.param(((0, 0), (0, 10)), ((0, 2), (0, 15)), 8.0, id="shifted segments"),
        pytest.param(((0, 2), (0, 8)), ((0, 0), (0, 10)), 6.0, id="nested segment"),
        pytest.param(
            ((0, 0), (0, 10)), ((0, 10), (0, 20)), 0.0, id="end to end, no overlap"
        ),
        pytest.param(
            ((0, 0), (0, 10)), ((0.5, 0), (0.5, 10)), 0.0, id="parallel but 50 cm apart"
        ),
        pytest.param(((0, 0), (0, 10)), ((0, 0), (10, 0)), 0.0, id="perpendicular"),
    ],
)
def test_shared_segment_length(a, b, expected):
    # GIVEN two wall segments in projected metres
    # WHEN the shared length is computed
    length = _shared_segment_length(a[0], a[1], b[0], b[1])

    # THEN it is the colinear overlap, whatever the layout of the ends
    assert length == pytest.approx(expected, abs=1e-6)


def test_buildings_sharing_one_corner_are_contiguous():
    # GIVEN two footprints aligned on the street with different depths: their
    # common wall is 10 m long but they share a single corner
    left = Polygon([(0, 0), (0, 10), (-8, 10), (-8, 0)])
    right = Polygon([(0, 0), (0, 15), (6, 15), (6, 0)])

    # WHEN the contiguity is checked
    # THEN the shared wall (>= 4 m) makes them one building
    assert _sont_contigus(left, right)


def test_buildings_with_a_short_shared_wall_are_not_contiguous():
    # GIVEN two footprints sharing only a 2 m wall
    left = Polygon([(0, 0), (0, 2), (-8, 2), (-8, 0)])
    right = Polygon([(0, -5), (0, 2), (6, 2), (6, -5)])

    # WHEN the contiguity is checked
    # THEN they stay separate buildings
    assert not _sont_contigus(left, right)


@pytest.mark.asyncio
async def test_construire_site_create_propagates_referentiel_failure():
    # GIVEN a creation payload while the referentiel tables are unreadable
    payload = SiteMcpCreate(
        op_id="219200250",
        nom="Mairie",
        usage_principal="mairie",
        parcelles=["92025000AC0221"],
        batiments=[BatimentMcpCreate(nom="Hôtel de ville", rnb_ids=["PW27ZJBVP2P8"])],
    )

    # WHEN the SiteCreate payload is built
    # THEN the unavailable referentiel (503) is raised, not an "unknown RNB" 422
    with (
        patch(
            "app.services.site_preparation.fetch_rnb_emprises_batch",
            AsyncMock(side_effect=ReferentielUnavailableError("fetch_rnb")),
        ),
        pytest.raises(ReferentielUnavailableError),
    ):
        await construire_site_create(payload)
