"""Integration tests for POST /consommations-pdl (create consumption)."""

from datetime import date, timedelta
from uuid import uuid4

from sqlalchemy import func, select

from app.constants.date import FRENCH_MONTHS
from app.enums.role import RoleEnum
from app.models.consommation_pdl import ConsommationPDL

from tests.factory.consommation_pdl import (
    ConsommationPDLAPISeuleFactory,
    ConsommationPDLFactory,
)
from tests.factory.pdl import PDLGazNaturelFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


def _previous_month(today: date | None = None) -> tuple[int, int]:
    """Return (annee, mois) of the month preceding today."""
    today = today or date.today()
    last_day = today.replace(day=1) - timedelta(days=1)
    return last_day.year, last_day.month


class TestCreateConsommationPDL:
    """Tests for POST /consommations-pdl (create consumption record)."""

    async def test_create_consommation_pdl_success(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating a consumption record with all fields."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 3,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["pdlId"] == str(pdl.id)
        assert data["annee"] == 2025
        assert data["mois"] == 3
        assert data["consommation"] == 1500.0
        assert data["cout"] == 225.00
        assert "id" in data
        assert "createdAt" in data
        assert "updatedAt" in data
        # The entry author is denormalized on the row
        assert data["saisieUserId"] == str(new_user.id)
        assert data["saisieUserName"] is not None
        assert data["saisieAt"] is not None
        assert data["selectionUserId"] is None
        # The climatic block is computed like on the read routes: the PDL of
        # the fixture is attached to no site.
        assert data["consommationAjustee"] is None
        assert data["ajustement"]["motifAbsence"] == "pdl_sans_site"

    async def test_create_consommation_pdl_without_cout(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Cost is optional: a cout-less POST succeeds with a null cout."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 3,
            "consommation": 1500.0,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["consommation"] == 1500.0
        assert data["cout"] is None
        assert data["statut"] == "manuelle"

    async def test_create_consommation_pdl_without_cost(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating a consumption record without the optional cost."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 3,
            "consommation": 1500.0,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["consommation"] == 1500.0
        assert data["cout"] is None

    async def test_create_consommation_pdl_previous_month_is_allowed(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating for the month preceding the current one succeeds."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]
        annee_max, mois_max = _previous_month()

        payload = {
            "pdlId": str(pdl.id),
            "annee": annee_max,
            "mois": mois_max,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["annee"] == annee_max
        assert data["mois"] == mois_max

    async def test_create_consommation_pdl_current_month_returns_422(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating for the current month returns 422 with the exact message."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]
        today = date.today()
        annee_max, mois_max = _previous_month(today)

        payload = {
            "pdlId": str(pdl.id),
            "annee": today.year,
            "mois": today.month,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 422
        data = response.json()
        assert data["name"] == "ConsommationPDLMoisInvalideError"
        assert data["message"] == (
            "Mois invalide : la saisie est limitée au mois précédent "
            f"({FRENCH_MONTHS[mois_max]} {annee_max})."
        )

    async def test_create_consommation_pdl_future_month_returns_422(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating for a month after the current one returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]
        today = date.today()
        next_month_year = today.year + (1 if today.month == 12 else 0)
        next_month = 1 if today.month == 12 else today.month + 1

        payload = {
            "pdlId": str(pdl.id),
            "annee": next_month_year,
            "mois": next_month,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 422
        data = response.json()
        assert data["name"] == "ConsommationPDLMoisInvalideError"

    async def test_create_consommation_pdl_duplicate_returns_409(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test creating a duplicate (same PDL, year, month) returns 409."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]
        existing = consommation_pdl_with_data["consommation1"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": existing.annee,
            "mois": existing.mois,
            "consommation": 999.0,
            "cout": 99.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 409
        data = response.json()
        assert data["name"] == "ConsommationPDLDuplicateError"
        assert data["message"] == (
            "Ajout impossible. Une consommation est déjà saisie "
            "sur la période déclarée."
        )

    async def test_create_consommation_pdl_duplicate_creates_nothing(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test that a rejected duplicate does not add any record."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_with_data["pdl"]
        existing = consommation_pdl_with_data["consommation1"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": existing.annee,
            "mois": existing.mois,
            "consommation": 999.0,
            "cout": 99.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )
        assert response.status_code == 409

        list_response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"),
            params={"pdlId": str(pdl.id)},
        )
        assert list_response.status_code == 200
        assert list_response.json()["total"] == 2

    async def test_create_consommation_pdl_same_month_other_pdl_succeeds(
        self,
        consommation_pdl_with_data,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test that the same year/month on a different PDL is accepted."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_with_data["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        existing = consommation_pdl_with_data["consommation1"]
        other_pdl = await PDLGazNaturelFactory.create(
            session=integration_db_session,
            op=consommation_pdl_with_data["op"],
            custom_identifier="PDL_GAZ_002",
        )

        payload = {
            "pdlId": str(other_pdl.id),
            "annee": existing.annee,
            "mois": existing.mois,
            "consommation": 850.0,
            "cout": 127.50,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["pdlId"] == str(other_pdl.id)
        assert data["annee"] == existing.annee
        assert data["mois"] == existing.mois

    async def test_create_consommation_pdl_empty_body_returns_422(
        self, authenticated_async_client
    ):
        """An empty body is a validation error, never a 500."""
        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl")
        )

        assert response.status_code == 422

    async def test_create_consommation_pdl_non_object_body_returns_422(
        self, authenticated_async_client
    ):
        """A JSON array body is a validation error, never a 500."""
        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=[],
        )

        assert response.status_code == 422

    async def test_create_consommation_pdl_pdl_not_found(
        self, authenticated_async_client
    ):
        """Test creating for non-existent PDL returns 422 (permission check fails)."""
        fake_pdl_id = uuid4()

        payload = {
            "pdlId": str(fake_pdl_id),
            "annee": 2025,
            "mois": 3,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 422
        assert response.json() == {
            "detail": [
                {
                    "loc": ["body", "pdlId"],
                    "msg": f"Aucun PDL trouvé avec l'id {fake_pdl_id}",
                    "type": "value_error.authorization",
                }
            ]
        }

    async def test_create_consommation_pdl_off_network_pdl_returns_400(
        self,
        off_network_pdl,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test creating for off-network PDL returns 400."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=off_network_pdl.op,
            user=new_user,
            role=RoleEnum.editor,
        )

        payload = {
            "pdlId": str(off_network_pdl.id),
            "annee": 2025,
            "mois": 3,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 400
        data = response.json()
        assert data["name"] == "PDLNotNetworkError"

    async def test_create_consommation_pdl_invalid_mois_returns_422(
        self,
        consommation_pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test creating with an out-of-range month returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 13,
            "consommation": 1500.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 422
        assert response.json() == {
            "detail": [
                {
                    "ctx": {"le": 12},
                    "input": payload["mois"],
                    "loc": ["body", "mois"],
                    "msg": "Input should be less than or equal to 12",
                    "type": "less_than_equal",
                }
            ]
        }

    async def test_create_consommation_pdl_validation_consommation_zero(
        self,
        consommation_pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A zero consumption is accepted (unoccupied building)."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 3,
            "consommation": 0.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 201, response.text
        assert response.json()["consommation"] == 0.0

    async def test_create_consommation_pdl_validation_consommation_negative(
        self,
        consommation_pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test creating with negative consumption returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 3,
            "consommation": -100.0,
            "cout": 225.00,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 422
        assert response.json() == {
            "detail": [
                {
                    "ctx": {"ge": 0},
                    "input": payload["consommation"],
                    "loc": ["body", "consommation"],
                    "msg": "Input should be greater than or equal to 0",
                    "type": "greater_than_equal",
                }
            ]
        }

    async def test_create_consommation_pdl_validation_cout_zero(
        self,
        consommation_pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A zero cost is accepted."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 3,
            "consommation": 1500.0,
            "cout": 0.0,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 201, response.text
        assert response.json()["cout"] == 0.0

    async def test_create_consommation_pdl_validation_cout_negative(
        self,
        consommation_pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Test creating with negative cost returns 422."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 3,
            "consommation": 1500.0,
            "cout": -50.0,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 422
        assert response.json() == {
            "detail": [
                {
                    "ctx": {"ge": 0},
                    "input": payload["cout"],
                    "loc": ["body", "cout"],
                    "msg": "Input should be greater than or equal to 0",
                    "type": "greater_than_equal",
                }
            ]
        }

    async def test_create_consommation_pdl_rounding(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """Test that values are rounded to 2 decimal places."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=consommation_pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        pdl = consommation_pdl_hierarchy["pdl"]

        payload = {
            "pdlId": str(pdl.id),
            "annee": 2025,
            "mois": 3,
            "consommation": 1234.5678,
            "cout": 185.5092,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json=payload,
        )

        assert response.status_code == 201
        data = response.json()
        assert data["consommation"] == 1234.57
        assert data["cout"] == 185.51


class TestCreateConsommationPDLExistingMonth:
    """POST onto a month already holding a row (manual or telemetered) is
    refused: a conflict only exists when the manual entry predates the API
    synchronization, never by user creation."""

    @staticmethod
    async def _grant_editor(integration_db_session, op, new_user):
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )

    async def test_create_on_api_only_month_returns_409(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A POST on a telemetered month is refused and leaves the row untouched."""
        await self._grant_editor(
            integration_db_session, consommation_pdl_hierarchy["op"], new_user
        )
        pdl = consommation_pdl_hierarchy["pdl"]
        existing = await ConsommationPDLAPISeuleFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=2,
            consommation_api=1250.00,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json={
                "pdlId": str(pdl.id),
                "annee": 2025,
                "mois": 2,
                "consommation": 1300.00,
                "cout": 200.00,
            },
        )

        assert response.status_code == 409
        assert response.json()["name"] == "ConsommationPDLDuplicateError"

        await integration_db_session.refresh(existing)
        assert existing.consommation is None
        assert existing.cout is None
        assert existing.saisie_user_id is None
        assert existing.consommation_api == 1250.00

        get_response = await authenticated_async_client.get(
            build_api_url("consommations-pdl"), params={"pdlId": str(pdl.id)}
        )
        items = [i for i in get_response.json()["items"] if i["id"] == str(existing.id)]
        assert items[0]["statut"] == "api"
        assert items[0]["conflit"] is None

    async def test_create_on_api_only_month_creates_no_second_row(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        await self._grant_editor(
            integration_db_session, consommation_pdl_hierarchy["op"], new_user
        )
        pdl = consommation_pdl_hierarchy["pdl"]
        await ConsommationPDLAPISeuleFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=2,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json={"pdlId": str(pdl.id), "annee": 2025, "mois": 2, "consommation": 1.0},
        )
        assert response.status_code == 409

        count = await integration_db_session.scalar(
            select(func.count())
            .select_from(ConsommationPDL)
            .where(
                ConsommationPDL.pdl_id == pdl.id,
                ConsommationPDL.annee == 2025,
                ConsommationPDL.mois == 2,
            )
        )
        assert count == 1

    async def test_create_on_manual_month_returns_409(
        self,
        consommation_pdl_hierarchy,
        authenticated_async_client,
        integration_db_session,
        new_user,
    ):
        """A month already holding a manual value yields 409 as well."""
        await self._grant_editor(
            integration_db_session, consommation_pdl_hierarchy["op"], new_user
        )
        pdl = consommation_pdl_hierarchy["pdl"]
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=2,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"),
            json={
                "pdlId": str(pdl.id),
                "annee": 2025,
                "mois": 2,
                "consommation": 1300.00,
            },
        )

        assert response.status_code == 409
        assert response.json()["name"] == "ConsommationPDLDuplicateError"
