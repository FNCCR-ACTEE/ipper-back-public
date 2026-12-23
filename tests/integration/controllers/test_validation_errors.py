"""Error contract of the sites and batiments write routes (IS-1912 / IS-2073).

Every validation error of a request field must be usable by a client without
reading the message: the ``detail[]`` array names the field (``loc``, JSON
names, item index included) and the rule (``type``). Errors raised by the
service layer keep their historical envelope (``message``, ``name``,
``status_code``) and gain that ``detail[]`` next to it.
"""

from unittest.mock import AsyncMock, patch

from geoalchemy2.shape import from_shape
import httpx
import pytest
from shapely import MultiPolygon, Polygon
from sqlalchemy import func, select

from app.constants.geo import SRID_WGS_84
from app.enums.role import RoleEnum
from app.models.batiment import Batiment
from app.models.site import Site, SiteParcelle
from app.services.referentiel import ParcelleEmprisesResult

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.batiment_rnb import BatimentRNBFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.site import SiteFactory
from tests.factory.site_parcelle import SiteParcelleFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils.api import build_api_url


EMPRISE = {
    "type": "MultiPolygon",
    "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]],
}
"""A valid GeoJSON emprise, the same shape the factories store."""

DEFAULT_PARCELLE_EMPRISE_WKB = from_shape(
    MultiPolygon([Polygon([(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)])]),
    srid=SRID_WGS_84,
)


@pytest.fixture(autouse=True)
def mock_parcelle_referentiel():
    """Keep the create path offline: every parcelle reference resolves."""

    async def fake_fetch(references, *, session=None):
        refs = list(dict.fromkeys(references))
        return ParcelleEmprisesResult(
            emprises={ref: DEFAULT_PARCELLE_EMPRISE_WKB for ref in refs},
            known_refs=set(refs),
            failed_refs=set(),
        )

    with patch(
        "app.services.referentiel.fetch_parcelles_emprises_batch",
        side_effect=fake_fetch,
    ):
        yield


async def _site_with_batiments(session, user, nb_batiments=1):
    """A site of an OP the user can write, with ``nb_batiments`` buildings."""
    op = await OrganismePublicFactory.create(session=session, nom="OP Erreurs")
    _ = await UserRoleFactory.create(
        session=session, organisme_public=op, user=user, role=RoleEnum.editor
    )
    site = await SiteFactory.create(session=session, op=op, nom="Site erreurs")
    _ = await SiteParcelleFactory.create(
        session=session, site=site, reference_cadastrale="ERREUR001"
    )
    adresse = await AdresseFactory.create(session=session)
    batiments = [
        await BatimentFactory.create(
            session=session,
            site=site,
            nom=f"Batiment {index}",
            surface_plancher=400,
            surface_chauffee=100,
            adresse_principale=adresse,
        )
        for index in range(nb_batiments)
    ]
    for batiment in batiments:
        _ = await BatimentRNBFactory.create(session=session, batiment=batiment)
    await session.commit()
    return site, batiments


def _detail(response):
    """The single ``detail[]`` entry of a 422 response."""
    body = response.json()
    assert isinstance(body.get("detail"), list), body
    assert len(body["detail"]) == 1, body
    return body["detail"][0]


class TestBatimentPatchFieldErrors:
    """``PATCH /batiments/{id}`` names the field it refuses."""

    async def test_siren_format(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a malformed SIREN
        WHEN PATCH /batiments/{id}
        THEN 422 with the field and the ``siren_format`` code.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"sirenProprietaire": "21940"},
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "value_error.siren_format"
        assert detail["loc"] == ["body", "sirenProprietaire"]
        assert detail["msg"] == "Le SIREN doit contenir exactement 9 chiffres."

    async def test_siren_not_found_keeps_the_business_envelope(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a SIREN unknown to the DB and to the external API
        WHEN PATCH /batiments/{id}
        THEN the historical envelope is kept and ``detail[]`` locates the field.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            AsyncMock(return_value=None),
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"batiments/{batiment.id}"),
                json={"sirenOccupant": "999999998"},
            )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "SirenNotFoundError"
        assert body["status_code"] == 422
        assert "999999998" in body["message"]
        assert body["detail"] == [
            {
                "type": "value_error.siren_not_found",
                "loc": ["body", "sirenOccupant"],
                "msg": body["message"],
                "input": "999999998",
            }
        ]

    async def test_external_lookup_unavailable_is_a_503_without_detail(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN the external SIREN lookup failing
        WHEN PATCH /batiments/{id}
        THEN 503: an infrastructure failure carries no field error.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            AsyncMock(side_effect=httpx.ConnectError("boom")),
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"batiments/{batiment.id}"),
                json={"sirenOccupant": "999999997"},
            )

        assert response.status_code == 503, response.content
        body = response.json()
        assert body["name"] == "SirenExternalLookupUnavailableError"
        assert "detail" not in body

    async def test_surface_chauffee_above_plancher(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a heated surface above the floor surface
        WHEN PATCH /batiments/{id}
        THEN 422 naming ``surfaceChauffee`` (ER_039 code).
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceChauffee": 500},
        )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "SurfaceChauffeeValidationError"
        assert "Ne peut pas être supérieure" in body["message"]
        assert body["detail"] == [
            {
                "type": "value_error.surface_chauffee_gt_surface_plancher",
                "loc": ["body", "surfaceChauffee"],
                "msg": body["message"],
                "input": 500.0,
            }
        ]

    async def test_surface_refroidie_above_plancher(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a cooled surface above the floor surface
        WHEN PATCH /batiments/{id}
        THEN 422 naming ``surfaceRefroidie``, not the heated one.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"surfaceRefroidie": 500},
        )

        assert response.status_code == 422, response.content
        assert response.json()["detail"][0] == {
            "type": "value_error.surface_refroidie_gt_surface_plancher",
            "loc": ["body", "surfaceRefroidie"],
            "msg": response.json()["message"],
            "input": 500.0,
        }

    async def test_nom_null(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN an explicit null name
        WHEN PATCH /batiments/{id}
        THEN 422 naming ``nom``, with the message the front already displays.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"nom": None},
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "value_error.none_forbidden"
        assert detail["loc"] == ["body", "nom"]
        assert "Le nom ne peut pas être null" in detail["msg"]

    async def test_emprise_null(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN an explicit null geometry
        WHEN PATCH /batiments/{id}
        THEN 422 naming ``emprise``: the pair is never half-cleared.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"emprise": None},
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "value_error.none_forbidden"
        assert detail["loc"] == ["body", "emprise"]

    async def test_empty_rnbs(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN an empty RNB list
        WHEN PATCH /batiments/{id}
        THEN 422 naming ``rnbs``: the set is replaced, never emptied.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"emprise": EMPRISE, "rnbs": []},
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "too_short"
        assert detail["loc"] == ["body", "rnbs"]

    async def test_both_address_kinds(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a BAN address and a manual address in the same payload
        WHEN PATCH /batiments/{id}
        THEN 422 naming ``adresseManuelle``.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)
        adresse = await AdresseFactory.create(session=integration_db_session)
        await integration_db_session.commit()

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={
                "adressePrincipale": adresse.cle_interop_ban,
                "adresseManuelle": "13 rue Aristide Briand",
            },
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "value_error.multiple_adresse_types"
        assert detail["loc"] == ["body", "adresseManuelle"]
        assert detail["msg"] == (
            "adressePrincipale et adresseManuelle ne peuvent pas être "
            "renseignées ensemble : un seul type d'adresse est actif à la fois."
        )

    async def test_emprise_without_rnbs(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a geometry without the RNB set
        WHEN PATCH /batiments/{id}
        THEN 422 with the ``emprise_rnbs_mismatch`` code.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            json={"emprise": EMPRISE},
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "value_error.emprise_rnbs_mismatch"
        assert detail["loc"] == ["body"]

    async def test_unknown_address_keeps_the_business_envelope(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a BAN key the referentiel does not know
        WHEN PATCH /batiments/{id}
        THEN 422 (a payload value, not a missing resource) naming the field.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)
        cle = "1111_1111_1111"

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value={}),
            ),
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"batiments/{batiment.id}"),
                json={"adressePrincipale": cle},
            )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "AdresseNotFoundError"
        assert body["detail"] == [
            {
                "type": "value_error.adresse_not_found",
                "loc": ["body", "adressePrincipale"],
                "msg": f"Aucune adresse ne correspond à la clé {cle}",
                "input": cle,
            }
        ]


class TestSitePatchFieldErrors:
    """``PATCH /sites/{id}`` names the field, item index included."""

    async def test_nom_null(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN an explicit null name
        WHEN PATCH /sites/{id}
        THEN 422 naming ``nom``.
        """
        site, _ = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id}"),
            json={"nom": None},
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "value_error.none_forbidden"
        assert detail["loc"] == ["body", "nom"]

    async def test_parcelles_null(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN an explicit null parcelle list
        WHEN PATCH /sites/{id}
        THEN 422 naming ``parcelles``.
        """
        site, _ = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site.id}"),
            json={"parcelles": None},
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "value_error.none_forbidden"
        assert detail["loc"] == ["body", "parcelles"]

    async def test_batiment_item_surface_error_carries_the_index(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a target list whose second item breaks the surface rule
        WHEN PATCH /sites/{id}
        THEN 422 whose ``loc`` names ``batiments[1].surfaceChauffee``.
        """
        site, (first, second) = await _site_with_batiments(
            integration_db_session, new_user, nb_batiments=2
        )
        site_id, first_id, second_id = site.id, first.id, second.id

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={
                "batiments": [
                    {"id": str(first_id), "nom": "Renommé"},
                    {"id": str(second_id), "surfaceChauffee": 500},
                ]
            },
        )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "SurfaceChauffeeValidationError"
        assert body["detail"][0]["loc"] == [
            "body",
            "batiments",
            1,
            "surfaceChauffee",
        ]

    async def test_batiment_item_unknown_id_carries_the_index(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a target list naming a batiment that is not on the site
        WHEN PATCH /sites/{id}
        THEN 422 whose ``loc`` names ``batiments[0].id``.
        """
        site, _ = await _site_with_batiments(integration_db_session, new_user)
        site_id = site.id
        foreign_id = "7c9e6679-7425-40de-944b-e07fc1f90ae7"

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={"batiments": [{"id": foreign_id, "nom": "Ailleurs"}]},
        )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "BatimentNotOnSiteError"
        assert body["detail"][0]["type"] == "value_error.batiment_not_on_site"
        assert body["detail"][0]["loc"] == ["body", "batiments", 0, "id"]

    async def test_batiment_item_nom_null_carries_the_index(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a target list whose second item carries an explicit null name
        WHEN PATCH /sites/{id}
        THEN the schema error names the item and the field; ``loc`` also
             contains the discriminating tag, which a client reads past.
        """
        site, (first, second) = await _site_with_batiments(
            integration_db_session, new_user, nb_batiments=2
        )
        site_id, first_id, second_id = site.id, first.id, second.id

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={
                "batiments": [
                    {"id": str(first_id), "nom": "Renommé"},
                    {"id": str(second_id), "nom": None},
                ]
            },
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "value_error.none_forbidden"
        assert detail["loc"][:3] == ["body", "batiments", 1]
        assert detail["loc"][-1] == "nom"

    async def test_batiment_item_unknown_siren_carries_the_index(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a target list whose second item carries an unknown SIREN
        WHEN PATCH /sites/{id}
        THEN 422 whose ``loc`` names ``batiments[1].sirenOccupant``.
        """
        site, (first, second) = await _site_with_batiments(
            integration_db_session, new_user, nb_batiments=2
        )
        site_id, first_id, second_id = site.id, first.id, second.id

        with patch(
            "app.services.organisme_public.lookup_siren_external",
            AsyncMock(return_value=None),
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site_id}"),
                json={
                    "batiments": [
                        {"id": str(first_id), "nom": "Renommé"},
                        {"id": str(second_id), "sirenOccupant": "999999996"},
                    ]
                },
            )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "SirenNotFoundError"
        assert body["detail"][0]["loc"] == [
            "body",
            "batiments",
            1,
            "sirenOccupant",
        ]

    async def test_batiment_item_unknown_address_carries_the_index(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a target list whose second item carries an unknown BAN key
        WHEN PATCH /sites/{id}
        THEN 422 whose ``loc`` names ``batiments[1].adressePrincipale``.
        """
        site, (first, second) = await _site_with_batiments(
            integration_db_session, new_user, nb_batiments=2
        )
        site_id, first_id, second_id = site.id, first.id, second.id
        cle = "2222_2222_2222"

        with (
            patch(
                "app.services.adresse.fetch_adresses_data",
                AsyncMock(return_value={}),
            ),
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site_id}"),
                json={
                    "batiments": [
                        {"id": str(first_id), "nom": "Renommé"},
                        {"id": str(second_id), "adressePrincipale": cle},
                    ]
                },
            )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "AdresseNotFoundError"
        assert body["detail"][0]["loc"] == [
            "body",
            "batiments",
            1,
            "adressePrincipale",
        ]

    async def test_created_batiment_surface_error_carries_the_index(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a target list whose second item creates an inconsistent building
        WHEN PATCH /sites/{id}
        THEN 422 naming ``batiments[1].surfaceChauffee``, before any write.
        """
        site, (first,) = await _site_with_batiments(integration_db_session, new_user)
        site_id, first_id = site.id, first.id

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={
                "batiments": [
                    {"id": str(first_id), "nom": "Renommé"},
                    {
                        "nom": "Nouveau bâtiment",
                        "emprise": EMPRISE,
                        "rnbs": ["RNBNEW001"],
                        "surfacePlancher": 100.0,
                        "surfaceChauffee": 200.0,
                    },
                ]
            },
        )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "SurfaceChauffeeValidationError"
        assert body["detail"][0]["loc"] == [
            "body",
            "batiments",
            1,
            "surfaceChauffee",
        ]
        # Nothing was written: the rename carried by the first item is rolled back.
        await integration_db_session.refresh(first)
        assert first.nom == "Batiment 0"

    async def test_lowered_plancher_below_a_cooled_surface(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a building with a recorded cooled surface
        WHEN PATCH /sites/{id} lowers its floor surface below it
        THEN 422 naming ``surfacePlancher`` with the cooled wording.
        """
        site, (batiment,) = await _site_with_batiments(integration_db_session, new_user)
        site_id, batiment_id = site.id, batiment.id

        first = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment_id}"),
            json={"surfaceRefroidie": 300},
        )
        assert first.status_code == 200, first.content

        response = await authenticated_async_client.patch(
            build_api_url(f"sites/{site_id}"),
            json={"batiments": [{"id": str(batiment_id), "surfacePlancher": 150}]},
        )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["detail"][0]["type"] == (
            "value_error.surface_plancher_lt_surface_refroidie"
        )
        assert body["detail"][0]["loc"] == [
            "body",
            "batiments",
            0,
            "surfacePlancher",
        ]
        assert "inférieure à la surface refroidie" in body["message"]

    async def test_unknown_parcelle_names_the_field(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a parcelle reference the referentiel does not know
        WHEN PATCH /sites/{id}
        THEN 422 (the site stays unchanged) naming ``parcelles``.
        """
        site, _ = await _site_with_batiments(integration_db_session, new_user)
        site_id = site.id

        async def fake_fetch(references, *, session=None):
            return ParcelleEmprisesResult(
                emprises={}, known_refs=set(), failed_refs=set()
            )

        with patch(
            "app.services.referentiel.fetch_parcelles_emprises_batch",
            side_effect=fake_fetch,
        ):
            response = await authenticated_async_client.patch(
                build_api_url(f"sites/{site_id}"),
                json={"parcelles": ["PARCELLE_INCONNUE"]},
            )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "ParcelleNotFoundError"
        assert body["detail"] == [
            {
                "type": "value_error.parcelle_not_found",
                "loc": ["body", "parcelles"],
                "msg": body["message"],
                "input": ["PARCELLE_INCONNUE"],
            }
        ]
        # The site keeps its parcelle: the failed update rolled back.
        references = await integration_db_session.scalars(
            select(SiteParcelle.reference_cadastrale).where(
                SiteParcelle.site_id == site_id
            )
        )
        assert list(references) == ["ERREUR001"]


class TestCreateSiteFieldErrors:
    """Creation reports the same located errors, and writes nothing."""

    async def test_batiment_item_surface_error_carries_the_index(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a creation payload whose building breaks the surface rule
        WHEN POST /sites
        THEN 422 naming ``batiments[0].surfaceChauffee`` and no site created.
        """
        op = await OrganismePublicFactory.create(
            session=integration_db_session, nom="OP Création"
        )
        _ = await UserRoleFactory.create(
            session=integration_db_session,
            organisme_public=op,
            user=new_user,
            role=RoleEnum.editor,
        )
        adresse = await AdresseFactory.create(session=integration_db_session)
        await integration_db_session.commit()

        response = await authenticated_async_client.post(
            build_api_url("sites"),
            json={
                "opId": str(op.id),
                "nom": "Site refusé",
                "usagePrincipal": "ecole",
                "parcelles": ["ERREUR002"],
                "adressePrincipale": adresse.cle_interop_ban,
                "batiments": [
                    {
                        "nom": "Bâtiment trop chauffé",
                        "emprise": EMPRISE,
                        "rnbs": ["RNBX001"],
                        "surfacePlancher": 100.0,
                        "surfaceChauffee": 200.0,
                    }
                ],
            },
        )

        assert response.status_code == 422, response.content
        body = response.json()
        assert body["name"] == "SurfaceChauffeeValidationError"
        assert body["detail"][0]["loc"] == [
            "body",
            "batiments",
            0,
            "surfaceChauffee",
        ]
        batiment_count = await integration_db_session.scalar(
            select(func.count()).select_from(Batiment)
        )
        site_count = await integration_db_session.scalar(
            select(func.count()).select_from(Site)
        )
        assert (batiment_count, site_count) == (0, 0)


NATIVE_ERROR_KEYS = {"type", "loc", "msg", "input", "ctx"}
"""Keys of a 422 entry of a built-in Pydantic validator carrying a context.

FastAPI builds these entries without the ``url`` of the Pydantic documentation.
"""


class TestNonFiniteFloatInput:
    """``PATCH /batiments/{id}`` answers 422, not 500, on an infinite number."""

    @staticmethod
    async def _patch_raw(client, batiment, raw_body: str):
        """Send ``raw_body`` as is: httpx refuses to encode a non-finite float."""
        return await client.patch(
            build_api_url(f"batiments/{batiment.id}"),
            content=raw_body.encode(),
            headers={"Content-Type": "application/json"},
        )

    async def test_infinite_number_on_an_integer_field(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a body whose integer field overflows to infinity (1e400)
        WHEN PATCH /batiments/{id}
        THEN 422 naming the field, the value echoed as a string.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await self._patch_raw(
            authenticated_async_client, batiment, '{"anneeConstruction": 1e400}'
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["loc"] == ["body", "anneeConstruction"]
        assert detail["input"] == "inf"

    async def test_infinite_number_on_a_float_field(
        self, authenticated_async_client, integration_db_session, new_user
    ):
        """GIVEN a body whose float field overflows to minus infinity (-1e400)
        WHEN PATCH /batiments/{id}
        THEN 422 on the bound of the field, the value echoed as a string.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await self._patch_raw(
            authenticated_async_client, batiment, '{"surfaceChauffee": -1e400}'
        )

        assert response.status_code == 422, response.content
        detail = _detail(response)
        assert detail["type"] == "greater_than_equal"
        assert detail["loc"] == ["body", "surfaceChauffee"]
        assert detail["input"] == "-inf"

    @pytest.mark.parametrize(
        ("payload", "error_type", "loc"),
        [
            pytest.param(
                {"usagePrincipal": "usage_inconnu"},
                "enum",
                ["body", "usagePrincipal"],
                id="enum",
            ),
            pytest.param(
                {"surfaceChauffee": -1},
                "greater_than_equal",
                ["body", "surfaceChauffee"],
                id="bound",
            ),
        ],
    )
    async def test_finite_value_keeps_the_native_entry(
        self,
        authenticated_async_client,
        integration_db_session,
        new_user,
        payload,
        error_type,
        loc,
    ):
        """GIVEN a finite value one of Pydantic's built-in validators refuses
        WHEN PATCH /batiments/{id}
        THEN the 422 entry keeps its native keys and echoes the value as sent.
        """
        _, (batiment,) = await _site_with_batiments(integration_db_session, new_user)

        response = await authenticated_async_client.patch(
            build_api_url(f"batiments/{batiment.id}"), json=payload
        )

        assert response.status_code == 422, response.content
        assert set(response.json()) == {"detail"}
        detail = _detail(response)
        assert set(detail) == NATIVE_ERROR_KEYS
        assert detail["type"] == error_type
        assert detail["loc"] == loc
        (sent,) = payload.values()
        assert detail["input"] == sent
