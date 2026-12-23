"""Unit tests for the non-committing batiment cores (IS-1847).

``apply_batiment_update`` is the shared core of ``PATCH /batiments/{id}`` and
of the batiments reconfiguration of ``PATCH /sites/{id}``: it writes in the
session, never commits, and reports what changed for the post-commit audits.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

from geoalchemy2 import WKBElement
from geoalchemy2.shape import from_shape
from pydantic import ValidationError
import pytest
from shapely import MultiPolygon, Polygon
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.geo import SRID_WGS_84
from app.enums.batiment_pdl_effet import BatimentPdlEffetEnum
from app.enums.distribution_mode import DistributionModeEnum
from app.exceptions.batiment import (
    SurfaceChauffeeValidationError,
    SurfacePlancherValidationError,
    SurfaceRefroidieValidationError,
)
from app.models.batiment import Batiment, BatimentRNB
from app.schemas.batiment import BatimentUpdate
from app.services.batiment import (
    apply_batiment_update,
    build_pdl_dissociation_outcome,
    check_payload_surfaces_within_plancher,
    check_surface_chauffee_consistency,
)
from app.services.distribution_pdl import (
    DistributionRowSnapshot,
    PdlDissociationPlan,
)


def _square(x0, y0, x1, y1):
    return MultiPolygon([Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])])


_SQUARE_GEOJSON = {
    "type": "MultiPolygon",
    "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
}
# Same square, ring starting at another vertex: equal shape, different bytes
_SQUARE_GEOJSON_ROTATED = {
    "type": "MultiPolygon",
    "coordinates": [[[[1, 0], [1, 1], [0, 1], [0, 0], [1, 0]]]],
}


def _batiment(*rnbs, emprise=_square(0, 0, 1, 1), **kwargs) -> Batiment:
    return Batiment(
        id=uuid4(),
        site_id=uuid4(),
        nom="Bâtiment A",
        surface_plancher=100.0,
        emprise=from_shape(emprise, srid=SRID_WGS_84) if emprise else None,
        batiment_rnbs=[BatimentRNB(rnb_id=rnb) for rnb in rnbs],
        **kwargs,
    )


@pytest.fixture
def db():
    return AsyncMock(spec=AsyncSession)


@pytest.mark.asyncio
class TestApplyBatimentUpdate:
    async def test_rnb_diff_is_deduped_and_collection_expired(self, db):
        """GIVEN a batiment with RNBs A and B
        WHEN the update sends B, C, C with the same emprise
        THEN C is added, A removed, the rows are rewritten once and the
        loaded collection is expired; the emprise is not reported as changed."""
        batiment = _batiment("A", "B")
        payload = BatimentUpdate(emprise=_SQUARE_GEOJSON_ROTATED, rnbs=["B", "C", "C"])

        outcome = await apply_batiment_update(db, batiment, payload)

        assert outcome.rnbs_ajoutes == ["C"]
        assert outcome.rnbs_retires == ["A"]
        assert outcome.emprise_modifiee is False
        assert outcome.invalide_verification is True
        assert outcome.modifie is True
        db.execute.assert_awaited_once()  # the bulk delete of the RNB rows
        added = sorted(call.args[0].rnb_id for call in db.add.call_args_list)
        assert added == ["B", "C"]
        db.expire.assert_called_once_with(batiment, ["batiment_rnbs"])
        db.commit.assert_not_awaited()

    async def test_same_rnbs_and_emprise_change_nothing(self, db):
        batiment = _batiment("A", "B")
        payload = BatimentUpdate(emprise=_SQUARE_GEOJSON, rnbs=["B", "A"])

        outcome = await apply_batiment_update(db, batiment, payload)

        assert outcome.rnbs_ajoutes == [] and outcome.rnbs_retires == []
        assert outcome.emprise_modifiee is False
        assert outcome.invalide_verification is False
        assert outcome.modifie is False
        db.execute.assert_not_awaited()
        db.add.assert_not_called()
        db.expire.assert_not_called()

    async def test_null_rnbs_is_refused_by_the_schema(self):
        """An explicit null must never reach ``apply_batiment_update``.

        ``data["rnbs"] or []`` would read it as "remove every RNB row" and
        silently invalidate the site verification.
        """
        with pytest.raises(ValidationError) as exc_info:
            BatimentUpdate(rnbs=None, emprise=None)

        errors = exc_info.value.errors()
        assert {(e["type"], e["loc"]) for e in errors} == {
            ("value_error.none_forbidden", ("emprise",)),
            ("value_error.none_forbidden", ("rnbs",)),
        }

    async def test_new_emprise_is_reported_and_written_as_wkb(self, db):
        batiment = _batiment("A")
        payload = BatimentUpdate(
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[2, 2], [3, 2], [3, 3], [2, 3], [2, 2]]]],
            },
            rnbs=["A"],
        )

        outcome = await apply_batiment_update(db, batiment, payload)

        assert outcome.emprise_modifiee is True
        assert outcome.invalide_verification is True
        assert isinstance(batiment.emprise, WKBElement)
        # emprise is excluded from the audit values by capture_changes
        assert "emprise" not in outcome.new_values

    async def test_plain_field_change_does_not_invalidate_verification(self, db):
        batiment = _batiment("A")
        payload = BatimentUpdate(nom="Renommé", surface_plancher=200.0)

        outcome = await apply_batiment_update(db, batiment, payload)

        assert outcome.invalide_verification is False
        assert outcome.modifie is True
        assert outcome.old_values["nom"] == "Bâtiment A"
        assert outcome.new_values["nom"] == "Renommé"
        assert batiment.surface_plancher == 200.0
        assert batiment.source_surface_plancher == "utilisateur"

    async def test_validate_sirens_false_skips_the_lookup(self, db):
        batiment = _batiment("A")
        payload = BatimentUpdate(siren_occupant="123456789")

        with patch(
            "app.services.batiment.validate_siren_exists_or_raise",
            new_callable=AsyncMock,
        ) as mock_validate:
            await apply_batiment_update(db, batiment, payload, validate_sirens=False)
            mock_validate.assert_not_awaited()

            await apply_batiment_update(db, batiment, payload)
            mock_validate.assert_awaited_once_with(
                db, "123456789", loc=("body", "sirenOccupant")
            )


class TestCheckSurfaceChauffeeConsistency:
    def test_chauffee_above_new_plancher_raises(self):
        with pytest.raises(SurfaceChauffeeValidationError) as exc_info:
            check_surface_chauffee_consistency(
                _batiment(), {"surface_plancher": 50.0, "surface_chauffee": 60.0}
            )

        assert exc_info.value.errors[0]["loc"] == ("body", "surfaceChauffee")

    def test_chauffee_above_persisted_plancher_raises(self):
        with pytest.raises(SurfaceChauffeeValidationError) as exc_info:
            check_surface_chauffee_consistency(_batiment(), {"surface_chauffee": 150.0})

        error = exc_info.value
        assert error.errors[0]["input"] == 150.0
        assert (
            error.errors[0]["type"]
            == "value_error.surface_chauffee_gt_surface_plancher"
        )

    def test_refroidie_above_plancher_names_the_cooled_surface(self):
        with pytest.raises(SurfaceRefroidieValidationError) as exc_info:
            check_surface_chauffee_consistency(
                _batiment(), {"surface_refroidie": 150.0}
            )

        assert exc_info.value.errors[0]["loc"] == ("body", "surfaceRefroidie")

    def test_loc_prefix_points_at_the_reconfiguration_item(self):
        with pytest.raises(SurfaceChauffeeValidationError) as exc_info:
            check_surface_chauffee_consistency(
                _batiment(),
                {"surface_chauffee": 150.0},
                loc_prefix=("body", "batiments", 2),
            )

        assert exc_info.value.errors[0]["loc"] == (
            "body",
            "batiments",
            2,
            "surfaceChauffee",
        )

    def test_payload_surfaces_within_plancher_rejects_a_cooled_surface(self):
        with pytest.raises(SurfaceRefroidieValidationError):
            check_payload_surfaces_within_plancher(
                surface_plancher=100.0, surface_chauffee=50.0, surface_refroidie=150.0
            )

    def test_payload_surfaces_within_plancher_accepts_consistent_values(self):
        check_payload_surfaces_within_plancher(
            surface_plancher=100.0, surface_chauffee=100.0, surface_refroidie=None
        )

    def test_new_plancher_below_persisted_chauffee_names_the_plancher(self):
        batiment = _batiment(surface_chauffee=80.0)

        with pytest.raises(SurfacePlancherValidationError) as exc_info:
            check_surface_chauffee_consistency(batiment, {"surface_plancher": 50.0})

        error = exc_info.value
        assert error.errors[0]["loc"] == ("body", "surfacePlancher")
        assert (
            error.errors[0]["type"]
            == "value_error.surface_plancher_lt_surface_chauffee"
        )
        assert "surface chauffée" in error.message

    def test_new_plancher_below_persisted_refroidie_names_the_plancher(self):
        batiment = _batiment(surface_refroidie=80.0)

        with pytest.raises(SurfacePlancherValidationError) as exc_info:
            check_surface_chauffee_consistency(batiment, {"surface_plancher": 50.0})

        assert (
            exc_info.value.errors[0]["type"]
            == "value_error.surface_plancher_lt_surface_refroidie"
        )

    def test_consistent_values_pass(self):
        batiment = _batiment(surface_chauffee=80.0)
        check_surface_chauffee_consistency(batiment, {"surface_plancher": 90.0})
        check_surface_chauffee_consistency(batiment, {"surface_chauffee": 100.0})
        check_surface_chauffee_consistency(batiment, {"nom": "x"})


class TestBuildPdlDissociationOutcome:
    @staticmethod
    def _plan(pdl_id, effet, batiment_ids, site_id, orphan=False, links=()):
        rows = [
            DistributionRowSnapshot(
                id=uuid4(),
                pdl_id=pdl_id,
                site_id=site_id,
                batiment_id=bid,
                percentage=50,
            )
            for bid in batiment_ids
        ]
        return PdlDissociationPlan(
            pdl_id=pdl_id,
            mode=DistributionModeEnum.batiments,
            multi_site=effet == BatimentPdlEffetEnum.bascule_mode_site,
            effet=effet,
            percentage_on_batiments=50,
            rows_to_unlink=rows,
            rows_to_link=[
                DistributionRowSnapshot(
                    id=uuid4(),
                    pdl_id=pdl_id,
                    site_id=sid,
                    batiment_id=None,
                    percentage=pct,
                )
                for sid, pct in links
            ],
            devient_orphelin=orphan,
        )

    def test_filters_on_batiment_and_reports_shared_pdl_under_both(self):
        site_a, site_b = uuid4(), uuid4()
        b1, b2 = uuid4(), uuid4()
        pdl_shared, pdl_b1, pdl_switch, pdl_none = uuid4(), uuid4(), uuid4(), uuid4()
        plans = {
            pdl_shared: self._plan(
                pdl_shared,
                BatimentPdlEffetEnum.ligne_supprimee,
                [b1, b2],
                site_a,
                orphan=True,
            ),
            pdl_b1: self._plan(
                pdl_b1, BatimentPdlEffetEnum.ligne_supprimee, [b1], site_a
            ),
            pdl_switch: self._plan(
                pdl_switch,
                BatimentPdlEffetEnum.bascule_mode_site,
                [b2],
                site_a,
                links=[(site_a, 50), (site_b, 50)],
            ),
            pdl_none: self._plan(pdl_none, BatimentPdlEffetEnum.aucun, [], site_a),
        }

        dissocies, bascules, orphelins = build_pdl_dissociation_outcome(plans)
        assert set(dissocies) == {pdl_shared, pdl_b1}
        assert [b.id for b in bascules] == [pdl_switch]
        assert {(d.site_id, d.percentage) for d in bascules[0].distribution} == {
            (site_a, 50),
            (site_b, 50),
        }
        assert orphelins == [pdl_shared]

        dissocies, bascules, orphelins = build_pdl_dissociation_outcome(plans, b1)
        assert set(dissocies) == {pdl_shared, pdl_b1}
        assert bascules == []
        assert orphelins == [pdl_shared]

        dissocies, bascules, orphelins = build_pdl_dissociation_outcome(plans, b2)
        assert dissocies == [pdl_shared]
        assert [b.id for b in bascules] == [pdl_switch]
        assert orphelins == [pdl_shared]
