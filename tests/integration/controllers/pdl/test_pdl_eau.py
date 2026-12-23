"""Integration tests: the water meter (type Eau) as a PDL.

A water meter is created with its number only, always in m³, never under a
consent, and outside every energy total.
"""

from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.enums.mandate_status import MandateStatusEnum
from app.enums.role import RoleEnum
from app.models.pdl import PDL, DistributionPDL, PDLEau

from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.distribution_pdl import DistributionPDLSitesFactory
from tests.factory.pdl import PDLEauFactory, PDLOffNetworkFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


_DEFER_VERIFICATION_PATH = "app.services.pdl.defer_pdl_verification"
_DEFER_BACKFILL_PATH = "app.services.pdl.defer_pdl_backfill"
_DEFER_GRDF_PATH = "app.services.pdl.defer_declarer_droit_pdl"


def _eau_payload(op_id: str, site_id: str, **overrides) -> dict:
    return {
        "opId": op_id,
        "typeEnergie": "eau",
        "pdlIdentifier": "CPT-EAU-2026",
        "distribution": {"items": [{"siteId": site_id, "percentage": 100}]},
        **overrides,
    }


@contextmanager
def _patch_provider_defers():
    """Patch every distributor defer of the creation: a water meter must not
    start any Enedis or GRDF job."""
    with (
        patch(_DEFER_VERIFICATION_PATH, new_callable=AsyncMock) as verify,
        patch(_DEFER_BACKFILL_PATH, new_callable=AsyncMock) as backfill,
        patch(_DEFER_GRDF_PATH, new_callable=AsyncMock) as grdf,
    ):
        yield verify, backfill, grdf


class TestCreateEauPDL:
    async def test_creates_with_the_meter_number_only(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id), str(pdl_hierarchy["site"].id)
            ),
        )

        assert response.status_code == 201
        body = response.json()
        assert body["typeEnergie"] == "eau"
        assert body["pdlIdentifier"] == "CPT-EAU-2026"
        assert body["unit"] == "m3"
        assert body["distributeurEau"] is None
        assert body["customIdentifier"] is None
        assert body["mandatStatus"] == "not_applicable"
        # No energy contract is attached to a water meter
        assert body["contrat"] == {
            "identifiant": None,
            "fournisseur": None,
            "dateDebut": None,
            "dateFin": None,
        }
        assert body["distribution"]["items"][0]["siteId"] == str(
            pdl_hierarchy["site"].id
        )
        assert body["distribution"]["items"][0]["percentage"] == 100

        pdl = (
            await integration_db_session.execute(
                select(PDL).where(PDL.id == body["id"])
            )
        ).scalar_one()
        assert pdl.energy_class == "eau"
        assert pdl.type_energie == "eau"
        assert pdl.unit == "m3"
        assert pdl.mandat_status == MandateStatusEnum.not_applicable.value

    async def test_stores_the_optional_fields(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                customIdentifier="EAU_00001",
                distributeurEau="Veolia",
                description="Compteur de l'entrée",
            ),
        )

        assert response.status_code == 201
        body = response.json()
        assert body["customIdentifier"] == "EAU_00001"
        assert body["distributeurEau"] == "Veolia"
        assert body["description"] == "Compteur de l'entrée"

        eau = (
            await integration_db_session.execute(
                select(PDLEau).where(PDLEau.id == body["id"])
            )
        ).scalar_one()
        assert eau.distributeur_eau == "Veolia"

    async def test_starts_no_distributor_collection(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        with _patch_provider_defers() as (verify, backfill, grdf):
            response = await authenticated_async_client.post(
                build_api_url("pdls"),
                json=_eau_payload(
                    str(pdl_hierarchy["op"].id), str(pdl_hierarchy["site"].id)
                ),
            )

        assert response.status_code == 201
        verify.assert_not_awaited()
        backfill.assert_not_awaited()
        grdf.assert_not_awaited()

    async def test_refuses_duplicate_identifier_in_the_organism(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        payload = _eau_payload(
            str(pdl_hierarchy["op"].id), str(pdl_hierarchy["site"].id)
        )

        first = await authenticated_async_client.post(
            build_api_url("pdls"), json=payload
        )
        assert first.status_code == 201

        second = await authenticated_async_client.post(
            build_api_url("pdls"), json=payload
        )
        assert second.status_code == 409
        assert "CPT-EAU-2026" in second.json()["message"]

    async def test_refuses_a_number_already_used_by_another_energy(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A water meter number is unique across the whole organism.

        The refusal names the energy class actually holding the number, not
        the one asked for: the collision here is with an electricity PDL.
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        # pdl_hierarchy already holds an electricity PDL on this identifier
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="12345678901234",
            ),
        )

        assert response.status_code == 409
        message = response.json()["message"]
        assert "12345678901234" in message
        assert "electricite" in message

    async def test_a_written_number_is_refused_to_another_energy_afterwards(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """The rule does not depend on which of the two was created first.

        A water meter number claims the whole organism, so an electricity PDL
        created afterwards on that number is refused too.
        """
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        created = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="CPT-EAU-0001",
            ),
        )
        assert created.status_code == 201

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json={
                "opId": str(pdl_hierarchy["op"].id),
                "typeEnergie": "electricite",
                "pdlIdentifier": "CPT-EAU-0001",
                "distribution": {
                    "items": [
                        {"siteId": str(pdl_hierarchy["site"].id), "percentage": 100}
                    ]
                },
            },
        )

        assert response.status_code == 409
        message = response.json()["message"]
        assert "CPT-EAU-0001" in message
        assert "'eau'" in message

    async def test_a_written_number_is_refused_to_an_energy_update(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Renaming an energy PDL onto a water meter number is refused too."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        created = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="CPT-EAU-0002",
            ),
        )
        assert created.status_code == 201

        hors_reseau = await PDLOffNetworkFactory.create(
            session=integration_db_session,
            op=pdl_hierarchy["op"],
            type_energie="fioul_domestique",
            unit="litre",
            pdl_identifier="FIOUL-0001",
        )
        await integration_db_session.commit()

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{hors_reseau.id}"),
            json={
                "typeEnergie": "fioul_domestique",
                "pdlIdentifier": "CPT-EAU-0002",
            },
        )

        assert response.status_code == 409
        message = response.json()["message"]
        assert "CPT-EAU-0002" in message
        assert "'eau'" in message

    async def test_refuses_a_contract(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                contrat={"fournisseur": "Veolia"},
            ),
        )

        assert response.status_code == 422
        locations = [error["loc"] for error in response.json()["detail"]]
        assert ["body", "eau", "contrat"] in locations

    async def test_refuses_an_invalid_identifier_format(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="EAU 2026",
            ),
        )

        assert response.status_code == 422

    async def test_refuses_an_identifier_shorter_than_five(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="EAU1",
            ),
        )

        assert response.status_code == 422

    async def test_refuses_an_identifier_longer_than_thirty(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="A" * 31,
            ),
        )

        assert response.status_code == 422


class TestReadEauPDL:
    async def test_the_list_can_be_filtered_on_the_water_type(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        eau = await PDLEauFactory.create(
            session=integration_db_session,
            op=pdl_hierarchy["op"],
            pdl_identifier="CPT-EAU-0001",
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls"),
            params={
                "opId": str(pdl_hierarchy["op"].id),
                "typeEnergie": "eau",
            },
        )

        assert response.status_code == 200
        items = response.json()["items"]
        assert [item["id"] for item in items] == [str(eau.id)]
        assert items[0]["typeEnergie"] == "eau"

    async def test_is_returned_by_the_detail_and_the_list(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        created = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                distributeurEau="Saur",
            ),
        )
        assert created.status_code == 201, created.text
        pdl_id = created.json()["id"]

        detail = await authenticated_async_client.get(build_api_url(f"pdls/{pdl_id}"))
        assert detail.status_code == 200
        assert detail.json()["typeEnergie"] == "eau"
        assert detail.json()["distributeurEau"] == "Saur"
        assert detail.json()["unit"] == "m3"
        assert detail.json()["estOrphelin"] is False

        listing = await authenticated_async_client.get(
            build_api_url("pdls"),
            params={"siteId": str(pdl_hierarchy["site"].id)},
        )
        assert listing.status_code == 200
        eau_items = [
            item for item in listing.json()["items"] if item["typeEnergie"] == "eau"
        ]
        assert [item["id"] for item in eau_items] == [pdl_id]

    async def test_distribution_counts_the_site(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        created = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id), str(pdl_hierarchy["site"].id)
            ),
        )
        pdl_id = created.json()["id"]

        rows = (
            await integration_db_session.execute(
                select(DistributionPDL).where(DistributionPDL.pdl_id == pdl_id)
            )
        ).scalars()
        rows = list(rows)
        assert len(rows) == 1
        assert str(rows[0].site_id) == str(pdl_hierarchy["site"].id)
        assert rows[0].percentage == 100


class TestUpdateEauPDL:
    async def test_updates_the_optional_fields_and_the_number(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        created = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id), str(pdl_hierarchy["site"].id)
            ),
        )
        assert created.status_code == 201
        pdl_id = created.json()["id"]

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl_id}"),
            json={
                "typeEnergie": "eau",
                "pdlIdentifier": "CPT-EAU-2027",
                "distributeurEau": "Régie des eaux",
                "description": "Compteur remplacé",
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["pdlIdentifier"] == "CPT-EAU-2027"
        assert body["distributeurEau"] == "Régie des eaux"
        assert body["description"] == "Compteur remplacé"
        assert body["unit"] == "m3"

    async def test_refuses_a_number_already_taken(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        first = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="CPT-EAU-0001",
            ),
        )
        second = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="CPT-EAU-0002",
            ),
        )
        assert first.status_code == 201
        assert second.status_code == 201

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{second.json()['id']}"),
            json={"typeEnergie": "eau", "pdlIdentifier": "CPT-EAU-0001"},
        )

        assert response.status_code == 409

    async def test_keeps_the_unit_at_m3(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        created = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id), str(pdl_hierarchy["site"].id)
            ),
        )
        pdl_id = created.json()["id"]

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl_id}"),
            json={"typeEnergie": "eau", "unit": "kwh"},
        )

        assert response.status_code == 200
        assert response.json()["unit"] == "m3"

    async def test_refuses_a_contract(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        created = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id), str(pdl_hierarchy["site"].id)
            ),
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{created.json()['id']}"),
            json={"typeEnergie": "eau", "contrat": {"fournisseur": "Veolia"}},
        )

        assert response.status_code == 422


class TestEauRights:
    async def test_the_reader_profile_cannot_create_a_meter(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """The read-only profile creates nothing: the OP is not among the
        organisms it may write, so its existence is hidden (422, like every
        body-scoped authorization failure)."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )

        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id), str(pdl_hierarchy["site"].id)
            ),
        )

        assert response.status_code == 422

    async def test_the_reader_profile_reads_the_meter(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        pdl = await PDLEauFactory.create(
            session=integration_db_session, op=pdl_hierarchy["op"]
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )

        response = await authenticated_async_client.get(build_api_url(f"pdls/{pdl.id}"))

        assert response.status_code == 200
        assert response.json()["typeEnergie"] == "eau"
        assert response.json()["distributeurEau"] == "Régie des eaux"

    async def test_the_reader_profile_cannot_update_a_meter(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        pdl = await PDLEauFactory.create(
            session=integration_db_session, op=pdl_hierarchy["op"]
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )

        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl.id}"),
            json={"typeEnergie": "eau", "description": "Tentative"},
        )

        # Existence is hidden from a profile without the write permission
        assert response.status_code == 404

    async def test_the_reader_profile_cannot_delete_a_meter(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        pdl = await PDLEauFactory.create(
            session=integration_db_session, op=pdl_hierarchy["op"]
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )

        response = await authenticated_async_client.delete(
            build_api_url(f"pdls/{pdl.id}")
        )

        assert response.status_code == 404


class TestEauOutsideEnergyViews:
    """A water meter enters no energy view and no kWh total."""

    @pytest.fixture
    async def site_with_eau_and_electricite(
        self, pdl_hierarchy, integration_db_session, new_user
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        op = pdl_hierarchy["op"]
        site = pdl_hierarchy["site"]
        created = await PDLEauFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="CPT-EAU-9001",
        )
        await DistributionPDLSitesFactory.create(
            session=integration_db_session, pdl=created, site=site, percentage=100
        )
        await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl_hierarchy["pdl"],
            annee=2025,
            mois=1,
            consommation=1000.0,
        )
        await integration_db_session.commit()
        return {"pdl": created, "site": site}

    async def test_the_grouped_site_view_ignores_water(
        self, site_with_eau_and_electricite, authenticated_async_client
    ):
        site = site_with_eau_and_electricite["site"]

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id}/consommations")
        )

        assert response.status_code == 200
        assert [item["typeEnergie"] for item in response.json()["items"]] == [
            "electricite"
        ]

    async def test_the_site_annual_totals_ignore_water(
        self, site_with_eau_and_electricite, authenticated_async_client
    ):
        site = site_with_eau_and_electricite["site"]

        response = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id}/consommations/totaux-annuels")
        )

        assert response.status_code == 200
        energies = {
            energie["typeEnergie"]
            for total in response.json()["items"]
            for energie in total["parEnergie"]
        }
        assert "eau" not in energies
        assert "electricite" in energies

    async def test_the_site_consumption_views_ignore_water(
        self, site_with_eau_and_electricite, authenticated_async_client
    ):
        site = site_with_eau_and_electricite["site"]

        consommation = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id}/consommations-pdl/annuelles")
        )
        assert consommation.status_code == 200
        assert [item["typeEnergie"] for item in consommation.json()["items"]] == [
            "electricite"
        ]

        # Water is never read as an off-network delivery either
        livraison = await authenticated_async_client.get(
            build_api_url(f"sites/{site.id}/livraisons-pdl/annuelles")
        )
        assert livraison.status_code == 200
        assert livraison.json()["items"] == []

    async def test_a_water_meter_is_not_a_network_meter(
        self, site_with_eau_and_electricite, authenticated_async_client
    ):
        """A monthly entry on a water meter is refused: water is yearly only."""
        body = {
            "pdlId": str(site_with_eau_and_electricite["pdl"].id),
            "annee": 2025,
            "mois": 1,
            "consommation": 10.0,
        }

        response = await authenticated_async_client.post(
            build_api_url("consommations-pdl"), json=body
        )

        assert response.status_code == 400


class TestEauDistributorVerification:
    async def test_the_distributor_verification_is_not_supported(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """Water has no distributor API: the route answers 501."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls/verify-distributor"),
            params={
                "pdlIdentifier": "CPT-EAU-0001",
                "typeEnergie": "eau",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )

        assert response.status_code == 501


class TestEauIdentifierCheck:
    async def test_check_identifier_reports_format_and_uniqueness(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="CPT-EAU-2026",
            ),
        )

        taken = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "CPT-EAU-2026",
                "typeEnergie": "eau",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )
        assert taken.status_code == 200
        assert taken.json()["checks"] == {"formatValid": True, "unique": False}

        malformed = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "EAU 2026",
                "typeEnergie": "eau",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )
        assert malformed.status_code == 200
        assert malformed.json()["checks"] == {"formatValid": False, "unique": True}

    async def test_check_identifier_reports_a_water_number_as_taken_by_an_energy(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """A number held by a water meter is not free for any other energy."""
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.editor,
        )
        await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eau_payload(
                str(pdl_hierarchy["op"].id),
                str(pdl_hierarchy["site"].id),
                pdlIdentifier="CPT-EAU-0001",
            ),
        )

        response = await authenticated_async_client.get(
            build_api_url("pdls/check-identifier"),
            params={
                "pdlIdentifier": "CPT-EAU-0001",
                "typeEnergie": "electricite",
                "opId": str(pdl_hierarchy["op"].id),
            },
        )

        assert response.status_code == 200
        assert response.json()["checks"] == {"formatValid": True, "unique": False}
