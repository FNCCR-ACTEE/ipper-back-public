"""Integration tests for PUT/PATCH /consommations-pdl (update consumption)."""

from datetime import date
from uuid import uuid4

from app.enums.role import RoleEnum

from tests.factory.consommation_pdl import (
    ConsommationPDLAPISeuleFactory,
    ConsommationPDLAvecAPIFactory,
    ConsommationPDLConflitFactory,
    ConsommationPDLFactory,
)
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.pdl import PDLElectriciteFactory, PDLOffNetworkFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


class TestReplaceConsommationPDL:
    """Tests for PUT /consommations-pdl/{id} (replace consumption record)."""

    async def test_replace_consommation_pdl_success(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing a consumption record completely."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 4,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(consommation.id)
        assert data["annee"] == 2025
        assert data["mois"] == 4
        assert data["consommation"] == 1500.0
        assert data["cout"] == 225.00
        assert data["ajustement"]["motifAbsence"] == "pdl_sans_site"
        # The saisie author/date trace is refreshed by the PUT
        assert data["saisieUserId"] == str(new_user.id)
        assert data["saisieAt"] is not None

    async def test_replace_consommation_pdl_without_cout_clears_it(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A PUT without cout clears the stored cost (full replacement)."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 4,
            "consommation": 1500.0,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] == 1500.0
        assert data["cout"] is None

    async def test_replace_consommation_pdl_clear_cost(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing without cost clears the previously stored value."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 4,
            "consommation": 1500.0,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(consommation.id)
        assert data["cout"] is None

    async def test_replace_consommation_pdl_set_cost_after_empty(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing an empty cost with a value stores it."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 4,
            "consommation": 1500.0,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )
        assert response.status_code == 200
        assert response.json()["cout"] is None

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json={**payload, "cout": 225.00},
        )

        assert response.status_code == 200
        assert response.json()["cout"] == 225.00

    async def test_replace_consommation_pdl_access_denied(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing a consumption record without permission."""
        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 4,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 404
        assert response.json()["name"] == "ResourceAccessDeniedError"

    async def test_replace_consommation_pdl_not_found(
        self, consommation_pdl_hierarchy, authenticated_async_client
    ):
        """Test replacing non-existent consumption record returns 404."""
        fake_id = uuid4()
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 4,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{fake_id}"),
            json=payload,
        )

        assert response.status_code == 404

    async def test_replace_consommation_pdl_cross_op_pdl_rejected(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An editor of OP A cannot re-point one of its rows onto OP B's PDL.

        Regression test for the cross-tenant write: the body's pdlId used to
        be trusted as-is, so a write-permitted user of one OP could inject an
        arbitrary consumption into any other OP's PDL.
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        victim_op = await OrganismePublicFactory.create(session=integration_db_session)
        victim_pdl = await PDLElectriciteFactory.create(
            session=integration_db_session, op=victim_op
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json={
                "pdlId": str(victim_pdl.id),
                "annee": 2025,
                "mois": 4,
                "consommation": 1500.0,
                "cout": 225.00,
            },
        )

        # Same 422 as POSTing a PDL the caller does not administer
        assert response.status_code == 422
        assert response.json() == {
            "detail": [
                {
                    "loc": ["body", "pdlId"],
                    "msg": f"Aucun PDL trouvé avec l'id {victim_pdl.id}",
                    "type": "value_error.authorization",
                }
            ]
        }
        await integration_db_session.refresh(consommation)
        assert consommation.pdl_id == pdl.id
        assert consommation.annee == 2025
        assert consommation.mois == 1
        assert consommation.consommation == 1234.56

    async def test_replace_consommation_pdl_cross_op_pdl_rejected_with_roles_on_both(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A user writing on both OPs still cannot move a row across OPs.

        The controller authorizes the body's PDL, which passes here; the
        service invariant must keep the row attached to its own OP. The victim
        PDL already holds the (annee, mois) targeted by the payload: the
        cross-OP refusal must win over the duplicate check, which would
        otherwise confirm the other OP's data through a 409.
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        victim_op = await OrganismePublicFactory.create(session=integration_db_session)
        victim_pdl = await PDLElectriciteFactory.create(
            session=integration_db_session, op=victim_op
        )
        _ = await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=victim_pdl,
            pdl_id=victim_pdl.id,
            annee=2025,
            mois=4,
            consommation=999.0,
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=victim_op,
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json={
                "pdlId": str(victim_pdl.id),
                "annee": 2025,
                "mois": 4,
                "consommation": 1500.0,
                "cout": 225.00,
            },
        )

        assert response.status_code == 404
        assert response.json()["name"] == "PDLNotFoundError"
        await integration_db_session.refresh(consommation)
        assert consommation.pdl_id == pdl.id
        assert consommation.consommation == 1234.56

    async def test_replace_consommation_pdl_same_op_other_pdl_succeeds(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Moving a row to another PDL of the same OP stays allowed."""
        op = consommation_pdl_with_data["op"]
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        other_pdl = await PDLElectriciteFactory.create(
            session=integration_db_session, op=op
        )

        consommation = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json={
                "pdlId": str(other_pdl.id),
                "annee": 2025,
                "mois": 4,
                "consommation": 1500.0,
                "cout": 225.00,
            },
        )

        assert response.status_code == 200
        assert response.json()["pdlId"] == str(other_pdl.id)

    async def test_replace_consommation_pdl_unknown_pdl_returns_422(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An unknown pdlId is refused by the body authorization (422)."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        fake_pdl_id = uuid4()

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json={
                "pdlId": str(fake_pdl_id),
                "annee": 2025,
                "mois": 4,
                "consommation": 1500.0,
                "cout": 225.00,
            },
        )

        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["body", "pdlId"]

    async def test_replace_consommation_pdl_empty_body_returns_422(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An empty body is a validation error, never a 500."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}")
        )

        assert response.status_code == 422

    async def test_replace_consommation_pdl_non_object_body_returns_422(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A JSON array body is a validation error, never a 500."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=[],
        )

        assert response.status_code == 422

    async def test_replace_consommation_pdl_change_pdl_to_off_network(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A PUT onto another PDL of the same OP still validates the class."""
        op = consommation_pdl_with_data["op"]
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        off_network_pdl = await PDLOffNetworkFactory.create(
            session=integration_db_session, op=op, custom_identifier="PDL_OFF_SAME_OP"
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]

        payload = {
            "pdlId": str(off_network_pdl.id),
            "annee": 2025,
            "mois": 4,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 400
        data = response.json()
        assert data["name"] == "PDLNotNetworkError"
        await integration_db_session.refresh(consommation)
        assert consommation.pdl_id == pdl.id

    async def test_replace_consommation_pdl_current_month_returns_422(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing with the current month returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]
        today = date.today()

        payload = {
            "pdlId": str(pdl.id),
            "annee": today.year,
            "mois": today.month,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 422
        data = response.json()
        assert data["name"] == "ConsommationPDLMoisInvalideError"

    async def test_replace_consommation_pdl_duplicate_returns_409(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test replacing onto an already used (annee, mois) returns 409."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation1 = consommation_pdl_with_data["consommation1"]
        consommation2 = consommation_pdl_with_data["consommation2"]
        pdl = consommation_pdl_with_data["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": consommation2.annee,
            "mois": consommation2.mois,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation1.id}"),
            json=payload,
        )

        assert response.status_code == 409
        data = response.json()
        assert data["name"] == "ConsommationPDLDuplicateError"


class TestUpdateConsommationPDL:
    """Tests for PATCH /consommations-pdl/{id} (partial update consumption record)."""

    async def test_update_consommation_pdl_single_field(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test updating only one field."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        payload = {"consommation": 1400.0}

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] == 1400.0
        # Other fields unchanged
        assert data["cout"] == 185.50
        assert data["annee"] == 2025
        assert data["mois"] == 1
        # A manual value change refreshes the saisie author/date trace
        assert data["saisieUserId"] == str(new_user.id)
        assert data["saisieAt"] is not None
        assert data["ajustement"]["motifAbsence"] == "pdl_sans_site"

    async def test_update_consommation_pdl_multiple_fields(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test updating multiple fields."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        payload = {
            "consommation": 1400.0,
            "cout": 210.00,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] == 1400.0
        assert data["cout"] == 210.00

    async def test_update_consommation_pdl_periode(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test updating the month only."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        payload = {"mois": 4}

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["annee"] == 2025
        assert data["mois"] == 4
        # Consumption values unchanged
        assert data["consommation"] == 1234.56
        assert data["cout"] == 185.50

    async def test_update_consommation_pdl_current_month_returns_422(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test patching onto the current month returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        today = date.today()

        payload = {"annee": today.year, "mois": today.month}

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 422
        data = response.json()
        assert data["name"] == "ConsommationPDLMoisInvalideError"

    async def test_update_consommation_pdl_duplicate_returns_409(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test patching onto an already used (annee, mois) returns 409."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation1 = consommation_pdl_with_data["consommation1"]
        consommation2 = consommation_pdl_with_data["consommation2"]

        payload = {"mois": consommation2.mois}

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation1.id}"),
            json=payload,
        )

        assert response.status_code == 409
        data = response.json()
        assert data["name"] == "ConsommationPDLDuplicateError"

    async def test_update_consommation_pdl_not_found(self, authenticated_async_client):
        """Test updating non-existent consumption record returns 404."""
        fake_id = uuid4()

        payload = {"consommation": 1400.0}

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{fake_id}"),
            json=payload,
        )

        assert response.status_code == 404

    async def test_update_consommation_pdl_access_denied(
        self, consommation_pdl_with_data, authenticated_async_client
    ):
        """Test updating without permission returns 404."""
        consommation = consommation_pdl_with_data["consommation1"]

        payload = {"consommation": 1400.0}

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 404

    async def test_update_consommation_pdl_invalid_consommation(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test updating with invalid consommation returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        payload = {"consommation": -100.0}

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 422

    async def test_update_consommation_pdl_invalid_cout(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test updating with a negative cout returns 422 (zero is allowed)."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        payload = {"cout": -1.0}

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 422

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json={"cout": 0.0},
        )

        assert response.status_code == 200
        assert response.json()["cout"] == 0.0

    async def test_update_consommation_pdl_zero_consommation_accepted(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PATCH consommation = 0 is accepted and persisted (ER_040)."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json={"consommation": 0.0},
        )

        assert response.status_code == 200, response.text
        assert response.json()["consommation"] == 0.0
        assert response.json()["statut"] == "manuelle"

        response = await authenticated_async_client.get(
            build_api_url(f"consommations-pdl/{consommation.id}")
        )

        assert response.status_code == 200
        assert response.json()["consommation"] == 0.0

    async def test_replace_consommation_pdl_zero_accepted_negative_rejected(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PUT follows ER_040: zero is accepted, a negative value is rejected."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]
        pdl = consommation_pdl_with_data["pdl"]
        payload = {
            "pdlId": str(pdl.id),
            "annee": consommation.annee,
            "mois": consommation.mois,
            "consommation": -1.0,
        }

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 422

        payload["consommation"] = 0.0
        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["consommation"] == 0.0
        assert data["cout"] is None
        assert data["statut"] == "manuelle"

    async def test_update_consommation_pdl_rounding(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test that updated values are rounded to 2 decimal places."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        consommation = consommation_pdl_with_data["consommation1"]

        payload = {
            "consommation": 1234.5678,
            "cout": 185.5092,
        }

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{consommation.id}"),
            json=payload,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["consommation"] == 1234.57
        assert data["cout"] == 185.51


class TestManualEntryOnApiRetainedRow:
    """A manual entry on a row retained 'api' becomes a manual correction.

    Product rule (IS-1692): when the retained source was the telemetered
    one, writing a manual value flips the row to ``correction_manuelle``
    (source 'manuelle', acting user as selector, previous motif cleared).
    Rows never arbitrated keep the conflict behaviour.
    """

    async def _grant_editor(self, hierarchy, session, user):
        await UserRoleFactory.create(
            session=session,
            organisme_public=hierarchy["op"],
            user=user,
            role=RoleEnum.editor,
        )

    async def _api_retained_row(self, hierarchy, session):
        pdl = hierarchy["pdl"]
        return await ConsommationPDLAvecAPIFactory.create(
            session=session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=3,
            consommation=300.0,
            cout=45.0,
            consommation_api=400.0,
            source_retenue="api",
            motif="telereleve_selectionne",
        )

    async def test_update_consommation_on_api_retained_row_becomes_correction_manuelle(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PATCH consommation on an 'api' row → correction_manuelle."""
        await self._grant_editor(
            consommation_pdl_with_data, integration_db_session, new_user
        )
        row = await self._api_retained_row(
            consommation_pdl_with_data, integration_db_session
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{row.id}"),
            json={"consommation": 350.0},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["statut"] == "correction_manuelle"
        assert data["sourceRetenue"] == "manuelle"
        assert data["consommation"] == 350.0
        assert data["consommationApi"] == 400.0
        # The previous arbitration motif justified the Enedis choice
        assert data["motif"] is None
        assert data["motifPrecision"] is None
        assert data["selectionUserId"] == str(new_user.id)
        assert data["selectionAt"] is not None
        assert data["conflit"] is None

    async def test_replace_consommation_on_api_retained_row_becomes_correction_manuelle(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """PUT on an 'api' row → correction_manuelle as well."""
        await self._grant_editor(
            consommation_pdl_with_data, integration_db_session, new_user
        )
        row = await self._api_retained_row(
            consommation_pdl_with_data, integration_db_session
        )
        pdl = consommation_pdl_with_data["pdl"]

        response = await authenticated_async_client.put(
            build_api_url(f"consommations-pdl/{row.id}"),
            json={
                "pdlId": str(pdl.id),
                "annee": 2025,
                "mois": 3,
                "consommation": 350.0,
                "cout": 50.0,
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["statut"] == "correction_manuelle"
        assert data["sourceRetenue"] == "manuelle"
        assert data["consommation"] == 350.0
        assert data["consommationApi"] == 400.0
        assert data["motif"] is None
        assert data["selectionUserId"] == str(new_user.id)
        assert data["selectionAt"] is not None

    async def test_update_cout_only_on_api_retained_row_keeps_api(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A cost-only PATCH is not a manual consumption entry."""
        await self._grant_editor(
            consommation_pdl_with_data, integration_db_session, new_user
        )
        row = await self._api_retained_row(
            consommation_pdl_with_data, integration_db_session
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{row.id}"),
            json={"cout": 10.0},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["statut"] == "api"
        assert data["sourceRetenue"] == "api"
        assert data["motif"] == "telereleve_selectionne"
        assert data["cout"] == 10.0

    async def test_update_explicit_source_api_on_api_retained_row_keeps_api(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An explicit sourceRetenue in the same PATCH wins over the switch."""
        await self._grant_editor(
            consommation_pdl_with_data, integration_db_session, new_user
        )
        row = await self._api_retained_row(
            consommation_pdl_with_data, integration_db_session
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{row.id}"),
            json={
                "consommation": 350.0,
                "sourceRetenue": "api",
                "motif": "erreur_compteur",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["statut"] == "api"
        assert data["sourceRetenue"] == "api"
        assert data["motif"] == "erreur_compteur"
        assert data["consommation"] == 350.0

    async def test_update_consommation_on_conflict_row_stays_conflit(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A never-arbitrated conflict is out of the switch's scope."""
        await self._grant_editor(
            consommation_pdl_with_data, integration_db_session, new_user
        )
        pdl = consommation_pdl_with_data["pdl"]
        row = await ConsommationPDLConflitFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=3,
            consommation=300.0,
            consommation_api=400.0,
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{row.id}"),
            json={"consommation": 350.0},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["statut"] == "conflit"
        assert data["sourceRetenue"] is None
        assert data["conflit"] is not None

    async def test_update_consommation_on_api_only_row_stays_conflit(
        self,
        consommation_pdl_with_data,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """An API-only row (never arbitrated) is out of scope: it becomes a
        conflict, as documented on the PATCH route."""
        await self._grant_editor(
            consommation_pdl_with_data, integration_db_session, new_user
        )
        pdl = consommation_pdl_with_data["pdl"]
        row = await ConsommationPDLAPISeuleFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=3,
            consommation_api=400.0,
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-pdl/{row.id}"),
            json={"consommation": 350.0},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["statut"] == "conflit"
        assert data["sourceRetenue"] is None
