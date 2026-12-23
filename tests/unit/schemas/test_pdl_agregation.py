"""Unit tests for the shared PDL annual-aggregation Pydantic schemas.

Tests validation logic for:
- ConsommationAgregationAnnuelleSchema: mois_manquants/mois_en_conflit
  exposure and the 1-12 constraint on each month
- the per-endpoint statut contract: each schema only advertises the
  statuses its service can produce (no delivery-only value in the
  consumption schema, no consumption-only value in the delivery schema)
"""

from pydantic import ValidationError
import pytest

from app.enums.agregation_annuelle_statut import (
    ConsommationAgregationStatutEnum,
    LivraisonAgregationStatutEnum,
)
from app.schemas.pdl_agregation import (
    ConsommationAgregationAnnuelleSchema,
    LivraisonAgregationAnnuelleSchema,
)


def make_consommation_aggregation(**overrides) -> dict:
    """Build a valid ConsommationAgregationAnnuelleSchema payload."""
    data = {
        "annee": 2025,
        "quantite": 14520.35,
        "statut": ConsommationAgregationStatutEnum.renseignee,
    }
    data.update(overrides)
    return data


def statut_enum_values(schema_cls) -> set[str]:
    """Resolve the enum values advertised for `statut` in the JSON schema."""
    json_schema = schema_cls.model_json_schema()
    statut = json_schema["properties"]["statut"]
    if "enum" in statut:
        return set(statut["enum"])
    ref = statut["$ref"].split("/")[-1]
    return set(json_schema["$defs"][ref]["enum"])


class TestConsommationAgregationAnnuelleSchema:
    """Tests for the annual aggregation schema of consumption records."""

    def test_extends_the_shared_schema(self):
        """The consumption aggregation keeps the shared annee/quantite/statut
        contract and adds the month-level detail."""
        aggregation = ConsommationAgregationAnnuelleSchema(
            **make_consommation_aggregation()
        )
        assert aggregation.annee == 2025
        assert aggregation.quantite == 14520.35
        assert aggregation.statut == ConsommationAgregationStatutEnum.renseignee

    def test_month_lists_default_to_empty(self):
        """Both month lists are always exposed, empty by default."""
        aggregation = ConsommationAgregationAnnuelleSchema(
            **make_consommation_aggregation(quantite=100.0)
        )
        assert aggregation.mois_manquants == []
        assert aggregation.mois_en_conflit == []

    def test_serializes_months_as_camel_case_integers(self):
        """Months are exposed as camelCase keys holding 1-12 integers."""
        payload = ConsommationAgregationAnnuelleSchema(
            **make_consommation_aggregation(
                annee=2026,
                quantite=5230.5,
                statut=ConsommationAgregationStatutEnum.donnee_manquante,
                mois_manquants=[6, 7, 8, 9, 10, 11, 12],
                mois_en_conflit=[3],
            )
        ).model_dump(by_alias=True)

        assert payload["moisManquants"] == [6, 7, 8, 9, 10, 11, 12]
        assert payload["moisEnConflit"] == [3]
        assert all(isinstance(mois, int) for mois in payload["moisManquants"])
        assert all(isinstance(mois, int) for mois in payload["moisEnConflit"])

    def test_accepts_snake_case_and_camel_case_input(self):
        """populate_by_name accepts both field naming conventions."""
        snake = ConsommationAgregationAnnuelleSchema.model_validate(
            {
                "annee": 2026,
                "quantite": 100.0,
                "statut": "conflit",
                "mois_manquants": [6],
                "mois_en_conflit": [2],
            }
        )
        camel = ConsommationAgregationAnnuelleSchema.model_validate(
            {
                "annee": 2026,
                "quantite": 100.0,
                "statut": "conflit",
                "moisManquants": [6],
                "moisEnConflit": [2],
            }
        )
        assert snake.mois_manquants == camel.mois_manquants == [6]
        assert snake.mois_en_conflit == camel.mois_en_conflit == [2]

    @pytest.mark.parametrize("field", ["mois_manquants", "mois_en_conflit"])
    def test_boundary_months_are_accepted(self, field: str):
        """Months 1 and 12 are valid for both lists."""
        aggregation = ConsommationAgregationAnnuelleSchema(
            **make_consommation_aggregation(
                statut=ConsommationAgregationStatutEnum.conflit,
                **{field: [1, 12]},
            )
        )
        assert getattr(aggregation, field) == [1, 12]

    @pytest.mark.parametrize("field", ["mois_manquants", "mois_en_conflit"])
    def test_month_below_one_is_rejected(self, field: str):
        """Month 0 is rejected: the contract locks months to 1-12."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationAgregationAnnuelleSchema(
                **make_consommation_aggregation(**{field: [0]})
            )
        errors = exc_info.value.errors()
        assert any(
            "greater than or equal to 1" in str(err) and field in str(err["loc"])
            for err in errors
        )

    @pytest.mark.parametrize("field", ["mois_manquants", "mois_en_conflit"])
    def test_month_above_twelve_is_rejected(self, field: str):
        """Month 13 is rejected: the contract locks months to 1-12."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationAgregationAnnuelleSchema(
                **make_consommation_aggregation(**{field: [13]})
            )
        errors = exc_info.value.errors()
        assert any(
            "less than or equal to 12" in str(err) and field in str(err["loc"])
            for err in errors
        )

    def test_rejection_points_at_the_offending_list_entry(self):
        """The validation error locates the exact list entry."""
        with pytest.raises(ValidationError) as exc_info:
            ConsommationAgregationAnnuelleSchema(
                **make_consommation_aggregation(
                    statut=ConsommationAgregationStatutEnum.conflit,
                    mois_manquants=[2, 13],
                )
            )
        assert any(
            err["loc"] == ("mois_manquants", 1) for err in exc_info.value.errors()
        )

    def test_openapi_statut_excludes_delivery_only_value(self):
        """The consumption schema never advertises the delivery-only
        'aucune_livraison' status (regression: it showed up as the 5th enum
        value in the annual-consumption Swagger)."""
        assert statut_enum_values(ConsommationAgregationAnnuelleSchema) == {
            "renseignee",
            "annee_en_cours",
            "conflit",
            "donnee_manquante",
        }

    def test_delivery_only_value_is_rejected(self):
        """'aucune_livraison' is not a valid consumption aggregation status."""
        with pytest.raises(ValidationError):
            ConsommationAgregationAnnuelleSchema(
                **make_consommation_aggregation(statut="aucune_livraison")
            )


class TestLivraisonAgregationAnnuelleSchema:
    """Tests for the annual aggregation schema of delivery records."""

    def test_extends_the_shared_schema(self):
        """The delivery aggregation keeps the shared annee/quantite/statut
        contract and adds the delivery count."""
        aggregation = LivraisonAgregationAnnuelleSchema(
            annee=2025,
            quantite=1800.0,
            statut=LivraisonAgregationStatutEnum.renseignee,
            nombre_livraisons=2,
        )
        assert aggregation.annee == 2025
        assert aggregation.quantite == 1800.0
        assert aggregation.statut == LivraisonAgregationStatutEnum.renseignee
        assert aggregation.nombre_livraisons == 2

    def test_negative_delivery_count_is_rejected(self):
        """A negative delivery count is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            LivraisonAgregationAnnuelleSchema(
                annee=2025,
                quantite=1800.0,
                statut=LivraisonAgregationStatutEnum.renseignee,
                nombre_livraisons=-1,
            )
        errors = exc_info.value.errors()
        assert any("greater than or equal to 0" in str(err) for err in errors)

    def test_openapi_statut_excludes_consumption_only_values(self):
        """The delivery schema never advertises the consumption-only
        'conflit' and 'donnee_manquante' statuses (mirror of the
        consumption-side regression)."""
        assert statut_enum_values(LivraisonAgregationAnnuelleSchema) == {
            "renseignee",
            "annee_en_cours",
            "aucune_livraison",
        }

    def test_consumption_only_values_are_rejected(self):
        """'conflit' and 'donnee_manquante' are not valid delivery
        aggregation statuses."""
        for statut in ("conflit", "donnee_manquante"):
            with pytest.raises(ValidationError):
                LivraisonAgregationAnnuelleSchema(
                    annee=2025,
                    quantite=1800.0,
                    statut=statut,
                    nombre_livraisons=2,
                )


class TestQuantiteKwh:
    """The shared annual schema carries the kWh of final energy, optional
    and serialized in camel case for both endpoints."""

    def test_defaults_to_none_on_both_schemas(self):
        """GIVEN an aggregation built without a kWh value
        WHEN read
        THEN quantite_kwh is None (no rate for the pair)."""
        conso = ConsommationAgregationAnnuelleSchema(**make_consommation_aggregation())
        livraison = LivraisonAgregationAnnuelleSchema(
            annee=2025,
            quantite=1800.0,
            statut=LivraisonAgregationStatutEnum.renseignee,
            nombre_livraisons=2,
        )
        assert conso.quantite_kwh is None
        assert livraison.quantite_kwh is None

    def test_serializes_as_camel_case(self):
        """GIVEN an aggregation with a kWh value
        WHEN dumped by alias
        THEN the key is quantiteKwh."""
        aggregation = ConsommationAgregationAnnuelleSchema(
            **make_consommation_aggregation(quantite_kwh=13068.32)
        )
        payload = aggregation.model_dump(by_alias=True)
        assert payload["quantiteKwh"] == 13068.32
        assert "quantite_kwh" not in payload
