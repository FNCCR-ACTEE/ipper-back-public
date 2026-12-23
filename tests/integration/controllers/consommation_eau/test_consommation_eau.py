"""Integration tests: the annual consumptions of a water meter.

Water is entered once per calendar year, in m³, on one or several years at a
time and all or nothing; the history shows the years left empty.
"""

from datetime import date
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import func, select, update

from app.constants.audit import ENTITY_CONSOMMATION_EAU, ENTITY_PDL
from app.enums.role import RoleEnum
from app.enums.saisie_masse import SaisieMasseStatutEnum
from app.exceptions.consommation_eau import ConsommationEauAnneesInvalidesError
from app.models.consommation_eau import ConsommationEau
from app.models.pdl import DistributionPDL
from app.schemas.consommation_eau import (
    ConsommationsEauSaisieMasseRequest,
    ConsommationsEauSaisieRequest,
)
from app.schemas.user import UserResponse
from app.services import consommation_eau as consommation_eau_service

from tests.factory.consommation_eau import ConsommationEauFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.pdl import PDLEauFactory, PDLElectriciteFactory
from tests.factory.site import SiteFactory
from tests.factory.user import UserFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


def _payload(pdl_id, *annees) -> dict:
    return {
        "pdlId": str(pdl_id),
        "annees": [{"annee": annee, "volume": volume} for annee, volume in annees],
    }


class TestCreateConsommationsEau:
    async def test_records_several_years_in_one_action(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(eau_hierarchy["pdl"].id, (2025, 1400.25), (2026, 1200.0)),
        )

        assert response.status_code == 201, response.text
        par_annee = {item["annee"]: item for item in response.json()["items"]}
        assert par_annee[2025]["volume"] == 1400.25
        assert par_annee[2026]["volume"] == 1200.0
        assert par_annee[2024]["volume"] == 1310.5
        # The author and date of the entry are kept with each year
        assert par_annee[2025]["saisieUserName"] == "Test User"
        assert par_annee[2025]["saisieAt"] is not None

        rows = (
            (
                await integration_db_session.execute(
                    select(ConsommationEau).where(
                        ConsommationEau.pdl_id == eau_hierarchy["pdl"].id,
                        ConsommationEau.annee == 2025,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert rows[0].volume == 1400.25
        assert rows[0].saisie_user_id == new_user.id

    async def test_ignores_the_years_left_empty(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(
                eau_hierarchy["pdl"].id,
                (2022, None),
                (2025, 1400.0),
            ),
        )

        assert response.status_code == 201, response.text
        count_2022 = await integration_db_session.scalar(
            select(func.count())
            .select_from(ConsommationEau)
            .where(
                ConsommationEau.pdl_id == eau_hierarchy["pdl"].id,
                ConsommationEau.annee == 2022,
            )
        )
        assert count_2022 == 0

    async def test_a_zero_volume_is_a_value(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Zero is a legitimate volume, distinct from a year left empty."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(eau_hierarchy["pdl"].id, (2025, 0.0)),
        )

        assert response.status_code == 201, response.text
        par_annee = {item["annee"]: item for item in response.json()["items"]}
        assert par_annee[2025]["volume"] == 0.0
        assert par_annee[2025]["id"] is not None
        assert par_annee[2026]["volume"] is None

    async def test_refuses_an_already_entered_year_and_writes_nothing(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(eau_hierarchy["pdl"].id, (2024, 999.0), (2025, 1400.0)),
        )

        assert response.status_code == 422
        body = response.json()
        assert body["name"] == "ConsommationEauAnneesInvalidesError"
        assert body["detail"][0]["loc"] == ["body", "annees", 0, "annee"]
        assert body["detail"][0]["type"] == "value_error.annee_deja_saisie"

        # The valid line of the same call was not written either
        count_2025 = await integration_db_session.scalar(
            select(func.count())
            .select_from(ConsommationEau)
            .where(
                ConsommationEau.pdl_id == eau_hierarchy["pdl"].id,
                ConsommationEau.annee == 2025,
            )
        )
        assert count_2025 == 0

    async def test_refuses_the_same_year_twice(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(eau_hierarchy["pdl"].id, (2025, 1400.0), (2025, 1500.0)),
        )

        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail[0]["loc"] == ["body", "annees", 1, "annee"]
        assert detail[0]["type"] == "value_error.annee_en_double"

    async def test_refuses_a_year_not_over_yet(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        annee_future = date.today().year + 1

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(eau_hierarchy["pdl"].id, (annee_future, 1400.0)),
        )

        assert response.status_code == 422
        assert response.json()["detail"][0]["type"] == "value_error.annee_future"

    @pytest.mark.parametrize("volume", [-1, -0.01])
    async def test_refuses_a_negative_volume(
        self,
        volume,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(eau_hierarchy["pdl"].id, (2025, volume)),
        )

        assert response.status_code == 422
        locations = [error["loc"] for error in response.json()["detail"]]
        assert ["body", "annees", 0, "volume"] in locations

    async def test_refuses_a_volume_that_is_not_a_number(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json={
                "pdlId": str(eau_hierarchy["pdl"].id),
                "annees": [{"annee": 2025, "volume": "beaucoup"}],
            },
        )

        assert response.status_code == 422
        locations = [error["loc"] for error in response.json()["detail"]]
        assert ["body", "annees", 0, "volume"] in locations

    async def test_refuses_a_monthly_entry(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A water volume is yearly: a month is refused, never stored as a year."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json={
                "pdlId": str(eau_hierarchy["pdl"].id),
                "annees": [{"annee": 2025, "mois": 3, "volume": 120.0}],
            },
        )

        assert response.status_code == 422
        locations = [error["loc"] for error in response.json()["detail"]]
        assert ["body", "annees", 0, "mois"] in locations

        # Nothing was written: 2025 is still the empty year it was
        history = await authenticated_async_client.get(
            build_api_url("consommations-eau"),
            params={"pdlId": str(eau_hierarchy["pdl"].id)},
        )
        assert history.status_code == 200
        par_annee = {item["annee"]: item for item in history.json()["items"]}
        assert par_annee[2025]["volume"] is None

    async def test_refuses_a_meter_that_is_not_a_water_meter(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        electricite = await PDLElectriciteFactory.create(
            session=integration_db_session,
            op=eau_hierarchy["op"],
            pdl_identifier="12345678901234",
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(electricite.id, (2025, 1400.0)),
        )

        assert response.status_code == 400
        assert response.json()["name"] == "PDLNotEauError"

    async def test_refuses_the_reader_profile(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(eau_hierarchy["pdl"].id, (2025, 1400.0)),
        )

        assert response.status_code == 422

    async def test_refuses_an_unknown_meter(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload("00000000-0000-4000-8000-000000000000", (2025, 1400.0)),
        )

        # The meter's OP is resolved before the service, so an unknown meter is
        # reported as an unknown organism (422), never disclosing its existence
        assert response.status_code == 422


class TestHistoriqueEau:
    async def test_spans_from_the_first_year_to_the_current_one(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )

        response = await authenticated_async_client.get(
            build_api_url("consommations-eau"),
            params={"pdlId": str(eau_hierarchy["pdl"].id)},
        )

        assert response.status_code == 200
        annees = response.json()["items"]
        assert [item["annee"] for item in annees] == list(
            range(2023, date.today().year + 1)
        )
        par_annee = {item["annee"]: item for item in annees}
        assert par_annee[2023]["volume"] == 1250.0
        assert par_annee[2024]["volume"] == 1310.5
        # A year without a value is null, never a zero
        assert par_annee[2025]["volume"] is None
        assert par_annee[2025]["id"] is None

    async def test_is_empty_without_any_entry(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        vierge = await PDLEauFactory.create(
            session=integration_db_session,
            op=eau_hierarchy["op"],
            pdl_identifier="CPT-EAU-0002",
        )

        response = await authenticated_async_client.get(
            build_api_url("consommations-eau"), params={"pdlId": str(vierge.id)}
        )

        assert response.status_code == 200
        assert response.json()["items"] == []

    async def test_refuses_a_meter_that_is_not_a_water_meter(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        electricite = await PDLElectriciteFactory.create(
            session=integration_db_session,
            op=eau_hierarchy["op"],
            pdl_identifier="12345678901234",
        )

        response = await authenticated_async_client.get(
            build_api_url("consommations-eau"), params={"pdlId": str(electricite.id)}
        )

        assert response.status_code == 400
        assert response.json()["name"] == "PDLNotEauError"


class TestUpdateConsommationEau:
    async def test_corrects_a_year_and_refreshes_its_author(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        annee = eau_hierarchy["annees"]["premiere"]
        assert annee.saisie_user_name == "Test User"
        saisie_at_initiale = annee.saisie_at

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-eau/{annee.id}"), json={"volume": 999.5}
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["annee"] == 2023
        assert body["volume"] == 999.5
        # The author and date of the correction replace the entry's own
        assert body["saisieUserName"] == "Test User"
        assert body["saisieAt"] != saisie_at_initiale.isoformat()
        await integration_db_session.refresh(annee)
        assert annee.saisie_at != saisie_at_initiale
        assert annee.saisie_user_id == new_user.id

    async def test_refuses_a_negative_volume(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        annee = eau_hierarchy["annees"]["premiere"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-eau/{annee.id}"), json={"volume": -5}
        )

        assert response.status_code == 422

    async def test_refuses_the_reader_profile(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        annee = eau_hierarchy["annees"]["premiere"]

        response = await authenticated_async_client.patch(
            build_api_url(f"consommations-eau/{annee.id}"), json={"volume": 999.5}
        )

        assert response.status_code == 404


class TestDeleteConsommationsEau:
    async def test_deletes_several_years_in_one_action(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        await ConsommationEauFactory.create(
            session=integration_db_session,
            pdl=eau_hierarchy["pdl"],
            annee=2022,
            volume=1200.0,
        )

        response = await authenticated_async_client.delete(
            build_api_url("consommations-eau"),
            params={
                "pdlId": str(eau_hierarchy["pdl"].id),
                "annees": [2022, 2023, 2044],
            },
        )

        assert response.status_code == 204
        restantes = (
            (
                await integration_db_session.execute(
                    select(ConsommationEau.annee).where(
                        ConsommationEau.pdl_id == eau_hierarchy["pdl"].id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert sorted(restantes) == [2024]

    async def test_requires_at_least_one_year(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.delete(
            build_api_url("consommations-eau"),
            params={"pdlId": str(eau_hierarchy["pdl"].id)},
        )

        assert response.status_code == 422

    async def test_refuses_the_reader_profile(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )

        response = await authenticated_async_client.delete(
            build_api_url("consommations-eau"),
            params={"pdlId": str(eau_hierarchy["pdl"].id), "annees": [2023]},
        )

        assert response.status_code == 422


class TestWaterConsumptionAudit:
    @patch("app.services.consommation_eau.log_create_audit", new_callable=AsyncMock)
    async def test_every_created_year_is_audited_under_its_meter(
        self,
        mock_log_create,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("consommations-eau"),
            json=_payload(eau_hierarchy["pdl"].id, (2025, 1400.0), (2026, 1300.0)),
        )

        assert response.status_code == 201, response.text
        assert mock_log_create.await_count == 2
        for appel in mock_log_create.await_args_list:
            assert appel.kwargs["entity_type"] == ENTITY_CONSOMMATION_EAU
            assert appel.kwargs["parent_entity_id"] == eau_hierarchy["pdl"].id
            assert appel.kwargs["parent_entity_type"] == ENTITY_PDL
            assert appel.kwargs["op_id"] == eau_hierarchy["op"].id


class TestSiteWaterView:
    async def test_returns_the_meter_with_its_prorated_years(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{eau_hierarchy['site'].id}/consommations-eau")
        )

        assert response.status_code == 200, response.text
        items = response.json()["items"]
        assert len(items) == 1
        assert items[0]["pdlIdentifier"] == "CPT-EAU-0001"
        assert items[0]["unit"] == "m3"
        assert items[0]["tauxAffectation"] == 100
        par_annee = {annee["annee"]: annee for annee in items[0]["annees"]}
        assert par_annee[2023]["volume"] == 1250.0
        assert par_annee[2025]["volume"] is None

    async def test_prorates_the_share_of_each_site(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        second_site = await SiteFactory.create(
            session=integration_db_session,
            op_id=eau_hierarchy["op"].id,
            nom="Site Eau 002",
        )
        # 40 % on the first site, 60 % on the second one
        await integration_db_session.execute(
            update(DistributionPDL)
            .where(DistributionPDL.pdl_id == eau_hierarchy["pdl"].id)
            .values(percentage=40)
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session,
            pdl=eau_hierarchy["pdl"],
            site=second_site,
            percentage=60,
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{second_site.id}/consommations-eau")
        )

        assert response.status_code == 200
        items = response.json()["items"]
        assert items[0]["tauxAffectation"] == 60
        par_annee = {annee["annee"]: annee for annee in items[0]["annees"]}
        assert par_annee[2023]["volume"] == 750.0

    async def test_is_empty_without_a_water_meter(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        site = await SiteFactory.create(
            session=integration_db_session,
            op_id=eau_hierarchy["op"].id,
            nom="Sans eau",
        )

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id}/consommations-eau")
        )

        assert response.status_code == 200
        assert response.json()["items"] == []


@pytest.fixture
async def auteur(integration_db_session):
    """A persisted user, as the service layer receives it."""
    user = await UserFactory.create(session=integration_db_session)
    return UserResponse(
        id=user.id,
        email=user.email,
        nom=user.nom,
        prenom=user.prenom,
    )


class TestConsommationEauKPI:
    async def test_returns_the_last_year_its_author_and_the_split(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-eau"),
            params={"pdlId": str(eau_hierarchy["pdl"].id)},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["anneeDerniereConsommation"] == {
            "annee": 2024,
            "quantite": 1310.5,
            "unite": "m3",
            "du": "2024-01-01",
            "au": "2024-12-31",
        }
        assert body["derniereDonnee"]["annee"] == 2024
        assert body["derniereDonnee"]["saisieUserName"] == "Test User"
        assert body["derniereDonnee"]["saisieAt"] is not None
        assert body["repartitionParSite"] == [
            {
                "siteId": str(eau_hierarchy["site"].id),
                "siteName": eau_hierarchy["site"].nom,
                "percentage": 100,
                "volume": 1310.5,
            }
        ]

    async def test_splits_the_last_year_over_the_sites(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        second_site = await SiteFactory.create(
            session=integration_db_session,
            op_id=eau_hierarchy["op"].id,
            nom="Site Eau 002",
        )
        await integration_db_session.execute(
            update(DistributionPDL)
            .where(DistributionPDL.pdl_id == eau_hierarchy["pdl"].id)
            .values(percentage=25)
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session,
            pdl=eau_hierarchy["pdl"],
            site=second_site,
            percentage=75,
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-eau"),
            params={"pdlId": str(eau_hierarchy["pdl"].id)},
        )

        assert response.status_code == 200
        repartition = {
            item["siteName"]: item["volume"]
            for item in response.json()["repartitionParSite"]
        }
        assert repartition == {
            eau_hierarchy["site"].nom: 327.62,
            "Site Eau 002": 982.88,
        }

    async def test_is_null_without_any_entry(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        vierge = await PDLEauFactory.create(
            session=integration_db_session,
            op=eau_hierarchy["op"],
            pdl_identifier="CPT-EAU-0009",
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-eau"),
            params={"pdlId": str(vierge.id)},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["anneeDerniereConsommation"] is None
        assert body["derniereDonnee"] is None
        assert body["repartitionParSite"] == []

    async def test_refuses_a_meter_that_is_not_a_water_meter(
        self,
        eau_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=eau_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        electricite = await PDLElectriciteFactory.create(
            session=integration_db_session,
            op=eau_hierarchy["op"],
            pdl_identifier="12345678901234",
        )

        response = await authenticated_async_client.get(
            build_api_url("kpis/consommations-eau"),
            params={"pdlId": str(electricite.id)},
        )

        assert response.status_code == 400


class TestSaisieMasseEau:
    """Two-step bulk entry used by the MCP tool ``saisir_consommations_eau``."""

    async def test_simulation_writes_nothing_and_classifies_every_year(
        self, eau_hierarchy, integration_db_session, auteur
    ):
        data = ConsommationsEauSaisieMasseRequest.model_validate(
            {
                **_payload(
                    eau_hierarchy["pdl"].id,
                    (2024, 999.0),
                    (2025, 1400.0),
                    (2025, 1500.0),
                ),
            }
        )

        recap = await consommation_eau_service.recapituler_saisie(
            integration_db_session, data, auteur
        )

        assert recap.ecrit is False
        statuts = [item.statut for item in recap.items]
        assert statuts == [
            SaisieMasseStatutEnum.deja_presente,
            SaisieMasseStatutEnum.a_creer,
            SaisieMasseStatutEnum.invalide,
        ]
        assert recap.nombre_par_statut == {
            SaisieMasseStatutEnum.deja_presente: 1,
            SaisieMasseStatutEnum.a_creer: 1,
            SaisieMasseStatutEnum.invalide: 1,
        }
        count_2025 = await integration_db_session.scalar(
            select(func.count())
            .select_from(ConsommationEau)
            .where(
                ConsommationEau.pdl_id == eau_hierarchy["pdl"].id,
                ConsommationEau.annee == 2025,
            )
        )
        assert count_2025 == 0

    async def test_a_confirmed_entry_with_an_invalid_line_writes_nothing(
        self, eau_hierarchy, integration_db_session, auteur
    ):
        data = ConsommationsEauSaisieMasseRequest.model_validate(
            {
                **_payload(
                    eau_hierarchy["pdl"].id,
                    (2025, 1400.0),
                    (date.today().year + 1, 1000.0),
                ),
                "confirmer": True,
            }
        )

        with pytest.raises(ConsommationEauAnneesInvalidesError):
            await consommation_eau_service.recapituler_saisie(
                integration_db_session, data, auteur
            )

        count_2025 = await integration_db_session.scalar(
            select(func.count())
            .select_from(ConsommationEau)
            .where(
                ConsommationEau.pdl_id == eau_hierarchy["pdl"].id,
                ConsommationEau.annee == 2025,
            )
        )
        assert count_2025 == 0

    async def test_a_confirmed_entry_creates_the_years_to_create(
        self, eau_hierarchy, integration_db_session, auteur
    ):
        data = ConsommationsEauSaisieMasseRequest.model_validate(
            {
                **_payload(eau_hierarchy["pdl"].id, (2024, 999.0), (2025, 1400.0)),
                "confirmer": True,
            }
        )

        recap = await consommation_eau_service.recapituler_saisie(
            integration_db_session, data, auteur
        )

        assert recap.ecrit is True
        assert recap.nombre_par_statut == {
            SaisieMasseStatutEnum.ignoree: 1,
            SaisieMasseStatutEnum.creee: 1,
        }
        assert recap.quantite_totale == 1400.0
        volume = await integration_db_session.scalar(
            select(ConsommationEau.volume).where(
                ConsommationEau.pdl_id == eau_hierarchy["pdl"].id,
                ConsommationEau.annee == 2025,
            )
        )
        assert volume == 1400.0


class TestSaisieEauRequestSchema:
    def test_refuses_a_year_before_the_floor(self, eau_hierarchy):
        with pytest.raises(Exception) as error:
            ConsommationsEauSaisieRequest.model_validate(
                _payload(eau_hierarchy["pdl"].id, (2019, 1200.0))
            )

        assert "annee" in str(error.value)

    def test_refuses_more_years_than_the_cap(self, eau_hierarchy):
        annees = [(annee, 1000.0) for annee in range(2020, 2071)]

        with pytest.raises(Exception) as error:
            ConsommationsEauSaisieRequest.model_validate(
                {
                    "pdlId": str(eau_hierarchy["pdl"].id),
                    "annees": [
                        {"annee": annee, "volume": volume} for annee, volume in annees
                    ],
                }
            )

        assert "annees" in str(error.value)
