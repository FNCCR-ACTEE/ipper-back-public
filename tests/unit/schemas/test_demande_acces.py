"""Unit tests for demande_acces schemas."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.enums.role import RoleEnum
from app.schemas.demande_acces import (
    DemandeAccesAcceptRequest,
    DemandeAccesCountsResponse,
    DemandeAccesCreate,
    DemandeAccesItemSchema,
    DemandeAccesListItemResponse,
    DemandeAccesListParams,
    DemandeAccesListResponse,
    DemandeAccesRefuseRequest,
    DemandeAccesResponse,
    split_full_contact_name,
)


@pytest.mark.parametrize(
    ("full_name", "expected"),
    [
        ("Marie Dupont", ("Marie", "Dupont")),
        ("Dupont", ("", "Dupont")),
        ("", ("", "")),
        ("Marie Claire Dupont", ("Marie", "Claire Dupont")),
    ],
)
def test_split_full_contact_name(full_name, expected):
    """GIVEN a legacy full name
    WHEN splitting it into a first name and a last name
    THEN the first word is the first name, the rest the last name
    """
    assert split_full_contact_name(full_name) == expected


class TestDemandeAccesItemSchema:
    def test_valid_item(self):
        item = DemandeAccesItemSchema(
            op_id="219400801",
            contact_prenom="Marie",
            contact_nom="Martin",
            contact_email="marie@mairie.fr",
            justification="Responsable energie",
        )
        assert item.op_id == "219400801"
        assert item.contact_prenom == "Marie"
        assert item.contact_nom == "Martin"
        assert item.contact_email == "marie@mairie.fr"
        assert item.justification == "Responsable energie"

    def test_invalid_email_raises(self):
        with pytest.raises(ValueError):
            DemandeAccesItemSchema(
                op_id="219400801",
                contact_prenom="Marie",
                contact_nom="Martin",
                contact_email="not-an-email",
                justification="Raison valide",
            )

    def test_empty_justification_raises(self):
        with pytest.raises(ValueError, match="justification ne peut pas"):
            DemandeAccesItemSchema(
                op_id="219400801",
                contact_prenom="Marie",
                contact_nom="Martin",
                contact_email="marie@mairie.fr",
                justification="   ",
            )

    @pytest.mark.parametrize(
        "field", ["contact_prenom", "contact_nom", "justification"]
    )
    def test_formula_injection_rejected(self, field):
        """GIVEN a demande item whose free-text field starts with a formula trigger
        WHEN validating the schema
        THEN validation fails (CSV/Excel injection defense)
        """
        payload = {
            "op_id": "219400801",
            "contact_prenom": "Marie",
            "contact_nom": "Martin",
            "contact_email": "marie@mairie.fr",
            "justification": "Raison valide",
            field: '=HYPERLINK("file:///etc/hosts","x")',
        }
        with pytest.raises(ValueError):
            DemandeAccesItemSchema.model_validate(payload)

    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_contact_last_name_required(self, value):
        """GIVEN a demande item without the contact last name (missing or blank)
        WHEN validating the schema
        THEN validation fails: it is mandatory
        """
        payload = {
            "opId": "219400801",
            "contactPrenom": "Marie",
            "contactNom": "Martin",
            "contactEmail": "marie@mairie.fr",
            "justification": "Raison valide",
        }
        if value is None:
            del payload["contactNom"]
        else:
            payload["contactNom"] = value
        with pytest.raises(ValueError):
            DemandeAccesItemSchema.model_validate(payload)

    @pytest.mark.parametrize("value", ["", "   "])
    def test_blank_contact_first_name_rejected(self, value):
        """GIVEN a demande item whose contact first name is sent blank
        WHEN validating the schema
        THEN validation fails: a client that has no first name omits the field
        """
        payload = {
            "opId": "219400801",
            "contactPrenom": value,
            "contactNom": "Martin",
            "contactEmail": "marie@mairie.fr",
            "justification": "Raison valide",
        }
        with pytest.raises(ValueError):
            DemandeAccesItemSchema.model_validate(payload)

    @pytest.mark.parametrize(
        ("full_name", "expected_prenom", "expected_nom"),
        [
            ("Marie Dupont", "Marie", "Dupont"),
            ("Dupont", "", "Dupont"),
            ("Marie Claire Dupont", "Marie", "Claire Dupont"),
            ("  Marie   Dupont  ", "Marie", "Dupont"),
        ],
    )
    def test_contact_first_name_split_from_full_name_when_omitted(
        self, full_name, expected_prenom, expected_nom
    ):
        """GIVEN a demande item whose contact first name is omitted and whose
        contact last name holds the full name
        WHEN validating the schema
        THEN the first name is split off, so both columns are fed
        """
        item = DemandeAccesItemSchema.model_validate(
            {
                "opId": "219400801",
                "contactNom": full_name,
                "contactEmail": "marie@mairie.fr",
                "justification": "Raison valide",
            }
        )
        assert item.contact_prenom == expected_prenom
        assert item.contact_nom == expected_nom

    def test_sent_contact_first_name_is_not_overridden(self):
        """GIVEN a demande item that sends both names
        WHEN validating the schema
        THEN each field is kept as sent, without splitting the last name
        """
        item = DemandeAccesItemSchema.model_validate(
            {
                "opId": "219400801",
                "contactPrenom": "Marie",
                "contactNom": "Dupont Martin",
                "contactEmail": "marie@mairie.fr",
                "justification": "Raison valide",
            }
        )
        assert item.contact_prenom == "Marie"
        assert item.contact_nom == "Dupont Martin"

    def test_null_contact_first_name_is_split_like_an_omitted_one(self):
        """GIVEN a demande item whose contact first name is sent as null
        WHEN validating the schema
        THEN it is treated as omitted and the full name is split
        """
        item = DemandeAccesItemSchema.model_validate(
            {
                "opId": "219400801",
                "contactPrenom": None,
                "contactNom": "Marie Dupont",
                "contactEmail": "marie@mairie.fr",
                "justification": "Raison valide",
            }
        )
        assert item.contact_prenom == "Marie"
        assert item.contact_nom == "Dupont"

    @pytest.mark.parametrize(
        "full_name",
        ["Marie =SUM(A1)", "=SUM(A1) Dupont", "Dupont +1", "Dupont @SUM"],
    )
    def test_formula_in_a_split_half_is_rejected(self, full_name):
        """GIVEN a demande item whose omitted first name is split from a full
        name that hides a formula trigger in one of the halves
        WHEN validating the schema
        THEN validation fails: the halves are checked again after the split
        """
        with pytest.raises(ValueError):
            DemandeAccesItemSchema.model_validate(
                {
                    "opId": "219400801",
                    "contactNom": full_name,
                    "contactEmail": "marie@mairie.fr",
                    "justification": "Raison valide",
                }
            )

    def test_contact_names_are_stripped(self):
        item = DemandeAccesItemSchema.model_validate(
            {
                "opId": "219400801",
                "contactPrenom": "  Marie ",
                "contactNom": " Martin  ",
                "contactEmail": "marie@mairie.fr",
                "justification": "Raison valide",
            }
        )
        assert item.contact_prenom == "Marie"
        assert item.contact_nom == "Martin"

    def test_camel_case_aliases(self):
        item = DemandeAccesItemSchema.model_validate(
            {
                "opId": "219400801",
                "contactPrenom": "Marie",
                "contactNom": "Martin",
                "contactEmail": "marie@mairie.fr",
                "justification": "Raison valide",
            }
        )
        assert item.op_id == "219400801"
        assert item.contact_prenom == "Marie"
        assert item.contact_nom == "Martin"
        assert item.contact_email == "marie@mairie.fr"


class TestDemandeAccesCreate:
    def _make_item(self, op_id: str = "219400801") -> dict:
        return {
            "opId": op_id,
            "contactPrenom": "Marie",
            "contactNom": "Martin",
            "contactEmail": "marie@mairie.fr",
            "justification": "Responsable energie",
        }

    def test_valid_single_demande(self):
        schema = DemandeAccesCreate.model_validate(
            {"demandes": [self._make_item()], "cguAccepted": True}
        )
        assert len(schema.demandes) == 1
        assert schema.demandes[0].op_id == "219400801"
        assert schema.cgu_accepted is True

    def test_valid_multiple_demandes(self):
        schema = DemandeAccesCreate.model_validate(
            {
                "demandes": [
                    self._make_item("219400801"),
                    self._make_item("219200466"),
                ],
                "cguAccepted": True,
            }
        )
        assert len(schema.demandes) == 2

    def test_empty_demandes_raises(self):
        with pytest.raises(ValueError, match="Au moins une demande"):
            DemandeAccesCreate.model_validate({"demandes": [], "cguAccepted": True})

    def test_deduplication_by_op_id(self):
        schema = DemandeAccesCreate.model_validate(
            {
                "demandes": [
                    self._make_item("219400801"),
                    self._make_item("219400801"),
                    self._make_item("219200466"),
                ],
                "cguAccepted": True,
            }
        )
        assert len(schema.demandes) == 2
        assert schema.demandes[0].op_id == "219400801"
        assert schema.demandes[1].op_id == "219200466"

    def test_cgu_accepted_defaults_to_false(self):
        schema = DemandeAccesCreate.model_validate({"demandes": [self._make_item()]})
        assert schema.cgu_accepted is False

    def test_cgu_accepted_camel_case_alias(self):
        schema = DemandeAccesCreate.model_validate(
            {"demandes": [self._make_item()], "cguAccepted": True}
        )
        assert schema.cgu_accepted is True


class TestDemandeAccesAcceptRequest:
    def test_default_role(self):
        schema = DemandeAccesAcceptRequest()
        assert schema.role == RoleEnum.editor

    def test_custom_role(self):
        schema = DemandeAccesAcceptRequest(role=RoleEnum.admin)
        assert schema.role == RoleEnum.admin


class TestDemandeAccesRefuseRequest:
    def test_missing_reason_rejected(self):
        """GIVEN a refuse payload without any refusal reason
        WHEN validating the schema
        THEN validation fails (the motif is mandatory)
        """
        with pytest.raises(ValueError):
            DemandeAccesRefuseRequest.model_validate({})

    def test_null_reason_rejected(self):
        """GIVEN a refuse payload with an explicit null reason
        WHEN validating the schema
        THEN validation fails
        """
        with pytest.raises(ValueError):
            DemandeAccesRefuseRequest.model_validate({"refusalReason": None})

    def test_blank_reason_rejected(self):
        """GIVEN a refuse payload with a whitespace-only reason
        WHEN validating the schema
        THEN validation fails (stripped value falls below the minimum length)
        """
        with pytest.raises(ValueError):
            DemandeAccesRefuseRequest.model_validate({"refusalReason": "   "})

    def test_reason_is_stripped(self):
        """GIVEN a refuse payload with surrounding whitespace in the reason
        WHEN validating the schema
        THEN the stored value is stripped
        """
        schema = DemandeAccesRefuseRequest.model_validate(
            {"refusalReason": "  Hors perimetre  "}
        )
        assert schema.refusal_reason == "Hors perimetre"

    @pytest.mark.parametrize(
        "malicious_value",
        [
            '=HYPERLINK("file:///etc/hosts","x")',
            "@SUM(A1:A10)",
            '  =HYPERLINK("file:///etc/hosts","x")',
        ],
    )
    def test_formula_injection_rejected(self, malicious_value):
        """GIVEN a refusal reason starting with a formula trigger, even after
        surrounding whitespace is stripped
        WHEN validating the schema
        THEN validation fails (CSV/Excel injection defense)
        """
        with pytest.raises(ValueError):
            DemandeAccesRefuseRequest.model_validate({"refusalReason": malicious_value})

    def test_refusal_reason_camel_case_alias(self):
        schema = DemandeAccesRefuseRequest.model_validate(
            {"refusalReason": "Hors perimetre"}
        )
        assert schema.refusal_reason == "Hors perimetre"

    def test_refusal_reason_snake_case_accepted(self):
        schema = DemandeAccesRefuseRequest.model_validate(
            {"refusal_reason": "Hors perimetre"}
        )
        assert schema.refusal_reason == "Hors perimetre"


class TestDemandeAccesResponseProcessingFields:
    """assigned_role / refusal_reason / processed_at on the response schema."""

    def _make_response(self, **kwargs) -> DemandeAccesResponse:
        defaults = {
            "id": uuid4(),
            "user_id": uuid4(),
            "op_id": "219400801",
            "status": DemandeAccesStatusEnum.pending,
        }
        defaults.update(kwargs)
        return DemandeAccesResponse(**defaults)

    def test_defaults_are_null_while_pending(self):
        response = self._make_response()
        assert response.assigned_role is None
        assert response.refusal_reason is None
        assert response.processed_at is None

    def test_assigned_role_is_coerced_to_role_enum(self):
        response = self._make_response(
            status=DemandeAccesStatusEnum.accepted, assigned_role="admin"
        )
        assert response.assigned_role == RoleEnum.admin

    def test_camel_case_serialization(self):
        processed_at = datetime(2026, 8, 31, 10, 0, tzinfo=UTC)
        response = self._make_response(
            status=DemandeAccesStatusEnum.refused,
            refusal_reason="Hors perimetre",
            processed_at=processed_at,
        )
        data = response.model_dump(by_alias=True)
        assert data["refusalReason"] == "Hors perimetre"
        assert data["processedAt"] == processed_at
        assert data["assignedRole"] is None


class TestDemandeAccesListParams:
    def test_defaults(self):
        params = DemandeAccesListParams()
        assert params.page == 1
        assert params.page_size == 10
        assert params.order_by == "dateDemande"
        assert params.order_direction == "desc"
        assert params.status is None
        assert params.search is None
        assert params.type_organisation is None
        assert params.op_id is None
        assert params.user_id is None

    def test_camel_case_query_params(self):
        user_id = uuid4()
        params = DemandeAccesListParams.model_validate(
            {
                "typeOrganisation": "private",
                "orderBy": "collectivite",
                "orderDirection": "asc",
                "pageSize": 25,
                "opId": "219400801",
                "userId": str(user_id),
            }
        )
        assert params.type_organisation == "private"
        assert params.order_by == "collectivite"
        assert params.order_direction == "asc"
        assert params.page_size == 25
        assert params.op_id == "219400801"
        assert params.user_id == user_id

    def test_invalid_user_id_rejected(self):
        with pytest.raises(ValueError):
            DemandeAccesListParams.model_validate({"userId": "not-a-uuid"})

    def test_invalid_order_by_rejected(self):
        with pytest.raises(ValueError):
            DemandeAccesListParams.model_validate({"orderBy": "hack"})

    def test_invalid_type_organisation_rejected(self):
        with pytest.raises(ValueError):
            DemandeAccesListParams.model_validate({"typeOrganisation": "unknown"})

    def test_page_size_bounds(self):
        with pytest.raises(ValueError):
            DemandeAccesListParams.model_validate({"pageSize": 0})
        with pytest.raises(ValueError):
            DemandeAccesListParams.model_validate({"pageSize": 101})

    def test_search_max_length(self):
        with pytest.raises(ValueError):
            DemandeAccesListParams.model_validate({"search": "x" * 101})


class TestDemandeAccesListItemResponse:
    def _make_item(self, **kwargs) -> DemandeAccesListItemResponse:
        defaults = {
            "id": uuid4(),
            "user_id": uuid4(),
            "date_demande": datetime(2026, 8, 31, 9, 0, tzinfo=UTC),
            "nom": "Martin",
            "prenom": "Marie",
            "statut": DemandeAccesStatusEnum.pending,
            "role": None,
            "collectivite": "Vincennes",
            "siren": "219400801",
            "email": "marie@test.fr",
        }
        defaults.update(kwargs)
        return DemandeAccesListItemResponse(**defaults)

    def test_pending_item_has_no_role(self):
        item = self._make_item()
        assert item.role is None
        assert item.statut == DemandeAccesStatusEnum.pending

    def test_accepted_item_has_assigned_role(self):
        item = self._make_item(
            statut=DemandeAccesStatusEnum.accepted, role=RoleEnum.admin
        )
        assert item.role == RoleEnum.admin

    def test_fiche_fields_served_by_the_listing(self):
        """The fiche fields (IS-1491/1494) ride on the same list item."""
        item = self._make_item(
            statut=DemandeAccesStatusEnum.refused,
            responsable_prenom="Sophie",
            responsable_nom="Responsable",
            responsable_email="sophie.responsable@partenaire.fr",
            contexte_mission="Audit energetique",
            motif_refus="Dossier incomplet",
            date_traitement=datetime(2026, 8, 31, 15, 0, tzinfo=UTC),
        )
        assert item.responsable_prenom == "Sophie"
        assert item.responsable_nom == "Responsable"
        assert item.responsable_email == "sophie.responsable@partenaire.fr"
        assert item.contexte_mission == "Audit energetique"
        assert item.motif_refus == "Dossier incomplet"
        assert item.date_traitement == datetime(2026, 8, 31, 15, 0, tzinfo=UTC)

    def test_fiche_fields_default_to_none(self):
        item = self._make_item()
        assert item.responsable_prenom is None
        assert item.responsable_nom is None
        assert item.responsable_email is None
        assert item.contexte_mission is None
        assert item.motif_refus is None
        assert item.date_traitement is None

    def test_camel_case_serialization(self):
        item = self._make_item(
            responsable_prenom="Sophie",
            responsable_nom="Responsable",
            motif_refus="Dossier incomplet",
            date_traitement=datetime(2026, 8, 31, 15, 0, tzinfo=UTC),
        )
        data = item.model_dump(by_alias=True)
        assert data["dateDemande"] == datetime(2026, 8, 31, 9, 0, tzinfo=UTC)
        assert data["statut"] == "pending"
        assert data["role"] is None
        assert data["collectivite"] == "Vincennes"
        assert data["siren"] == "219400801"
        assert data["email"] == "marie@test.fr"
        assert data["responsablePrenom"] == "Sophie"
        assert data["responsableNom"] == "Responsable"
        assert data["motifRefus"] == "Dossier incomplet"
        assert data["dateTraitement"] == datetime(2026, 8, 31, 15, 0, tzinfo=UTC)


class TestDemandeAccesCountsResponse:
    def test_counts(self):
        counts = DemandeAccesCountsResponse(pending=3, accepted=1, refused=2)
        assert counts.pending == 3
        assert counts.accepted == 1
        assert counts.refused == 2

    def test_camel_case_is_identity(self):
        counts = DemandeAccesCountsResponse(pending=0, accepted=0, refused=0)
        assert counts.model_dump(by_alias=True) == {
            "pending": 0,
            "accepted": 0,
            "refused": 0,
        }


class TestDemandeAccesListResponse:
    """Paginated listing + global per-status counts metadata."""

    def _make_item(self) -> DemandeAccesListItemResponse:
        return DemandeAccesListItemResponse(
            id=uuid4(),
            user_id=uuid4(),
            date_demande=datetime(2026, 8, 31, 9, 0, tzinfo=UTC),
            statut=DemandeAccesStatusEnum.pending,
            siren="219400801",
        )

    def test_counts_ride_on_the_paginated_response(self):
        response = DemandeAccesListResponse(
            items=[self._make_item()],
            total=6,
            page=1,
            page_size=2,
            total_pages=3,
            counts=DemandeAccesCountsResponse(pending=2, accepted=2, refused=2),
        )
        assert response.counts.pending == 2
        assert response.total == 6
        assert len(response.items) == 1

    def test_camel_case_serialization(self):
        response = DemandeAccesListResponse(
            items=[],
            total=0,
            page=2,
            page_size=10,
            total_pages=0,
            counts=DemandeAccesCountsResponse(pending=1, accepted=0, refused=0),
        )
        data = response.model_dump(by_alias=True)
        assert data["pageSize"] == 10
        assert data["totalPages"] == 0
        assert data["counts"] == {"pending": 1, "accepted": 0, "refused": 0}
