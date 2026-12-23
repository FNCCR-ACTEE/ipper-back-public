"""Unit tests for the pure batiment dissociation plan (IS-1846)."""

from uuid import uuid4

from app.enums.batiment_pdl_effet import BatimentPdlEffetEnum
from app.enums.distribution_mode import DistributionModeEnum
from app.services.distribution_pdl import (
    DistributionRowSnapshot,
    compute_dissociation_plan,
)


def _row(pdl_id, site_id, batiment_id, percentage):
    return DistributionRowSnapshot(
        id=uuid4(),
        pdl_id=pdl_id,
        site_id=site_id,
        batiment_id=batiment_id,
        percentage=percentage,
    )


class TestComputeDissociationPlan:
    def test_case1_mono_site_removes_only_batiment_rows(self):
        pdl, site, b1, b2 = uuid4(), uuid4(), uuid4(), uuid4()
        rows = [_row(pdl, site, b1, 40), _row(pdl, site, b2, 60)]

        plan = compute_dissociation_plan(rows, {b1})[pdl]

        assert plan.effet == BatimentPdlEffetEnum.ligne_supprimee
        assert plan.mode == DistributionModeEnum.batiments
        assert plan.multi_site is False
        assert plan.percentage_on_batiments == 40
        assert [r.batiment_id for r in plan.rows_to_unlink] == [b1]
        assert plan.rows_to_link == []
        assert plan.devient_orphelin is False

    def test_case1_orphan_when_no_row_remains(self):
        pdl, site, b1 = uuid4(), uuid4(), uuid4()

        plan = compute_dissociation_plan([_row(pdl, site, b1, 100)], {b1})[pdl]

        assert plan.effet == BatimentPdlEffetEnum.ligne_supprimee
        assert plan.devient_orphelin is True
        assert len(plan.rows_to_unlink) == 1

    def test_case2_sites_mode_pdl_is_not_affected(self):
        pdl, site_a, site_b, b1 = uuid4(), uuid4(), uuid4(), uuid4()
        rows = [_row(pdl, site_a, None, 70), _row(pdl, site_b, None, 30)]

        plan = compute_dissociation_plan(rows, {b1})[pdl]

        assert plan.effet == BatimentPdlEffetEnum.aucun
        assert plan.mode == DistributionModeEnum.sites
        assert plan.multi_site is True
        assert plan.rows_to_unlink == []
        assert plan.rows_to_link == []
        assert plan.devient_orphelin is False

    def test_batiments_mode_pdl_on_other_batiments_only_is_not_affected(self):
        pdl, site, b1, b2 = uuid4(), uuid4(), uuid4(), uuid4()

        plan = compute_dissociation_plan([_row(pdl, site, b2, 100)], {b1})[pdl]

        assert plan.effet == BatimentPdlEffetEnum.aucun
        assert plan.percentage_on_batiments == 0

    def test_case3_multi_site_switches_to_sites_mode_with_sums(self):
        """40 % B1 (A), 30 % B2 (A), 30 % B3 (B); delete B1 -> A 70, B 30."""
        pdl, site_a, site_b = uuid4(), uuid4(), uuid4()
        b1, b2, b3 = uuid4(), uuid4(), uuid4()
        rows = [
            _row(pdl, site_a, b1, 40),
            _row(pdl, site_a, b2, 30),
            _row(pdl, site_b, b3, 30),
        ]

        plan = compute_dissociation_plan(rows, {b1})[pdl]

        assert plan.effet == BatimentPdlEffetEnum.bascule_mode_site
        assert plan.multi_site is True
        assert plan.percentage_on_batiments == 40
        assert len(plan.rows_to_unlink) == 3
        assert {
            (r.site_id, r.batiment_id, r.percentage) for r in plan.rows_to_link
        } == {
            (site_a, None, 70),
            (site_b, None, 30),
        }
        assert sum(r.percentage for r in plan.rows_to_link) == sum(
            r.percentage for r in rows
        )
        assert plan.devient_orphelin is False
        assert plan.old_distribution == [
            {"site_id": str(site_a), "batiment_id": str(b1), "percentage": 40},
            {"site_id": str(site_a), "batiment_id": str(b2), "percentage": 30},
            {"site_id": str(site_b), "batiment_id": str(b3), "percentage": 30},
        ]
        assert {
            (d["site_id"], d["batiment_id"], d["percentage"])
            for d in plan.new_distribution
        } == {(str(site_a), None, 70), (str(site_b), None, 30)}

    def test_case3_removed_site_gets_no_row(self):
        """Site deletion: every batiment of site A is removed and site A gets
        no sites-mode row; the remaining site keeps the sum of its batiments."""
        pdl, site_a, site_b = uuid4(), uuid4(), uuid4()
        b1, b2, b3, b4 = uuid4(), uuid4(), uuid4(), uuid4()
        rows = [
            _row(pdl, site_a, b1, 40),
            _row(pdl, site_a, b2, 30),
            _row(pdl, site_b, b3, 20),
            _row(pdl, site_b, b4, 10),
        ]

        plan = compute_dissociation_plan(rows, {b1, b2}, removed_site_id=site_a)[pdl]

        assert plan.effet == BatimentPdlEffetEnum.bascule_mode_site
        assert plan.percentage_on_batiments == 70
        assert [(r.site_id, r.percentage) for r in plan.rows_to_link] == [(site_b, 30)]
        assert plan.devient_orphelin is False

    def test_case3_orphan_when_only_removed_site_remains(self):
        pdl, site_a, site_b, b1, b3 = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        rows = [_row(pdl, site_a, b1, 60), _row(pdl, site_b, b3, 40)]

        # Defensive: both sites removed at once
        plan = compute_dissociation_plan(rows, {b1, b3}, removed_site_id=site_a)[pdl]

        assert [(r.site_id, r.percentage) for r in plan.rows_to_link] == [(site_b, 40)]
        assert plan.devient_orphelin is False

    def test_plans_are_computed_per_pdl(self):
        site, b1 = uuid4(), uuid4()
        pdl_1, pdl_2 = uuid4(), uuid4()
        rows = [_row(pdl_1, site, b1, 100), _row(pdl_2, site, None, 100)]

        plans = compute_dissociation_plan(rows, {b1})

        assert plans[pdl_1].effet == BatimentPdlEffetEnum.ligne_supprimee
        assert plans[pdl_2].effet == BatimentPdlEffetEnum.aucun

    def test_empty_rows_gives_empty_plan(self):
        assert compute_dissociation_plan([], {uuid4()}) == {}
