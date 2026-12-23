"""Unit tests for ConsommationPDL Pydantic schemas.

Tests validation logic for:
- ConsommationPDLCreate: annee/mois bounds, consommation and cout must be positive
- ConsommationPDLUpdate: all fields optional, source_retenue enum
- ConsommationPDLReplace: all fields required except id/timestamps
- ConsommationPDLListParams: mois filter requires annee
- ConsommationPDLResponse: from_attributes validation, API fields, statut/conflit
"""

from datetime import UTC, datetime
from uuid import uuid4

from pydantic import ValidationError
import pytest

from app.enums.consommation_motif import ConsommationMotifEnum
from app.enums.consommation_source import ConsommationSourceEnum
from app.enums.consommation_statut import ConsommationStatutEnum
from app.schemas.consommation_pdl import (
    ConsommationMensuelleProrateeSchema,
    ConsommationPDLArbitrageRequest,
    ConsommationPDLCreate,
    ConsommationPDLListParams,
    ConsommationPDLReplace,
    ConsommationPDLResponse,
    ConsommationPDLUpdate,
)


def make_response_data(**overrides) -> dict:
    """Build a valid ConsommationPDLResponse payload, overridable per test."""
    data = {
        "id": uuid4(),
        "pdl_id": uuid4(),
        "annee": 2025,
        "mois": 1,
        "consommation": 1234.56,
        "cout": 185.50,
        "consommation_api": None,
        "api_provider": None,
        "api_updated_at": None,
        "api_nature": None,
        "source_retenue": None,
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }
    data.update(overrides)
    return data


class TestConsommationPDLCreate:
    """Tests for ConsommationPDLCreate schema."""

    def test_valid_consommation_create_all_fields(self):
        """Test valid creation with all fields provided."""
        pdl_id = uuid4()
        consommation = ConsommationPDLCreate(
            pdl_id=pdl_id,
            annee=2025,
            mois=1,
            consommation=1234.56,
            cout=185.50,
        )
        assert consommation.pdl_id == pdl_id
        assert consommation.annee == 2025
        assert consommation.mois == 1
        assert consommation.consommation == 1234.56
        assert consommation.cout == 185.50

    def test_valid_consommation_create_without_cost(self):
        """Test valid creation without cost (optional field)."""
        consommation = ConsommationPDLCreate(
            pdl_id=uuid4(),
            annee=2025,
            mois=1,
            consommation=1234.56,
        )
        assert consommation.cout is None

    def test_invalid_annee_below_minimum(self):
        """Test that a year before 2020 is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLCreate(
                pdl_id=uuid4(),
                annee=2019,
                mois=1,
                consommation=1000.0,
                cout=100.0,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 2020" in str(err) for err in errors)

    def test_invalid_mois_zero(self):
        """Test that month 0 is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLCreate(
                pdl_id=uuid4(),
                annee=2025,
                mois=0,
                consommation=1000.0,
                cout=100.0,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 1" in str(err) for err in errors)

    def test_invalid_mois_thirteen(self):
        """Test that month 13 is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLCreate(
                pdl_id=uuid4(),
                annee=2025,
                mois=13,
                consommation=1000.0,
                cout=100.0,
            )
        errors = exc_info.value.errors()
        assert any("less than or equal to 12" in str(err) for err in errors)

    def test_valid_consommation_zero(self):
        """Zero consumption is legitimate (unoccupied building)."""
        create = ConsommationPDLCreate(
            pdl_id=uuid4(),
            annee=2025,
            mois=1,
            consommation=0.0,
            cout=100.0,
        )
        assert create.consommation == 0.0

    def test_invalid_consommation_negative(self):
        """Test that negative consommation is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLCreate(
                pdl_id=uuid4(),
                annee=2025,
                mois=1,
                consommation=-100.0,
                cout=100.0,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)

    def test_valid_cout_zero(self):
        """Zero cost is accepted."""
        create = ConsommationPDLCreate(
            pdl_id=uuid4(),
            annee=2025,
            mois=1,
            consommation=1000.0,
            cout=0.0,
        )
        assert create.cout == 0.0

    def test_invalid_cout_negative(self):
        """Test that negative cout is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLCreate(
                pdl_id=uuid4(),
                annee=2025,
                mois=1,
                consommation=1000.0,
                cout=-50.0,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)

    def test_rounding_to_two_decimals(self):
        """Test that consommation and cout are rounded to 2 decimals."""
        pdl_id = uuid4()
        consommation = ConsommationPDLCreate(
            pdl_id=pdl_id,
            annee=2025,
            mois=1,
            consommation=1234.5678,
            cout=185.5092,
        )
        assert consommation.consommation == 1234.57
        assert consommation.cout == 185.51

    def test_cout_is_optional(self):
        """An omitted cout is valid (cost entry is optional)."""
        consommation = ConsommationPDLCreate(
            pdl_id=uuid4(),
            annee=2025,
            mois=1,
            consommation=1234.56,
        )
        assert consommation.cout is None


class TestConsommationPDLUpdate:
    """Tests for ConsommationPDLUpdate schema (PATCH - partial updates)."""

    def test_all_fields_optional(self):
        """Test that all fields are optional for partial update."""
        update = ConsommationPDLUpdate()
        assert update.annee is None
        assert update.mois is None
        assert update.consommation is None
        assert update.cout is None

    def test_update_single_field(self):
        """Test updating only one field."""
        update = ConsommationPDLUpdate(consommation=1500.0)
        assert update.consommation == 1500.0
        assert update.cout is None
        assert update.annee is None

    def test_update_multiple_fields(self):
        """Test updating multiple fields."""
        update = ConsommationPDLUpdate(
            consommation=1500.0,
            cout=225.00,
        )
        assert update.consommation == 1500.0
        assert update.cout == 225.00
        assert update.annee is None

    def test_update_all_fields(self):
        """Test updating all fields."""
        update = ConsommationPDLUpdate(
            annee=2025,
            mois=2,
            consommation=1500.0,
            cout=225.00,
        )
        assert update.annee == 2025
        assert update.mois == 2
        assert update.consommation == 1500.0
        assert update.cout == 225.00

    def test_invalid_annee_if_provided(self):
        """Test that annee must be >= 2020 if provided."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLUpdate(annee=2019)
        errors = exc_info.value.errors()
        assert any("greater than or equal to 2020" in str(err) for err in errors)

    def test_invalid_mois_if_provided(self):
        """Test that mois must be in 1-12 if provided."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLUpdate(mois=13)
        errors = exc_info.value.errors()
        assert any("less than or equal to 12" in str(err) for err in errors)

    def test_zero_consommation_if_provided(self):
        """Zero is a valid consumption value on PATCH."""
        assert ConsommationPDLUpdate(consommation=0.0).consommation == 0.0

    def test_invalid_consommation_if_provided(self):
        """Test that consommation must be >= 0 if provided."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLUpdate(consommation=-1.0)
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)

    def test_invalid_cout_if_provided(self):
        """Test that cout must be >= 0 if provided."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLUpdate(cout=-100.0)
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)

    def test_rounding_when_provided(self):
        """Test that values are rounded to 2 decimals when provided."""
        update = ConsommationPDLUpdate(
            consommation=1234.5678,
            cout=185.5092,
        )
        assert update.consommation == 1234.57
        assert update.cout == 185.51


class TestConsommationPDLReplace:
    """Tests for ConsommationPDLReplace schema (PUT - full replacement)."""

    def test_valid_replace_all_fields(self):
        """Test valid replacement with all required fields."""
        pdl_id = uuid4()
        replace = ConsommationPDLReplace(
            pdl_id=pdl_id,
            annee=2025,
            mois=1,
            consommation=1200.0,
            cout=180.00,
        )
        assert replace.pdl_id == pdl_id
        assert replace.annee == 2025
        assert replace.mois == 1
        assert replace.consommation == 1200.0
        assert replace.cout == 180.00

    def test_valid_replace_without_cost(self):
        """Test valid replacement without cost (clears the stored value)."""
        replace = ConsommationPDLReplace(
            pdl_id=uuid4(),
            annee=2025,
            mois=1,
            consommation=1200.0,
        )
        assert replace.cout is None

    def test_missing_pdl_id_fails(self):
        """Test that missing pdl_id raises validation error."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLReplace(
                annee=2025,
                mois=1,
                consommation=1200.0,
                cout=180.00,
            )
        errors = exc_info.value.errors()
        # Check that pdlId is in the error location (uses camelCase alias)
        assert any(err.get("loc") and "pdlId" in str(err.get("loc")) for err in errors)

    def test_missing_consommation_fails(self):
        """Test that missing consommation raises validation error."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLReplace(
                pdl_id=uuid4(),
                annee=2025,
                mois=1,
                cout=180.00,
            )
        errors = exc_info.value.errors()
        assert any("consommation" in str(err) for err in errors)

    def test_missing_cout_is_valid(self):
        """An omitted cout is valid on a PUT: it clears the stored cost."""
        replace = ConsommationPDLReplace(
            pdl_id=uuid4(),
            annee=2025,
            mois=1,
            consommation=1200.0,
        )
        assert replace.cout is None

    def test_invalid_consommation(self):
        """Test that invalid consommation raises validation error."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLReplace(
                pdl_id=uuid4(),
                annee=2025,
                mois=1,
                consommation=-100.0,
                cout=180.00,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)

    def test_invalid_mois(self):
        """Test that an out-of-range month is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLReplace(
                pdl_id=uuid4(),
                annee=2025,
                mois=0,
                consommation=1200.0,
                cout=180.00,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 1" in str(err) for err in errors)


class TestConsommationPDLListParams:
    """Tests for ConsommationPDLListParams schema (query params for list endpoint)."""

    def test_only_pdl_id_is_valid(self):
        """List params accept just a pdl_id (no period filter)."""
        params = ConsommationPDLListParams(pdl_id=uuid4())
        assert params.annee is None
        assert params.mois is None

    def test_annee_only_is_valid(self):
        """Providing only the year filter is valid."""
        params = ConsommationPDLListParams(
            pdl_id=uuid4(),
            annee=2025,
        )
        assert params.annee == 2025
        assert params.mois is None

    def test_annee_and_mois_is_valid(self):
        """Providing both year and month filters is valid."""
        params = ConsommationPDLListParams(
            pdl_id=uuid4(),
            annee=2025,
            mois=6,
        )
        assert params.annee == 2025
        assert params.mois == 6

    def test_mois_without_annee_raises(self):
        """Providing mois without annee is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLListParams(
                pdl_id=uuid4(),
                mois=6,
            )
        errors = exc_info.value.errors()
        assert any("annee" in str(err).lower() for err in errors)

    def test_invalid_mois_out_of_range(self):
        """Month filter outside 1-12 is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLListParams(
                pdl_id=uuid4(),
                annee=2025,
                mois=13,
            )
        errors = exc_info.value.errors()
        assert any("less than or equal to 12" in str(err) for err in errors)


class TestConsommationPDLResponse:
    """Tests for ConsommationPDLResponse schema."""

    def test_from_attributes_valid(self):
        """Test from_attributes with valid model-like object."""

        class MockConsommationPDL:
            id = uuid4()
            pdl_id = uuid4()
            annee = 2025
            mois = 1
            consommation = 1234.56
            cout = 185.50
            created_at = datetime.now(UTC)
            updated_at = datetime.now(UTC)

        mock = MockConsommationPDL()
        response = ConsommationPDLResponse.model_validate(mock, from_attributes=True)

        assert response.id == mock.id
        assert response.pdl_id == mock.pdl_id
        assert response.annee == mock.annee
        assert response.mois == mock.mois
        assert response.consommation == mock.consommation
        assert response.cout == mock.cout

    def test_from_dict_valid(self):
        """Test creating response from dict."""
        data = {
            "id": uuid4(),
            "pdl_id": uuid4(),
            "annee": 2025,
            "mois": 1,
            "consommation": 1234.56,
            "cout": 185.50,
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        }
        response = ConsommationPDLResponse.model_validate(data)

        assert response.id == data["id"]
        assert response.pdl_id == data["pdl_id"]
        assert response.annee == data["annee"]
        assert response.mois == data["mois"]

    def test_response_without_cost(self):
        """Test response when cost is None."""
        data = {
            "id": uuid4(),
            "pdl_id": uuid4(),
            "annee": 2025,
            "mois": 1,
            "consommation": 1234.56,
            "cout": None,
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        }
        response = ConsommationPDLResponse.model_validate(data)
        assert response.cout is None

    def test_api_only_row_with_null_manual_values(self):
        """A 100% API row (no manual entry) is a valid response."""
        data = make_response_data(
            consommation=None,
            cout=None,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
            api_nature="B",
        )
        response = ConsommationPDLResponse.model_validate(data)

        assert response.consommation is None
        assert response.cout is None
        assert response.consommation_api == 1300.0
        assert response.api_provider == "enedis"
        assert response.api_nature == "B"

    def test_serialization_exposes_api_fields_in_camel_case(self):
        """API fields are serialized with camelCase aliases; the internal
        has_conflict helper is not exposed."""
        data = make_response_data(
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
            api_nature="B",
            source_retenue="api",
        )
        dumped = ConsommationPDLResponse.model_validate(data).model_dump(by_alias=True)

        assert dumped["consommationApi"] == 1300.0
        assert dumped["apiProvider"] == "enedis"
        assert "apiUpdatedAt" in dumped
        assert dumped["apiNature"] == "B"
        assert dumped["sourceRetenue"] == "api"
        assert "hasConflict" not in dumped
        assert dumped["statut"] != "conflit"


class TestConsommationPDLResponseHasConflict:
    """Tests for the internal has_conflict helper property."""

    def test_conflict_when_values_differ_and_no_source_selected(self):
        """Both values present, different, no selection: conflict."""
        data = make_response_data(
            consommation=1234.56,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
        )
        response = ConsommationPDLResponse.model_validate(data)
        assert response.has_conflict is True

    def test_no_conflict_when_values_equal_after_rounding(self):
        """Values equal once rounded to 2 decimals: no conflict."""
        data = make_response_data(
            consommation=1234.56,
            consommation_api=1234.5649,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
        )
        response = ConsommationPDLResponse.model_validate(data)
        assert response.has_conflict is False

    def test_no_conflict_when_api_value_only(self):
        """API-only row: nothing to conflict with."""
        data = make_response_data(
            consommation=None,
            cout=None,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
        )
        response = ConsommationPDLResponse.model_validate(data)
        assert response.has_conflict is False

    def test_no_conflict_when_manual_value_only(self):
        """Manual-only row: nothing to conflict with."""
        response = ConsommationPDLResponse.model_validate(make_response_data())
        assert response.has_conflict is False

    def test_no_conflict_when_source_selected(self):
        """Differing values but an arbitrated source: conflict resolved."""
        data = make_response_data(
            consommation=1234.56,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
            source_retenue="manuelle",
        )
        response = ConsommationPDLResponse.model_validate(data)
        assert response.has_conflict is False


class TestConsommationPDLUpdateSourceRetenue:
    """Tests for source_retenue on the PATCH schema."""

    def test_source_retenue_accepts_enum_values(self):
        """Both enum values are accepted."""
        assert (
            ConsommationPDLUpdate(source_retenue="manuelle").source_retenue
            == ConsommationSourceEnum.manuelle
        )
        assert (
            ConsommationPDLUpdate(source_retenue="api").source_retenue
            == ConsommationSourceEnum.api
        )

    def test_source_retenue_accepts_camel_case_alias(self):
        """sourceRetenue camelCase alias is accepted."""
        update = ConsommationPDLUpdate.model_validate({"sourceRetenue": "api"})
        assert update.source_retenue == ConsommationSourceEnum.api

    def test_source_retenue_defaults_to_none(self):
        """Omitted source_retenue stays None (not provided)."""
        assert ConsommationPDLUpdate().source_retenue is None

    def test_source_retenue_rejects_invalid_value(self):
        """An unknown source value is rejected."""
        with pytest.raises(ValidationError):
            ConsommationPDLUpdate(source_retenue="enedis")


class TestConsommationPDLUpdateMotif:
    """Tests for the motif/motifPrecision payload rules on PATCH."""

    def test_source_with_motif_is_valid(self):
        """A source selection accompanied by a motif is accepted."""
        update = ConsommationPDLUpdate(source_retenue="api", motif="erreur_compteur")
        assert update.motif == ConsommationMotifEnum.erreur_compteur
        assert update.motif_precision is None

    def test_motif_without_source_is_rejected(self):
        """A motif alone (no sourceRetenue) fails validation."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLUpdate(motif="erreur_compteur")
        assert "sourceRetenue" in str(exc_info.value)

    def test_motif_autre_requires_precision(self):
        """motif = 'autre' without a precision fails validation."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationPDLUpdate(source_retenue="api", motif="autre")
        assert "motifPrecision" in str(exc_info.value)

    def test_motif_autre_rejects_blank_precision(self):
        """motif = 'autre' with a whitespace-only precision fails validation."""
        with pytest.raises(ValidationError):
            ConsommationPDLUpdate(
                source_retenue="api", motif="autre", motif_precision="   "
            )

    def test_motif_autre_with_precision_is_valid(self):
        """motif = 'autre' with a free-text precision is accepted."""
        update = ConsommationPDLUpdate(
            source_retenue="api",
            motif="autre",
            motif_precision="Relevé contesté par le fournisseur",
        )
        assert update.motif == ConsommationMotifEnum.autre
        assert update.motif_precision == "Relevé contesté par le fournisseur"

    def test_precision_without_motif_autre_is_rejected(self):
        """A precision on a non-'autre' motif fails validation."""
        with pytest.raises(ValidationError):
            ConsommationPDLUpdate(
                source_retenue="api",
                motif="erreur_compteur",
                motif_precision="détail",
            )

    def test_motif_accepts_camel_case_alias(self):
        """motifPrecision camelCase alias is accepted."""
        update = ConsommationPDLUpdate.model_validate(
            {
                "sourceRetenue": "manuelle",
                "motif": "autre",
                "motifPrecision": "Compteur remplacé en mai",
            }
        )
        assert update.motif == ConsommationMotifEnum.autre
        assert update.motif_precision == "Compteur remplacé en mai"

    def test_motif_rejects_invalid_value(self):
        """An unknown motif value is rejected."""
        with pytest.raises(ValidationError):
            ConsommationPDLUpdate(source_retenue="api", motif="parce_que")


class TestConsommationPDLResponseStatut:
    """Tests for the computed statut field."""

    def test_statut_zero_manual_value_is_manuelle(self):
        """A zero manual value is a value: the row is a plain manual entry."""
        data = make_response_data(consommation=0.0, cout=None)
        response = ConsommationPDLResponse.model_validate(data)
        assert response.statut == ConsommationStatutEnum.manuelle
        assert response.consommation_finale == 0.0

    def test_statut_conflit_when_unresolved_conflict(self):
        """An unresolved conflict row has the 'conflit' status."""
        data = make_response_data(
            consommation=1234.56,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
        )
        response = ConsommationPDLResponse.model_validate(data)
        assert response.statut == ConsommationStatutEnum.conflit

    def test_statut_manuelle_for_manual_only_row(self):
        """A manual-only row has the 'manuelle' status."""
        response = ConsommationPDLResponse.model_validate(make_response_data())
        assert response.statut == ConsommationStatutEnum.manuelle

    def test_statut_api_for_api_only_row(self):
        """An API-only row has the 'api' status."""
        data = make_response_data(
            consommation=None,
            cout=None,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
        )
        response = ConsommationPDLResponse.model_validate(data)
        assert response.statut == ConsommationStatutEnum.api

    def test_statut_follows_selected_source(self):
        """An arbitrated conflict takes the status of the selected source:
        'api' for the API value, 'correction_manuelle' when the manual
        value is kept over an existing API value."""
        data = make_response_data(
            consommation=1234.56,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
            source_retenue="api",
        )
        assert (
            ConsommationPDLResponse.model_validate(data).statut
            == ConsommationStatutEnum.api
        )
        data["source_retenue"] = "manuelle"
        assert (
            ConsommationPDLResponse.model_validate(data).statut
            == ConsommationStatutEnum.correction_manuelle
        )

    def test_statut_manuelle_when_values_equal_no_selection(self):
        """A manual value equal to the API value with no arbitration stays
        a plain 'manuelle' row: no conflict, both values readable."""
        data = make_response_data(
            consommation=1300.0,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
        )
        response = ConsommationPDLResponse.model_validate(data)
        assert response.statut == ConsommationStatutEnum.manuelle
        assert response.conflit is None

    def test_statut_manuelle_when_manual_selected_without_api_value(self):
        """Selecting the manual source without any API value stays a plain
        'manuelle' row, not a correction."""
        data = make_response_data(source_retenue="manuelle")
        response = ConsommationPDLResponse.model_validate(data)
        assert response.statut == ConsommationStatutEnum.manuelle

    def test_statut_serialized_in_camel_case_dump(self):
        """statut is exposed in the serialized payload."""
        dumped = ConsommationPDLResponse.model_validate(
            make_response_data()
        ).model_dump(by_alias=True)
        assert dumped["statut"] == "manuelle"


class TestConsommationPDLResponseConsommationFinale:
    """Tests for the computed consommation_finale field."""

    def test_finale_manual_only(self):
        """A manual-only row resolves to the manual value."""
        response = ConsommationPDLResponse.model_validate(make_response_data())
        assert response.consommation_finale == 1234.56

    def test_finale_api_only(self):
        """An API-only row resolves to the API value."""
        response = ConsommationPDLResponse.model_validate(
            make_response_data(
                consommation=None,
                cout=None,
                consommation_api=1300.0,
                api_provider="enedis",
                api_updated_at=datetime.now(UTC),
            )
        )
        assert response.consommation_finale == 1300.0

    def test_finale_unresolved_conflict_uses_manual(self):
        """While a conflict is unresolved, the manual value is retained."""
        response = ConsommationPDLResponse.model_validate(
            make_response_data(
                consommation=1234.56,
                consommation_api=1300.0,
                api_provider="enedis",
                api_updated_at=datetime.now(UTC),
            )
        )
        assert response.has_conflict is True
        assert response.consommation_finale == 1234.56

    def test_finale_resolved_conflict_uses_selected_source(self):
        """An arbitrated conflict resolves to the selected source value."""
        data = make_response_data(
            consommation=1234.56,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=datetime.now(UTC),
            source_retenue="api",
        )
        assert (
            ConsommationPDLResponse.model_validate(data).consommation_finale == 1300.0
        )
        data["source_retenue"] = "manuelle"
        assert (
            ConsommationPDLResponse.model_validate(data).consommation_finale == 1234.56
        )

    def test_finale_value_less_row_is_null(self):
        """A row without any value resolves to null (defensive: the DB
        constraint forbids such a row)."""
        response = ConsommationPDLResponse.model_validate(
            make_response_data(consommation=None, cout=None)
        )
        assert response.consommation_finale is None

    def test_finale_serialized_in_camel_case_dump(self):
        """consommationFinale is exposed in the serialized payload."""
        dumped = ConsommationPDLResponse.model_validate(
            make_response_data()
        ).model_dump(by_alias=True)
        assert dumped["consommationFinale"] == 1234.56


class TestManualInputSchemasIgnoreAPIFields:
    """Manual entry schemas must never accept the API fields."""

    def test_create_ignores_api_fields(self):
        """API fields in a POST payload are silently ignored."""
        create = ConsommationPDLCreate.model_validate(
            {
                "pdlId": str(uuid4()),
                "annee": 2025,
                "mois": 1,
                "consommation": 1234.56,
                "cout": 185.50,
                "consommationApi": 9999.0,
                "apiProvider": "enedis",
                "sourceRetenue": "api",
            }
        )
        assert not hasattr(create, "consommation_api")
        assert not hasattr(create, "api_provider")
        assert not hasattr(create, "source_retenue")

    def test_replace_ignores_api_fields(self):
        """API fields in a PUT payload are silently ignored."""
        replace = ConsommationPDLReplace.model_validate(
            {
                "pdlId": str(uuid4()),
                "annee": 2025,
                "mois": 1,
                "consommation": 1500.0,
                "cout": 225.0,
                "consommationApi": 9999.0,
                "apiUpdatedAt": datetime.now(UTC).isoformat(),
            }
        )
        assert not hasattr(replace, "consommation_api")
        assert not hasattr(replace, "api_updated_at")


class TestConsommationPDLArbitrageRequest:
    """Validation of the dedicated arbitration payload."""

    def test_valid_payload(self):
        """A source with a standard motif is accepted."""
        request = ConsommationPDLArbitrageRequest.model_validate(
            {"sourceRetenue": "api", "motif": "erreur_compteur"}
        )
        assert request.source_retenue == ConsommationSourceEnum.api
        assert request.motif == ConsommationMotifEnum.erreur_compteur
        assert request.motif_precision is None

    def test_source_retenue_is_required(self):
        """The payload without a source is rejected."""
        with pytest.raises(ValidationError):
            ConsommationPDLArbitrageRequest.model_validate({"motif": "erreur_compteur"})

    def test_motif_is_required(self):
        """The payload without a motif is rejected."""
        with pytest.raises(ValidationError):
            ConsommationPDLArbitrageRequest.model_validate({"sourceRetenue": "api"})

    def test_motif_autre_requires_precision(self):
        """The 'autre' motif needs a non-blank motifPrecision."""
        with pytest.raises(ValidationError):
            ConsommationPDLArbitrageRequest.model_validate(
                {"sourceRetenue": "manuelle", "motif": "autre"}
            )
        with pytest.raises(ValidationError):
            ConsommationPDLArbitrageRequest.model_validate(
                {
                    "sourceRetenue": "manuelle",
                    "motif": "autre",
                    "motifPrecision": "   ",
                }
            )

    def test_motif_autre_with_precision_is_valid(self):
        """The 'autre' motif with a precision passes."""
        request = ConsommationPDLArbitrageRequest.model_validate(
            {
                "sourceRetenue": "manuelle",
                "motif": "autre",
                "motifPrecision": "Relevé contesté",
            }
        )
        assert request.motif_precision == "Relevé contesté"

    def test_precision_forbidden_with_other_motif(self):
        """A motifPrecision with a standard motif is rejected."""
        with pytest.raises(ValidationError):
            ConsommationPDLArbitrageRequest.model_validate(
                {
                    "sourceRetenue": "api",
                    "motif": "erreur_compteur",
                    "motifPrecision": "interdit",
                }
            )

    def test_accepts_snake_case_input(self):
        """populate_by_name allows snake_case field names too."""
        request = ConsommationPDLArbitrageRequest.model_validate(
            {"source_retenue": "api", "motif": "erreur_compteur"}
        )
        assert request.source_retenue == ConsommationSourceEnum.api


class TestConsommationPDLResponseConflit:
    """The explicit conflit block derived on responses."""

    def test_conflit_block_present_on_unresolved_conflict(self):
        """Diverging values without a selected source emit the full block."""
        response = ConsommationPDLResponse.model_validate(
            make_response_data(consommation=1234.56, consommation_api=1240.0)
        )
        assert response.has_conflict is True
        block = response.model_dump(by_alias=True)["conflit"]
        assert block == {
            "valeurManuelle": 1234.56,
            "valeurApi": 1240.0,
            "ecart": 5.44,
        }

    def test_conflit_ecart_is_rounded_to_two_decimals(self):
        """The gap is absolute and rounded to 2 decimals."""
        response = ConsommationPDLResponse.model_validate(
            make_response_data(consommation=1234.556, consommation_api=1240.0)
        )
        assert response.conflit.ecart == round(abs(1234.556 - 1240.0), 2)

    def test_conflit_none_when_values_equal(self):
        """Equal values (2 decimals) yield no conflict block."""
        response = ConsommationPDLResponse.model_validate(
            make_response_data(consommation=1234.56, consommation_api=1234.5649)
        )
        assert response.conflit is None

    def test_conflit_none_when_arbitrated(self):
        """A selected source suppresses the conflict block."""
        response = ConsommationPDLResponse.model_validate(
            make_response_data(
                consommation=1234.56,
                consommation_api=1240.0,
                source_retenue=ConsommationSourceEnum.api,
                motif=ConsommationMotifEnum.erreur_compteur,
            )
        )
        assert response.conflit is None

    def test_conflit_none_when_single_value(self):
        """API-only and manual-only rows have no conflict block."""
        api_only = ConsommationPDLResponse.model_validate(
            make_response_data(consommation=None, cout=None, consommation_api=1240.0)
        )
        manual_only = ConsommationPDLResponse.model_validate(
            make_response_data(consommation=1234.56, consommation_api=None)
        )
        assert api_only.conflit is None
        assert manual_only.conflit is None


class TestConsommationPDLResponseKwh:
    """quantite_kwh / facteur_kwh on a consumption row: optional, camel case."""

    def test_fields_default_to_none(self):
        """GIVEN a response built without conversion fields
        WHEN read
        THEN both are None."""
        response = ConsommationPDLResponse.model_validate(make_response_data())
        assert response.quantite_kwh is None
        assert response.facteur_kwh is None

    def test_fields_serialize_in_camel_case(self):
        """GIVEN a response with conversion fields
        WHEN dumped by alias
        THEN the keys are quantiteKwh and facteurKwh."""
        response = ConsommationPDLResponse.model_validate(
            make_response_data(quantite_kwh=900.0, facteur_kwh=0.9)
        )
        payload = response.model_dump(by_alias=True)
        assert payload["quantiteKwh"] == 900.0
        assert payload["facteurKwh"] == 0.9


class TestConsommationMensuelleProrateeKwh:
    """quantite_kwh on a prorated month of consumptions."""

    def test_optional_and_camel_case(self):
        """GIVEN a month with and without a kWh value
        WHEN built and dumped
        THEN the field defaults to None and serializes as quantiteKwh."""
        sans = ConsommationMensuelleProrateeSchema(
            annee=2025, mois=1, quantite=1000.0, statut=ConsommationStatutEnum.manuelle
        )
        avec = ConsommationMensuelleProrateeSchema(
            annee=2025,
            mois=1,
            quantite=1000.0,
            quantite_kwh=900.0,
            statut=ConsommationStatutEnum.manuelle,
        )
        assert sans.quantite_kwh is None
        assert avec.model_dump(by_alias=True)["quantiteKwh"] == 900.0
