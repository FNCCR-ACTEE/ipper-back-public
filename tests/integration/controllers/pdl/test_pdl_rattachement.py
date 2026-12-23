"""Integration tests of the public lighting attachment of a PDL: creation of a
public lighting PDL and of its armoire, armoire routes, attachment switch,
list filter and deletion."""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.constants.audit import ACTION_UNLINK, ENTITY_ARMOIRE_ECLAIRAGE
from app.enums.role import RoleEnum
from app.models import ArmoireEclairage, ConsommationPDL
from app.models.pdl import PDL, DistributionPDL

from tests.factory.adresse import AdresseFactory
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.pdl import PDLGazNaturelFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


ECLAIRAGE = "armoire_eclairage"
SITES = "sites_batiments"


@pytest.fixture
async def editor(pdl_hierarchy, integration_db_session, new_user):
    await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=pdl_hierarchy["op"],
        user=new_user,
        role=RoleEnum.editor,
    )
    return new_user


@pytest.fixture
async def adresse(integration_db_session):
    return await AdresseFactory.create(session=integration_db_session)


def _eclairage_payload(op_id, **extra) -> dict:
    return {
        "opId": str(op_id),
        "typeEnergie": "electricite",
        "pdlIdentifier": "98765432109876",
        "typeRattachement": ECLAIRAGE,
        **extra,
    }


async def _create_eclairage(client, op_id, **extra) -> dict:
    response = await client.post(
        build_api_url("pdls"), json=_eclairage_payload(op_id, **extra)
    )
    assert response.status_code == 201, response.content
    return response.json()


async def _count(session, model, *where) -> int:
    session.expire_all()
    return await session.scalar(select(func.count()).select_from(model).where(*where))


@pytest.mark.usefixtures("editor")
class TestCreateEclairagePublic:
    async def test_create_with_armoire(
        self, pdl_hierarchy, adresse, integration_db_session, authenticated_async_client
    ):
        """GIVEN an editor and a known BAN address
        WHEN an electricity PDL is created attached to public lighting with a
        armoire name and address
        THEN it has no distribution, is not an orphan, and its armoire is
        stored in armoire_eclairage with the BAN address
        """
        body = await _create_eclairage(
            authenticated_async_client,
            pdl_hierarchy["op"].id,
            armoire={
                "nom": "  Armoire Mairie  ",
                "adressePrincipale": adresse.cle_interop_ban,
            },
        )

        assert body["typeRattachement"] == ECLAIRAGE
        assert body["estOrphelin"] is False
        assert body["distribution"] == {"items": []}
        assert body["armoire"]["nom"] == "Armoire Mairie"
        assert (
            body["armoire"]["adressePrincipale"]["cleInteropBan"]
            == adresse.cle_interop_ban
        )
        pdl = await integration_db_session.get(PDL, body["id"])
        assert str(pdl.armoire_id) == body["armoire"]["id"]
        assert (
            await _count(
                integration_db_session,
                DistributionPDL,
                DistributionPDL.pdl_id == pdl.id,
            )
            == 0
        )

    async def test_create_without_armoire(
        self, pdl_hierarchy, integration_db_session, authenticated_async_client
    ):
        """GIVEN an editor
        WHEN a public lighting PDL is created without name nor address
        THEN it is valid and no armoire row is created
        """
        body = await _create_eclairage(
            authenticated_async_client, pdl_hierarchy["op"].id
        )

        assert body["armoire"] is None
        assert await _count(integration_db_session, ArmoireEclairage) == 0

    @pytest.mark.parametrize(
        "extra",
        [
            pytest.param({"typeEnergie": "gaz_naturel"}, id="non_electricite"),
            pytest.param({"armoire": {}}, id="armoire_vide"),
            pytest.param({"armoire": {"nom": "   "}}, id="nom_blanc"),
        ],
    )
    async def test_create_refused(
        self, extra, pdl_hierarchy, authenticated_async_client
    ):
        """GIVEN an editor
        WHEN a public lighting PDL is created for another energy than
        electricity, or with an armoire with neither name nor address
        THEN the request is refused (422)
        """
        response = await authenticated_async_client.post(
            build_api_url("pdls"),
            json=_eclairage_payload(pdl_hierarchy["op"].id, **extra),
        )
        assert response.status_code == 422, response.content

    async def test_create_refuses_distribution(
        self, pdl_hierarchy, authenticated_async_client
    ):
        """GIVEN an editor
        WHEN a public lighting PDL is sent with a distribution on a site
        THEN the request is refused (422)
        """
        payload = _eclairage_payload(
            pdl_hierarchy["op"].id,
            distribution={
                "items": [{"siteId": str(pdl_hierarchy["site"].id), "percentage": 100}]
            },
        )
        response = await authenticated_async_client.post(
            build_api_url("pdls"), json=payload
        )
        assert response.status_code == 422, response.content

    @pytest.mark.parametrize(
        "extra",
        [
            pytest.param({}, id="sans_repartition"),
            pytest.param(
                {"distribution": {"items": []}, "armoire": {"nom": "A"}},
                id="armoire_sur_pdl_sites",
            ),
        ],
    )
    async def test_create_sites_batiments_rules(
        self, extra, pdl_hierarchy, authenticated_async_client
    ):
        """GIVEN an editor
        WHEN a sites/buildings PDL is sent without distribution, or with a
        armoire
        THEN the request is refused (422)
        """
        payload = _eclairage_payload(pdl_hierarchy["op"].id, **extra)
        payload["typeRattachement"] = SITES
        response = await authenticated_async_client.post(
            build_api_url("pdls"), json=payload
        )
        assert response.status_code == 422, response.content


@pytest.mark.usefixtures("editor")
class TestArmoireRoutes:
    async def test_post_then_patch_armoire(
        self, pdl_hierarchy, adresse, integration_db_session, authenticated_async_client
    ):
        """GIVEN a public lighting PDL created without armoire
        WHEN an armoire is created with POST /armoires, then renamed and given
        an address with PATCH /armoires/:id
        THEN the armoire is attached to the PDL and updated
        """
        pdl = await _create_eclairage(
            authenticated_async_client, pdl_hierarchy["op"].id
        )

        created = await authenticated_async_client.post(
            build_api_url("armoires"), json={"pdlId": pdl["id"], "nom": "Armoire 1"}
        )
        assert created.status_code == 201, created.content
        armoire_id = created.json()["id"]

        patched = await authenticated_async_client.patch(
            build_api_url(f"armoires/{armoire_id}"),
            json={"nom": "Armoire Nord", "adressePrincipale": adresse.cle_interop_ban},
        )
        assert patched.status_code == 200, patched.content
        assert patched.json()["nom"] == "Armoire Nord"
        assert (
            patched.json()["adressePrincipale"]["cleInteropBan"]
            == adresse.cle_interop_ban
        )

        detail = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl['id']}")
        )
        assert detail.json()["armoire"]["id"] == armoire_id

    async def test_patch_cannot_empty_armoire(
        self, pdl_hierarchy, authenticated_async_client
    ):
        """GIVEN an armoire with a name only
        WHEN its name is cleared
        THEN the request is refused (422): an armoire keeps a name or an address
        """
        pdl = await _create_eclairage(
            authenticated_async_client, pdl_hierarchy["op"].id, armoire={"nom": "A"}
        )
        response = await authenticated_async_client.patch(
            build_api_url(f"armoires/{pdl['armoire']['id']}"), json={"nom": None}
        )
        assert response.status_code == 422, response.content

    async def test_post_refused(self, pdl_hierarchy, authenticated_async_client):
        """GIVEN a PDL that already has an armoire and a sites/buildings PDL
        WHEN an armoire is created for each
        THEN it is refused: 409 for the first, 422 for the second
        """
        eclairage = await _create_eclairage(
            authenticated_async_client, pdl_hierarchy["op"].id, armoire={"nom": "A"}
        )
        deja = await authenticated_async_client.post(
            build_api_url("armoires"), json={"pdlId": eclairage["id"], "nom": "B"}
        )
        assert deja.status_code == 409, deja.content

        sites = await authenticated_async_client.post(
            build_api_url("armoires"),
            json={"pdlId": str(pdl_hierarchy["pdl"].id), "nom": "B"},
        )
        assert sites.status_code == 422, sites.content


@pytest.mark.usefixtures("editor")
class TestChangeRattachement:
    async def test_sites_to_eclairage_and_back(
        self, pdl_hierarchy, integration_db_session, authenticated_async_client
    ):
        """GIVEN a PDL distributed over two buildings, with a consumption
        WHEN it switches to public lighting with an armoire, then back to a site
        THEN the distribution is lost on the first switch, the armoire on the
        second (the old distribution is not restored), and the consumption is
        kept throughout
        """
        pdl = pdl_hierarchy["pdl"]
        pdl_id = pdl.id
        await ConsommationPDLFactory.create(session=integration_db_session, pdl=pdl)
        url = build_api_url(f"pdls/{pdl_id}/rattachement")

        vers_eclairage = await authenticated_async_client.put(
            url, json={"type": ECLAIRAGE, "armoire": {"nom": "Armoire Sud"}}
        )
        assert vers_eclairage.status_code == 200, vers_eclairage.content
        body = vers_eclairage.json()
        assert body["typeRattachement"] == ECLAIRAGE
        assert body["distribution"] == {"items": []}
        assert body["estOrphelin"] is False
        assert body["armoire"]["nom"] == "Armoire Sud"

        vers_sites = await authenticated_async_client.put(
            url,
            json={
                "type": SITES,
                "distribution": {
                    "items": [
                        {"siteId": str(pdl_hierarchy["site"].id), "percentage": 100}
                    ]
                },
            },
        )
        assert vers_sites.status_code == 200, vers_sites.content
        body = vers_sites.json()
        assert body["typeRattachement"] == SITES
        assert body["armoire"] is None
        assert body["distribution"]["items"][0]["percentage"] == 100
        assert all(
            b["percentage"] == 0 for b in body["distribution"]["items"][0]["batiments"]
        )

        assert await _count(integration_db_session, ArmoireEclairage) == 0
        assert (
            await _count(
                integration_db_session,
                ConsommationPDL,
                ConsommationPDL.pdl_id == pdl_id,
            )
            == 1
        )

    async def test_switch_is_audited(
        self, pdl_hierarchy, integration_db_session, authenticated_async_client
    ):
        """GIVEN a PDL distributed over two buildings
        WHEN it switches to public lighting with an armoire
        THEN the type change, one UNLINK per building and the armoire creation
        are audited
        """
        with (
            patch(
                "app.services.pdl.log_update_audit", new_callable=AsyncMock
            ) as update,
            patch(
                "app.services.pdl.log_pdl_link_audit", new_callable=AsyncMock
            ) as link,
            patch(
                "app.services.armoire_eclairage.log_create_audit",
                new_callable=AsyncMock,
            ) as create,
        ):
            response = await authenticated_async_client.put(
                build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}/rattachement"),
                json={"type": ECLAIRAGE, "armoire": {"nom": "Armoire Sud"}},
            )
        assert response.status_code == 200, response.content

        update.assert_awaited_once()
        assert update.await_args.kwargs["old_values"] == {"type_rattachement": SITES}
        assert update.await_args.kwargs["new_values"] == {
            "type_rattachement": ECLAIRAGE
        }
        assert [c.kwargs["action"] for c in link.await_args_list] == [ACTION_UNLINK] * 2
        create.assert_awaited_once()
        assert create.await_args.kwargs["entity_type"] == ENTITY_ARMOIRE_ECLAIRAGE

    @pytest.mark.parametrize(
        "payload, status",
        [
            pytest.param(
                {"type": SITES, "distribution": {"items": []}}, 422, id="sans_site"
            ),
            pytest.param(
                {
                    "type": SITES,
                    "distribution": {"items": [{"siteId": "", "percentage": 1}]},
                },
                422,
                id="site_invalide",
            ),
        ],
    )
    async def test_to_sites_requires_a_site(
        self, payload, status, pdl_hierarchy, authenticated_async_client
    ):
        """GIVEN a public lighting PDL
        WHEN it switches to sites/buildings without a valid site
        THEN the request is refused
        """
        pdl = await _create_eclairage(
            authenticated_async_client, pdl_hierarchy["op"].id
        )
        response = await authenticated_async_client.put(
            build_api_url(f"pdls/{pdl['id']}/rattachement"), json=payload
        )
        assert response.status_code == status, response.content

    async def test_same_type_is_a_conflict(
        self, pdl_hierarchy, authenticated_async_client
    ):
        """GIVEN a sites/buildings PDL
        WHEN it is switched to sites/buildings
        THEN the request is refused (409)
        """
        response = await authenticated_async_client.put(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}/rattachement"),
            json={
                "type": SITES,
                "distribution": {
                    "items": [
                        {"siteId": str(pdl_hierarchy["site"].id), "percentage": 100}
                    ]
                },
            },
        )
        assert response.status_code == 409, response.content

    async def test_patch_distribution_refused_on_eclairage(
        self, pdl_hierarchy, authenticated_async_client
    ):
        """GIVEN a public lighting PDL
        WHEN a distribution is sent with PATCH /pdls/:pdl_id
        THEN the request is refused (422)
        """
        pdl = await _create_eclairage(
            authenticated_async_client, pdl_hierarchy["op"].id
        )
        response = await authenticated_async_client.patch(
            build_api_url(f"pdls/{pdl['id']}"),
            json={
                "distribution": {
                    "items": [
                        {"siteId": str(pdl_hierarchy["site"].id), "percentage": 100}
                    ]
                }
            },
        )
        assert response.status_code == 422, response.content


@pytest.mark.usefixtures("editor")
class TestRattachementSummary:
    async def test_summary_of_a_sites_pdl(
        self, pdl_hierarchy, integration_db_session, authenticated_async_client
    ):
        """GIVEN a PDL distributed over two buildings, with a consumption
        WHEN the recap of its change of attachment is read
        THEN it targets public lighting, lists the distribution that would be
        lost and the kept consumption, and modifies nothing
        """
        pdl = pdl_hierarchy["pdl"]
        pdl_id = pdl.id
        await ConsommationPDLFactory.create(session=integration_db_session, pdl=pdl)

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl_id}/rattachement-summary")
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["typeRattachement"] == SITES
        assert body["typeRattachementCible"] == ECLAIRAGE
        assert body["armoirePerdue"] is None
        assert body["consommationsCount"] == 1
        assert body["livraisonsCount"] == 0
        [site] = body["repartitionPerdue"]["items"]
        assert site["siteId"] == str(pdl_hierarchy["site"].id)
        assert sorted(b["percentage"] for b in site["batiments"]) == [45, 55]
        assert (
            await _count(
                integration_db_session,
                DistributionPDL,
                DistributionPDL.pdl_id == pdl_id,
            )
            == 2
        )

    async def test_summary_of_an_eclairage_pdl(
        self, pdl_hierarchy, integration_db_session, authenticated_async_client
    ):
        """GIVEN a public lighting PDL with an armoire
        WHEN the recap of its change of attachment is read
        THEN it targets sites/buildings and gives the armoire the change would
        delete, while the recap itself deletes nothing
        """
        pdl = await _create_eclairage(
            authenticated_async_client,
            pdl_hierarchy["op"].id,
            armoire={"nom": "Armoire Nord"},
        )

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl['id']}/rattachement-summary")
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["typeRattachement"] == ECLAIRAGE
        assert body["typeRattachementCible"] == SITES
        assert body["repartitionPerdue"] == {"items": []}
        assert body["armoirePerdue"]["nom"] == "Armoire Nord"
        assert await _count(integration_db_session, ArmoireEclairage) == 1

    async def test_summary_refused_for_a_gas_pdl(
        self, pdl_hierarchy, integration_db_session, authenticated_async_client
    ):
        """GIVEN a natural gas PDL attached to sites/buildings
        WHEN the recap of its change of attachment is read
        THEN it is refused (422): only electricity can go to public lighting
        """
        gaz = await PDLGazNaturelFactory.create(
            session=integration_db_session,
            op=pdl_hierarchy["op"],
            pdl_identifier="GI000001",
            type_energie="gaz_naturel",
        )

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{gaz.id}/rattachement-summary")
        )

        assert response.status_code == 422, response.content

    async def test_summary_of_an_unknown_pdl(self, authenticated_async_client):
        """GIVEN an id that matches no PDL
        WHEN the recap of its change of attachment is read
        THEN it is not found (404)
        """
        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{uuid4()}/rattachement-summary")
        )

        assert response.status_code == 404, response.content


class TestListAndDelete:
    async def test_list_filter_and_site_exclusion(
        self, editor, pdl_hierarchy, authenticated_async_client
    ):
        """GIVEN a sites/buildings PDL and a public lighting PDL of the OP
        WHEN the PDLs are listed by type, and by site
        THEN each type filter returns its PDL, and the site list ignores the
        lighting PDL
        """
        eclairage = await _create_eclairage(
            authenticated_async_client, pdl_hierarchy["op"].id
        )
        op_id = str(pdl_hierarchy["op"].id)

        for type_rattachement, expected in (
            (ECLAIRAGE, eclairage["id"]),
            (SITES, str(pdl_hierarchy["pdl"].id)),
        ):
            response = await authenticated_async_client.get(
                build_api_url("pdls"),
                params={"opId": op_id, "typeRattachement": type_rattachement},
            )
            assert response.status_code == 200, response.content
            assert [item["id"] for item in response.json()["items"]] == [expected]

        by_site = await authenticated_async_client.get(
            build_api_url("pdls"), params={"siteId": str(pdl_hierarchy["site"].id)}
        )
        assert [item["id"] for item in by_site.json()["items"]] == [
            str(pdl_hierarchy["pdl"].id)
        ]

    async def test_delete_pdl_deletes_armoire(
        self, editor, pdl_hierarchy, integration_db_session, authenticated_async_client
    ):
        """GIVEN a public lighting PDL with an armoire
        WHEN the PDL is deleted
        THEN its armoire is deleted too
        """
        pdl = await _create_eclairage(
            authenticated_async_client, pdl_hierarchy["op"].id, armoire={"nom": "A"}
        )
        response = await authenticated_async_client.delete(
            build_api_url(f"pdls/{pdl['id']}")
        )
        assert response.status_code == 204, response.content
        assert await _count(integration_db_session, ArmoireEclairage) == 0

    async def test_reader_cannot_change_rattachement(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN a user with the reader role on the OP
        WHEN they switch a PDL to public lighting
        THEN the request is refused (existence hidden: 404) and nothing changes
        """
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        response = await authenticated_async_client.put(
            build_api_url(f"pdls/{pdl_hierarchy['pdl'].id}/rattachement"),
            json={"type": ECLAIRAGE},
        )
        assert response.status_code == 404, response.content
        assert (
            await _count(
                integration_db_session,
                DistributionPDL,
                DistributionPDL.pdl_id == pdl_hierarchy["pdl"].id,
            )
            == 2
        )

    async def test_reader_cannot_read_rattachement_summary(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
    ):
        """GIVEN a user with the reader role on the OP
        WHEN they read the recap of a PDL's change of attachment
        THEN the PDL itself is readable but the recap is refused (existence
        hidden: 404), as it requires the write right of the change it previews
        """
        await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=pdl_hierarchy["op"],
            user=new_user,
            role=RoleEnum.reader,
        )
        pdl_id = pdl_hierarchy["pdl"].id
        readable = await authenticated_async_client.get(build_api_url(f"pdls/{pdl_id}"))
        assert readable.status_code == 200, readable.content

        response = await authenticated_async_client.get(
            build_api_url(f"pdls/{pdl_id}/rattachement-summary")
        )
        assert response.status_code == 404, response.content
