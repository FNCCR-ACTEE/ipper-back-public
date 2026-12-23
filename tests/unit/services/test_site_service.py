"""Tests for site service functions."""

from datetime import date
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.audit import ACTION_LINK, ACTION_UNLINK
from app.enums.usage_batiment import UsageBatimentEnum
from app.exceptions.batiment import BatimentNotOnSiteError
from app.models.site import Site, SiteParcelle
from app.schemas.batiment import BatimentCreate
from app.schemas.site import SiteBatimentsReconfigurationResponse, SiteUpdate
from app.services.site import prepare_batiment_data, update_site
from app.services.site_batiment import (
    SiteBatimentsPartition,
    SiteBatimentsReconfigurationOutcome,
)


class TestPrepareBatimentData:
    """Tests for prepare_batiment_data function."""

    def test_prepare_batiment_with_all_fields(self):
        """
        GIVEN a batiment payload with all fields populated
        WHEN preparing batiment data
        THEN should return complete data dictionary
        """
        site_id = uuid4()
        batiment_payload = BatimentCreate(
            nom="Bâtiment Test",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            rnbs=["RNB_TEST_001"],
            usage_principal=UsageBatimentEnum.ecole,
            annee_construction=1980,
            siren_proprietaire="123456789",
            siren_occupant="123456789",
            est_occupation_totale=False,
            surface_plancher=500.0,
            surface_chauffee=200.0,
            surface_refroidie=150.0,
            est_chauffe_refroidi=True,
            adresse_principale="94033_6216_00009",
            id_metier="CUSTOM-ID-123",
            hpe={
                "niveau_hpe": "en_cours",
                "reference_audit": "AUDIT-2024-001",
                "date_realisation_audit": "2024-01-15",
                "date_envisagee_atteinte_hpe": "2025-06-30",
            },
        )

        result = prepare_batiment_data(batiment_payload, site_id, "94033_6216_00009")

        assert result["site_id"] == site_id
        assert result["id_metier"] == "CUSTOM-ID-123"
        assert result["nom"] == "Bâtiment Test"
        assert result["usage_principal"] == UsageBatimentEnum.ecole
        assert result["annee_construction"] == 1980
        assert result["siren_proprietaire"] == "123456789"
        assert result["siren_occupant"] == "123456789"
        assert result["est_occupation_totale"] is False
        assert result["surface_plancher"] == 500.0
        # Manual creation tags the surface origin as 'utilisateur'
        assert result["source_surface_plancher"] == "utilisateur"
        assert result["surface_chauffee"] == 200.0
        assert result["surface_refroidie"] == 150.0
        assert result["est_chauffe_refroidi"] is True
        assert result["adresse_principale_id"] == "94033_6216_00009"
        # The nested hpe object lands in the flat HPE columns
        assert result["niveau_hpe"] == "en_cours"
        assert result["reference_audit"] == "AUDIT-2024-001"
        assert result["date_realisation_audit"] == date(2024, 1, 15)
        assert result["date_envisagee_atteinte_hpe"] == date(2025, 6, 30)
        assert result["date_atteinte_hpe"] is None

    def test_prepare_batiment_without_hpe_defaults_to_non_renseigne(self):
        """
        GIVEN a batiment payload without hpe
        WHEN preparing batiment data
        THEN niveau_hpe is 'non_renseigne' (NOT NULL column) and the HPE details are None
        """
        batiment_payload = BatimentCreate(
            nom="Bâtiment sans HPE",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            rnbs=["RNB_TEST_002"],
        )

        result = prepare_batiment_data(batiment_payload, uuid4(), None)

        assert result["niveau_hpe"] == "non_renseigne"
        assert result["reference_audit"] is None
        assert result["date_realisation_audit"] is None
        assert result["date_envisagee_atteinte_hpe"] is None
        assert result["date_atteinte_hpe"] is None

    def test_prepare_batiment_without_surface_has_no_source(self):
        """
        GIVEN: Un payload de création sans surface_plancher
        WHEN: prepare_batiment_data est appelé
        THEN: source_surface_plancher est None, car une source ne peut pas
              décrire une surface qui n'existe pas
        """
        site_id = uuid4()
        batiment_payload = BatimentCreate(
            nom="Bâtiment Sans Surface",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[2.35, 48.85], [2.36, 48.85], [2.36, 48.86]]]],
            },
            rnbs=["RNB_TEST_002"],
            usage_principal=UsageBatimentEnum.ecole,
            surface_plancher=None,
        )

        result = prepare_batiment_data(batiment_payload, site_id, None)

        assert result["surface_plancher"] is None
        assert result["source_surface_plancher"] is None

    def test_prepare_batiment_preserves_custom_id_metier(self):
        """
        GIVEN a batiment payload with custom id_metier
        WHEN preparing batiment data
        THEN should preserve the custom id_metier
        """
        site_id = uuid4()
        custom_id = "MY-CUSTOM-ID-456"
        batiment_payload = BatimentCreate(
            nom="Bâtiment Custom",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            rnbs=["RNB_CUSTOM_001"],
            surface_plancher=250.0,
            adresse_principale="94033_6216_00009",
            id_metier=custom_id,
        )

        result = prepare_batiment_data(batiment_payload, site_id, "94033_6216_00009")

        assert result["id_metier"] == custom_id

    def test_prepare_batiment_with_minimal_fields(self):
        """
        GIVEN a batiment payload with only required fields
        WHEN preparing batiment data
        THEN should return data with defaults for optional fields
        """
        site_id = uuid4()
        batiment_payload = BatimentCreate(
            nom="Bâtiment Minimal",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            rnbs=["RNB_MINIMAL_001"],
            surface_plancher=100.0,
            adresse_principale="94033_6216_00009",
        )

        result = prepare_batiment_data(batiment_payload, site_id, "94033_6216_00009")

        # Required fields
        assert result["nom"] == "Bâtiment Minimal"
        assert result["surface_plancher"] == 100.0
        assert result["site_id"] == site_id
        assert result["adresse_principale_id"] == "94033_6216_00009"

        # Optional fields
        assert result["id_metier"] is None
        assert result["est_occupation_totale"] is None
        assert result["est_chauffe_refroidi"] is None
        assert result["usage_principal"] is None
        assert result["annee_construction"] is None
        assert result["siren_proprietaire"] is None
        assert result["siren_occupant"] is None

    def test_prepare_batiment_uses_provided_adresse_id(self):
        """
        GIVEN different site_id and adresse_id
        WHEN preparing batiment data
        THEN should use the provided IDs correctly
        """
        site_id = uuid4()
        different_adresse_id = "92040_0000_9999"

        batiment_payload = BatimentCreate(
            nom="Test",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            rnbs=["RNB_ADDR_001"],
            surface_plancher=200.0,
            adresse_principale="94033_6216_00009",  # This is the input, not the prepared ID
        )

        result = prepare_batiment_data(batiment_payload, site_id, different_adresse_id)

        assert result["site_id"] == site_id
        assert (
            result["adresse_principale_id"] == different_adresse_id  # Uses provided ID
        )

    def test_prepare_batiment_without_adresse(self):
        """
        GIVEN a batiment payload without adresse_principale
        WHEN preparing batiment data with adresse_id=None
        THEN should return data with adresse_principale_id=None
        """
        site_id = uuid4()
        batiment_payload = BatimentCreate(
            nom="Bâtiment Sans Adresse",
            emprise={
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
            },
            rnbs=["RNB_NO_ADDR_001"],
            surface_plancher=300.0,
            # no adresse_principale provided, defaults to None
        )

        result = prepare_batiment_data(batiment_payload, site_id, None)

        assert result["site_id"] == site_id
        assert result["nom"] == "Bâtiment Sans Adresse"
        assert result["surface_plancher"] == 300.0
        assert result["adresse_principale_id"] is None


class TestUpdateSiteRollback:
    """update_site must roll back the session when an update fails."""

    @pytest.mark.asyncio
    async def test_update_site_rolls_back_on_failure(self):
        """
        GIVEN: Une mise à jour de site valide
        WHEN: Une erreur survient après le début de l'écriture (recompute KO)
        THEN: La session est rollbackée et l'exception remonte
        """
        db = AsyncMock(spec=AsyncSession)
        site = Site(
            id=uuid4(),
            op_id="123456789",
            nom="Ancien nom",
            est_verifie=False,
            est_incomplet=False,
            est_non_localise=False,
        )
        payload = SiteUpdate(nom="Nouveau nom")

        with (
            patch(
                "app.services.site.recompute_site_computed_fields",
                AsyncMock(side_effect=RuntimeError("boom")),
            ),
            patch("app.services.site.log_update_audit", AsyncMock()),
        ):
            with pytest.raises(RuntimeError, match="boom"):
                await update_site(db, site, payload)

        db.rollback.assert_awaited_once()


class TestUpdateSiteParcelleAudit:
    """Parcelle diff on PATCH: LINK/UNLINK audits, est_verifie reset, dedupe."""

    @staticmethod
    def _site_with_parcelles(*refs, est_verifie=True, parcelles_import="buffer"):
        return Site(
            id=uuid4(),
            op_id="123456789",
            nom="Site A",
            est_verifie=est_verifie,
            est_incomplet=False,
            est_non_localise=False,
            parcelles_import=parcelles_import,
            site_parcelles=[SiteParcelle(reference_cadastrale=ref) for ref in refs],
        )

    @pytest.mark.asyncio
    async def test_diff_logs_link_and_unlink_after_commit_and_resets_verifie(self):
        """GIVEN a verified site with parcelles A and B
        WHEN PATCH replaces them by B, C, C
        THEN one LINK for C and one UNLINK for A are logged after commit,
        est_verifie is reset, the import buffer is kept and rows are deduped."""
        db = AsyncMock(spec=AsyncSession)
        site = self._site_with_parcelles("A", "B")
        payload = SiteUpdate(parcelles=["B", "C", "C"])
        mock_link = AsyncMock()

        def _assert_committed(*args, **kwargs):
            assert db.commit.await_count == 1

        mock_link.side_effect = _assert_committed

        with (
            patch(
                "app.services.site.compute_emprise_from_parcelles",
                AsyncMock(return_value=None),
            ),
            patch("app.services.site.recompute_site_computed_fields", AsyncMock()),
            patch(
                "app.services.site.get_op_name_by_id",
                AsyncMock(return_value="Mairie de Test"),
            ),
            patch("app.services.site.log_update_audit", AsyncMock()),
            patch("app.services.site.log_site_parcelle_link_audit", mock_link),
        ):
            await update_site(db, site, payload)

        assert site.est_verifie is False
        assert site.parcelles_import == "buffer"
        added = [
            c.kwargs["reference_cadastrale"]
            for c in mock_link.await_args_list
            if c.kwargs["action"] == ACTION_LINK
        ]
        removed = [
            c.kwargs["reference_cadastrale"]
            for c in mock_link.await_args_list
            if c.kwargs["action"] == ACTION_UNLINK
        ]
        assert added == ["C"]
        assert removed == ["A"]
        for c in mock_link.await_args_list:
            assert c.kwargs["site_id"] == site.id
            assert c.kwargs["site_name"] == "Site A"
            assert c.kwargs["op_id"] == "123456789"
            assert c.kwargs["op_name"] == "Mairie de Test"
        # One SiteParcelle row per distinct reference
        added_refs = sorted(
            call.args[0].reference_cadastrale for call in db.add.call_args_list
        )
        assert added_refs == ["B", "C"]

    @pytest.mark.asyncio
    async def test_same_set_reordered_logs_nothing_and_keeps_verifie(self):
        db = AsyncMock(spec=AsyncSession)
        site = self._site_with_parcelles("A", "B")
        payload = SiteUpdate(parcelles=["B", "A", "A"])
        mock_link = AsyncMock()

        with (
            patch(
                "app.services.site.compute_emprise_from_parcelles",
                AsyncMock(return_value=None),
            ),
            patch("app.services.site.recompute_site_computed_fields", AsyncMock()),
            patch("app.services.site.get_op_name_by_id", AsyncMock(return_value="OP")),
            patch("app.services.site.log_update_audit", AsyncMock()),
            patch("app.services.site.log_site_parcelle_link_audit", mock_link),
        ):
            await update_site(db, site, payload)

        assert site.est_verifie is True
        assert site.parcelles_import == "buffer"
        mock_link.assert_not_awaited()
        assert db.add.call_count == 2


class TestUpdateSiteBatimentsReconfiguration:
    """``batiments`` target list: wiring of the reconfiguration inside
    ``update_site`` (reads first, audits after commit, est_verifie reset)."""

    @staticmethod
    def _site(est_verifie=True):
        return Site(
            id=uuid4(),
            op_id="123456789",
            nom="Site A",
            est_verifie=est_verifie,
            est_incomplet=False,
            est_non_localise=False,
            site_parcelles=[SiteParcelle(reference_cadastrale="A")],
        )

    @staticmethod
    def _patches(outcome, partition=None):
        return (
            patch(
                "app.services.site_batiment.load_site_batiments",
                AsyncMock(return_value=[]),
            ),
            patch(
                "app.services.site_batiment.partition_batiment_items",
                return_value=partition or SiteBatimentsPartition(),
            ),
            patch(
                "app.services.site_batiment.reconfigure_site_batiments",
                AsyncMock(return_value=outcome),
            ),
            patch(
                "app.services.site_batiment.emit_site_batiments_reconfiguration_audits",
                new_callable=AsyncMock,
            ),
            patch(
                "app.services.site_batiment.build_site_batiments_reconfiguration_response",
                return_value=SiteBatimentsReconfigurationResponse(
                    batiments_crees=[], batiments_modifies=[], batiments_supprimes=[]
                ),
            ),
            patch("app.services.site.validate_sirens_exist_or_raise", AsyncMock()),
            patch("app.services.site.recompute_site_computed_fields", AsyncMock()),
            patch("app.services.site.get_op_name_by_id", AsyncMock(return_value="OP")),
            patch("app.services.site.log_update_audit", AsyncMock()),
        )

    @pytest.mark.asyncio
    async def test_omitted_field_never_loads_batiments(self):
        db = AsyncMock(spec=AsyncSession)
        site = self._site()
        outcome = SiteBatimentsReconfigurationOutcome()
        patches = self._patches(outcome)

        with (
            patches[0] as mock_load,
            patches[2] as mock_reconf,
            patches[6],
            patches[7],
            patches[8],
        ):
            result = await update_site(db, site, SiteUpdate(nom="Nouveau nom"))

        mock_load.assert_not_awaited()
        mock_reconf.assert_not_awaited()
        assert result.batiments_reconfiguration is None
        assert result.site is site
        assert site.est_verifie is True

    @pytest.mark.asyncio
    async def test_structural_change_resets_verifie_and_audits_after_commit(self):
        """GIVEN a verified site
        WHEN the target list creates a batiment (invalidating outcome)
        THEN est_verifie is reset, the site UPDATE audit traces it, the batiment
        audits are emitted after the commit and the response block is set."""
        db = AsyncMock(spec=AsyncSession)
        site = self._site()
        outcome = SiteBatimentsReconfigurationOutcome(crees=[(object(), object())])
        patches = self._patches(outcome)
        mock_update_audit = patches[8].new

        def _assert_committed(*args, **kwargs):
            assert db.commit.await_count == 1

        with (
            patches[0],
            patches[1],
            patches[2],
            patches[3] as mock_emit,
            patches[4],
            patches[5],
            patches[6],
            patches[7],
            patches[8],
        ):
            mock_emit.side_effect = _assert_committed
            result = await update_site(db, site, SiteUpdate(batiments=[]))

        assert site.est_verifie is False
        mock_emit.assert_awaited_once()
        assert mock_emit.await_args.kwargs["site_id"] == site.id
        assert mock_emit.await_args.kwargs["op_name"] == "OP"
        assert mock_update_audit.await_args.kwargs["old_values"] == {
            "est_verifie": True
        }
        assert mock_update_audit.await_args.kwargs["new_values"] == {
            "est_verifie": False
        }
        assert isinstance(
            result.batiments_reconfiguration, SiteBatimentsReconfigurationResponse
        )

    @pytest.mark.asyncio
    async def test_non_structural_outcome_keeps_verifie(self):
        db = AsyncMock(spec=AsyncSession)
        site = self._site()
        outcome = SiteBatimentsReconfigurationOutcome()  # nothing created/removed
        patches = self._patches(outcome)

        with (
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            patches[4],
            patches[5],
            patches[6],
            patches[7],
            patches[8],
        ):
            result = await update_site(db, site, SiteUpdate(batiments=[]))

        assert site.est_verifie is True
        assert result.batiments_reconfiguration is not None

    @pytest.mark.asyncio
    async def test_unknown_batiment_id_rolls_back_before_any_write(self):
        db = AsyncMock(spec=AsyncSession)
        site = self._site()
        bad_id = uuid4()

        with (
            patch(
                "app.services.site_batiment.load_site_batiments",
                AsyncMock(return_value=[]),
            ),
            patch(
                "app.services.site.validate_sirens_exist_or_raise", AsyncMock()
            ) as mock_sirens,
            patch("app.services.site.recompute_site_computed_fields", AsyncMock()),
        ):
            with pytest.raises(BatimentNotOnSiteError):
                await update_site(
                    db, site, SiteUpdate(batiments=[{"id": bad_id, "nom": "x"}])
                )

        db.rollback.assert_awaited_once()
        db.commit.assert_not_awaited()
        db.execute.assert_not_awaited()
        db.add.assert_not_called()
        mock_sirens.assert_not_awaited()
