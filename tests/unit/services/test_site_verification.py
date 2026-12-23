"""Unit tests for site verification service."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.emprise_intersection import EmpriseIntersectionEnum
from app.models.batiment import Batiment, BatimentRNB
from app.models.site import Site
from app.schemas.site_verification import ChampManquantSchema
from app.services.site_emprise import BatimentHorsEmprise
from app.services.site_verification import (
    VerificationResult,
    activate_site_verification,
    build_verification_error_response,
    check_batiment_required_fields,
    check_site_required_fields,
    verifier_site,
)


class TestCheckSiteRequiredFields:
    """Tests for check_site_required_fields function."""

    def test_site_with_all_fields_present(self):
        """Site with both required fields should have no missing fields."""
        site = MagicMock(spec=Site)
        site.adresse_principale_id = "92040_0000_9999"
        site.usage_principal = MagicMock()
        site.emprise = MagicMock()
        site.site_parcelles = [MagicMock()]

        result = check_site_required_fields(site)
        assert result == []

    def test_site_missing_adresse(self):
        """Site missing adresse_principale_id should report missing field."""
        site = MagicMock(spec=Site)
        site.adresse_principale_id = None
        site.adresse_manuelle = None
        site.usage_principal = MagicMock()
        site.emprise = MagicMock()
        site.site_parcelles = [MagicMock()]

        result = check_site_required_fields(site)
        assert len(result) == 1
        assert result[0].code == "adressePrincipaleId"
        assert result[0].libelle == "Adresse principale du site"

    def test_site_with_manual_address_only(self):
        """A manual address satisfies the address requirement without BAN."""
        site = MagicMock(spec=Site)
        site.adresse_principale_id = None
        site.adresse_manuelle = "Lieu-dit Les Granges"
        site.usage_principal = MagicMock()
        site.emprise = MagicMock()
        site.site_parcelles = [MagicMock()]

        result = check_site_required_fields(site)
        assert result == []

    def test_site_missing_usage(self):
        """Site missing usage_principal should report missing field."""
        site = MagicMock(spec=Site)
        site.adresse_principale_id = "92040_0000_9999"
        site.usage_principal = None
        site.emprise = MagicMock()
        site.site_parcelles = [MagicMock()]

        result = check_site_required_fields(site)
        assert len(result) == 1
        assert result[0].code == "usagePrincipal"
        assert result[0].libelle == "Usage principal du site"

    def test_site_missing_both_fields(self):
        """Site missing both required fields should report both."""
        site = MagicMock(spec=Site)
        site.adresse_principale_id = None
        site.adresse_manuelle = None
        site.usage_principal = None
        site.emprise = MagicMock()
        site.site_parcelles = [MagicMock()]

        result = check_site_required_fields(site)
        assert len(result) == 2
        codes = [r.code for r in result]
        assert "adressePrincipaleId" in codes
        assert "usagePrincipal" in codes


class TestCheckBatimentRequiredFields:
    """Tests for check_batiment_required_fields function."""

    def test_batiment_with_all_fields_present(self):
        """Building with all required fields should have no missing fields."""
        batiment = MagicMock(spec=Batiment)
        batiment.usage_principal = MagicMock()
        batiment.adresse_principale_id = "92040_0000_9999"
        batiment.batiment_rnbs = [
            MagicMock(spec=BatimentRNB),
            MagicMock(spec=BatimentRNB),
        ]
        batiment.surface_plancher = 500.0
        batiment.est_chauffe_refroidi = True
        batiment.niveau_hpe = "atteint"
        batiment.emprise = MagicMock()

        result = check_batiment_required_fields(batiment)
        assert result == []

    def test_batiment_missing_usage(self):
        """Building missing usage_principal should report missing field."""
        batiment = MagicMock(spec=Batiment)
        batiment.usage_principal = None
        batiment.adresse_principale_id = "92040_0000_9999"
        batiment.batiment_rnbs = [MagicMock(spec=BatimentRNB)]
        batiment.surface_plancher = 500.0
        batiment.est_chauffe_refroidi = True
        batiment.niveau_hpe = "atteint"
        batiment.emprise = MagicMock()

        result = check_batiment_required_fields(batiment)
        assert len(result) == 1
        assert result[0].code == "usagePrincipal"
        assert result[0].libelle == "Usage principal du bâtiment"

    def test_batiment_with_manual_address_only(self):
        """A manual address satisfies the address requirement without BAN."""
        batiment = MagicMock(spec=Batiment)
        batiment.usage_principal = MagicMock()
        batiment.adresse_principale_id = None
        batiment.adresse_manuelle = "Ferme du Haut"
        batiment.batiment_rnbs = [MagicMock(spec=BatimentRNB)]
        batiment.surface_plancher = 500.0
        batiment.est_chauffe_refroidi = True
        batiment.niveau_hpe = "atteint"
        batiment.emprise = MagicMock()

        result = check_batiment_required_fields(batiment)
        assert result == []

    def test_batiment_missing_adresse(self):
        """Building missing adresse_principale_id should report missing field."""
        batiment = MagicMock(spec=Batiment)
        batiment.usage_principal = MagicMock()
        batiment.adresse_principale_id = None
        batiment.adresse_manuelle = None
        batiment.batiment_rnbs = [MagicMock(spec=BatimentRNB)]
        batiment.surface_plancher = 500.0
        batiment.est_chauffe_refroidi = True
        batiment.niveau_hpe = "atteint"
        batiment.emprise = MagicMock()

        result = check_batiment_required_fields(batiment)
        assert len(result) == 1
        assert result[0].code == "adressePrincipaleId"
        assert result[0].libelle == "Adresse principale du bâtiment"

    def test_batiment_missing_rnb(self):
        """Building with no RNBs should report missing field."""
        batiment = MagicMock(spec=Batiment)
        batiment.usage_principal = MagicMock()
        batiment.adresse_principale_id = "92040_0000_9999"
        batiment.batiment_rnbs = []
        batiment.surface_plancher = 500.0
        batiment.est_chauffe_refroidi = True
        batiment.niveau_hpe = "atteint"
        batiment.emprise = MagicMock()

        result = check_batiment_required_fields(batiment)
        assert len(result) == 1
        assert result[0].code == "batimentRnbs"
        assert result[0].libelle == "Identifiant(s) RNB du bâtiment"

    def test_batiment_missing_surface(self):
        """Building with NULL surface_plancher should report missing field."""
        batiment = MagicMock(spec=Batiment)
        batiment.usage_principal = MagicMock()
        batiment.adresse_principale_id = "92040_0000_9999"
        batiment.batiment_rnbs = [MagicMock(spec=BatimentRNB)]
        batiment.surface_plancher = None
        batiment.est_chauffe_refroidi = True
        batiment.niveau_hpe = "atteint"
        batiment.emprise = MagicMock()

        result = check_batiment_required_fields(batiment)
        assert len(result) == 1
        assert result[0].code == "surfacePlancher"
        assert result[0].libelle == "Surface plancher du bâtiment"

    def test_batiment_missing_chauffe_refroidi(self):
        """Building with NULL est_chauffe_refroidi should report missing field."""
        batiment = MagicMock(spec=Batiment)
        batiment.usage_principal = MagicMock()
        batiment.adresse_principale_id = "92040_0000_9999"
        batiment.batiment_rnbs = [MagicMock(spec=BatimentRNB)]
        batiment.surface_plancher = 500.0
        batiment.est_chauffe_refroidi = None
        batiment.niveau_hpe = "atteint"
        batiment.emprise = MagicMock()

        result = check_batiment_required_fields(batiment)
        assert len(result) == 1
        assert result[0].code == "estChauffeRefroidi"
        assert result[0].libelle == "Bâtiment chauffé ou refroidi"

    def test_batiment_chauffe_refroidi_false_is_valid(self):
        """Building with est_chauffe_refroidi=False should be valid (only None is invalid)."""
        batiment = MagicMock(spec=Batiment)
        batiment.usage_principal = MagicMock()
        batiment.adresse_principale_id = "92040_0000_9999"
        batiment.batiment_rnbs = [MagicMock(spec=BatimentRNB)]
        batiment.surface_plancher = 500.0
        batiment.est_chauffe_refroidi = False  # Valid value
        batiment.niveau_hpe = "atteint"
        batiment.emprise = MagicMock()

        result = check_batiment_required_fields(batiment)
        assert result == []

    def test_batiment_niveau_hpe_not_required(self):
        """niveau_hpe is not mandatory: no value (including 'non_renseigne') blocks."""
        for valid_value in ["non_renseigne", "non_atteint", "en_cours", "atteint"]:
            batiment = MagicMock(spec=Batiment)
            batiment.usage_principal = MagicMock()
            batiment.adresse_principale_id = "92040_0000_9999"
            batiment.batiment_rnbs = [MagicMock(spec=BatimentRNB)]
            batiment.surface_plancher = 500.0
            batiment.est_chauffe_refroidi = True
            batiment.niveau_hpe = valid_value
            batiment.emprise = MagicMock()

            result = check_batiment_required_fields(batiment)
            assert result == [], (
                f"Expected no missing fields for niveau_hpe={valid_value}"
            )

    def test_batiment_multiple_missing_fields(self):
        """Building with multiple missing fields should report all of them."""
        batiment = MagicMock(spec=Batiment)
        batiment.usage_principal = None
        batiment.adresse_principale_id = None
        batiment.adresse_manuelle = None
        batiment.batiment_rnbs = []
        batiment.surface_plancher = 500.0
        batiment.est_chauffe_refroidi = True
        batiment.niveau_hpe = "atteint"
        batiment.emprise = MagicMock()

        result = check_batiment_required_fields(batiment)
        assert len(result) == 3
        codes = [r.code for r in result]
        assert "usagePrincipal" in codes
        assert "adressePrincipaleId" in codes
        assert "batimentRnbs" in codes


class TestVerifierSite:
    """Tests for verifier_site async function."""

    @pytest.mark.asyncio
    async def test_verifier_site_all_valid(self, mock_db_session):
        """Site with all valid fields should return is_valid=True."""
        site_id = uuid4()
        # Create mock site with valid data
        mock_site = MagicMock(spec=Site)
        mock_site.id = site_id
        mock_site.adresse_principale_id = "92040_0000_9999"
        mock_site.usage_principal = MagicMock()
        mock_site.emprise = MagicMock()
        mock_site.site_parcelles = [MagicMock()]
        mock_site.batiments = []

        mock_result = MagicMock()
        mock_result.scalars.return_value.unique.return_value.first.return_value = (
            mock_site
        )

        mock_outside = AsyncMock(return_value=[])
        with (
            patch("app.services.site_verification.select") as mock_select,
            patch(
                "app.services.site_verification.find_batiments_outside_emprise",
                mock_outside,
            ),
        ):
            mock_select.return_value = MagicMock()
            mock_db_session.execute.return_value = mock_result
            result = await verifier_site(mock_db_session, site_id)

            assert result.is_valid is True
            assert result.site_champs_manquants == []
            assert result.batiments_errors == []
            assert result.avertissements == []
            mock_outside.assert_awaited_once_with(
                mock_db_session, site_id, mock_site.emprise
            )

    @pytest.mark.asyncio
    async def test_verifier_site_valid_with_batiment_outside_emprise(
        self, mock_db_session
    ):
        """A batiment outside the site emprise is a warning, never a failure."""
        site_id = uuid4()
        mock_site = MagicMock(spec=Site)
        mock_site.id = site_id
        mock_site.adresse_principale_id = "92040_0000_9999"
        mock_site.usage_principal = MagicMock()
        mock_site.emprise = MagicMock()
        mock_site.site_parcelles = [MagicMock()]
        mock_site.batiments = []
        mock_result = MagicMock()
        mock_result.scalars.return_value.unique.return_value.first.return_value = (
            mock_site
        )
        warning = BatimentHorsEmprise(
            batiment_id=uuid4(),
            nom="Dehors",
            intersection=EmpriseIntersectionEnum.aucune,
        )

        with (
            patch("app.services.site_verification.select") as mock_select,
            patch(
                "app.services.site_verification.find_batiments_outside_emprise",
                AsyncMock(return_value=[warning]),
            ),
        ):
            mock_select.return_value = MagicMock()
            mock_db_session.execute.return_value = mock_result
            result = await verifier_site(mock_db_session, site_id)

        assert result.is_valid is True
        assert result.avertissements == [warning]

    @pytest.mark.asyncio
    async def test_verifier_site_site_missing_fields(self, mock_db_session):
        """Site with missing fields should return is_valid=False."""
        site_id = uuid4()
        mock_site = MagicMock(spec=Site)
        mock_site.id = site_id
        mock_site.adresse_principale_id = None
        mock_site.adresse_manuelle = None
        mock_site.usage_principal = None
        mock_site.emprise = MagicMock()
        mock_site.site_parcelles = [MagicMock()]
        mock_site.batiments = []

        mock_result = MagicMock()
        mock_result.scalars.return_value.unique.return_value.first.return_value = (
            mock_site
        )

        with patch("app.services.site_verification.select") as mock_select:
            mock_select.return_value = MagicMock()
            mock_db_session.execute.return_value = mock_result
            result = await verifier_site(mock_db_session, site_id)

            assert result.is_valid is False
            assert len(result.site_champs_manquants) == 2

    @pytest.mark.asyncio
    async def test_verifier_site_batiment_missing_fields(self, mock_db_session):
        """Site with building missing fields should return is_valid=False."""
        site_id = uuid4()
        batiment_id = uuid4()
        mock_batiment = MagicMock(spec=Batiment)
        mock_batiment.id = batiment_id
        mock_batiment.nom = "Test Bâtiment"
        mock_batiment.usage_principal = None
        mock_batiment.adresse_principale_id = None
        mock_batiment.adresse_manuelle = None
        mock_batiment.batiment_rnbs = []
        mock_batiment.surface_plancher = 500.0
        mock_batiment.est_chauffe_refroidi = True
        mock_batiment.niveau_hpe = "atteint"
        mock_batiment.emprise = MagicMock()

        mock_site = MagicMock(spec=Site)
        mock_site.id = site_id
        mock_site.adresse_principale_id = "92040_0000_9999"
        mock_site.usage_principal = MagicMock()
        mock_site.emprise = MagicMock()
        mock_site.site_parcelles = [MagicMock()]
        mock_site.batiments = [mock_batiment]

        mock_result = MagicMock()
        mock_result.scalars.return_value.unique.return_value.first.return_value = (
            mock_site
        )

        with patch("app.services.site_verification.select") as mock_select:
            mock_select.return_value = MagicMock()
            mock_db_session.execute.return_value = mock_result
            result = await verifier_site(mock_db_session, site_id)

            assert result.is_valid is False
            assert len(result.site_champs_manquants) == 0
            assert len(result.batiments_errors) == 1
            assert result.batiments_errors[0].batiment_id == str(mock_batiment.id)


class TestActivateSiteVerification:
    """Tests for activate_site_verification function."""

    @staticmethod
    def _mock_site(est_verifie: bool) -> MagicMock:
        mock_site = MagicMock(spec=Site)
        mock_site.id = uuid4()
        mock_site.nom = "Site Test"
        mock_site.op_id = "219400801"
        mock_site.est_verifie = est_verifie
        return mock_site

    @pytest.mark.asyncio
    async def test_activate_site_verification(self, mock_db_session):
        """Should set est_verifie=True, commit and audit the Brouillon -> Vérifié transition."""
        mock_site = self._mock_site(est_verifie=False)

        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_site

        with (
            patch("app.services.site_verification.select") as mock_select,
            patch(
                "app.services.site_verification.get_op_name_by_id",
                new_callable=AsyncMock,
                return_value="Mairie de Test",
            ),
            patch(
                "app.services.site_verification.log_site_verification_audit",
                new_callable=AsyncMock,
            ) as mock_audit,
        ):
            mock_select.return_value = MagicMock()
            mock_db_session.execute.return_value = mock_result
            _ = await activate_site_verification(mock_db_session, mock_site.id)

            assert mock_site.est_verifie is True
            assert mock_db_session.commit.called
            assert mock_db_session.refresh.called
            mock_audit.assert_awaited_once_with(
                site_id=mock_site.id,
                site_name="Site Test",
                op_id="219400801",
                op_name="Mairie de Test",
            )

    @pytest.mark.asyncio
    async def test_activate_already_verified_site_logs_nothing(self, mock_db_session):
        """Re-verifying an already verified site is idempotent and writes no audit entry."""
        mock_site = self._mock_site(est_verifie=True)

        mock_result = MagicMock()
        mock_result.scalars.return_value.first.return_value = mock_site

        with (
            patch("app.services.site_verification.select") as mock_select,
            patch(
                "app.services.site_verification.get_op_name_by_id",
                new_callable=AsyncMock,
            ) as mock_op_name,
            patch(
                "app.services.site_verification.log_site_verification_audit",
                new_callable=AsyncMock,
            ) as mock_audit,
        ):
            mock_select.return_value = MagicMock()
            mock_db_session.execute.return_value = mock_result
            _ = await activate_site_verification(mock_db_session, mock_site.id)

            assert mock_site.est_verifie is True
            assert mock_db_session.commit.called
            mock_op_name.assert_not_awaited()
            mock_audit.assert_not_awaited()


class TestBuildVerificationErrorResponse:
    """Tests for build_verification_error_response function."""

    def test_build_error_response_empty(self):
        """Should build empty error response."""
        result = VerificationResult(
            is_valid=False,
            site_champs_manquants=[],
            batiments_errors=[],
        )

        response = build_verification_error_response(result)

        assert response.site_champs_manquants == []
        assert response.batiments == []

    def test_build_error_response_with_site_errors(self):
        """Should build error response with site errors."""
        missing_fields = [
            ChampManquantSchema(
                code="adressePrincipaleId", libelle="Adresse principale"
            ),
        ]
        result = VerificationResult(
            is_valid=False,
            site_champs_manquants=missing_fields,
            batiments_errors=[],
        )

        response = build_verification_error_response(result)

        assert len(response.site_champs_manquants) == 1
        assert response.site_champs_manquants[0].code == "adressePrincipaleId"
        assert response.batiments == []

    def test_build_error_response_with_batiment_errors(self):
        """Should build error response with building errors."""
        from app.schemas.site_verification import BatimentVerificationErrorSchema

        batiment_id = str(uuid4())
        batiment_error = BatimentVerificationErrorSchema(
            batiment_id=batiment_id,
            batiment_nom="Test Bâtiment",
            champs_manquants=[
                ChampManquantSchema(code="usagePrincipal", libelle="Usage"),
            ],
        )
        result = VerificationResult(
            is_valid=False,
            site_champs_manquants=[],
            batiments_errors=[batiment_error],
        )

        response = build_verification_error_response(result)

        assert response.site_champs_manquants == []
        assert len(response.batiments) == 1
        assert response.batiments[0].batiment_id == batiment_id


@pytest.fixture
def mock_db_session():
    """Create a mock database session."""
    session = MagicMock(spec=AsyncSession)
    return session
